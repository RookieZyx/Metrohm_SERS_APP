"""Measurement-set folders: save (rep JSON, result.csv, meta.json), history, load, rename.

Layout::

    data/<YYYYMMDD_HHMMSS>_<name>/
        rep1.json rep2.json rep3.json   # exact device payload bytes
        result.csv                      # wavenumber,rep1,rep2,rep3,mean,sd
        meta.json
        peaks.csv                       # v1.2 peak analysis (only if a preset was used)
        targets.csv                     # v1.3 screening: detected substances and relative share
"""
from __future__ import annotations

import csv
import json
import logging
import os
import re
from datetime import datetime
from pathlib import Path

import numpy as np

from .analysis import Preset, analyse_set
from .measurement import SetResult

log = logging.getLogger("mira.storage")

from .paths import DATA_DIR  # Documents\SERS_App\data
DEFAULT_NAME = "sample"
MAX_NAME_LEN = 60
APP_VERSION = "0.2"

_FOLDER_RE = re.compile(r"(\d{8}_\d{6})_([A-Za-z0-9_-]+)")


def sanitize_name(name: str) -> str:
    """Reduce a user-given name to ``[A-Za-z0-9_-]``; empty → ``sample``.

    Runs of other characters become a single ``_``; leading/trailing ``_`` are
    stripped and the result is cut to 60 characters.
    """
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", name or "").strip("_")[:MAX_NAME_LEN].strip("_")
    return clean or DEFAULT_NAME


def _check_folder(folder: str, base_dir: Path) -> Path:
    """Return the path of an existing set folder; reject anything that isn't one."""
    if not _FOLDER_RE.fullmatch(folder or ""):
        raise ValueError(f"not a measurement-set folder name: {folder!r}")
    path = base_dir / folder
    if not (path / "meta.json").is_file():
        raise FileNotFoundError(f"no measurement set {folder!r}")
    return path


