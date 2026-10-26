"""Screening (v1.3): importer, saving targets.csv/meta, worker integration, API.

Ported from the PC's test_screening_flow.py (FastAPI → ``handle()``); the phone-is-read-only
tests are dropped (on Android the phone is the controller).
"""
from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from api_client import Events, Rig, idle, measure, wait_for
from sers.measurement import SetResult
from sers.mira.device import Params, Spectrum
from sers.mira.simulator import FIXTURES_DIR
from sers.storage import save_set, unmix_saved_set
from sers.unmixing import load_library

X = 400.0 + np.arange(1901)
TEMPLATE = json.loads((FIXTURES_DIR / "test2_rep1.json").read_text(encoding="utf-8"))
_IN = (X >= 400) & (X <= 1800)
SHAPE = {s["letter"]: np.asarray(s["shape"]) / np.linalg.norm(np.asarray(s["shape"])[_IN])
         for s in load_library()["substances"]}


def pesticide_set(base: Path, amounts: dict[str, float], name: str = "blind") -> str:
    spectra = []
    rng = np.random.default_rng(1)
    for i in range(3):
        y = 700 + 0.25 * (X - 400) + rng.normal(0, 5, X.size)
        for letter, a in amounts.items():
            y = y + a * SHAPE[letter]
        d = dict(TEMPLATE, Intensities=y.tolist())
        spectra.append(Spectrum(raw=json.dumps([d]).encode(), data=d, x=X, y=y, start_s=15, download_s=0.3))
    res = SetResult(name=name, params=Params(), started=datetime(2026, 10, 25, 12, 0), spectra=spectra)
    return save_set(res, base).name


# --------------------------------------------------------------------------- importer

def test_importer_builds_library(tmp_path: Path) -> None:
    openpyxl = pytest.importorskip("openpyxl")
    from sers.standards.importer import build_library

    for name, peak in (("Alpha_SERS_2_Concentrations.xlsx", 800), ("Beta_beta_SERS_2_Concentrations.xlsx", 1500)):
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        for conc, scale in (("1 ppm", 0.1), ("100 ppm", 1.0)):
            ws = wb.create_sheet(conc)
            ws.append(["Raman shift"] + list(range(1, 5)))
            rng = np.random.default_rng(0)
            for xi in X:
                v = scale * 1000 * np.exp(-((xi - peak) / 8) ** 2)
                ws.append([int(xi)] + [float(v + rng.normal(0, 2)) for _ in range(4)])
        wb.save(tmp_path / name)
    rng = np.random.default_rng(1)
    bg_csv = tmp_path / "Sensor background.csv"
    bg_csv.write_text("\n".join(f"{int(xi)},{3000 - xi + rng.normal(0, 3):.3f}" for xi in X),
                      encoding="utf-8")
    lib = build_library(tmp_path, bg_csv)
    assert [(s["letter"], s["name"]) for s in lib["substances"]] == [("A", "Alpha"), ("B", "Beta beta")]
    assert lib["background"]["name"] == "Sensor background" and len(lib["background"]["shape"]) == 1901
    assert lib["analysis_range"] == [400.0, 1800.0]
    assert lib["substances"][0]["provenance"]["sheet"] == "100 ppm"
    assert abs(lib["substances"][0]["peaks"][0] - 800) <= 1
    assert np.linalg.norm(lib["substances"][1]["shape"]) == pytest.approx(1, abs=1e-4)


# --------------------------------------------------------------------------- saving

def test_unmix_saved_set_writes_targets_csv_and_meta(tmp_path: Path) -> None:
    folder = pesticide_set(tmp_path, {"A": 900, "E": 2100})
    raw_before = (tmp_path / folder / "rep1.json").read_bytes()
    r = unmix_saved_set(folder, ["A", "B", "C", "D", "E"], tmp_path)
    assert {t["target"] for t in r["targets"] if t["detected"]} == {"A", "E"}
    rows = list(csv.reader((tmp_path / folder / "targets.csv").open(encoding="utf-8")))
    assert rows[0] == ["target", "name", "coefficient", "t_value", "detected", "share_percent", "status"]
    assert [row[0] for row in rows[1:]] == ["A", "B", "C", "D", "E"]
    assert rows[1][4] == "yes" and abs(float(rows[1][5]) - 30) < 3 and rows[1][6] == "detected"
    assert rows[2][6] == "not detected"
    meta = json.loads((tmp_path / folder / "meta.json").read_text(encoding="utf-8"))
    assert meta["unmixing"]["panel"] == ["A", "B", "C", "D", "E"] and "analysed" in meta["unmixing"]
    assert (tmp_path / folder / "rep1.json").read_bytes() == raw_before
    assert unmix_saved_set(folder, [], tmp_path) is None
    assert not (tmp_path / folder / "targets.csv").exists()


# --------------------------------------------------------------------------- worker & API

@pytest.fixture
def api(tmp_path: Path):
    r = Rig(tmp_path, start_delay=0.02)
    wait_for(r.client, idle)
    yield r.client, r, tmp_path
    r.close()


def test_library_endpoint_and_default_screening(api) -> None:
    pc, rig, _ = api
    lib = pc.get("/api/library").json()
    assert [s["letter"] for s in lib["substances"]] == list("ABCDE")
    assert lib["screening"] == list("ABCDE") and rig.worker.screening == list("ABCDE")
    assert pc.get("/api/state").json()["screening"] == list("ABCDE")


def test_measured_set_is_screened(api) -> None:
    pc, _, base = api
    cur = measure(pc, "screen")  # simulator spectra are 4-MBA: not in the library
    assert cur["unmixing"]["inconclusive"] is True and cur["unmixing_error"] is None
    assert (base / cur["folder"] / "targets.csv").is_file()


def test_screening_off_and_subset(api) -> None:
    pc, _, base = api
    assert pc.post("/api/screening", json={"letters": ["E", "A", "A"]}).json() == {"screening": ["A", "E"]}
    assert pc.post("/api/screening", json={"letters": ["Z"]}).status_code == 400
    assert pc.post("/api/screening", json={"letters": "A"}).status_code == 422
    assert pc.post("/api/screening", json={"letters": []}).json() == {"screening": []}
    cur = measure(pc, "screen")
    assert cur["unmixing"] is None and not (base / cur["folder"] / "targets.csv").exists()


def test_reunmix_endpoint(api) -> None:
    pc, rig, base = api
    folder = pesticide_set(base, {"B": 1200, "D": 400})
    ws = Events(rig.api)
    ws.receive_json()  # snapshot
    r = pc.post(f"/api/sets/{folder}/unmix", json={"letters": list("ABCDE")})
    assert r.status_code == 200
    detected = {t["target"] for t in r.json()["unmixing"]["targets"] if t["detected"]}
    assert detected == {"B", "D"}
    msg = ws.receive_json()
    assert msg["type"] == "unmixing_changed" and msg["folder"] == folder
    assert pc.post(f"/api/sets/{folder}/unmix", json={"letters": ["Q"]}).status_code == 400
    assert pc.post("/api/sets/20260101_000000_x/unmix", json={"letters": ["A"]}).status_code == 404
    assert pc.post(f"/api/sets/{folder}/unmix", json={"letters": []}).json()["unmixing"] is None
