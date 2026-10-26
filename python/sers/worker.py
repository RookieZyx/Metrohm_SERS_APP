"""DeviceWorker: the single thread that owns the MIRA, plus the app state machine.

HTTP handlers call the thread-safe methods (``start``, ``cancel``, ``set_params``,
``detect_again``, ``snapshot``); the worker thread does all device I/O. Every state
change and every new spectrum is passed to the registered listeners as a dict.

States (CLAUDE.md v1.1)::

    detecting → no_device | busy | initializing → idle → measuring (scan i/3) → idle
    plus disconnected (USB unplugged / Bluetooth link lost) and error

While ``no_device``, ``busy`` or ``disconnected`` the worker re-detects every
``poll_s`` seconds; while ``idle`` it polls the port list (or, for Bluetooth, the
backend's ``link_alive()``) to notice an unplug (no device commands are sent).
``error`` is only left by ``detect_again``.
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from pathlib import Path
from typing import Callable

from .measurement import N_SCANS, SetResult, run_set
from .mira.backend import Backend, NotReachable, PortBusy, PortGone
from .mira.device import MiraDevice, Params
from .presets import PRESETS_PATH, get_preset
from .storage import DATA_DIR, analyse_saved_set, save_set, unmix_saved_set
from .unmixing import library_info

log = logging.getLogger("mira.worker")

Listener = Callable[[dict], None]

AUTO_RETRY_STATES = ("no_device", "busy", "disconnected")
DETECT_AGAIN_STATES = ("no_device", "busy", "disconnected", "error")


class Busy(Exception):
    """A request was refused because of the current state (e.g. already measuring)."""


class DeviceWorker:
    """Owns the device thread, the job queue and the shared state.

    Args:
        backend: finds/opens the port (:class:`SerialBackend` or :class:`SimBackend`).
        data_dir: where measurement sets are saved.
        poll_s: re-detection / unplug polling interval in seconds.
        presets_path: analyte presets file (v1.2 peak analysis).
    """

    def __init__(self, backend: Backend, data_dir: Path = DATA_DIR, poll_s: float = 2.0,
                 presets_path: Path = PRESETS_PATH) -> None:
        self.backend = backend
        self.data_dir = data_dir
        self.presets_path = presets_path
        self.preset_name: str | None = None  # active analyte preset, None = no analysis
        try:  # v1.3 screening panel: library letters, default all substances
            self._library_letters = [x["letter"] for x in library_info()["substances"]]
        except (OSError, ValueError, KeyError):
            self._library_letters = []
        self.screening: list[str] = list(self._library_letters)
        self.poll_s = poll_s
        # Extra seconds per scan of this link for the estimates (Bluetooth packet download).
        self.scan_extra_s = float(getattr(backend, "scan_extra_s", 0.0))
        self._device: MiraDevice | None = None
        self._jobs: queue.Queue[tuple] = queue.Queue()
        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._skip_pause = threading.Event()  # "Fire now": end the pause between scans early
        self._listeners: list[Listener] = []
        self._thread = threading.Thread(target=self._run, name="device-worker", daemon=True)
        self.software_off_sent = False

        self.state = "detecting"
        self.message = "Detecting device ..."
        self.params = Params()
        self.device_info: dict = {}
        self.progress: dict = {}
        self.current: dict | None = None  # the set being measured or last measured

    # ------------------------------------------------------------ public, thread-safe

    def add_listener(self, fn: Listener) -> None:
        self._listeners.append(fn)

    def begin(self) -> None:
        """Start the worker thread and run the first detection."""
        self._thread.start()
        self._jobs.put(("detect", True))

    @property
    def software_on(self) -> bool:
        """True while the MIRA is in PC-control mode (``software off`` due on exit)."""
        dev = self._device
        return bool(dev and dev.software_on)

    def snapshot(self) -> dict:
        """Full JSON-able state for a newly connected client."""
        with self._lock:
            return {
                "state": self.state,
                "message": self.message,
                "params": self.params.to_dict(),
                "preset": self.preset_name,
                "screening": self.screening,
                "estimate_s": round(self.params.set_estimate_s(N_SCANS, self.scan_extra_s), 1),
                "scan_extra_s": self.scan_extra_s,
                "device": self.device_info,
                "progress": self.progress,
                "current": self.current,
                "simulated": self.backend.simulated,
                "server_time": time.time(),
            }

    def set_params(self, params: Params) -> None:
        """Change the acquisition parameters (refused while measuring)."""
        params.validate()
        with self._lock:
            if self.state == "measuring":
                raise Busy("Cannot change parameters during a measurement.")
            self.params = params
        self._emit({"type": "params", "params": params.to_dict(),
                    "estimate_s": round(params.set_estimate_s(N_SCANS, self.scan_extra_s), 1)})

    def set_preset(self, name: str | None) -> None:
        """Choose the analyte preset used for the next sets (None = no peak analysis)."""
        if name is not None:
            name = get_preset(name, self.presets_path).name  # KeyError if unknown
        with self._lock:
            if self.state == "measuring":
                raise Busy("Cannot change the preset during a measurement.")
            self.preset_name = name
        self._emit({"type": "preset", "preset": name})

    def check_letters(self, letters: list[str]) -> None:
        """Raise ValueError unless every letter is a library substance."""
        unknown = [x for x in letters if x not in self._library_letters]
        if unknown:
            raise ValueError(f"not in the standards library: {', '.join(unknown)}")

    def set_screening(self, letters: list[str]) -> None:
        """Choose the library substances screened in the next sets ([] = screening off)."""
        self.check_letters(letters)
        letters = [x for x in self._library_letters if x in set(letters)]  # library order
        with self._lock:
            if self.state == "measuring":
                raise Busy("Cannot change the screening panel during a measurement.")
            self.screening = letters
        self._emit({"type": "screening", "screening": letters})

    def note_unmixing(self, folder: str, result: dict | None) -> None:
        """Keep ``current`` in sync when its saved set is re-screened."""
        with self._lock:
            if self.current and self.current.get("folder") == folder:
                self.current["unmixing"] = result
                self.current["unmixing_error"] = None
                if self.current.get("meta"):
                    self.current["meta"]["unmixing"] = result

    def start(self, name: str = "sample", params: Params | None = None) -> None:
        """Queue one 3-scan set. Raises :class:`Busy` unless the device is ready (idle)."""
        with self._lock:
            if self.state == "measuring":
                raise Busy("A measurement is already running.")
            if self.state != "idle" or self._device is None:
                raise Busy(f"The device is not ready ({self.message}).")
            if params is not None:
                self.params = params.validate()
            self._cancel.clear()
            self._set_state("measuring", f"Measuring '{name}'", emit=False)
            self.progress = {"index": 0, "n": N_SCANS, "started_at": time.time(),
                             "elapsed_s": 0.0,
                             "remaining_s": self.params.set_estimate_s(N_SCANS, self.scan_extra_s),
                             "waiting_until": None,
                             "cancel_requested": False}
            self.current = {"name": name, "params": self.params.to_dict(), "x": None,
                            "reps": [], "mean": None, "sd": None, "status": "running",
                            "folder": None, "error": None, "meta": None,
                            "preset": self.preset_name, "analysis": None,
                            "analysis_error": None, "screening": list(self.screening),
                            "unmixing": None, "unmixing_error": None}
            self._jobs.put(("run", name, self.params, self.preset_name, list(self.screening)))
            started = {"type": "set_started", "current": self.current}
            self._emit(started)
        self._emit_state()

    def cancel(self) -> None:
        """Stop the running set after the current scan (a running ``start`` is never cut)."""
        with self._lock:
            if self.state != "measuring":
                raise Busy("No measurement is running.")
            self._cancel.set()
            self.progress["cancel_requested"] = True
            self.message = "Cancelling after the current scan ..."
        self._emit_state()

    def skip_pause(self) -> None:
        """End the pause between two scans now; the next scan (laser) starts at once."""
        with self._lock:
            if self.state != "measuring" or not self.progress.get("waiting_until"):
                raise Busy("No pause between scans is running.")
            self._skip_pause.set()

    def detect_again(self) -> None:
        """Manual "Detect again" (allowed when not ready: no device, busy, disconnected, error)."""
        with self._lock:
            if self.state not in DETECT_AGAIN_STATES:
                raise Busy(f"Detect again is not available now (state: {self.state}).")
            self._set_state("detecting", "Detecting device ...", emit=False)
        self._emit_state()
        self._jobs.put(("detect", True))

    def note_renamed(self, old_folder: str, new_folder: str, new_name: str) -> None:
        """Keep ``current`` in sync when its saved folder is renamed."""
        with self._lock:
            if self.current and self.current.get("folder") == old_folder:
                self.current["folder"] = new_folder
                self.current["name"] = new_name
                if self.current.get("meta"):
                    self.current["meta"].update(folder=new_folder, name=new_name)

    def note_deleted(self, folder: str) -> None:
        """The set ``folder`` was deleted (moved to trash): forget it as the current set."""
        with self._lock:
            if self.current and self.current.get("folder") == folder:
                self.current = None

    def note_analysis(self, folder: str, analysis: dict | None) -> None:
        """Keep ``current`` in sync when its saved set is re-analysed."""
        with self._lock:
            if self.current and self.current.get("folder") == folder:
                self.current["analysis"] = analysis
                self.current["analysis_error"] = None
                self.current["preset"] = analysis["preset"] if analysis else None
                if self.current.get("meta"):
                    self.current["meta"]["analysis"] = analysis

    def shutdown(self, timeout: float = 130.0) -> bool:
        """Cancel any set, let the running scan finish, send ``software off``, close.

        Idempotent. Returns True if ``software off`` was sent.
        """
        self._cancel.set()
        if self._thread.is_alive():
            self._jobs.put(("stop",))
            self._thread.join(timeout)
        else:
            self._close_device()
        return self.software_off_sent

    # ------------------------------------------------------------ worker thread

    def _run(self) -> None:
        try:
            while True:
                try:
                    job = self._jobs.get(timeout=self.poll_s)
                except queue.Empty:
                    self._tick()
                    continue
                if job[0] == "stop":
                    break
                if job[0] == "detect":
                    self._detect(announce=job[1])
                elif job[0] == "run":
                    self._do_run(job[1], job[2], job[3], job[4])
        except Exception:
            log.exception("device worker crashed")
        finally:
            self._close_device(final=True)

    def _tick(self) -> None:
        """Periodic: auto re-detect when not connected; notice an unplug when idle."""
        if self.state in AUTO_RETRY_STATES:
            self._detect(announce=False)
        elif self.state == "idle" and self._device is not None:
            if self._port_gone():
                log.warning("device unplugged while idle")
                self._drop_device()
                self._set_state("disconnected", "Device disconnected")

    def _port_gone(self) -> bool:
        try:
            link_alive = getattr(self.backend, "link_alive", None)
            if link_alive is not None:  # Bluetooth: a bonded device is always "found"
                return not link_alive()
            return self.backend.find() is None
        except Exception as exc:  # listing ports failed; don't flap the state
            log.error("port listing failed: %s", exc)
            return False

    def _detect(self, announce: bool) -> None:
        """One detection attempt: find → open → initialize."""
        if self._device is not None:
            # Re-open without `software off` (that would force a PIN login on the MIRA).
            self._drop_device()
        if announce:
            self._set_state("detecting", "Detecting device ...")
        try:
            name = self.backend.find()
        except NotReachable as exc:
            self._not_reachable(exc, announce)
            return
        except Exception as exc:
            log.error("port listing failed: %s", exc)
            name = None
        if name is None:
            if self.state != "disconnected" or announce:
                self._set_state_if_changed("no_device", "No device found")
            return
        try:
            port = self.backend.open(name)
        except PortBusy as exc:
            log.info("port %s busy: %s", name, exc)
            self._set_state_if_changed("busy", "Device in use")
            return
        except PortGone:
            self._set_state_if_changed("no_device", "No device found")
            return
        except NotReachable as exc:
            self._not_reachable(exc, announce)
            return
        except Exception as exc:
            log.error("opening %s failed: %s", name, exc)
            self._set_state("error", f"Could not open {name}: {exc}")
            return

        self._set_state("initializing", "Initializing ...")
        dev = MiraDevice(port=port, port_name=name, simulate=self.backend.simulated,
                         pc_control=getattr(self.backend, "pc_control", True),
                         packet_download=getattr(self.backend, "packet_download", False))
        try:
            dev.connect()  # id, sync configuration get, software on
        except Exception as exc:
            log.error("initialization failed: %s", exc)
            dev.close(software_off=False)
            if self._port_gone():
                self._set_state("disconnected", "Device disconnected")
            else:
                self._set_state("error", f"Initialization failed: {exc}")
            return
        with self._lock:
            self._device = dev
            self.device_info = {"port": dev.port_name, "serial": dev.serial_number,
                                "firmware": dev.firmware, "simulated": dev.simulate}
        self._set_state("idle", "Connected")

    def _not_reachable(self, exc: NotReachable, announce: bool) -> None:
        """Known device that can't be reached: keep re-detecting, show the reason."""
        log.info("device not reachable: %s", exc)
        state = "disconnected" if self.state == "disconnected" and not announce else "no_device"
        self._set_state_if_changed(state, str(exc))

    def _do_run(self, name: str, params: Params, preset_name: str | None,
                screening: list[str]) -> None:
        assert self._device is not None
        result = run_set(self._device, params, name=name, cancel=self._cancel,
                         on_event=self._on_measure_event, scan_extra_s=self.scan_extra_s,
                         skip_pause=self._skip_pause)
        self._finish(result, preset_name, screening)

    def _on_measure_event(self, e: dict) -> None:
        with self._lock:
            self.progress.update(index=e["index"], n=e["n"], elapsed_s=e["elapsed_s"],
                                 remaining_s=e["remaining_s"],
                                 scan_done=e["type"] in ("spectrum", "waiting"),
                                 waiting_until=e.get("until"))
            if e["type"] == "scan_started":
                if not self.progress.get("cancel_requested"):
                    self.message = f"Scan {e['index']} / {e['n']}"
                msg = None
            elif e["type"] == "waiting":
                if not self.progress.get("cancel_requested"):
                    self.message = (f"Waiting {e['pause_s']:g} s - scan {e['index'] + 1} / {e['n']} "
                                    "then fires automatically")
                msg = None
            else:
                s = e["spectrum"]
                rep = {"index": e["index"], "scan_number": s.scan_number,
                       "y": s.y.tolist(), "start_s": round(s.start_s, 2),
                       "download_s": round(s.download_s, 2)}
                if self.current["x"] is None:
                    self.current["x"] = s.x.tolist()
                self.current["reps"].append(rep)
                msg = {"type": "spectrum", "rep": rep, "x": self.current["x"]}
        if msg:
            self._emit(msg)
        self._emit_state()

    def _analyse(self, folder: str, preset_name: str) -> tuple[dict | None, str | None]:
        """Peak analysis of a just-saved set; never raises (saving must not depend on it)."""
        try:
            preset = get_preset(preset_name, self.presets_path)
            return analyse_saved_set(folder, preset, self.data_dir), None
        except Exception as exc:
            log.exception("peak analysis failed for %s", folder)
            return None, f"Peak analysis failed: {exc}"

    def _screen(self, folder: str, letters: list[str]) -> tuple[dict | None, str | None]:
        """Unmixing of a just-saved set; never raises (saving must not depend on it)."""
        try:
            return unmix_saved_set(folder, letters, self.data_dir), None
        except Exception as exc:
            log.exception("screening failed for %s", folder)
            return None, f"Screening failed: {exc}"

    def _finish(self, result: SetResult, preset_name: str | None = None,
                screening: list[str] | None = None) -> None:
        unplugged = result.status == "error" and self._port_gone()
        if unplugged:
            result.error = f"Device disconnected during the set ({result.error})"
        folder = None
        try:
            if result.spectra:
                dev = self._device
                path = save_set(result, self.data_dir,
                                dev.serial_number if dev else None,
                                dev.firmware if dev else None,
                                simulated=bool(dev and dev.simulate))
                folder = path.name
        except Exception as exc:
            log.exception("saving failed")
            result.status, result.error = "error", f"Saving failed: {exc}"
        analysis = analysis_error = None
        if folder and preset_name:
            analysis, analysis_error = self._analyse(folder, preset_name)
        unmixing_result = unmixing_error = None
        if folder and screening:
            unmixing_result, unmixing_error = self._screen(folder, screening)
        mean, sd = result.stats() if result.spectra else (None, None)
        with self._lock:
            self.current.update(
                name=result.name, status=result.status, error=result.error, folder=folder,
                mean=None if mean is None else mean.tolist(),
                sd=None if sd is None else sd.tolist(),
                total_s=round(result.total_s, 1),
                analysis=analysis, analysis_error=analysis_error,
                unmixing=unmixing_result, unmixing_error=unmixing_error,
            )
            if folder:
                self.current["meta"] = json.loads(
                    (self.data_dir / folder / "meta.json").read_text(encoding="utf-8"))
            self.progress.update(elapsed_s=result.total_s, remaining_s=0.0)
            done = {"type": "set_done", "current": self.current}
        self._emit(done)
        if folder:
            self._emit({"type": "history_changed"})
        n = len(result.spectra)
        if unplugged:
            self._drop_device()
            self._set_state("disconnected",
                            f"Device disconnected during the set ({n} / {result.n_planned} "
                            f"scans saved)")
        elif result.status == "error":
            self._set_state("error", result.error or "Measurement failed")
        elif result.status == "cancelled":
            self._set_state("idle", f"Cancelled after {n} / {result.n_planned} scans")
        else:
            self._set_state("idle", f"Done in {result.total_s:.0f} s")

    def _drop_device(self) -> None:
        """Close the port without `software off` (device gone, or about to re-open)."""
        with self._lock:
            dev, self._device = self._device, None
            self.device_info = {}
        if dev is not None:
            dev.close(software_off=False)

    def _close_device(self, final: bool = False) -> None:
        """Clean shutdown: `software off` (if it was sent on) and close the port."""
        with self._lock:
            dev, self._device = self._device, None
        if dev is not None:
            was_on = dev.software_on
            dev.close()
            if was_on and not dev.software_on:
                self.software_off_sent = True
        if final:
            self._set_state("disconnected", "Program closed")

    # ------------------------------------------------------------ events

    def _set_state_if_changed(self, state: str, message: str) -> None:
        if (self.state, self.message) != (state, message):
            self._set_state(state, message)

    def _set_state(self, state: str, message: str, emit: bool = True) -> None:
        with self._lock:
            self.state, self.message = state, message
        log.info("state %s: %s", state, message)
        if emit:
            self._emit_state()

    def _emit_state(self) -> None:
        with self._lock:
            msg = {"type": "state", "state": self.state, "message": self.message,
                   "progress": self.progress, "device": self.device_info,
                   "server_time": time.time()}
        self._emit(msg)

    def _emit(self, msg: dict) -> None:
        for fn in list(self._listeners):
            try:
                fn(msg)
            except Exception:
                log.exception("listener failed")
