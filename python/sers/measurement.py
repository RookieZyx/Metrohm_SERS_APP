"""Run one measurement set (3 scans at the same spot) and compute mean ± SD."""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

import numpy as np

from .mira.device import MiraDevice, Params, Spectrum

log = logging.getLogger("mira.measurement")

N_SCANS = 3

Event = dict
EventCallback = Callable[[Event], None]


@dataclass
class SetResult:
    """Outcome of a measurement set. ``status`` is ``complete``, ``cancelled`` or ``error``."""

    name: str
    params: Params
    started: datetime
    n_planned: int = N_SCANS
    spectra: list[Spectrum] = field(default_factory=list)
    status: str = "complete"
    error: str | None = None
    total_s: float = 0.0

    @property
    def x(self) -> np.ndarray | None:
        return self.spectra[0].x if self.spectra else None

    def stats(self) -> tuple[np.ndarray | None, np.ndarray | None]:
        """Mean and sample SD (ddof=1) over the completed scans; (None, None) if fewer than 2."""
        return compute_stats([s.y for s in self.spectra], [s.x for s in self.spectra])


def compute_stats(
    ys: list[np.ndarray], xs: list[np.ndarray] | None = None
) -> tuple[np.ndarray | None, np.ndarray | None]:
    """Return (mean, SD with ddof=1) of the spectra; (None, None) if fewer than 2.

    Raises ``ValueError`` if the spectra do not share the same x axis.
    """
    if xs is not None and any(
        x.shape != xs[0].shape or not np.allclose(x, xs[0]) for x in xs[1:]
    ):
        raise ValueError("spectra do not share the same wavenumber axis")
    if len(ys) < 2:
        return None, None
    stack = np.vstack(ys)
    return stack.mean(axis=0), stack.std(axis=0, ddof=1)


def run_set(
    device: MiraDevice,
    params: Params,
    name: str = "sample",
    cancel: threading.Event | None = None,
    on_event: EventCallback | None = None,
    n_scans: int = N_SCANS,
    scan_extra_s: float = 0.0,
    skip_pause: threading.Event | None = None,
) -> SetResult:
    """Configure the device once, then acquire ``n_scans`` spectra at the same spot.

    Cancel is checked only *between* scans — a running ``start`` is never interrupted.
    Between scans the set waits ``params.pause_s`` (laser off, the user may adjust the probe);
    ``cancel`` ends the pause at once (no further ``start``), ``skip_pause`` ends it early.
    Device errors stop the set (no retry) and are reported in the result, not raised.
    Events passed to ``on_event``:
      ``{"type": "scan_started", "index", "n", "elapsed_s", "remaining_s"}``
      ``{"type": "spectrum", "index", "n", "spectrum", "elapsed_s", "remaining_s"}``
      ``{"type": "waiting", "index", "n", "pause_s", "until", "elapsed_s", "remaining_s"}``
      (``index`` = the scan just done; ``until`` = wall-clock end of the pause, epoch seconds)
    """
    params.validate()
    cancel = cancel or threading.Event()
    emit = on_event or (lambda e: None)
    result = SetResult(name=name, params=params, started=datetime.now(), n_planned=n_scans)
    t0 = time.monotonic()

    pause = float(params.pause_s)
    skip = skip_pause or threading.Event()
    paused = 0.0  # seconds spent in pauses so far (excluded from the per-scan time)

    def remaining(done: int, pause_pending: bool = False, pause_left: float = 0.0) -> float:
        per_scan = ((time.monotonic() - t0 - paused) / done if done
                    else params.scan_estimate_s(scan_extra_s))
        pauses = max(0, n_scans - done - 1) + (1 if pause_pending and done < n_scans else 0)
        return per_scan * (n_scans - done) + pause * pauses + pause_left

    try:
        device.configure(params)
        for i in range(1, n_scans + 1):
            if cancel.is_set():
                result.status = "cancelled"
                log.info("set cancelled after %d/%d scans", i - 1, n_scans)
                break
            emit({"type": "scan_started", "index": i, "n": n_scans,
                  "elapsed_s": time.monotonic() - t0, "remaining_s": remaining(i - 1)})
            spec = device.acquire_one()
            result.spectra.append(spec)
            log.info("scan %d/%d: ScanNumber %s, start %.1f s, download %.2f s",
                     i, n_scans, spec.scan_number, spec.start_s, spec.download_s)
            emit({"type": "spectrum", "index": i, "n": n_scans, "spectrum": spec,
                  "elapsed_s": time.monotonic() - t0,
                  "remaining_s": remaining(i, pause_pending=pause > 0)})
            if i < n_scans and pause > 0 and not cancel.is_set():
                p0 = time.monotonic()
                skip.clear()
                emit({"type": "waiting", "index": i, "n": n_scans, "pause_s": pause,
                      "until": time.time() + pause, "elapsed_s": p0 - t0,
                      "remaining_s": remaining(i, pause_left=pause)})
                log.info("waiting %.0f s before scan %d/%d", pause, i + 1, n_scans)
                while (time.monotonic() - p0 < pause and not cancel.is_set()
                       and not skip.is_set()):
                    cancel.wait(0.05)
                paused += time.monotonic() - p0
    except Exception as exc:
        result.status = "error"
        result.error = f"{type(exc).__name__}: {exc}"
        log.error("set stopped by error after %d/%d scans: %s",
                  len(result.spectra), n_scans, result.error)
    result.total_s = time.monotonic() - t0
    return result
