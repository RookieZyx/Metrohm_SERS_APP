"""The PC app's REST API (``reference/pc_app/server.py``) as a plain route table for Android.

Kotlin calls :func:`handle` (from a background thread, never the UI thread) with the request
the page would have sent over HTTP and gets ``(status, json_text)`` back; worker events, which
the page used to receive over ``/ws``, go to the listener registered with :func:`subscribe`.

Same routes, JSON shapes, validation and error messages as the PC (``{"detail": ...}``, with
FastAPI's status codes: 404 not found, 409 busy, 400 bad value, 422 invalid body). Dropped
PC-only concepts: localhost/Origin/``X-SERS-Control`` checks (everything on the phone is
local, ``can_control`` is always true), ``phone_url``, the index page and static files.
No FastAPI or pydantic (no Android wheels for pydantic-core).
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote

import numpy as np

from . import analysis, export, presets, storage, unmixing
from .logging_setup import setup_logging
from .mira.device import PAUSE_MAX_S, Params
from .worker import Busy, DeviceWorker

log = logging.getLogger("mira.android_api")

PHONE_PAUSE_S = 8.0  # default pause between scans on the phone (user adjusts the probe)
BT_RETRY_S = 5.0  # Bluetooth connects are slow: re-detect every ~5 s (CLAUDE.md)
SIM_RETRY_S = 2.0

EventListener = Callable[[str], None]


class ApiError(Exception):
    """An error response: ``status`` and FastAPI-style ``detail`` (str or list of errors)."""

    def __init__(self, status: int, detail: Any) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


# --------------------------------------------------------------------------- validation
# Hand-written equivalents of the pydantic models in server.py. Errors are 422 with a
# pydantic-like ``detail`` list (the page joins the ``msg`` fields).

_MISSING = object()


class _Invalid(Exception):
    def __init__(self, loc: list, msg: str) -> None:
        super().__init__(msg)
        self.loc, self.msg = loc, msg


def _int(v: Any, loc: list, lo: int, hi: int) -> int:
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise _Invalid(loc, "Input should be a valid integer")
    try:
        f = float(v)
    except ValueError:
        raise _Invalid(loc, "Input should be a valid integer") from None
    if not math.isfinite(f) or f != int(f):
        raise _Invalid(loc, "Input should be a valid integer")
    n = int(f)
    if n < lo:
        raise _Invalid(loc, f"Input should be greater than or equal to {lo}")
    if n > hi:
        raise _Invalid(loc, f"Input should be less than or equal to {hi}")
    return n


def _float(v: Any, loc: list, lo: float | None = None, hi: float | None = None) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise _Invalid(loc, "Input should be a valid number")
    try:
        f = float(v)
    except ValueError:
        raise _Invalid(loc, "Input should be a valid number") from None
    if not math.isfinite(f):
        raise _Invalid(loc, "Input should be a finite number")
    if lo is not None and f < lo:
        raise _Invalid(loc, f"Input should be greater than or equal to {lo:g}")
    if hi is not None and f > hi:
        raise _Invalid(loc, f"Input should be less than or equal to {hi:g}")
    return f


def _bool(v: Any, loc: list) -> bool:
    if isinstance(v, bool):
        return v
    if v in (0, 1) and not isinstance(v, float):
        return bool(v)
    if isinstance(v, str) and v.lower() in ("true", "false", "1", "0", "yes", "no", "on", "off"):
        return v.lower() in ("true", "1", "yes", "on")
    raise _Invalid(loc, "Input should be a valid boolean")


def _str(v: Any, loc: list, optional: bool = False) -> str | None:
    if v is None and optional:
        return None
    if not isinstance(v, str):
        raise _Invalid(loc, "Input should be a valid string")
    return v


def _list(v: Any, loc: list, max_length: int | None = None) -> list:
    if not isinstance(v, list):
        raise _Invalid(loc, "Input should be a valid list")
    if max_length is not None and len(v) > max_length:
        raise _Invalid(loc, f"List should have at most {max_length} items after validation, "
                            f"not {len(v)}")
    return v


def _obj(v: Any, loc: list) -> dict:
    if not isinstance(v, dict):
        raise _Invalid(loc, "Input should be a valid dictionary or object")
    return v


def _field(body: dict, key: str, default: Any = _MISSING) -> Any:
    if key in body:
        return body[key]
    if default is _MISSING:
        raise _Invalid(["body", key], "Field required")
    return default


def parse_params(d: Any, loc: list) -> Params:
    """``ParamsIn``: laser 1–5, int_time 0.1–10 s, averages 1–10, raster, pause between scans
    0–10 s (all optional; a missing pause is 0, as on the PC)."""
    d = _obj(d, loc)
    return Params(
        _int(d.get("laser_power", 3), loc + ["laser_power"], 1, 5),
        _float(d.get("int_time", 1.0), loc + ["int_time"], 0.1, 10),
        _int(d.get("averages", 1), loc + ["averages"], 1, 10),
        _bool(d.get("raster", True), loc + ["raster"]),
        _float(d.get("pause_s", 0.0), loc + ["pause_s"], 0, PAUSE_MAX_S),
    )


def parse_preset(body: dict) -> tuple[str, list[tuple[str, float, float]], str | None]:
    """``PresetIn`` → (name, [(label, lo, hi)], old_name); checked by ``Preset.validate``."""
    name = _str(_field(body, "name"), ["body", "name"])
    windows = []
    for i, w in enumerate(_list(_field(body, "windows"), ["body", "windows"])):
        loc = ["body", "windows", i]
        w = _obj(w, loc)
        windows.append((_str(_field(w, "label"), loc + ["label"]),
                        _float(_field(w, "lo"), loc + ["lo"]),
                        _float(_field(w, "hi"), loc + ["hi"])))
    old_name = _str(body.get("old_name"), ["body", "old_name"], optional=True)
    return name, windows, old_name


def _letters(body: dict) -> list[str]:
    loc = ["body", "letters"]
    return [_str(x, loc + [i]) for i, x in enumerate(_list(body.get("letters", []), loc))]


# --------------------------------------------------------------------------- routes

@dataclass
class Route:
    method: str
    pattern: re.Pattern
    fn: Callable[..., Any]


class Hub:
    """Fans worker/API events out to the registered listeners as JSON text, in order."""

    def __init__(self) -> None:
        self.listeners: list[EventListener] = []
        self._lock = threading.Lock()

    def publish(self, msg: dict) -> None:
        text = dumps(msg)
        with self._lock:  # keep the order of events from different threads
            for fn in list(self.listeners):
                try:
                    fn(text)
                except Exception:
                    log.exception("event listener failed")


def _jsonable(o: Any) -> Any:
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, Path):
        return str(o)
    raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")


def dumps(obj: Any) -> str:
    """JSON like FastAPI's response (no NaN/Infinity: they are not valid JSON)."""
    return json.dumps(obj, default=_jsonable, allow_nan=False, ensure_ascii=False)


