"""API + WebSocket tests against the simulator (no hardware)."""
from __future__ import annotations

import time
import warnings
from pathlib import Path

import pytest

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from app.mira.simulator import FakeMiraSerial, SimBackend
from app.server import create_app
from app.worker import DeviceWorker


def pc_client(app) -> TestClient:
    """A client that looks like the browser on the PC itself (allowed to control)."""
    return TestClient(app, client=("127.0.0.1", 50000), headers={"X-SERS-Control": "1"})


class Rig:
    """A server wired to one simulator instance, so tests can inspect it."""

    def __init__(self, tmp_path: Path, start_delay: float = 0.05, **sim_kwargs) -> None:
        self.backend = SimBackend(start_delay=start_delay, **sim_kwargs)
        self.worker = DeviceWorker(self.backend, tmp_path, poll_s=0.05)
        self.app = create_app(self.worker)

    @property
    def sim(self) -> FakeMiraSerial:
        return self.backend.port


def wait_for(client: TestClient, pred, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        s = client.get("/api/state").json()
        if pred(s):
            return s
        time.sleep(0.02)
    raise AssertionError(f"timed out; last state: {s['state']} {s['message']}")


def idle(s: dict) -> bool:
    return s["state"] == "idle"


@pytest.fixture
def rig(tmp_path: Path):
    r = Rig(tmp_path)
    with pc_client(r.app) as client:
        r.client = client
        wait_for(client, idle)
        yield r


def test_connects_on_startup_and_software_off_on_shutdown(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    with pc_client(r.app) as client:
        s = wait_for(client, idle)
        assert s["device"]["serial"] == "192600200802531"
        assert r.sim.received == ["id", "sync configuration get", "software on"]
    assert r.sim.received[-1] == "software off"
    assert r.sim.received.count("software off") == 1
    assert r.worker.software_off_sent


def test_index_and_vendored_plotly(rig: Rig) -> None:
    html = rig.client.get("/")
    assert html.status_code == 200 and "Start measurement" in html.text
    assert "cdn" not in html.text.lower()
    assert rig.client.get("/static/vendor/plotly.min.js").status_code == 200
    assert rig.client.get("/static/app.js").status_code == 200


def test_full_set_saves_and_appears_in_history(rig: Rig, tmp_path: Path) -> None:
    c = rig.client
    r = c.post("/api/start", json={"name": "4-MBA chip 1"})
    assert r.status_code == 200
    s = wait_for(c, lambda s: idle(s) and s["current"]["status"] != "running")
    cur = s["current"]
    assert cur["status"] == "complete"
    assert len(cur["reps"]) == 3 and len(cur["x"]) == 1901
    assert cur["mean"] is not None and cur["sd"] is not None
    assert cur["folder"].endswith("_4-MBA_chip_1")
    assert (tmp_path / cur["folder"] / "result.csv").is_file()
    assert rig.sim.laser_fires == 3

    hist = c.get("/api/history").json()
    assert [h["folder"] for h in hist] == [cur["folder"]]
    loaded = c.get(f"/api/sets/{cur['folder']}").json()
    assert len(loaded["reps"]) == 3 and loaded["meta"]["status"] == "complete"


def test_second_start_rejected_while_measuring(tmp_path: Path) -> None:
    r = Rig(tmp_path, start_delay=0.3)
    with pc_client(r.app) as c:
        wait_for(c, idle)
        assert c.post("/api/start", json={}).status_code == 200
        second = c.post("/api/start", json={})
        assert second.status_code == 409
        assert "already running" in second.json()["detail"]
        assert c.post("/api/params", json={"int_time": 2}).status_code == 409
        wait_for(c, idle)
        assert r.sim.laser_fires == 3


def test_cancel_stops_after_current_scan(tmp_path: Path) -> None:
    r = Rig(tmp_path, start_delay=0.3)
    with pc_client(r.app) as c:
        wait_for(c, idle)
        c.post("/api/start", json={"name": "cancel me"})
        wait_for(c, lambda s: s["progress"].get("index") == 1)
        assert c.post("/api/cancel").status_code == 200
        s = wait_for(c, idle)
        assert s["current"]["status"] == "cancelled"
        assert len(s["current"]["reps"]) == 1
        assert r.sim.laser_fires == 1
        assert c.post("/api/cancel").status_code == 409  # nothing running


def test_params_validation_and_update(rig: Rig) -> None:
    c = rig.client
    assert c.post("/api/params", json={"laser_power": 6}).status_code == 422
    assert c.post("/api/params", json={"int_time": 0.05}).status_code == 422
    assert c.post("/api/params", json={"averages": 11}).status_code == 422
    r = c.post("/api/params", json={"laser_power": 4, "int_time": 2, "averages": 2,
                                    "raster": False})
    assert r.status_code == 200
    s = r.json()
    assert s["params"] == {"laser_power": 4, "int_time": 2.0, "averages": 2, "raster": False}
    assert s["estimate_s"] == pytest.approx(3 * (14.5 + 1.65 * 2 + 4.2 * 1), abs=0.1)
    c.post("/api/start", json={})
    wait_for(c, lambda s: idle(s) and s["current"]["status"] == "complete")
    assert "int_time 2" in rig.sim.received and "laserpwr config 4" in rig.sim.received


def test_device_error_reported_not_retried(tmp_path: Path) -> None:
    # interlock_blocked is passed through SimBackend to FakeMiraSerial
    r = Rig(tmp_path, interlock_blocked=True)
    with pc_client(r.app) as c:
        wait_for(c, idle)
        c.post("/api/start", json={})
        s = wait_for(c, lambda s: s["state"] == "error")
        assert "SYNTAX" in s["message"]
        assert r.sim.received.count("start") == 1
        assert c.get("/api/history").json() == []  # nothing acquired, nothing saved


def test_rename_endpoint(rig: Rig, tmp_path: Path) -> None:
    c = rig.client
    c.post("/api/start", json={"name": "old"})
    s = wait_for(c, lambda s: idle(s) and s["current"]["folder"])
    folder = s["current"]["folder"]
    r = c.post(f"/api/sets/{folder}/rename", json={"name": "new name!"})
    assert r.status_code == 200
    assert r.json() == {"folder": folder[:15] + "_new_name", "name": "new_name"}
    assert c.get("/api/state").json()["current"]["folder"] == folder[:15] + "_new_name"
    assert c.post("/api/sets/20260101_000000_nope/rename", json={"name": "x"}).status_code == 404
    assert c.post("/api/sets/..%2F..%2Fetc/rename", json={"name": "x"}).status_code in (400, 404)


def test_detect_again_refused_when_connected(rig: Rig) -> None:
    r = rig.client.post("/api/detect")
    assert r.status_code == 409 and "not available" in r.json()["detail"]


def test_websocket_snapshot_and_live_events(rig: Rig) -> None:
    c = rig.client
    with c.websocket_connect("/ws") as ws:
        first = ws.receive_json()
        assert first["type"] == "snapshot" and first["state"] == "idle"
        c.post("/api/start", json={"name": "ws"})
        types, spectra = [], 0
        while True:
            msg = ws.receive_json()
            types.append(msg["type"])
            if msg["type"] == "spectrum":
                spectra += 1
                assert len(msg["rep"]["y"]) == len(msg["x"]) == 1901
            if msg["type"] == "set_done":
                assert msg["current"]["status"] == "complete"
                break
        assert spectra == 3
        assert types[0] == "set_started"
        assert "state" in types