def _write_json(path: Path, obj: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def write_csv(path: Path, x: np.ndarray, reps: list[np.ndarray],
              mean: np.ndarray | None, sd: np.ndarray | None) -> None:
    """Write ``wavenumber,rep1..repN[,mean,sd]``; mean/sd columns only when available."""
    header = ["wavenumber"] + [f"rep{i}" for i in range(1, len(reps) + 1)]
    cols = [x, *reps]
    if mean is not None and sd is not None:
        header += ["mean", "sd"]
        cols += [mean, sd]
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        for row in zip(*cols):
            w.writerow([f"{v:.10g}" for v in row])


def build_meta(result: SetResult, folder: str, device_serial: str | None,
               firmware: str | None, simulated: bool = False) -> dict:
    """Assemble the ``meta.json`` content for a set."""
    return {
        "name": result.name,
        "folder": folder,
        "created": result.started.isoformat(timespec="seconds"),
        "status": result.status,
        "error": result.error,
        "params": result.params.to_dict(),
        "n_planned": result.n_planned,
        "n_completed": len(result.spectra),
        "scan_numbers": [s.scan_number for s in result.spectra],
        "scans": [
            {
                "rep": i,
                "file": f"rep{i}.json",
                "scan_number": s.scan_number,
                "acquired_device_time": s.data.get("AcquireDateTime"),
                "start_s": round(s.start_s, 3),
                "download_s": round(s.download_s, 3),
            }
            for i, s in enumerate(result.spectra, 1)
        ],
        "durations": {
            "total_s": round(result.total_s, 3),
            "per_scan_s": [round(s.start_s + s.download_s, 3) for s in result.spectra],
            "estimate_s": round(result.params.set_estimate_s(result.n_planned), 1),
        },
        "device": {"serial": device_serial, "firmware": firmware, "simulated": simulated},
        "analysis": None,  # filled by write_analysis() when a peak preset is used
        "unmixing": None,  # filled by write_unmixing() when screening is on (v1.3)
        "app_version": APP_VERSION,
    }


def save_set(result: SetResult, base_dir: Path = DATA_DIR,
             device_serial: str | None = None, firmware: str | None = None,
             simulated: bool = False) -> Path:
    """Save a set (even a partial one) to a new folder and return its path."""
    base_dir.mkdir(parents=True, exist_ok=True)
    name = sanitize_name(result.name)
    result.name = name
    stem = f"{result.started:%Y%m%d_%H%M%S}_{name}"
    folder, n = stem, 2
    while (base_dir / folder).exists():
        folder, n = f"{stem}-{n}", n + 1
    path = base_dir / folder
    path.mkdir()
    for i, spec in enumerate(result.spectra, 1):
        (path / f"rep{i}.json").write_bytes(spec.raw)
    if result.spectra:
        mean, sd = result.stats()
        write_csv(path / "result.csv", result.x, [s.y for s in result.spectra], mean, sd)
    _write_json(path / "meta.json", build_meta(result, folder, device_serial, firmware, simulated))
    log.info("saved set %s (%s, %d scans)", folder, result.status, len(result.spectra))
    return path


def list_sets(base_dir: Path = DATA_DIR) -> list[dict]:
    """Return ``meta.json`` of every saved set, newest first (by timestamp prefix)."""
    if not base_dir.is_dir():
        return []
    sets = []
    for p in sorted(base_dir.iterdir(), key=lambda p: p.name, reverse=True):
        if not (p.is_dir() and _FOLDER_RE.fullmatch(p.name)):
            continue
        try:
            meta = json.loads((p / "meta.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("skipping %s: %s", p.name, exc)
            continue
        meta["folder"] = p.name
        sets.append(meta)
    return sets


def load_set(folder: str, base_dir: Path = DATA_DIR) -> dict:
    """Load a set: ``{"meta", "x", "reps", "mean", "sd"}`` (arrays as lists, mean/sd may be None)."""
    path = _check_folder(folder, base_dir)
    meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
    meta["folder"] = folder
    out: dict = {"meta": meta, "x": [], "reps": [], "mean": None, "sd": None}
    csv_path = path / "result.csv"
    if not csv_path.is_file():
        return out
    with csv_path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    header, body = rows[0], np.array(rows[1:], dtype=float)
    cols = {h: body[:, i].tolist() for i, h in enumerate(header)}
    out["x"] = cols["wavenumber"]
    out["reps"] = [cols[h] for h in header if h.startswith("rep")]
    out["mean"] = cols.get("mean")
    out["sd"] = cols.get("sd")
    return out


def rename_set(folder: str, new_name: str, base_dir: Path = DATA_DIR) -> str:
    """Rename a set, keeping its timestamp prefix. Returns the new folder name.

    Updates ``meta.json`` (``name``, ``folder``). Raises ``FileExistsError`` if the
    target folder already exists.
    """
    path = _check_folder(folder, base_dir)
    prefix = _FOLDER_RE.fullmatch(folder).group(1)
    name = sanitize_name(new_name)
    new_folder = f"{prefix}_{name}"
    new_path = base_dir / new_folder
    if new_folder != folder:
        if new_path.exists():
            raise FileExistsError(f"a set named {new_folder!r} already exists")
        path.rename(new_path)
    meta_path = new_path / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update(name=name, folder=new_folder,
                renamed=datetime.now().isoformat(timespec="seconds"))
    try:
        _write_json(meta_path, meta)
    except OSError:
        if new_folder != folder:
            new_path.rename(path)  # keep folder and meta consistent
        raise
    log.info("renamed set %s -> %s", folder, new_folder)
    return new_folder


def delete_set(folder: str, base_dir: Path = DATA_DIR, trash_dir: Path | None = None) -> Path:
    """Remove a set from History by moving its folder to ``trash_dir`` (default: ``trash`` next
    to ``base_dir``). Nothing is erased; the raw files stay recoverable. Returns the new path.
    """
    path = _check_folder(folder, base_dir)
    trash = trash_dir or base_dir.parent / "trash"
    trash.mkdir(parents=True, exist_ok=True)
    target = trash / folder
    n = 2
    while target.exists():  # the same folder name deleted before
        target = trash / f"{folder}~{n}"
        n += 1
    path.rename(target)
    log.info("deleted set %s -> %s", folder, target)
    return target


# --------------------------------------------------------------------------- peak analysis (v1.2)

PEAKS_HEADER = ["label", "lo", "hi", "rep", "position", "height_counts", "height_cps"]
TARGETS_HEADER = ["target", "name", "coefficient", "t_value", "detected", "share_percent", "status"]


def write_analysis(path: Path, analysis: dict | None) -> None:
    """Write ``peaks.csv`` and the ``analysis`` block of ``meta.json`` for the set at ``path``.

    ``analysis=None`` removes both (set analysed with no preset). Raw files are untouched.
    """
    peaks = path / "peaks.csv"
    if analysis is None:
        peaks.unlink(missing_ok=True)
    else:
        analysis = {**analysis, "analysed": datetime.now().isoformat(timespec="seconds")}
        with peaks.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(PEAKS_HEADER)
            for rep_i, rep in enumerate(analysis["reps"], 1):
                for r in rep:
                    w.writerow([r["label"], f"{r['lo']:g}", f"{r['hi']:g}", rep_i,
                                f"{r['position']:.3f}", f"{r['height_counts']:.4f}",
                                f"{r['height_cps']:.4f}"])
    meta_path = path / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["analysis"] = analysis
    _write_json(meta_path, meta)


def read_reps(path: Path) -> tuple[np.ndarray, list[np.ndarray]]:
    """x and the intensities of every ``repN.json`` in a set folder (from the raw device files)."""
    from .mira.device import parse_spectrum_payload

    files = sorted(path.glob("rep*.json"), key=lambda p: int(p.stem[3:]))
    x, reps = None, []
    for f in files:
        _, fx, fy = parse_spectrum_payload(f.read_bytes())
        if x is None:
            x = fx
        elif fx.shape != x.shape or not np.allclose(fx, x):
            raise ValueError(f"{f.name} has a different wavenumber axis")
        reps.append(fy)
    if x is None:
        raise ValueError("set has no spectra")
    return x, reps


def analyse_saved_set(folder: str, preset: Preset | None,
                      base_dir: Path = DATA_DIR) -> dict | None:
    """(Re-)analyse a saved set with ``preset`` (or clear its analysis with None)."""
    path = _check_folder(folder, base_dir)
    if preset is None:
        write_analysis(path, None)
        return None
    meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
    x, reps = read_reps(path)
    analysis = analyse_set(x, reps, preset, float(meta["params"]["int_time"]))
    write_analysis(path, analysis)
    log.info("analysed %s with preset %r", folder, preset.name)
    return json.loads((path / "meta.json").read_text(encoding="utf-8"))["analysis"]


# --------------------------------------------------------------------------- screening (v1.3)

def write_unmixing(path: Path, result: dict | None) -> None:
    """Write ``targets.csv`` and the ``unmixing`` block of ``meta.json`` (None removes both)."""
    targets_csv = path / "targets.csv"
    if result is None:
        targets_csv.unlink(missing_ok=True)
    else:
        result = {**result, "analysed": datetime.now().isoformat(timespec="seconds")}
        with targets_csv.open("w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(TARGETS_HEADER)
            for t in result["targets"]:
                w.writerow([t["target"], t["name"], f"{t['coefficient']:.4f}",
                            f"{t['t_value']:.2f}", "yes" if t["detected"] else "no",
                            f"{t['share_percent']:.2f}", t.get("status", "")])
    meta_path = path / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["unmixing"] = result
    _write_json(meta_path, meta)


def unmix_saved_set(folder: str, letters: list[str] | None,
                    base_dir: Path = DATA_DIR) -> dict | None:
    """(Re-)screen a saved set against the library substances ``letters`` (None/[] = remove)."""
    from .unmixing import unmix

    path = _check_folder(folder, base_dir)
    if not letters:
        write_unmixing(path, None)
        return None
    x, reps = read_reps(path)
    result = unmix(x, np.mean(reps, axis=0), letters)
    write_unmixing(path, result)
    log.info("screened %s: detected %s, R2 %.3f", folder,
             [t["target"] for t in result["targets"] if t["detected"]] or "none", result["r2"])
    return json.loads((path / "meta.json").read_text(encoding="utf-8"))["unmixing"]
