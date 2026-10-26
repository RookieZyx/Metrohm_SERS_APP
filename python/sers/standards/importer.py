"""Build ``app/standards/library.json`` from the user's standard SERS spectra (Excel).

    python -m sers.standards.importer "<folder with *_SERS_*.xlsx>"
        [--background "<sensor background .csv>"] [--out app/standards/library.json]

Expected workbook layout (as supplied 2026-10-25): one file per substance named
``<Name>_SERS_<n>_Concentrations.xlsx``; one sheet per concentration (e.g. "100 ppm");
column A = "Raman shift" (cm⁻¹), columns B… = one spectrum each (already baseline-corrected).

For each substance the sheet with the highest concentration is averaged, passed through the
same ALS baseline as test spectra (so both are processed identically), and stored as a
unit-norm shape together with its main peaks (within the analysis range) and provenance.
The optional sensor background (CSV: Raman shift, intensity; one spectrum) is stored the same
way as a ``background`` entry: it takes part in the fit but is never reported (its bands at
501, 607, 1146, 1268 cm-1 ... overlap pesticide peaks). The input files are only read.
Needs ``openpyxl`` (development only; the app itself does not).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path

import numpy as np

from ..analysis import X_MAX, X_MIN, als_baseline, peak_in_window, suggest_peaks

LIBRARY_PATH = Path(__file__).resolve().parent / "library.json"
LETTERS = "ABCDEFGH"


def _ppm(sheet_name: str) -> float:
    m = re.match(r"\s*([\d.]+)\s*ppm", sheet_name, re.I)
    if not m:
        raise ValueError(f"sheet name {sheet_name!r} is not like '100 ppm'")
    return float(m.group(1))


def read_workbook(path: Path) -> dict[str, tuple[np.ndarray, np.ndarray]]:
    """``{sheet name: (x, spectra[n, points])}`` for every sheet of one workbook."""
    import openpyxl

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    out = {}
    try:
        for ws in wb.worksheets:
            rows = list(ws.iter_rows(values_only=True))
            if not rows or str(rows[0][0]).strip().lower() != "raman shift":
                raise ValueError(f"{path.name} / {ws.title}: first cell must be 'Raman shift'")
            body = [r for r in rows[1:] if r and r[0] is not None]
            x = np.array([float(r[0]) for r in body])
            y = np.array([[float(v) for v in r[1:] if v is not None] for r in body]).T
            out[ws.title] = (x, y)
    finally:
        wb.close()
    return out


def substance_entry(name: str, path: Path, letter: str) -> dict:
    """Library entry for one workbook (highest-concentration sheet)."""
    sheets = read_workbook(path)
    sheet = max(sheets, key=_ppm)
    x, spectra = sheets[sheet]
    if not np.allclose(np.diff(x), 1.0) or x[0] != 400 or x[-1] != 2300:
        raise ValueError(f"{path.name}: expected 400-2300 cm-1 in 1 cm-1 steps")
    mean = spectra.mean(axis=0)
    shape = mean - als_baseline(mean)
    norm = float(np.linalg.norm(shape))
    windows = suggest_peaks(x, shape, n=6)
    peaks = sorted(windows, key=lambda w: -peak_in_window(x, shape, w, 1.0).height_counts)[:5]
    return {
        "letter": letter,
        "name": name,
        "peaks": sorted(int(w.label) for w in peaks),
        "shape": [round(float(v) / norm, 7) for v in shape],
        "provenance": {"file": path.name, "sheet": sheet, "n_spectra": int(spectra.shape[0]),
                       "concentrations": sorted(sheets, key=_ppm), "norm": round(norm, 3),
                       "processing": "mean of sheet; ALS baseline (same as test spectra); unit norm"},
    }


def read_csv_spectrum(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """(x, y) from a two-column CSV (Raman shift, intensity); a header row is skipped."""
    import csv

    xs, ys = [], []
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            if len(row) < 2:
                continue
            try:
                xs.append(float(row[0]))
                ys.append(float(row[1]))
            except ValueError:
                continue  # header
    return np.array(xs), np.array(ys)


def background_entry(path: Path) -> dict:
    """Library entry for the sensor background (fit component, never reported)."""
    x, y = read_csv_spectrum(path)
    if len(x) != 1901 or x[0] != 400 or x[-1] != 2300:
        raise ValueError(f"{path.name}: expected 400-2300 cm-1 in 1 cm-1 steps")
    shape = y - als_baseline(y)
    norm = float(np.linalg.norm(shape))
    return {"name": "Sensor background", "shape": [round(float(v) / norm, 7) for v in shape],
            "provenance": {"file": path.name, "n_spectra": 1, "norm": round(norm, 3),
                           "processing": "ALS baseline (same as test spectra); unit norm"}}


def build_library(folder: Path, background: Path | None = None) -> dict:
    """Library dict from every ``*_SERS_*.xlsx`` in ``folder`` (letters A, B, … alphabetically)."""
    files = sorted(folder.glob("*_SERS_*.xlsx"), key=lambda p: p.name.lower())
    if not files:
        raise FileNotFoundError(f"no *_SERS_*.xlsx files in {folder}")
    if len(files) > len(LETTERS):
        raise ValueError(f"at most {len(LETTERS)} substances supported")
    subs = []
    for letter, f in zip(LETTERS, files):
        name = f.name.split("_SERS_")[0].replace("_", " ")
        print(f"  {letter}: {name} <- {f.name}", flush=True)
        subs.append(substance_entry(name, f, letter))
    lib = {"version": date.today().isoformat(), "x0": 400, "step": 1, "points": 1901,
           "analysis_range": [X_MIN, X_MAX], "source_folder": folder.name, "substances": subs}
    if background is not None:
        print(f"  background <- {background.name}", flush=True)
        lib["background"] = background_entry(background)
    return lib


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m sers.standards.importer", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", type=Path)
    ap.add_argument("--background", type=Path, default=None,
                    help="sensor background spectrum (CSV: Raman shift, intensity)")
    ap.add_argument("--out", type=Path, default=LIBRARY_PATH)
    args = ap.parse_args(argv)
    lib = build_library(args.folder, args.background)
    args.out.write_text(json.dumps(lib, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {args.out} ({len(lib['substances'])} substances)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
