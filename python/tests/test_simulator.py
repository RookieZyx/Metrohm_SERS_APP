"""Tests for the FakeMira simulator's device behaviour."""
from __future__ import annotations

import json
import time

import pytest

from sers.mira.protocol import PROMPT, MiraProtocol, MiraSyntaxError
from sers.mira.simulator import FIXTURES_DIR, FakeMiraSerial


def _configure(proto: MiraProtocol, int_time: str = "1", averages: str = "1") -> None:
    for cmd in ("software on", "laserpwr config 3", "raster config on", f"averages {averages}",
                "int_time auto off", f"int_time {int_time}"):
        proto.command(cmd)


def _acquire(proto: MiraProtocol) -> dict:
    assert proto.command("start") == "lastspectrum"
    return json.loads(proto.sized_download("downloadsha1 lastspectrum"))[0]


def test_start_delay_respected() -> None:
    proto = MiraProtocol(FakeMiraSerial(start_delay=0.3))
    _configure(proto)
    t0 = time.monotonic()
    proto.command("start")
    assert time.monotonic() - t0 >= 0.3


def test_start_requires_software_mode() -> None:
    sim = FakeMiraSerial(start_delay=0)
    with pytest.raises(MiraSyntaxError):
        MiraProtocol(sim).command("start")
    assert sim.laser_fires == 0


def test_interlock_blocked() -> None:
    sim = FakeMiraSerial(start_delay=0, interlock_blocked=True)
    proto = MiraProtocol(sim)
    _configure(proto)
    with pytest.raises(MiraSyntaxError):
        proto.command("start")


def test_scan_numbers_increment_and_settings_reported() -> None:
    sim = FakeMiraSerial(start_delay=0)
    proto = MiraProtocol(sim)
    _configure(proto, int_time="2")
    scans = [_acquire(proto) for _ in range(3)]
    numbers = [s["ScanNumber"] for s in scans]
    assert numbers == [numbers[0], numbers[0] + 1, numbers[0] + 2]
    assert all(s["IntTime"] == 2.0 and s["LaserPwrLevel"] == 3 and s["AutoInt"] is False
               for s in scans)
    assert sim.laser_fires == 3


def test_intensity_scales_with_int_time() -> None:
    fixture = json.loads((FIXTURES_DIR / "test2_rep1.json").read_text(encoding="utf-8"))
    proto = MiraProtocol(FakeMiraSerial(start_delay=0))
    _configure(proto, int_time="2")
    s = _acquire(proto)
    i = 1077 - 400
    assert s["Intensities"][i] == pytest.approx(2 * fixture["Intensities"][i])


def test_averages_do_not_scale_intensity() -> None:
    """The device averages its internal averages (PROTOCOL.md §6)."""
    fixture = json.loads((FIXTURES_DIR / "test2_rep1.json").read_text(encoding="utf-8"))
    proto = MiraProtocol(FakeMiraSerial(start_delay=0))
    _configure(proto, int_time="1", averages="3")
    s = _acquire(proto)
    assert s["Averages"] == 3
    assert s["Intensities"][677] == pytest.approx(fixture["Intensities"][677])


def test_unknown_command_gives_syntax() -> None:
    sim = FakeMiraSerial()
    sim.write(b"status magsw\r")
    assert sim.read(100) == b"\r\nSYNTAX?" + PROMPT


def test_device_ignores_commands_until_y() -> None:
    """Without the 'y' handshake the device ignores the next command (PROTOCOL.md §3)."""
    sim = FakeMiraSerial()
    sim.write(b"downloadsha1 lastspectrum\r")
    assert sim.read(100).strip().endswith(b">")
    sim.write(b"id\r")
    assert sim.read(100) == b""  # ignored
    sim.write(b"y")
    data = b""
    while not data.endswith(PROMPT):
        data += sim.read(100_000)
    assert data.startswith(b"[{")


def test_records_received_commands() -> None:
    sim = FakeMiraSerial(start_delay=0)
    proto = MiraProtocol(sim)
    _configure(proto)
    assert sim.received == ["software on", "laserpwr config 3", "raster config on",
                            "averages 1", "int_time auto off", "int_time 1"]
