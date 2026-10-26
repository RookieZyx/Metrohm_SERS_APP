"""android_api route table: ported from the PC's test_server.py (FastAPI → ``handle()``).

Dropped: index page / vendored plotly (served as APK assets on Android) and the PC-only
access rules (test_access.py). The WebSocket test uses a registered listener instead.
"""
from __future__ import annotations

import logging
from pathlib import Path

import pytest

from api_client import Events, Rig, idle, wait_for


@pytest.fixture
def rig(tmp_path: Path):
    r = Rig(tmp_path)
    wait_for(r.client, idle)
    yield r
    r.close()


def test_connects_on_startup_without_software_on_or_off(tmp_path: Path) -> None:
    r = Rig(tmp_path)
    try:
        s = wait_for(r.client, idle)
        assert s["device"]["serial"] == "192600200802531"
        assert s["can_control"] is True and "phone_url" not in s
    finally:
        r.close()
    assert r.sim.received == ["id", "sync configuration get"]  # as over Bluetooth
    assert not r.worker.software_off_sent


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
    c = r.client
    try:
        wait_for(c, idle)
        assert c.post("/api/start", json={}).status_code == 200
        second = c.post("/api/start", json={})
        assert second.status_code == 409
        assert "already running" in second.json()["detail"]
        assert c.post("/api/params", json={"int_time": 2}).status_code == 409
        wait_for(c, idle)
        assert r.sim.laser_fires == 3
    finally:
        r.close()


def test_cancel_stops_after_current_scan(tmp_path: Path) -> None:
    r = Rig(tmp_path, start_delay=0.3)
    c = r.client
    try:
        wait_for(c, idle)
        c.post("/api/start", json={"name": "cancel me"})
        wait_for(c, lambda s: s["progress"].get("index") == 1)
        assert c.post("/api/cancel").status_code == 200
        s = wait_for(c, idle)
        assert s["current"]["status"] == "cancelled"
        assert len(s["current"]["reps"]) == 1
        assert r.sim.laser_fires == 1
        assert c.post("/api/cancel").status_code == 409  # nothing running
    finally:
        r.close()


def test_params_validation_and_update(rig: Rig) -> None:
    c = rig.client
    assert c.post("/api/params", json={"laser_power": 6}).status_code == 422
    assert c.post("/api/params", json={"int_time": 0.05}).status_code == 422
    assert c.post("/api/params", json={"averages": 11}).status_code == 422
    r = c.post("/api/params", json={"laser_power": 4, "int_time": 2, "averages": 2,
                                    "raster": False})
    assert r.status_code == 200
    s = r.json()
    assert s["params"] == {"laser_power": 4, "int_time": 2.0, "averages": 2, "raster": False,
                         "pause_s": 0.0}
    assert s["estimate_s"] == pytest.approx(3 * (14.5 + 1.65 * 2 + 4.2 * 1), abs=0.1)
    c.post("/api/start", json={})
    wait_for(c, lambda s: idle(s) and s["current"]["status"] == "complete")
    assert "int_time 2" in rig.sim.received and "laserpwr config 4" in rig.sim.received


def test_device_error_reported_not_retried(tmp_path: Path) -> None:
    r = Rig(tmp_path, interlock_blocked=True)
    c = r.client
    try:
        wait_for(c, idle)
        c.post("/api/start", json={})
        s = wait_for(c, lambda s: s["state"] == "error")
        assert "SYNTAX" in s["message"]
        assert r.sim.received.count("start") == 1
        assert c.get("/api/history").json() == []  # nothing acquired, nothing saved
    finally:
        r.close()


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
    assert c.post(f"/api/sets/{folder[:15]}_new_name/rename", json={}).status_code == 422


def test_detect_again_refused_when_connected(rig: Rig) -> None:
    r = rig.client.post("/api/detect")
    assert r.status_code == 409 and "not available" in r.json()["detail"]


def test_listener_snapshot_and_live_events(rig: Rig) -> None:
    c = rig.client
    ws = Events(rig.api)
    first = ws.receive_json()
    assert first["type"] == "snapshot" and first["state"] == "idle"
    assert first["can_control"] is True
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


# --------------------------------------------------------------------------- Android-only

def test_unknown_route_method_and_bad_body(rig: Rig) -> None:
    api = rig.api
    assert api.handle("GET", "/api/nope", None)[0] == 404
    assert api.handle("GET", "/api/start", None)[0] == 405
    status, text = api.handle("POST", "/api/params", "{not json")
    assert status == 422 and "JSON" in text
    assert api.handle("POST", "/api/params", "[1, 2]")[0] == 422
    assert api.handle("POST", "/api/cancel", None)[0] == 409  # empty body is fine


def test_validation_detail_is_pydantic_like(rig: Rig) -> None:
    r = rig.client.post("/api/params", json={"laser_power": 6})
    detail = r.json()["detail"]
    assert detail == [{"loc": ["body", "laser_power"],
                       "msg": "Input should be less than or equal to 5"}]
    r = rig.client.post("/api/start", json={"params": {"averages": 1.5}})
    assert r.status_code == 422 and r.json()["detail"][0]["loc"] == ["body", "params", "averages"]
    assert rig.client.post("/api/params", json={"raster": "maybe"}).status_code == 422
    assert rig.client.post("/api/params", json={"laser_power": True}).status_code == 422
    assert rig.sim.laser_fires == 0


