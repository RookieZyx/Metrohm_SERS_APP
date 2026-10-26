"""FastAPI app: REST endpoints, WebSocket push and the static page.

Handlers never touch the serial port: device work goes through :class:`DeviceWorker`.
"""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlparse

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import numpy as np

from . import analysis, presets, storage, unmixing
from .mira.device import Params
from .netinfo import lan_ipv4
from .worker import Busy, DeviceWorker

log = logging.getLogger("mira.server")

STATIC_DIR = Path(__file__).resolve().parent / "static"

# Control (anything that changes state or fires the laser) is allowed only from the PC.
LOCAL_HOSTS = frozenset({"127.0.0.1", "::1", "::ffff:127.0.0.1"})
LOCAL_ORIGIN_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
# A custom header can't be sent cross-site without a CORS preflight, which this server
# never approves - so a web page from another site open on the PC can't start a scan.
CONTROL_HEADER = "X-SERS-Control"


def is_local(host: str | None) -> bool:
    """True if the client address is this PC's loopback interface."""
    return host in LOCAL_HOSTS


def control_refusal(client_host: str | None, headers) -> str | None:
    """Return why a control request must be refused, or None if it is allowed."""
    if not is_local(client_host):
        return "View only: control is available only on the PC running the app."
    if headers.get(CONTROL_HEADER) != "1":
        return f"Control requests need the {CONTROL_HEADER} header."
    origin = headers.get("origin")
    if origin and urlparse(origin).hostname not in LOCAL_ORIGIN_HOSTS:
        return "Cross-site control request refused."
    return None


def require_control(request: Request) -> None:
    """FastAPI dependency: 403 unless the request may control the instrument."""
    reason = control_refusal(request.client.host if request.client else None,
                             request.headers)
    if reason:
        log.warning("refused %s %s from %s: %s", request.method, request.url.path,
                    request.client.host if request.client else "?", reason)
        raise HTTPException(status_code=403, detail=reason)


class ParamsIn(BaseModel):
    laser_power: int = Field(3, ge=1, le=5)
    int_time: float = Field(1.0, ge=0.1, le=10)
    averages: int = Field(1, ge=1, le=10)
    raster: bool = True

    def to_params(self) -> Params:
        return Params(self.laser_power, float(self.int_time), self.averages, self.raster)


class StartIn(BaseModel):
    name: str = "sample"
    params: ParamsIn | None = None


class RenameIn(BaseModel):
    name: str


class WindowIn(BaseModel):
    label: str
    lo: float
    hi: float


class PresetIn(BaseModel):
    name: str
    windows: list[WindowIn]
    old_name: str | None = None  # set when editing (allows renaming)

    def to_preset(self) -> analysis.Preset:
        return analysis.Preset(self.name.strip(), tuple(
            analysis.Window(w.label.strip(), float(w.lo), float(w.hi)) for w in self.windows)
        ).validate()


class ScreeningIn(BaseModel):
    letters: list[str] = Field(default_factory=list)  # library substances; [] = screening off


class PresetChoiceIn(BaseModel):
    name: str | None = None  # None = no peak analysis


class AnalyseIn(BaseModel):
    preset: str | None = None  # None = remove the analysis


class BaselineIn(BaseModel):
    spectra: list[list[float]] = Field(..., max_length=10)


class Hub:
    """Fans worker events out to WebSocket clients, preserving order per client.

    Each client is registered with the event loop it runs on, and messages are
    delivered on that loop (thread-safe; called from the worker thread).
    """

    def __init__(self) -> None:
        self.clients: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[str]]] = set()

    def publish(self, msg: dict) -> None:
        """Called from any thread. Serialises immediately, delivers on each client's loop."""
        if not self.clients:
            return
        text = json.dumps(msg)
        for loop, q in list(self.clients):
            try:
                loop.call_soon_threadsafe(q.put_nowait, text)
            except RuntimeError:  # that client's loop is closed
                self.clients.discard((loop, q))


