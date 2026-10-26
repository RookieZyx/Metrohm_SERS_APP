"""Desktop shell (v1.1): close confirmation, single instance, server thread, paths, data move."""
from __future__ import annotations

import json
import socket
import time
import urllib.request
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import desktop
from app.desktop import IDOK, DesktopApp, acquire_single_instance, close_prompt
from app.paths import documents_dir, move_tree_verified


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def make_app(tmp_path: Path, monkeypatch):
    monkeypatch.setattr("app.logging_setup.setup_logging", lambda *a, **k: tmp_path / "x.log")
    made: list[DesktopApp] = []

    def _make(**kw) -> DesktopApp:
        args = SimpleNamespace(simulate=True, sim_unplugged=False, start_delay=0.05,
                               port=free_port(), data_dir=tmp_path / "data",
                               log_dir=tmp_path / "logs")
        for k, v in kw.items():
            setattr(args, k, v)
        a = DesktopApp(args)
        a.worker.poll_s = 0.05
        made.append(a)
        return a

    yield _make
    for a in made:
        a.stop_server() if a.server else a.worker.shutdown(timeout=5)


def wait_state(app: DesktopApp, state: str, timeout: float = 5) -> None:
    deadline = time.monotonic() + timeout
    while app.worker.state != state:
        assert time.monotonic() < deadline, f"still {app.worker.state}"
        time.sleep(0.02)


# --------------------------------------------------------------------------- dialog text

def test_close_prompt_texts() -> None:
    text, icon = close_prompt("measuring", True)
    assert "measurement is running" in text and "PIN" in text and icon == desktop.MB_ICONWARNING
    text, _ = close_prompt("idle", True)
    assert "software off" in text and "PIN" in text
    text, _ = close_prompt("no_device", False)
    assert text == "Close SERS App?"


# --------------------------------------------------------------------------- single instance

def test_single_instance_mutex() -> None:
    name = f"Local\\SERS_App_test_{uuid.uuid4().hex}"
    first = acquire_single_instance(name)
    assert first is not None
    assert acquire_single_instance(name) is None  # a second instance is refused
    desktop.release_single_instance(first)
    again = acquire_single_instance(name)
    assert again is not None
    desktop.release_single_instance(again)


# --------------------------------------------------------------------------- closing logic

def test_close_cancelled_keeps_window(make_app, monkeypatch) -> None:
    a = make_app()
    monkeypatch.setattr(desktop, "message_box", lambda *args, **kw: 2)  # IDCANCEL
    assert a.on_closing() is False
    assert a._quitting is False


def test_close_confirmed_when_idle(make_app, monkeypatch) -> None:
    a = make_app()
    a.worker.begin()
    wait_state(a, "idle")
    shown = []
    monkeypatch.setattr(desktop, "message_box", lambda text, flags: shown.append(text) or IDOK)
    assert a.on_closing() is True
    assert "software off" in shown[0]
    assert a.on_closing() is True  # the second closing event (after confirm) is not re-asked
    assert len(shown) == 1


def test_close_during_set_waits_for_current_scan(make_app, monkeypatch) -> None:
    a = make_app(start_delay=0.4)
    a.worker.begin()
    wait_state(a, "idle")
    destroyed = []
    a.window = SimpleNamespace(destroy=lambda: destroyed.append(a.worker.state))
    monkeypatch.setattr(desktop, "message_box", lambda *args, **kw: IDOK)
    a.worker.start("closing")
    time.sleep(0.1)  # scan 1 is running
    assert a.on_closing() is False  # window stays open for now
    assert a.worker.progress["cancel_requested"]
    deadline = time.monotonic() + 5
    while not destroyed:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert destroyed == ["idle"]  # closed only after the scan finished
    assert a.worker.current["status"] == "cancelled"
    assert len(a.worker.current["reps"]) == 1
    assert a.worker.backend.port.laser_fires == 1


# --------------------------------------------------------------------------- server thread

def test_server_thread_phone_url_and_clean_stop(make_app) -> None:
    a = make_app()
    assert a.start_server()
    port = a.args.port
    deadline = time.monotonic() + 5
    while True:
        state = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state"))
        if state["state"] == "idle":
            break
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert state["can_control"] is True
    assert "phone_url" in state  # shown in the window for the phone
    if state["phone_url"]:
        assert state["phone_url"].endswith(f":{port}")
    sim = a.worker.backend.port
    a.stop_server()
    assert sim.received.count("software off") == 1
    assert a.worker.software_off_sent


def test_server_start_fails_when_port_taken(make_app) -> None:
    with socket.socket() as s:
        s.bind(("0.0.0.0", 0))
        s.listen()
        a = make_app(port=s.getsockname()[1])
        assert a.start_server(timeout=5) is False
        assert a.worker.backend.ports == []  # the MIRA was never touched (no software on)


# --------------------------------------------------------------------------- paths & data move

def test_documents_dir_exists() -> None:
    assert documents_dir().is_dir()


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_move_tree_verified(tmp_path: Path) -> None:
    src, dst = tmp_path / "old", tmp_path / "new"
    (src / "20261025_163914_sample").mkdir(parents=True)
    (src / "20261025_163914_sample" / "rep1.json").write_bytes(b"[1]")
    (src / "20261025_163914_sample" / "meta.json").write_bytes(b"{}")
    before = _tree(src)
    moved = move_tree_verified(src, dst)
    assert len(moved) == 2
    assert _tree(dst) == before
    assert not src.exists()


def test_move_tree_identical_existing_ok_conflict_stops(tmp_path: Path) -> None:
    src, dst = tmp_path / "old", tmp_path / "new"
    (src / "a").mkdir(parents=True)
    (src / "a" / "same.txt").write_text("x")
    (src / "a" / "diff.txt").write_text("mine")
    (dst / "a").mkdir(parents=True)
    (dst / "a" / "same.txt").write_text("x")
    (dst / "a" / "diff.txt").write_text("theirs")
    with pytest.raises(FileExistsError):
        move_tree_verified(src, dst)
    assert (src / "a" / "diff.txt").read_text() == "mine"  # nothing deleted
    assert (dst / "a" / "diff.txt").read_text() == "theirs"  # nothing overwritten
