"""Device detection states (CLAUDE.md v1.1): no device, busy, init failure, unplug, re-plug."""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from sers.mira.backend import PortBusy, PortGone, classify_open_error
from sers.mira.simulator import SimBackend
from sers.worker import Busy, DeviceWorker

POLL = 0.05


class Harness:
    def __init__(self, tmp_path: Path, **backend_kwargs) -> None:
        self.backend = SimBackend(start_delay=0.05, **backend_kwargs)
        self.worker = DeviceWorker(self.backend, tmp_path, poll_s=POLL)
        self.states: list[str] = []
        self.worker.add_listener(self._on)

    def _on(self, msg: dict) -> None:
        if msg["type"] == "state" and (not self.states or self.states[-1] != msg["state"]):
            self.states.append(msg["state"])

    def wait(self, state: str, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        while self.worker.state != state:
            if time.monotonic() > deadline:
                raise AssertionError(f"wanted {state}, still {self.worker.state} "
                                     f"({self.worker.message}); seen {self.states}")
            time.sleep(0.01)

    def settle(self, n_polls: int = 6) -> None:
        time.sleep(POLL * n_polls)


@pytest.fixture
def make(tmp_path: Path):
    made: list[Harness] = []

    def _make(**kw) -> Harness:
        h = Harness(tmp_path, **kw)
        h.worker.begin()
        made.append(h)
        return h

    yield _make
    for h in made:
        h.worker.shutdown(timeout=5)


# --------------------------------------------------------------------------- start-up

def test_connected_at_start(make) -> None:
    h = make()
    h.wait("idle")
    assert h.states[:3] == ["detecting", "initializing", "idle"]
    assert h.worker.message == "Connected"
    assert h.backend.port.received == ["id", "sync configuration get", "software on"]
    assert h.worker.device_info["serial"] == "192600200802531"


def test_no_device_then_plug_in_connects_automatically(make) -> None:
    h = make(plugged=False)
    h.wait("no_device")
    h.settle()
    assert h.backend.ports == []  # nothing opened, nothing sent
    assert h.states == ["detecting", "no_device"]  # auto retries don't flicker the state
    h.backend.plug()
    h.wait("idle")
    assert h.states[-2:] == ["initializing", "idle"]


def test_busy_then_free_connects_automatically(make) -> None:
    h = make(busy=True)
    h.wait("busy")
    assert h.worker.message == "Device in use"
    h.settle()
    assert h.states == ["detecting", "busy"]
    h.backend.busy = False
    h.wait("idle")


def test_init_failure_is_error_and_not_retried_automatically(make) -> None:
    h = make(broken_id=True)
    h.wait("error")
    assert "Initialization failed" in h.worker.message
    h.settle()
    assert len(h.backend.ports) == 1  # no automatic retry from error
    assert "software on" not in h.backend.port.received
    h.backend.broken_id = False
    h.worker.detect_again()
    h.wait("idle")
    assert len(h.backend.ports) == 2


# --------------------------------------------------------------------------- unplug / re-plug

def test_unplug_while_idle_then_replug(make) -> None:
    h = make()
    h.wait("idle")
    first = h.backend.port
    sent_before = list(first.received)
    h.backend.unplug()
    h.wait("disconnected")
    assert h.worker.message == "Device disconnected"
    assert first.received == sent_before  # nothing sent (no software off to a gone device)
    h.settle()
    assert h.worker.state == "disconnected"  # stays 'disconnected', not 'no_device'
    h.backend.plug()
    h.wait("idle")
    second = h.backend.port
    assert second is not first
    # Re-plug: software on again, never software off first (CLAUDE.md device rules).
    assert second.received == ["id", "sync configuration get", "software on"]


def test_unplug_during_set_saves_completed_scans(make, tmp_path: Path) -> None:
    h = make()
    h.wait("idle")

    def on(msg: dict) -> None:
        if msg["type"] == "spectrum" and msg["rep"]["index"] == 1:
            h.backend.unplug()

    h.worker.add_listener(on)
    h.worker.start("pulled")
    h.wait("disconnected", timeout=5)
    assert "1 / 3 scans saved" in h.worker.message
    cur = h.worker.current
    assert cur["status"] == "error" and "disconnected" in cur["error"]
    meta = json.loads((tmp_path / cur["folder"] / "meta.json").read_text(encoding="utf-8"))
    assert meta["status"] == "error" and meta["n_completed"] == 1
    assert h.backend.ports[0].laser_fires == 1  # scan 2 never fired; no retry
    h.backend.plug()
    h.wait("idle")


# --------------------------------------------------------------------------- what is allowed when

def test_start_refused_unless_idle(make) -> None:
    h = make(plugged=False)
    h.wait("no_device")
    with pytest.raises(Busy, match="not ready"):
        h.worker.start("x")


def test_start_refused_in_error(make) -> None:
    h = make(broken_id=True)
    h.wait("error")
    with pytest.raises(Busy):
        h.worker.start("x")


def test_detect_again_refused_when_connected(make) -> None:
    h = make()
    h.wait("idle")
    with pytest.raises(Busy):
        h.worker.detect_again()


def test_detect_again_when_no_device(make) -> None:
    h = make(plugged=False)
    h.wait("no_device")
    h.worker.detect_again()
    h.wait("no_device")
    assert h.states.count("detecting") == 2  # the manual retry is announced


def test_port_listing_failure_does_not_drop_connection(make) -> None:
    h = make()
    h.wait("idle")

    def broken_find():
        raise OSError("listing failed")

    h.backend.find = broken_find
    h.settle()
    assert h.worker.state == "idle"


# --------------------------------------------------------------------------- shutdown

def test_shutdown_after_unplug_is_clean(make) -> None:
    h = make()
    h.wait("idle")
    h.backend.unplug()
    h.wait("disconnected")
    assert h.worker.shutdown(timeout=5) is False  # nothing to switch off


def test_shutdown_when_idle_sends_software_off_once(make) -> None:
    h = make()
    h.wait("idle")
    assert h.worker.shutdown(timeout=5) is True
    assert h.backend.port.received.count("software off") == 1


# --------------------------------------------------------------------------- real-port error mapping

@pytest.mark.parametrize("text, kind", [
    ("could not open port 'COM3': PermissionError(13, 'Access is denied.', None, 5)", PortBusy),
    ("could not open port 'COM3': PermissionError(13, '拒绝访问。', None, 5)", PortBusy),
    ("could not open port 'COM3': FileNotFoundError(2, 'The system cannot find the file "
     "specified.', None, 2)", PortGone),
    ("could not open port 'COM3': FileNotFoundError(2, '系统找不到指定的文件。', None, 2)", PortGone),
])
def test_classify_open_error(text: str, kind: type) -> None:
    assert isinstance(classify_open_error(Exception(text)), kind)


def test_classify_unknown_error_passes_through() -> None:
    exc = Exception("something else")
    assert classify_open_error(exc) is exc