def create_app(worker: DeviceWorker, phone_port: int | None = None) -> FastAPI:
    """Build the FastAPI app around a (not yet started) worker.

    ``phone_port``: if set, PC clients get ``phone_url`` (``http://<LAN IPv4>:<port>``)
    in the state, so the window can show the address for the phone.
    """
    hub = Hub()
    worker.add_listener(hub.publish)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        worker.begin()
        yield
        if worker.state == "measuring":
            print("Finishing the current scan before disconnecting ...", flush=True)
        await asyncio.to_thread(worker.shutdown)

    app = FastAPI(title="SERS App", lifespan=lifespan)
    app.state.worker = worker
    app.state.hub = hub

    def client_extras(host: str | None) -> dict:
        local = is_local(host)
        extras: dict = {"can_control": local}
        if local and phone_port:
            ip = lan_ipv4()
            extras["phone_url"] = f"http://{ip}:{phone_port}" if ip else None
        return extras

    def refuse(exc: Exception, status: int = 409) -> HTTPException:
        return HTTPException(status_code=status, detail=str(exc))

    # ------------------------------------------------------------ read-only

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/api/state")
    def get_state(request: Request) -> dict:
        return {**worker.snapshot(),
                **client_extras(request.client.host if request.client else None)}

    @app.get("/api/history")
    def get_history() -> list[dict]:
        return storage.list_sets(worker.data_dir)

    @app.get("/api/sets/{folder}")
    def get_set(folder: str) -> dict:
        try:
            return storage.load_set(folder, worker.data_dir)
        except (ValueError, FileNotFoundError) as exc:
            raise refuse(exc, 404) from exc

    @app.get("/api/presets")
    def get_presets() -> dict:
        return {"presets": [p.to_dict() for p in presets.load_presets(worker.presets_path)],
                "active": worker.preset_name}

    @app.get("/api/library")
    def get_library() -> dict:
        """The embedded standards library (names, letters, peaks, provenance; no shapes)."""
        return {**unmixing.library_info(), "screening": worker.screening}

    @app.get("/api/sets/{folder}/suggest")
    def get_suggest(folder: str) -> dict:
        """Suggested peak windows for a saved set (mean spectrum, or rep 1 if only one)."""
        try:
            path = storage._check_folder(folder, worker.data_dir)
            x, reps = storage.read_reps(path)
        except (ValueError, FileNotFoundError) as exc:
            raise refuse(exc, 404) from exc
        y = np.mean(reps, axis=0) if len(reps) >= 2 else reps[0]
        return {"windows": [w.to_dict() for w in analysis.suggest_peaks(x, y)],
                "source": "mean" if len(reps) >= 2 else "rep1"}

    @app.post("/api/baseline")
    def post_baseline(body: BaselineIn) -> dict:
        """ALS baselines for display only (read-only computation, allowed for viewers)."""
        out = []
        for y in body.spectra:
            if not 10 <= len(y) <= 5000:
                raise HTTPException(status_code=422, detail="each spectrum needs 10-5000 points")
            out.append(analysis.als_baseline(np.asarray(y, dtype=float)).tolist())
        return {"baselines": out, "lam": analysis.ALS_LAM, "p": analysis.ALS_P}

    # ------------------------------------------------------------ control (PC only)

    control = [Depends(require_control)]

    @app.post("/api/params", dependencies=control)
    def post_params(body: ParamsIn) -> dict:
        try:
            worker.set_params(body.to_params())
        except Busy as exc:
            raise refuse(exc) from exc
        return worker.snapshot()

    @app.post("/api/start", dependencies=control)
    def post_start(body: StartIn) -> dict:
        try:
            worker.start(storage.sanitize_name(body.name),
                         body.params.to_params() if body.params else None)
        except Busy as exc:
            raise refuse(exc) from exc
        return worker.snapshot()

    @app.post("/api/cancel", dependencies=control)
    def post_cancel() -> dict:
        try:
            worker.cancel()
        except Busy as exc:
            raise refuse(exc) from exc
        return worker.snapshot()

    @app.post("/api/detect", dependencies=control)
    def post_detect() -> dict:
        try:
            worker.detect_again()
        except Busy as exc:
            raise refuse(exc) from exc
        return worker.snapshot()

    if worker.backend.simulated:
        # Simulate-mode only: drive the fake USB link to try the detection states.
        sim = worker.backend

        @app.post("/api/sim/{action}", dependencies=control)
        def post_sim(action: str) -> dict:
            if action == "plug":
                sim.plug()
            elif action == "unplug":
                sim.unplug()
            elif action in ("busy", "free"):
                sim.busy = action == "busy"
            else:
                raise HTTPException(status_code=404, detail=f"unknown action {action!r}")
            return {"plugged": sim.plugged, "busy": sim.busy}

    @app.post("/api/preset", dependencies=control)
    def post_preset_choice(body: PresetChoiceIn) -> dict:
        try:
            worker.set_preset(body.name)
        except KeyError as exc:
            raise refuse(exc, 404) from exc
        except Busy as exc:
            raise refuse(exc) from exc
        return {"active": worker.preset_name}

    @app.post("/api/presets", dependencies=control)
    def post_presets(body: PresetIn) -> dict:
        """Create a preset, or replace/rename the one called ``old_name``."""
        try:
            preset = body.to_preset()
            presets.upsert_preset(preset, worker.presets_path, old_name=body.old_name)
        except KeyError as exc:
            raise refuse(exc, 404) from exc
        except ValueError as exc:
            raise refuse(exc, 400) from exc
        old = (body.old_name or "").strip().lower()
        if worker.preset_name and old and worker.preset_name.lower() == old:
            try:
                worker.set_preset(preset.name)  # follow a rename of the active preset
            except Busy:
                pass
        hub.publish({"type": "presets_changed"})
        return get_presets()

    @app.post("/api/presets/{name}/delete", dependencies=control)
    def post_preset_delete(name: str) -> dict:
        try:
            presets.delete_preset(name, worker.presets_path)
        except KeyError as exc:
            raise refuse(exc, 404) from exc
        if worker.preset_name and worker.preset_name.lower() == name.strip().lower():
            try:
                worker.set_preset(None)
            except Busy:
                pass
        hub.publish({"type": "presets_changed"})
        return get_presets()

    @app.post("/api/screening", dependencies=control)
    def post_screening(body: ScreeningIn) -> dict:
        """Choose the library substances screened in the next sets ([] = off)."""
        try:
            worker.set_screening(body.letters)
        except ValueError as exc:
            raise refuse(exc, 400) from exc
        except Busy as exc:
            raise refuse(exc) from exc
        return {"screening": worker.screening}

    @app.post("/api/sets/{folder}/unmix", dependencies=control)
    def post_unmix(folder: str, body: ScreeningIn) -> dict:
        """Re-screen a saved set with the given substances ([] removes the result)."""
        try:
            worker.check_letters(body.letters)
            result = storage.unmix_saved_set(folder, body.letters, worker.data_dir)
        except FileNotFoundError as exc:
            raise refuse(exc, 404) from exc
        except ValueError as exc:
            raise refuse(exc, 400) from exc
        worker.note_unmixing(folder, result)
        hub.publish({"type": "unmixing_changed", "folder": folder, "unmixing": result})
        return {"folder": folder, "unmixing": result}

    @app.post("/api/sets/{folder}/analyse", dependencies=control)
    def post_analyse(folder: str, body: AnalyseIn) -> dict:
        """Re-analyse a saved set with another preset (or remove its analysis)."""
        try:
            preset = presets.get_preset(body.preset, worker.presets_path) if body.preset else None
            result = storage.analyse_saved_set(folder, preset, worker.data_dir)
        except KeyError as exc:
            raise refuse(exc, 404) from exc
        except FileNotFoundError as exc:
            raise refuse(exc, 404) from exc
        except ValueError as exc:
            raise refuse(exc, 400) from exc
        worker.note_analysis(folder, result)
        hub.publish({"type": "analysis_changed", "folder": folder, "analysis": result})
        return {"folder": folder, "analysis": result}

    @app.post("/api/sets/{folder}/rename", dependencies=control)
    def post_rename(folder: str, body: RenameIn) -> dict:
        try:
            new_folder = storage.rename_set(folder, body.name, worker.data_dir)
        except FileNotFoundError as exc:
            raise refuse(exc, 404) from exc
        except FileExistsError as exc:
            raise refuse(exc, 409) from exc
        except (ValueError, OSError) as exc:
            raise refuse(exc, 400) from exc
        new_name = storage.sanitize_name(body.name)
        worker.note_renamed(folder, new_folder, new_name)
        hub.publish({"type": "history_changed", "renamed": {"from": folder, "to": new_folder}})
        return {"folder": new_folder, "name": new_name}

    # ------------------------------------------------------------ push

    @app.websocket("/ws")
    async def ws(websocket: WebSocket) -> None:
        await websocket.accept()
        q: asyncio.Queue[str] = asyncio.Queue()
        client = (asyncio.get_running_loop(), q)
        hub.clients.add(client)
        extras = client_extras(websocket.client.host if websocket.client else None)
        q.put_nowait(json.dumps({"type": "snapshot", **worker.snapshot(), **extras}))

        async def sender() -> None:
            try:
                while True:
                    await websocket.send_text(await q.get())
            except Exception:  # client went away
                pass

        task = asyncio.create_task(sender())
        try:
            while True:
                await websocket.receive_text()  # read-only push: incoming text is ignored
        except WebSocketDisconnect:
            pass
        finally:
            hub.clients.discard(client)
            task.cancel()

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
