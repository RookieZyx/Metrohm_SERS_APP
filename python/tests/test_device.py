"""Tests for MiraDevice and Params against the simulator."""
from __future__ import annotations

import pytest

from sers.mira.device import MiraDevice, Params, parse_spectrum_payload
from sers.mira.protocol import ChecksumError, MiraProtocol, MiraSyntaxError, ProtocolError
from sers.mira.simulator import FakeMiraSerial


def make(**sim_kwargs) -> tuple[MiraDevice, FakeMiraSerial]:
    sim = FakeMiraSerial(start_delay=0, **sim_kwargs)
    return MiraDevice(port=sim), sim


def test_connect_sequence_and_identity() -> None:
    dev, sim = make()
    dev.connect()
    assert sim.received == ["id", "sync configuration get", "software on"]
    assert dev.serial_number == "192600200802531"
    assert dev.firmware == "8.0.118"
    assert dev.software_on and sim.software_mode


def test_configure_order_auto_off_before_int_time() -> None:
    dev, sim = make()
    dev.connect()
    sim.received.clear()
    dev.configure(Params(laser_power=4, int_time=0.5, averages=2, raster=False))
    assert sim.received == ["laserpwr config 4", "raster config off", "averages 2",
                            "int_time auto off", "int_time 0.5"]
    assert (sim.laser_power, sim.int_time, sim.averages, sim.raster) == (4, 0.5, 2, False)


def test_acquire_one() -> None:
    dev, sim = make()
    dev.connect()
    dev.configure(Params())
    s = dev.acquire_one()
    assert s.raw.startswith(b"[{")
    assert len(s.x) == len(s.y) == 1901
    assert s.x[0] == 400 and s.x[-1] == 2300
    assert s.scan_number == sim.scan_number
    assert s.start_s >= 0 and s.download_s >= 0


def test_start_error_is_not_retried() -> None:
    dev, sim = make(interlock_blocked=True)
    dev.connect()
    dev.configure(Params())
    with pytest.raises(MiraSyntaxError):
        dev.acquire_one()
    assert sim.received.count("start") == 1


def test_bad_sha_raises() -> None:
    dev, sim = make()
    dev.connect()
    dev.configure(Params())
    sim.corrupt_sha1 = True
    with pytest.raises(ChecksumError):
        dev.acquire_one()


def test_close_sends_software_off_once_and_is_idempotent() -> None:
    dev, sim = make()
    dev.connect()
    dev.close()
    dev.close()
    assert sim.received.count("software off") == 1
    assert not sim.software_mode and not sim.is_open
    assert not dev.connected


def test_close_without_software_on_sends_nothing() -> None:
    dev, sim = make()
    dev._proto = MiraProtocol(sim)  # port open, but software on never sent
    dev.close()
    assert sim.received == []


def test_close_waits_for_interrupted_start() -> None:
    sim = FakeMiraSerial(start_delay=0.3)
    dev = MiraDevice(port=sim)
    dev.connect()
    # Simulate a start whose wait was interrupted (e.g. Ctrl+C): sent, reply not read.
    sim.write(b"start\r")
    dev._start_in_flight = True
    dev.close()
    assert sim.received[-1] == "software off"
    assert not sim.software_mode


@pytest.mark.parametrize("kwargs", [
    {"laser_power": 0}, {"laser_power": 6}, {"int_time": 0.05}, {"int_time": 11},
    {"averages": 0}, {"averages": 11}, {"raster": "yes"},
])
def test_params_validation(kwargs: dict) -> None:
    with pytest.raises(ValueError):
        Params(**kwargs).validate()


def test_params_estimate() -> None:
    assert Params().set_estimate_s() == pytest.approx(3 * (14.5 + 1.65))
    assert Params(int_time=2, averages=3).set_estimate_s() == pytest.approx(
        3 * (14.5 + 1.65 * 2 + 4.2 * 2))
    # measured on the device (2026-10-25): averages 2, int 1 s -> 63 s per set (incl. saving)
    assert Params(averages=2).set_estimate_s() == pytest.approx(63.0, abs=3.0)


def test_parse_spectrum_payload_errors() -> None:
    with pytest.raises(ProtocolError):
        parse_spectrum_payload(b"not json")
    with pytest.raises(ProtocolError):
        parse_spectrum_payload(b'[{"x": 1}]')
    with pytest.raises(ProtocolError):
        parse_spectrum_payload(
            b'[{"Intensities": [1, 2], "IntensitiesCount": 3, '
            b'"FirstWavenumber": 400, "ResolutionFactor": 1}]'
        )


def test_without_pc_control_no_software_on_or_off() -> None:
    """Bluetooth (PROTOCOL §8): only id + config read; close sends nothing."""
    sim = FakeMiraSerial(start_delay=0, bluetooth_mode=True)
    dev = MiraDevice(port=sim, pc_control=False)
    dev.connect()
    assert sim.received == ["id", "sync configuration get"]
    assert not dev.software_on and not sim.software_mode
    spec = dev.acquire_one()  # in Bluetooth Mode start works without software on
    assert len(spec.y) == 1901
    dev.close()
    assert "software on" not in sim.received and "software off" not in sim.received


def test_usb_simulator_refuses_start_without_software_on() -> None:
    sim = FakeMiraSerial(start_delay=0)
    dev = MiraDevice(port=sim, pc_control=False)
    dev.connect()
    with pytest.raises(MiraSyntaxError):
        dev.acquire_one()