class Api:
    """The route table around one (not yet started) :class:`DeviceWorker`."""

    def __init__(self, worker: DeviceWorker, exports_dir: Path | None = None) -> None:
        self.worker = worker
        # Share / export zips (Android only): next to data/ unless given.
        self.exports_dir = exports_dir or worker.data_dir.parent / "exports"
        self.trash_dir = worker.data_dir.parent / "trash"  # deleted sets (recoverable)
        self.hub = Hub()
        worker.add_listener(self.hub.publish)
        self.routes: list[Route] = []
        r = self._route
        # read-only
        r("GET", "/api/state", self.get_state)
        r("GET", "/api/history", self.get_history)
        r("GET", "/api/sets/{folder}", self.get_set)
        r("GET", "/api/presets", self.get_presets)
        r("GET", "/api/library", self.get_library)
        r("GET", "/api/sets/{folder}/suggest", self.get_suggest)
        r("POST", "/api/baseline", self.post_baseline)
        # control
        r("POST", "/api/params", self.post_params)
        r("POST", "/api/start", self.post_start)
        r("POST", "/api/cancel", self.post_cancel)
        r("POST", "/api/next", self.post_next)  # Android: end the pause between scans now
        r("POST", "/api/detect", self.post_detect)
        if worker.backend.simulated:
            r("POST", "/api/sim/{action}", self.post_sim)
        r("POST", "/api/preset", self.post_preset_choice)
        r("POST", "/api/presets", self.post_presets)
        r("POST", "/api/presets/{name}/delete", self.post_preset_delete)
        r("POST", "/api/screening", self.post_screening)
        r("POST", "/api/sets/{folder}/unmix", self.post_unmix)
        r("POST", "/api/sets/{folder}/analyse", self.post_analyse)
        r("POST", "/api/sets/{folder}/rename", self.post_rename)
        r("POST", "/api/sets/{folder}/delete", self.post_delete)  # Android: move to trash
        # Android only: share / export (zip, then the Android share sheet)
        r("POST", "/api/sets/{folder}/export", self.post_export_set)
        r("POST", "/api/export", self.post_export_all)

    def _route(self, method: str, template: str, fn: Callable[..., Any]) -> None:
        pattern = re.compile("^" + re.sub(r"\{(\w+)\}", r"(?P<\1>[^/]+)", template) + "$")
        self.routes.append(Route(method, pattern, fn))

    # ------------------------------------------------------------ dispatch

    def handle(self, method: str, path: str, body_json: str | None = None) -> tuple[int, str]:
        """One request → ``(status, json_text)``. Never raises."""
        method = (method or "GET").upper()
        path = (path or "").split("?", 1)[0]
        try:
            allowed = False
            for route in self.routes:
                m = route.pattern.match(path)
                if not m:
                    continue
                if route.method != method:
                    allowed = True
                    continue
                args = {k: unquote(v) for k, v in m.groupdict().items()}
                if method == "POST":
                    args["body"] = self._body(body_json)
                return 200, dumps(route.fn(**args))
            if allowed:
                raise ApiError(405, "Method Not Allowed")
            raise ApiError(404, "Not Found")
        except _Invalid as exc:
            return 422, dumps({"detail": [{"loc": exc.loc, "msg": exc.msg}]})
        except ApiError as exc:
            if exc.status >= 400 and exc.status not in (404, 405):
                log.info("%s %s -> %d: %s", method, path, exc.status, exc.detail)
            return exc.status, dumps({"detail": exc.detail})
        except Exception as exc:
            log.exception("%s %s failed", method, path)
            return 500, dumps({"detail": f"Internal error: {type(exc).__name__}: {exc}"})

    @staticmethod
    def _body(body_json: str | None) -> dict:
        if body_json is None or body_json == "":
            return {}
        try:
            body = json.loads(body_json)
        except (TypeError, ValueError) as exc:
            raise _Invalid(["body"], f"JSON decode error: {exc}") from None
        if body is None:
            return {}
        return _obj(body, ["body"])

    @staticmethod
    def refuse(exc: Exception, status: int = 409) -> ApiError:
        return ApiError(status, str(exc))

    # ------------------------------------------------------------ events

    def subscribe(self, listener: EventListener) -> None:
        """Register a listener; it first gets a ``snapshot`` (as on ``/ws`` connect)."""
        with self.hub._lock:
            listener(dumps({"type": "snapshot", **self.worker.snapshot(), "can_control": True}))
            self.hub.listeners.append(listener)

    def unsubscribe(self, listener: EventListener) -> None:
        with self.hub._lock:
            if listener in self.hub.listeners:
                self.hub.listeners.remove(listener)

    # ------------------------------------------------------------ read-only

    def get_state(self) -> dict:
        return {**self.worker.snapshot(), "can_control": True}

    def get_history(self) -> list[dict]:
        return storage.list_sets(self.worker.data_dir)

    def get_set(self, folder: str) -> dict:
        try:
            return storage.load_set(folder, self.worker.data_dir)
        except (ValueError, FileNotFoundError) as exc:
            raise self.refuse(exc, 404) from exc

    def get_presets(self) -> dict:
        return {"presets": [p.to_dict() for p in presets.load_presets(self.worker.presets_path)],
                "active": self.worker.preset_name}

    def get_library(self) -> dict:
        """The embedded standards library (names, letters, peaks, provenance; no shapes)."""
        return {**unmixing.library_info(), "screening": self.worker.screening}

    def get_suggest(self, folder: str) -> dict:
        """Suggested peak windows for a saved set (mean spectrum, or rep 1 if only one)."""
        try:
            path = storage._check_folder(folder, self.worker.data_dir)
            x, reps = storage.read_reps(path)
        except (ValueError, FileNotFoundError) as exc:
            raise self.refuse(exc, 404) from exc
        y = np.mean(reps, axis=0) if len(reps) >= 2 else reps[0]
        return {"windows": [w.to_dict() for w in analysis.suggest_peaks(x, y)],
                "source": "mean" if len(reps) >= 2 else "rep1"}

    def post_baseline(self, body: dict) -> dict:
        """ALS baselines for display only."""
        spectra = _list(_field(body, "spectra"), ["body", "spectra"], max_length=10)
        out = []
        for i, y in enumerate(spectra):
            loc = ["body", "spectra", i]
            y = [_float(v, loc + [j]) for j, v in enumerate(_list(y, loc))]
            if not 10 <= len(y) <= 5000:
                raise ApiError(422, "each spectrum needs 10-5000 points")
            out.append(analysis.als_baseline(np.asarray(y, dtype=float)).tolist())
        return {"baselines": out, "lam": analysis.ALS_LAM, "p": analysis.ALS_P}

    # ------------------------------------------------------------ control

    def post_params(self, body: dict) -> dict:
        params = parse_params(body, ["body"])
        try:
            self.worker.set_params(params)
        except Busy as exc:
            raise self.refuse(exc) from exc
        return self.worker.snapshot()

    def post_start(self, body: dict) -> dict:
        name = _str(body.get("name", "sample"), ["body", "name"])
        p = body.get("params")
        params = None if p is None else parse_params(p, ["body", "params"])
        try:
            self.worker.start(storage.sanitize_name(name), params)
        except Busy as exc:
            raise self.refuse(exc) from exc
        return self.worker.snapshot()

    def post_next(self, body: dict) -> dict:
        """"Fire now": end the pause between two scans; the next scan starts at once."""
        try:
            self.worker.skip_pause()
        except Busy as exc:
            raise self.refuse(exc) from exc
        return self.worker.snapshot()

    def post_cancel(self, body: dict) -> dict:
        try:
            self.worker.cancel()
        except Busy as exc:
            raise self.refuse(exc) from exc
        return self.worker.snapshot()

    def post_detect(self, body: dict) -> dict:
        try:
            self.worker.detect_again()
        except Busy as exc:
            raise self.refuse(exc) from exc
        return self.worker.snapshot()

    def post_sim(self, action: str, body: dict) -> dict:
        """Simulate-mode only: drive the fake link to try the detection states."""
        sim = self.worker.backend
        if action == "plug":
            sim.plug()
        elif action == "unplug":
            sim.unplug()
        elif action in ("busy", "free"):
            sim.busy = action == "busy"
        else:
            raise ApiError(404, f"unknown action {action!r}")
        return {"plugged": sim.plugged, "busy": sim.busy}

    def post_preset_choice(self, body: dict) -> dict:
        name = _str(body.get("name"), ["body", "name"], optional=True)
        try:
            self.worker.set_preset(name)
        except KeyError as exc:
            raise self.refuse(exc, 404) from exc
        except Busy as exc:
            raise self.refuse(exc) from exc
        return {"active": self.worker.preset_name}

    def post_presets(self, body: dict) -> dict:
        """Create a preset, or replace/rename the one called ``old_name``."""
        name, windows, old_name = parse_preset(body)
        worker = self.worker
        try:
            preset = analysis.Preset(name.strip(), tuple(
                analysis.Window(label.strip(), lo, hi) for label, lo, hi in windows)).validate()
            presets.upsert_preset(preset, worker.presets_path, old_name=old_name)
        except KeyError as exc:
            raise self.refuse(exc, 404) from exc
        except ValueError as exc:
            raise self.refuse(exc, 400) from exc
        old = (old_name or "").strip().lower()
        if worker.preset_name and old and worker.preset_name.lower() == old:
            try:
                worker.set_preset(preset.name)  # follow a rename of the active preset
            except Busy:
                pass
        self.hub.publish({"type": "presets_changed"})
        return self.get_presets()

    def post_preset_delete(self, name: str, body: dict) -> dict:
        worker = self.worker
        try:
            presets.delete_preset(name, worker.presets_path)
        except KeyError as exc:
            raise self.refuse(exc, 404) from exc
        if worker.preset_name and worker.preset_name.lower() == name.strip().lower():
            try:
                worker.set_preset(None)
            except Busy:
                pass
        self.hub.publish({"type": "presets_changed"})
        return self.get_presets()

    def post_screening(self, body: dict) -> dict:
        """Choose the library substances screened in the next sets ([] = off)."""
        letters = _letters(body)
        try:
            self.worker.set_screening(letters)
        except ValueError as exc:
            raise self.refuse(exc, 400) from exc
        except Busy as exc:
            raise self.refuse(exc) from exc
        return {"screening": self.worker.screening}

    def post_unmix(self, folder: str, body: dict) -> dict:
        """Re-screen a saved set with the given substances ([] removes the result)."""
        letters = _letters(body)
        try:
            self.worker.check_letters(letters)
            result = storage.unmix_saved_set(folder, letters, self.worker.data_dir)
        except FileNotFoundError as exc:
            raise self.refuse(exc, 404) from exc
        except ValueError as exc:
            raise self.refuse(exc, 400) from exc
        self.worker.note_unmixing(folder, result)
        self.hub.publish({"type": "unmixing_changed", "folder": folder, "unmixing": result})
        return {"folder": folder, "unmixing": result}

    def post_analyse(self, folder: str, body: dict) -> dict:
        """Re-analyse a saved set with another preset (or remove its analysis)."""
        name = _str(body.get("preset"), ["body", "preset"], optional=True)
        worker = self.worker
        try:
            preset = presets.get_preset(name, worker.presets_path) if name else None
            result = storage.analyse_saved_set(folder, preset, worker.data_dir)
        except KeyError as exc:
            raise self.refuse(exc, 404) from exc
        except FileNotFoundError as exc:
            raise self.refuse(exc, 404) from exc
        except ValueError as exc:
            raise self.refuse(exc, 400) from exc
        worker.note_analysis(folder, result)
        self.hub.publish({"type": "analysis_changed", "folder": folder, "analysis": result})
        return {"folder": folder, "analysis": result}

    def post_delete(self, folder: str, body: dict) -> dict:
        """Delete a set from History: its folder moves to ``trash/`` (recoverable)."""
        if self.worker.state == "measuring":
            raise ApiError(409, "A set is being measured. Delete sets when it is done.")
        try:
            target = storage.delete_set(folder, self.worker.data_dir, self.trash_dir)
        except FileNotFoundError as exc:
            raise self.refuse(exc, 404) from exc
        except ValueError as exc:
            raise self.refuse(exc, 404) from exc
        except OSError as exc:
            raise self.refuse(exc, 400) from exc
        self.worker.note_deleted(folder)
        self.hub.publish({"type": "history_changed", "deleted": folder})
        return {"folder": folder, "trash": str(target)}

    def post_rename(self, folder: str, body: dict) -> dict:
        name = _str(_field(body, "name"), ["body", "name"])
        try:
            new_folder = storage.rename_set(folder, name, self.worker.data_dir)
        except FileNotFoundError as exc:
            raise self.refuse(exc, 404) from exc
        except FileExistsError as exc:
            raise self.refuse(exc, 409) from exc
        except (ValueError, OSError) as exc:
            raise self.refuse(exc, 400) from exc
        new_name = storage.sanitize_name(name)
        self.worker.note_renamed(folder, new_folder, new_name)
        self.hub.publish({"type": "history_changed", "renamed": {"from": folder, "to": new_folder}})
        return {"folder": new_folder, "name": new_name}


    # ------------------------------------------------------------ share / export (Android)

    def post_export_set(self, folder: str, body: dict) -> dict:
        """Zip one saved set for sharing. The raw files are only read.

        (A set being measured has no folder yet: it is saved when the set ends.)
        """
        try:
            path = export.zip_set(folder, self.worker.data_dir, self.exports_dir)
        except FileNotFoundError as exc:
            raise self.refuse(exc, 404) from exc
        except ValueError as exc:
            raise self.refuse(exc, 404) from exc
        return {"path": str(path), "name": path.name, "bytes": path.stat().st_size}

    def post_export_all(self, body: dict) -> dict:
        """Zip all saved sets and presets.json ("Export all"); refused while measuring
        (the newest set is still being written: analysis, screening)."""
        if self.worker.state == "measuring":
            raise ApiError(409, "A set is being measured. Export when it is done.")
        path, n_sets = export.zip_all(self.worker.data_dir, self.exports_dir, self.worker.presets_path)
        if n_sets == 0:
            path.unlink(missing_ok=True)
            raise ApiError(404, "No saved sets to export.")
        return {"path": str(path), "name": path.name, "bytes": path.stat().st_size, "sets": n_sets}