def test_start_with_params_and_query_string(rig: Rig) -> None:
    c = rig.client
    r = c.post("/api/start", json={"name": "p", "params": {"laser_power": 2, "int_time": 0.5}})
    assert r.status_code == 200 and r.json()["params"]["laser_power"] == 2
    wait_for(c, lambda s: idle(s) and s["current"]["status"] == "complete")
    assert c.get("/api/state?x=1").status_code == 200


def test_sim_routes(rig: Rig) -> None:
    c = rig.client
    assert c.post("/api/sim/unplug").json() == {"plugged": False, "busy": False}
    wait_for(c, lambda s: s["state"] == "disconnected")
    assert c.post("/api/sim/plug").json()["plugged"] is True
    wait_for(c, idle)
    assert c.post("/api/sim/explode").status_code == 404


def test_not_ready_before_init() -> None:
    from sers import android_api

    assert android_api._api is None
    status, text = android_api.handle("GET", "/api/state")
    assert status == 503


def test_module_init_subscribe_shutdown(tmp_path: Path) -> None:
    from sers import android_api

    android_api.init(str(tmp_path / "SERS_App"), simulate=True, start_delay=0.02)
    try:
        got: list[str] = []

        class KotlinListener:  # what Chaquopy hands over: an object with onEvent(String)
            def onEvent(self, text: str) -> None:
                got.append(text)

        token = android_api.subscribe(KotlinListener())
        assert '"type": "snapshot"' in got[0]
        android_api.unsubscribe(token)
        android_api.unsubscribe(token)  # twice is harmless (page reloaded twice)
        n = len(got)
        android_api._require().hub.publish({"type": "probe"})
        assert len(got) == n  # no events after unsubscribe
        status, _ = android_api.handle("GET", "/api/history")
        assert status == 200
        assert (tmp_path / "SERS_App" / "logs").is_dir()
    finally:
        android_api.shutdown(timeout=10)
        root = logging.getLogger()
        for h in [h for h in root.handlers if getattr(h, "_sers_app", False)]:
            root.removeHandler(h)
            h.close()
    assert android_api._api is None


def test_phone_simulator_has_no_extra_download_time(tmp_path: Path) -> None:
    from api_client import Rig

    rig = Rig(tmp_path)
    try:
        assert rig.client.get("/api/state").json()["scan_extra_s"] == 0.0
    finally:
        rig.close()


def test_pause_param_and_fire_now(tmp_path: Path) -> None:
    from api_client import Rig

    rig = Rig(tmp_path)
    try:
        c = rig.client
        wait_for(c, idle)
        assert c.post("/api/params", json={"pause_s": 11}).status_code == 422
        assert c.post("/api/next").status_code == 409  # no pause running
        assert c.post("/api/start", json={"name": "p", "params": {"pause_s": 10}}).status_code == 200
        s = wait_for(c, lambda s: (s["progress"] or {}).get("waiting_until"), timeout=10)
        assert s["state"] == "measuring" and s["message"].startswith("Waiting 10 s")
        assert s["estimate_s"] == round(rig.worker.params.set_estimate_s(3), 1)
        assert c.post("/api/next").status_code == 200  # skip the pause
        s = wait_for(c, lambda s: (s["progress"] or {}).get("index") == 2
                     and not s["progress"].get("waiting_until"), timeout=5)
        assert c.post("/api/cancel").status_code == 200
        s = wait_for(c, lambda s: idle(s) and s["current"]["status"] != "running", timeout=10)
        assert s["current"]["params"]["pause_s"] == 10
    finally:
        rig.close()


def test_phone_default_pause_is_8_s(tmp_path: Path) -> None:
    from sers import android_api

    android_api.init(str(tmp_path / "SERS_App"), simulate=True, start_delay=0.02)
    try:
        status, text = android_api.handle("GET", "/api/state")
        assert status == 200 and '"pause_s": 8.0' in text
    finally:
        android_api.shutdown(timeout=10)
        root = logging.getLogger()
        for h in [h for h in root.handlers if getattr(h, "_sers_app", False)]:
            root.removeHandler(h)
            h.close()


def test_delete_set_route(tmp_path: Path) -> None:
    from api_client import Rig

    rig = Rig(tmp_path, data_dir=tmp_path / "data")
    try:
        c = rig.client
        ev = Events(rig.api)
        wait_for(c, idle)
        assert c.post("/api/start", json={"name": "gone"}).status_code == 200
        assert c.post("/api/sets/20261026_120000_x/delete").status_code == 409  # measuring
        wait_for(c, lambda s: idle(s) and s["current"]["status"] != "running", timeout=20)
        folder = c.get("/api/history").json()[0]["folder"]
        r = c.post(f"/api/sets/{folder}/delete")
        assert r.status_code == 200 and r.json()["trash"].endswith(f"trash/{folder}")
        assert c.get("/api/history").json() == []
        assert (tmp_path / "trash" / folder / "rep1.json").is_file()
        assert c.get("/api/state").json()["current"] is None  # no longer the current set
        assert c.post(f"/api/sets/{folder}/delete").status_code == 404
        msgs = []
        while True:
            try:
                msgs.append(ev.receive_json(timeout=0.5))
            except Exception:
                break
        assert {"type": "history_changed", "deleted": folder} in msgs
    finally:
        rig.close()
