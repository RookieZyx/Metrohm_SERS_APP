"""Tests for the 3-scan set runner and mean/SD."""
from __future__ import annotations

import threading
import time

import numpy as np
import pytest

from sers.measurement import compute_stats, run_set
from sers.mira.device import MiraDevice, Params
from sers.mira.simulator import FakeMiraSerial


def connected(**sim_kwargs) -> tuple[MiraDevice, FakeMiraSerial]:
    sim = FakeMiraSerial(start_delay=0, **sim_kwargs)
    dev = MiraDevice(port=sim)
    dev.connect()
    return dev, sim


def test_compute_stats_sample_sd() -> None:
    ys = [np.array([1.0, 10.0]), np.array([2.0, 20.0]), np.array([3.0, 30.0])]
    mean, sd = compute_stats(ys)
    np.testing.assert_allclose(mean, [2.0, 20.0])
    np.testing.assert_allclose(sd, [1.0, 10.0])  # ddof=1


def test_compute_stats_needs_two() -> None:
    assert compute_stats([np.array([1.0])]) == (None, None)
    assert compute_stats([]) == (None, None)


def test_compute_stats_axis_mismatch() -> None:
    xs = [np.arange(3.0), np.arange(3.0) + 1]
    with pytest.raises(ValueError):
        compute_stats([np.ones(3), np.ones(3)], xs)


def test_run_set_complete_and_events() -> None:
    dev, sim = connected()
    events: list[dict] = []
    res = run_set(dev, Params(), name="4MBA", on_event=events.append)
    assert res.status == "complete" and res.error is None
    assert len(res.spectra) == 3 and sim.laser_fires == 3
    assert [e["type"] for e in events] == ["scan_started", "spectrum"] * 3
    assert [e["index"] for e in events if e["type"] == "spectrum"] == [1, 2, 3]
    assert events[-1]["remaining_s"] == 0
    mean, sd = res.stats()
    assert mean.shape == sd.shape == (1901,)
    # configured once, before the first start
    assert sim.received.index("int_time 1") < sim.received.index("start")
    assert sim.received.count("int_time auto off") == 1


def test_run_set_cancel_between_scans() -> None:
    dev, sim = connected()
    cancel = threading.Event()

    def on_event(e: dict) -> None:
        if e["type"] == "spectrum" and e["index"] == 1:
            cancel.set()  # pressed during scan 1 → scan 1 finishes, no scan 2

    res = run_set(dev, Params(), cancel=cancel, on_event=on_event)
    assert res.status == "cancelled"
    assert len(res.spectra) == 1 and sim.laser_fires == 1
    assert res.stats() == (None, None)


def test_run_set_error_stops_without_retry() -> None:
    dev, sim = connected(interlock_blocked=True)
    res = run_set(dev, Params())
    assert res.status == "error"
    assert "SYNTAX" in res.error
    assert sim.received.count("start") == 1
    assert res.spectra == []


def test_run_set_error_mid_set_keeps_completed_scans() -> None:
    dev, sim = connected()

    def on_event(e: dict) -> None:
        if e["type"] == "spectrum" and e["index"] == 2:
            sim.interlock_blocked = True

    res = run_set(dev, Params(), on_event=on_event)
    assert res.status == "error"
    assert len(res.spectra) == 2
    assert sim.received.count("start") == 3  # third attempt failed, never retried
    mean, sd = res.stats()
    assert mean is not None


# ------------------------------------------------------------------ pause between scans

def test_pause_between_scans_waits_with_laser_off() -> None:
    dev, sim = connected()
    events: list[dict] = []
    fires_at_wait: list[int] = []

    def on_event(e: dict) -> None:
        events.append(e)
        if e["type"] == "waiting":
            fires_at_wait.append(sim.laser_fires)

    t0 = time.monotonic()
    result = run_set(dev, Params(pause_s=0.3), on_event=on_event)
    took = time.monotonic() - t0
    assert result.status == "complete" and len(result.spectra) == 3
    waits = [e for e in events if e["type"] == "waiting"]
    assert [w["index"] for w in waits] == [1, 2]  # between scans only, not after the last
    assert fires_at_wait == [1, 2]  # no extra laser shot during a pause
    assert all(w["pause_s"] == 0.3 and w["until"] > time.time() - 5 for w in waits)
    assert took >= 0.6
    assert [e["type"] for e in events] == ["scan_started", "spectrum", "waiting",
                                           "scan_started", "spectrum", "waiting",
                                           "scan_started", "spectrum"]
    assert sim.received.count("start") == 3


def test_cancel_during_pause_stops_at_once_without_start() -> None:
    dev, sim = connected()
    cancel = threading.Event()

    def on_event(e: dict) -> None:
        if e["type"] == "waiting":
            threading.Timer(0.1, cancel.set).start()

    t0 = time.monotonic()
    result = run_set(dev, Params(pause_s=10), cancel=cancel, on_event=on_event)
    assert result.status == "cancelled" and len(result.spectra) == 1
    assert sim.received.count("start") == 1
    assert time.monotonic() - t0 < 3  # did not wait the full 10 s


def test_fire_now_ends_the_pause_early() -> None:
    dev, sim = connected()
    skip = threading.Event()

    def on_event(e: dict) -> None:
        if e["type"] == "waiting":
            threading.Timer(0.1, skip.set).start()

    t0 = time.monotonic()
    result = run_set(dev, Params(pause_s=10), on_event=on_event, skip_pause=skip)
    assert result.status == "complete" and len(result.spectra) == 3
    assert time.monotonic() - t0 < 5  # two 10 s pauses were skipped


def test_pause_validation_and_estimate() -> None:
    assert Params(pause_s=8).set_estimate_s(3) == pytest.approx(Params().set_estimate_s(3) + 16)
    for bad in (-1, 10.5):
        with pytest.raises(ValueError, match="pause"):
            Params(pause_s=bad).validate()