# --------------------------------------------------------------------------- module API (Kotlin)

_api: Api | None = None
_init_lock = threading.Lock()


def sim_backend(start_delay: float = 2.0, **sim_kwargs: Any) -> Any:
    """The simulator as the phone sees the MIRA: like Bluetooth, no ``software on/off`` and
    packet downloads (PROTOCOL §8.1)."""
    from .mira.simulator import SimBackend

    backend = SimBackend(start_delay=start_delay, bluetooth_mode=True, **sim_kwargs)
    backend.pc_control = False  # type: ignore[attr-defined]
    backend.packet_download = True  # type: ignore[attr-defined]
    return backend


def init(home: str, simulate: bool = False, transport: Any = None,
         start_delay: float = 2.0) -> None:
    """Create the worker and start it (first detection). Idempotent per process.

    ``home``: the app folder (``getExternalFilesDir(null)/SERS_App``); data, logs and
    presets.json live below it, as on the PC. ``transport``: the Kotlin Bluetooth transport
    (ignored when ``simulate``).
    """
    global _api
    with _init_lock:
        if _api is not None:
            return
        home_path = Path(home)
        log_path = setup_logging(home_path / "logs")
        if simulate:
            backend: Any = sim_backend(start_delay=start_delay)
            poll_s = SIM_RETRY_S
        else:
            from .mira.bt_backend import BluetoothBackend
            if transport is None:
                raise ValueError("a Bluetooth transport is required unless simulate=True")
            backend = BluetoothBackend(transport)
            poll_s = BT_RETRY_S
        worker = DeviceWorker(backend, home_path / "data", poll_s=poll_s,
                              presets_path=home_path / "presets.json")
        worker.params = Params(pause_s=PHONE_PAUSE_S)
        _api = Api(worker, exports_dir=home_path / "exports")
        log.info("android api ready (%s), log %s",
                 "simulator" if simulate else "bluetooth", log_path)
        worker.begin()


