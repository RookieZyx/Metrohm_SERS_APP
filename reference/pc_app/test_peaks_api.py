"""v1.2 endpoints: presets, active preset, re-analyse, suggest, ALS baseline; phone is read-only."""
from __future__ import annotations

import time
import warnings
from pathlib import Path

import pytest

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from app.mira.simulator import SimBackend
from app.server import create_app
from app.worker import DeviceWorker

PC = ("127.0.0.1", 50000)
PHONE = ("192.168.1.50", 51000)
CONTROL = {"X-SERS-Control": "1"}
B = {"name": "Analyte B", "windows": [{"label": "1000", "lo": 985, "hi": 1015},
                                       {"label": "1584", "lo": 1560, "hi": 1610}]}


@pytest.fixture
def clients(tmp_path: Path):
    worker = DeviceWorker(SimBackend(start_delay=0.02), tmp_path / "data", poll_s=0.05,
                          presets_path=tmp_path / "presets.json")
    app = create_app(worker)
    pc = TestClient(app, client=PC, headers=CONTROL)
    with pc:
        deadline = time.monotonic() + 5
        while pc.get("/api/state").json()["state"] != "idle":
            assert time.monotonic() < deadline
            time.sleep(0.02)
        yield pc, TestClient(app, client=PHONE), worker


def measure(pc: TestClient, name: str = "s") -> dict:
    assert pc.post("/api/start", json={"name": name}).status_code == 200
    deadline = time.monotonic() + 5
    while True:
        s = pc.get("/api/state").json()
        if s["state"] == "idle" and s["current"]["status"] != "running":
            return s["current"]
        assert time.monotonic() < deadline
        time.sleep(0.02)


# --------------------------------------------------------------------------- presets

def test_presets_crud(clients) -> None:
    pc, phone, worker = clients
    assert [p["name"] for p in pc.get("/api/presets").json()["presets"]] == ["4-MBA"]
    r = pc.post("/api/presets", json=B)
    assert r.status_code == 200
    assert [p["name"] for p in r.json()["presets"]] == ["4-MBA", "Analyte B"]
    # rename + edit
    r = pc.post("/api/presets", json={**B, "name": "Analyte C", "old_name": "Analyte B"})
    assert [p["name"] for p in r.json()["presets"]] == ["4-MBA", "Analyte C"]
    r = pc.post("/api/presets/Analyte%20C/delete")
    assert [p["name"] for p in r.json()["presets"]] == ["4-MBA"]
    assert pc.post("/api/presets/nope/delete").status_code == 404


@pytest.mark.parametrize("bad", [
    {"name": "", "windows": [{"label": "a", "lo": 1000, "hi": 1030}]},
    {"name": "x", "windows": []},
    {"name": "x", "windows": [{"label": "a", "lo": 1030, "hi": 1000}]},
    {"name": "x", "windows": [{"label": "a", "lo": 300, "hi": 330}]},
    {"name": "x", "windows": [{"label": "a", "lo": 1000, "hi": 1030},
                              {"label": "a", "lo": 1100, "hi": 1130}]},
    {"name": "4-mba", "windows": [{"label": "a", "lo": 1000, "hi": 1030}]},  # name clash
])
def test_invalid_preset_rejected(clients, bad) -> None:
    pc, _, _ = clients
    r = pc.post("/api/presets", json=bad)
    assert r.status_code in (400, 422)
    assert [p["name"] for p in pc.get("/api/presets").json()["presets"]] == ["4-MBA"]


def test_active_preset_follows_rename_and_delete(clients) -> None:
    pc, _, worker = clients
    pc.post("/api/presets", json=B)
    assert pc.post("/api/preset", json={"name": "analyte b"}).json() == {"active": "Analyte B"}
    pc.post("/api/presets", json={**B, "name": "Renamed", "old_name": "Analyte B"})
    assert worker.preset_name == "Renamed"
    pc.post("/api/presets/Renamed/delete")
    assert worker.preset_name is None
    assert pc.post("/api/preset", json={"name": "nope"}).status_code == 404
    assert pc.post("/api/preset", json={"name": None}).json() == {"active": None}


