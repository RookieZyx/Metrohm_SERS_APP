"""Held-out validation of the screening on the user's real standard spectra (CLAUDE.md v1.3).

A library is built from spectra 1–60 of each substance's 100 ppm sheet (+ the real sensor
background); blind samples are the sensor background (intensity ×0.6–1.4) + 3-scan means of
spectra 61–120 (any concentration), summed for mixtures, + sensor-level noise (σ 57 per scan).
Skipped if the raw folder (outside the project) or openpyxl is not available.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

RAW = Path(__file__).resolve().parents[2] / "pesticides Raman raw data"
openpyxl = pytest.importorskip("openpyxl")
pytestmark = pytest.mark.skipif(not (RAW / "Sensor background.csv").is_file(),
                                reason="raw standards folder not available")


@pytest.fixture(scope="module")
def data():
    from sers.standards.importer import read_workbook

    out = {}
    for f in sorted(RAW.glob("*_SERS_*.xlsx")):
        out[f.name.split("_SERS_")[0]] = read_workbook(f)
    return out


def test_held_out_blind_samples(data) -> None:
    from sers.analysis import als_baseline
    from sers.standards.importer import read_csv_spectrum
    from sers.unmixing import unmix

    names = sorted(data)
    x = data[names[0]]["100 ppm"][0]
    subs = []
    for letter, n in zip("ABCDE", names):
        m = data[n]["100 ppm"][1][:60].mean(axis=0)
        s = m - als_baseline(m)
        subs.append({"letter": letter, "name": n, "shape": (s / np.linalg.norm(s)).tolist()})
    _, bg = read_csv_spectrum(RAW / "Sensor background.csv")
    bgc = bg - als_baseline(bg)
    lib = {"version": "test", "x0": 400, "step": 1, "points": 1901, "analysis_range": [400, 1800],
           "substances": subs, "background": {"shape": (bgc / np.linalg.norm(bgc)).tolist()}}
    concs = ["0.01 ppm", "0.1 ppm", "1 ppm", "10 ppm", "100 ppm"]
    rng = np.random.default_rng(7)
    tp = fp = fn = tn = 0
    blank_hits = blanks = 0
    high = [0, 0]
    errors = []
    for _ in range(200):
        k = int(rng.integers(0, 4))
        present = rng.choice(5, size=k, replace=False)
        y = bg * rng.uniform(0.6, 1.4) + rng.normal(0, 57, x.size) / np.sqrt(3)  # sensor + noise
        parts = {}
        for i in present:
            ci = int(rng.integers(0, 5))
            s = data[names[i]][concs[ci]][1][60 + rng.choice(60, 3, replace=False)].mean(axis=0)
            y = y + s
            parts[i] = (ci, s)
        r = unmix(x, y, library=lib)
        det = np.array([t["detected"] for t in r["targets"]])
        truth = np.zeros(5, bool)
        truth[present] = True
        tp += (det & truth).sum(); fp += (det & ~truth).sum()
        fn += (~det & truth).sum(); tn += (~det & ~truth).sum()
        if k == 0:
            blanks += 1
            blank_hits += det.any()
        for i, (ci, _) in parts.items():
            if ci >= 3:
                high[0] += det[i]; high[1] += 1
        if k >= 2 and det.any():
            pure = np.zeros(5)
            for i, (_, s) in parts.items():
                pure[i] = unmix(x, s + bg, library=lib)["targets"][i]["coefficient"]
            share = np.array([t["share_percent"] for t in r["targets"]])
            errors.append(np.abs(share - 100 * pure / pure.sum()).max())
    assert blank_hits == 0, "a blank sample produced a detection"
    assert fp / (fp + tn) < 0.05
    assert high[0] / high[1] > 0.95  # >= 10 ppm
    assert tp / (tp + fn) > 0.7  # incl. 0.01-0.1 ppm (~33 % / ~53 % detected)
    assert np.median(errors) < 4.0
