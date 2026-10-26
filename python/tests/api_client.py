"""Test helpers: call ``android_api.Api.handle`` like the PC tests used FastAPI's TestClient."""
from __future__ import annotations

import json
import queue
import time
from pathlib import Path

from sers.android_api import Api, sim_backend
from sers.mira.simulator import FakeMiraSerial
from sers.worker import DeviceWorker


class Resp:
    def __init__(self, status: int, text: str) -> None:
        self.status_code = status
        self.text = text

    def json(self):
        return json.loads(self.text)


class Client:
    """``get`` / ``post`` with the same call shapes as ``fastapi.testclient.TestClient``."""

    def __init__(self, api: Api) -> None:
        self.api = api

    def get(self, path: str) -> Resp:
        return Resp(*self.api.handle("GET", path, None))

    def post(self, path: str, json: object = None) -> Resp:
        import json as _json

        body = None if json is None else _json.dumps(json)
        return Resp(*self.api.handle("POST", path, body))


class Events:
    """A registered listener (replaces the PC's WebSocket client)."""

    def __init__(self, api: Api) -> None:
        self.q: queue.Queue[str] = queue.Queue()
        api.subscribe(self.q.put)

    def receive_json(self, timeout: float = 5.0) -> dict:
        return json.loads(self.q.get(timeout=timeout))


class Rig:
    """Worker (simulator, as on the phone) + Api, started; ``close()`` shuts it down."""

    def __init__(self, tmp_path: Path, start_delay: float = 0.05, data_dir: Path | None = None,
                 **sim_kwargs) -> None:
        self.backend = sim_backend(start_delay=start_delay, **sim_kwargs)
        self.worker = DeviceWorker(self.backend, data_dir or tmp_path, poll_s=0.05,
                                   presets_path=tmp_path / "presets.json")
        self.api = Api(self.worker)
        self.client = Client(self.api)
        self.worker.begin()

    @property
    def sim(self) -> FakeMiraSerial:
        return self.backend.port

    def close(self) -> None:
        self.worker.shutdown(timeout=10)


def wait_for(client: Client, pred, timeout: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        s = client.get("/api/state").json()
        if pred(s):
            return s
        time.sleep(0.02)
    raise AssertionError(f"timed out; last state: {s['state']} {s['message']}")


def idle(s: dict) -> bool:
    return s["state"] == "idle"


def measure(client: Client, name: str = "s") -> dict:
    assert client.post("/api/start", json={"name": name}).status_code == 200
    s = wait_for(client, lambda s: idle(s) and s["current"]["status"] != "running")
    return s["current"]