def _require() -> Api:
    if _api is None:
        raise RuntimeError("android_api.init() has not been called")
    return _api


def handle(method: str, path: str, body_json: str | None = None) -> tuple[int, str]:
    """One request from the page → ``(status, json_text)``."""
    if _api is None:
        return 503, dumps({"detail": "The app is still starting."})
    return _api.handle(method, path, body_json)


_subscriptions: dict[int, EventListener] = {}
_next_token = 0


def subscribe(listener: Any) -> int:
    """Register the Kotlin listener (a callable, or an object with ``onEvent(String)``).

    Returns a token for :func:`unsubscribe` (Java proxies are not reliably comparable).
    """
    global _next_token
    fn = getattr(listener, "onEvent", None) or listener
    api = _require()
    with _init_lock:
        _next_token += 1
        token = _next_token
        _subscriptions[token] = fn
    api.subscribe(fn)
    return token


def unsubscribe(token: int) -> None:
    """Remove a listener registered with :func:`subscribe` (e.g. the page was reloaded)."""
    with _init_lock:
        fn = _subscriptions.pop(int(token), None)
    if fn is not None and _api is not None:
        _api.unsubscribe(fn)


def shutdown(timeout: float = 130.0) -> None:
    """Cancel any set and close the link (no ``software off`` over Bluetooth)."""
    global _api
    with _init_lock:
        api, _api = _api, None
        _subscriptions.clear()
    if api is not None:
        api.worker.shutdown(timeout)