# --------------------------------------------------------------------------- measuring & re-analysing

def test_measured_set_analysed_with_active_preset(clients) -> None:
    pc, _, _ = clients
    pc.post("/api/preset", json={"name": "4-MBA"})
    cur = measure(pc, "auto")
    assert cur["analysis"]["preset"] == "4-MBA"
    assert [s["label"] for s in cur["analysis"]["summary"]] == ["1077", "1584"]
    hist = pc.get("/api/history").json()
    assert hist[0]["analysis"]["preset"] == "4-MBA"


def test_reanalyse_and_remove(clients) -> None:
    pc, _, worker = clients
    cur = measure(pc, "later")
    folder = cur["folder"]
    assert cur["analysis"] is None
    pc.post("/api/presets", json=B)
    r = pc.post(f"/api/sets/{folder}/analyse", json={"preset": "Analyte B"})
    assert r.status_code == 200 and r.json()["analysis"]["preset"] == "Analyte B"
    assert worker.current["analysis"]["preset"] == "Analyte B"  # current kept in sync
    assert pc.get(f"/api/sets/{folder}").json()["meta"]["analysis"]["preset"] == "Analyte B"
    r = pc.post(f"/api/sets/{folder}/analyse", json={"preset": None})
    assert r.json()["analysis"] is None
    assert pc.post(f"/api/sets/{folder}/analyse", json={"preset": "nope"}).status_code == 404
    assert pc.post("/api/sets/20260101_000000_x/analyse", json={"preset": None}).status_code == 404


def test_suggest_and_baseline(clients) -> None:
    pc, phone, _ = clients
    folder = measure(pc)["folder"]
    r = phone.get(f"/api/sets/{folder}/suggest")  # read-only: allowed for viewers
    assert r.status_code == 200 and r.json()["source"] == "mean"
    centers = [(w["lo"] + w["hi"]) / 2 for w in r.json()["windows"]]
    assert any(abs(c - 1077) <= 3 for c in centers) and any(abs(c - 1584) <= 3 for c in centers)
    spectra = pc.get(f"/api/sets/{folder}").json()["reps"]
    r = phone.post("/api/baseline", json={"spectra": spectra})
    assert r.status_code == 200
    body = r.json()
    assert len(body["baselines"]) == 3 and len(body["baselines"][0]) == 1901
    assert body["lam"] == 1e5 and body["p"] == 0.01
    assert phone.post("/api/baseline", json={"spectra": [[1.0, 2.0]]}).status_code == 422


def test_websocket_announces_preset_and_analysis(clients) -> None:
    pc, _, _ = clients
    folder = measure(pc)["folder"]
    with pc.websocket_connect("/ws") as ws:
        assert ws.receive_json()["type"] == "snapshot"
        pc.post("/api/preset", json={"name": "4-MBA"})
        pc.post(f"/api/sets/{folder}/analyse", json={"preset": "4-MBA"})
        seen = []
        while "analysis_changed" not in seen:
            msg = ws.receive_json()
            seen.append(msg["type"])
        assert "preset" in seen
        assert msg["folder"] == folder and msg["analysis"]["preset"] == "4-MBA"


# --------------------------------------------------------------------------- phone is read-only

@pytest.mark.parametrize("url, body", [
    ("/api/preset", {"name": "4-MBA"}),
    ("/api/presets", B),
    ("/api/presets/4-MBA/delete", None),
    ("/api/sets/20261025_100000_x/analyse", {"preset": None}),
])
def test_phone_cannot_change_presets_or_analysis(clients, url, body) -> None:
    _, phone, _ = clients
    assert phone.post(url, json=body, headers=CONTROL).status_code == 403


def test_phone_can_read_presets(clients) -> None:
    _, phone, _ = clients
    r = phone.get("/api/presets")
    assert r.status_code == 200 and r.json()["presets"][0]["name"] == "4-MBA"
