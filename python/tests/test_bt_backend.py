"""Bluetooth backend (PROTOCOL §8) with a fake Kotlin transport around the simulator."""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from sers.mira.backend import NotReachable
from sers.mira.bt_backend import (
    BLUETOOTH_MODE_STEPS,
    PROBLEMS,
    BluetoothBackend,
    BtSerial,
    LinkLost,
)
from sers.mira.device import MiraDevice
from sers.mira.simulator import FakeMiraSerial
from sers.worker import DeviceWorker

NAME = "MIRA DS 192600200802531"
POLL = 0.05


class FakeTransport:
    """What ``BluetoothTransport`` (Kotlin) does, backed by a simulator in Bluetooth Mode."""

    def __init__(self, paired: bool = True, reachable: bool = True,
                 problem: str = "not_paired", start_delay: float = 0.05, **sim_kwargs) -> None:
        self.paired = paired
        self.reachable = reachable
        self._problem = problem
        self.start_delay = start_delay
        self.sim_kwargs = sim_kwargs
        self.sims: list[FakeMiraSerial] = []
        self.connected = False
        self.connects = 0

    @property
    def sim(self) -> FakeMiraSerial:
        return self.sims[-1]

    def find_mira(self) -> str | None:
        return NAME if self.paired else None

    def problem(self) -> str | None:
        return None if self.paired else self._problem

    def connect(self, name: str) -> str | None:
        assert name == NAME
        self.connects += 1
        if not self.reachable:
            return "read failed, socket might closed or timeout, read ret: -1"
        self.sims.append(FakeMiraSerial(start_delay=self.start_delay, bluetooth_mode=True,
                                        **self.sim_kwargs))
        self.connected = True
        return None

    def is_connected(self) -> bool:
        return self.connected

    def available(self) -> int:
        return self.sim.in_waiting if self.connected else 0

    def read(self, max_bytes: int, timeout_ms: int) -> bytes | None:
        if not self.connected:
            return None
        self.sim.timeout = timeout_ms / 1000
        return self.sim.read(max_bytes)

    def write(self, data: bytes) -> bool:
        if not self.connected:
            return False
        self.sim.write(data)
        return True

    def close(self) -> None:
        self.connected = False

    def drop(self) -> None:
        """MIRA switched off / out of range: the socket dies and reconnects fail."""
        self.connected = False
        self.reachable = False


# --------------------------------------------------------------------------- BtSerial

def test_serial_read_timeout_like_pyserial() -> None:
    t = FakeTransport()
    t.connect(NAME)
    port = BtSerial(t)
    t0 = time.monotonic()
    assert port.read(10) == b""
    assert 0.08 <= time.monotonic() - t0 < 0.5
    assert port.in_waiting == 0


def test_serial_raises_link_lost() -> None:
    t = FakeTransport()
    t.connect(NAME)
    port = BtSerial(t)
    t.drop()
    for op in (lambda: port.read(1), lambda: port.write(b"id\r"), lambda: port.in_waiting,
               port.reset_input_buffer):
        with pytest.raises(LinkLost):
            op()


def test_serial_close_closes_transport_once() -> None:
    t = FakeTransport()
    t.connect(NAME)
    port = BtSerial(t)
    port.close()
    port.close()
    assert not t.connected
    with pytest.raises(LinkLost):
        port.read(1)


# --------------------------------------------------------------------------- backend

@pytest.mark.parametrize("problem", sorted(PROBLEMS))
def test_find_problems_become_messages(problem: str) -> None:
    backend = BluetoothBackend(FakeTransport(paired=False, problem=problem))
    with pytest.raises(NotReachable) as exc:
        backend.find()
    assert str(exc.value) == PROBLEMS[problem]


def test_open_failure_explains_bluetooth_mode() -> None:
    backend = BluetoothBackend(FakeTransport(reachable=False))
    with pytest.raises(NotReachable) as exc:
        backend.open(NAME)
    assert NAME in str(exc.value) and BLUETOOTH_MODE_STEPS in str(exc.value)
    assert not backend.link_alive()


def test_device_over_bluetooth_never_sends_software_on_or_off() -> None:
    t = FakeTransport()
    backend = BluetoothBackend(t)
    assert backend.pc_control is False
    port = backend.open(backend.find())
    dev = MiraDevice(port=port, port_name=NAME, pc_control=backend.pc_control)
    dev.connect()
    assert t.sim.received == ["id", "sync configuration get"]
    assert dev.serial_number == "192600200802531" and not dev.software_on
    assert backend.link_alive()
    dev.close()
    assert t.sim.received == ["id", "sync configuration get"]
    assert not t.connected and not backend.link_alive()


# --------------------------------------------------------------------------- worker

