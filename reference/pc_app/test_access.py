"""Control vs view: only the PC (127.0.0.1) may control; the phone is read-only."""
from __future__ import annotations

import time
import warnings
from pathlib import Path

import pytest

with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from fastapi.testclient import TestClient

from app.mira.simulator import SimBackend
from app.server import control_refusal, create_app, is_local
from app.worker import DeviceWorker

PHONE = ("192.168.1.50", 51000)
PC = ("127.0.0.1", 50000)
CONTROL = {"X-SERS-Control": "1"}

CONTROL_CALLS = [
    ("/api/start", {"name": "x"}),
    ("/api/cancel", None),
    ("/api/params", {"laser_power": 5}),
    ("/api/detect", None),
    ("/api/sim/unplug", None),
    ("/api/sets/20261025_100000_sample/rename", {"name": "y"}),
]


@pytest.fixture
def rig(tmp_path: Path):
    backend = SimBackend(start_delay=0.05)
    worker = DeviceWorker(backend, tmp_path, poll_s=0.05)
    app = create_app(worker)
    pc = TestClient(app, client=PC, headers=CONTROL)
    with pc:
        deadline = time.monotonic() + 5
        while pc.get("/api/state").json()["state"] != "idle":
            assert time.monotonic() < deadline
            time.sleep(0.02)
        phone = TestClient(app, client=PHONE)
        yield pc, phone, backend.port, worker


# --------------------------------------------------------------------------- unit

@pytest.mark.parametrize("host, local", [
    ("127.0.0.1", True), ("::1", True), ("::ffff:127.0.0.1", True),
    ("192.168.1.50", False), ("10.0.0.2", False), ("127.0.0.2", False),
    ("localhost", False), ("testclient", False), (None, False),
])
def test_is_local(host, local) -> None:
    assert is_local(host) is local


def test_control_refusal_rules() -> None:
    assert control_refusal("127.0.0.1", CONTROL) is None
    assert control_refusal("127.0.0.1", {**CONTROL, "origin": "http://127.0.0.1:8000"}) is None
    assert control_refusal("127.0.0.1", {**CONTROL, "origin": "http://localhost:8000"}) is None
    assert "View only" in control_refusal("192.168.1.50", CONTROL)
    assert "header" in control_refusal("127.0.0.1", {})
    assert "Cross-site" in control_refusal("127.0.0.1", {**CONTROL, "origin": "https://evil.example"})
    assert "Cross-site" in control_refusal("127.0.0.1", {**CONTROL, "origin": "http://192.168.1.5:8000"})


# --------------------------------------------------------------------------- phone

@pytest.mark.parametrize("url, body", CONTROL_CALLS)
def test_phone_cannot_control_even_with_header(rig, url, body) -> None:
    pc, phone, sim, _ = rig
    r = phone.post(url, json=body, headers=CONTROL)
    assert r.status_code == 403
    assert "View only" in r.json()["detail"]
    assert sim.laser_fires == 0


def test_phone_can_read_everything(rig) -> None:
    pc, phone, sim, _ = rig
    pc.post("/api/start", json={"name": "shared"})
    deadline = time.monotonic() + 5
    while pc.get("/api/state").json()["current"]["status"] == "running":
        assert time.monotonic() < deadline
        time.sleep(0.02)

    state = phone.get("/api/state").json()
    assert state["can_control"] is False
    assert state["current"]["status"] == "complete"
    assert phone.get("/").status_code == 200
    assert phone.get("/static/vendor/plotly.min.js").status_code == 200
    hist = phone.get("/api/history").json()
    assert len(hist) == 1
    assert phone.get(f"/api/sets/{hist[0]['folder']}").status_code == 200
    assert pc.get("/api/state").json()["can_control"] is True


def test_phone_websocket_is_view_only_and_live(rig) -> None:
    pc, phone, sim, _ = rig
    with phone.websocket_connect("/ws") as ws:
        snap = ws.receive_json()
        assert snap["type"] == "snapshot" and snap["can_control"] is False
        ws.send_text('{"type": "start"}')  # ignored: the socket is push-only
        pc.post("/api/start", json={"name": "watch"})
        types = []
        while True:
            msg = ws.receive_json()
            types.append(msg["type"])
            if msg["type"] == "set_done":
                break
        assert types.count("spectrum") == 3
    assert sim.laser_fires == 3  # only the PC's single Start fired the laser


def test_pc_websocket_snapshot_can_control(rig) -> None:
    pc, *_ = rig
    with pc.websocket_connect("/ws") as ws:
        assert ws.receive_json()["can_control"] is True


# --------------------------------------------------------------------------- cross-site on the PC

@pytest.mark.parametrize("url, body", CONTROL_CALLS)
def test_pc_without_control_header_refused(rig, url, body) -> None:
    pc, phone, sim, _ = rig
    r = pc.post(url, json=body, headers={"X-SERS-Control": ""})
    assert r.status_code == 403
    assert sim.laser_fires == 0


def test_pc_foreign_origin_refused(rig) -> None:
    pc, phone, sim, _ = rig
    r = pc.post("/api/start", json={}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403
    assert sim.laser_fires == 0


def test_pc_ipv6_loopback_allowed(rig, tmp_path) -> None:
    pc, phone, sim, worker = rig
    v6 = TestClient(pc.app, client=("::1", 50001), headers=CONTROL)
    assert v6.post("/api/params", json={"laser_power": 2}).status_code == 200