class Harness:
    def __init__(self, tmp_path: Path, **transport_kwargs) -> None:
        self.t = FakeTransport(**transport_kwargs)
        self.backend = BluetoothBackend(self.t)
        self.worker = DeviceWorker(self.backend, tmp_path, poll_s=POLL)
        self.worker.begin()

    def wait(self, state: str, timeout: float = 3.0) -> None:
        deadline = time.monotonic() + timeout
        while self.worker.state != state:
            if time.monotonic() > deadline:
                raise AssertionError(f"wanted {state}, still {self.worker.state} "
                                     f"({self.worker.message})")
            time.sleep(0.01)


@pytest.fixture
def make(tmp_path: Path):
    made: list[Harness] = []

    def _make(**kw) -> Harness:
        h = Harness(tmp_path, **kw)
        made.append(h)
        return h

    yield _make
    for h in made:
        h.worker.shutdown(timeout=10)


def test_worker_connects_over_bluetooth(make) -> None:
    h = make()
    h.wait("idle")
    assert h.worker.device_info["port"] == NAME
    assert h.t.sim.received == ["id", "sync configuration get"]
    h.worker.shutdown(timeout=10)
    assert "software off" not in h.t.sim.received and not h.worker.software_off_sent


def test_not_paired_is_no_device_then_pairing_connects(make) -> None:
    h = make(paired=False)
    h.wait("no_device")
    assert h.worker.message == PROBLEMS["not_paired"]
    h.t.paired = True
    h.wait("idle")


def test_not_in_bluetooth_mode_keeps_retrying_with_steps(make) -> None:
    h = make(reachable=False)
    h.wait("no_device")
    assert BLUETOOTH_MODE_STEPS in h.worker.message
    time.sleep(POLL * 6)
    assert h.t.connects >= 3  # automatic re-detection
    h.t.reachable = True
    h.wait("idle")


def test_link_lost_while_idle_is_disconnected_then_reconnects(make) -> None:
    h = make()
    h.wait("idle")
    n_before = len(h.t.sim.received)
    h.t.drop()
    h.wait("disconnected")
    time.sleep(POLL * 6)
    assert h.worker.state == "disconnected"  # stays "disconnected" while unreachable
    assert BLUETOOTH_MODE_STEPS in h.worker.message
    assert len(h.t.sims[0].received) == n_before  # nothing was sent to notice the loss
    h.t.reachable = True
    h.wait("idle")
    assert len(h.t.sims) == 2 and h.t.sim.received == ["id", "sync configuration get"]


def test_link_lost_during_set_saves_scans_and_never_retries(make, tmp_path: Path) -> None:
    h = make(start_delay=0.3)
    h.wait("idle")
    h.worker.start("bt drop")
    deadline = time.monotonic() + 5
    while len(h.worker.current["reps"]) < 1:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    h.t.drop()
    h.wait("disconnected")
    cur = h.worker.current
    assert cur["status"] == "error" and "disconnected" in cur["error"].lower()
    assert len(cur["reps"]) == 1 and cur["folder"]
    assert (tmp_path / cur["folder"] / "rep1.json").is_file()
    assert h.t.sims[0].laser_fires <= 2  # the running scan is never repeated
    time.sleep(POLL * 6)
    assert sum(s.received.count("start") for s in h.t.sims) == h.t.sims[0].laser_fires


def test_set_over_bluetooth_downloads_in_packets(make, tmp_path: Path) -> None:
    """PROTOCOL §8.1: over Bluetooth spectra come with `downloadpacket`, never `downloadsha1`."""
    h = make()
    h.wait("idle")
    assert h.backend.packet_download is True
    h.worker.start("bt_set")
    deadline = time.monotonic() + 10
    while not (h.worker.current and h.worker.current["status"] != "running"):
        assert time.monotonic() < deadline, "set did not finish"
        time.sleep(0.02)
    assert h.worker.current["status"] == "complete"
    received = h.t.sim.received
    assert received.count("downloadpacket 500 lastspectrum") == 3
    assert "downloadsha1 lastspectrum" not in received
    assert received.count("start") == 3 and "software on" not in received


def test_estimate_includes_bluetooth_download_time(make) -> None:
    """Over Bluetooth each scan also needs ~15.5 s for the packet download (§8.1)."""
    from sers.mira.device import Params

    h = make()
    h.wait("idle")
    snap = h.worker.snapshot()
    assert snap["scan_extra_s"] == BluetoothBackend.scan_extra_s == 15.5
    p = Params()
    assert snap["estimate_s"] == round(p.set_estimate_s(3, 15.5), 1)
    assert p.set_estimate_s(3, 15.5) - p.set_estimate_s(3) == pytest.approx(46.5)
