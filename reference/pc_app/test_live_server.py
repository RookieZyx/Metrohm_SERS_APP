"""End-to-end: a real uvicorn server on localhost and a real WebSocket client.

Catches problems the in-process TestClient cannot see (e.g. uvicorn lacking a
WebSocket library, which makes browsers fail to connect).
"""
from __future__ import annotations

import json
import socket
import threading
import time
import urllib.request
from pathlib import Path

import uvicorn
from websockets.sync.client import connect

from app.mira.simulator import SimBackend
from app.server import create_app
from app.worker import DeviceWorker


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_real_server_websocket_and_measurement(tmp_path: Path) -> None:
    worker = DeviceWorker(SimBackend(start_delay=0.05), tmp_path, poll_s=0.05)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(worker), host="127.0.0.1", port=port,
                                           log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.started

        with connect(f"ws://127.0.0.1:{port}/ws", open_timeout=5) as ws:
            snap = json.loads(ws.recv(timeout=5))
            assert snap["type"] == "snapshot"
            while snap["state"] != "idle":  # wait for the simulator to connect
                snap = json.loads(ws.recv(timeout=5))

            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/start", method="POST",
                data=json.dumps({"name": "live"}).encode(),
                headers={"Content-Type": "application/json", "X-SERS-Control": "1"})
            assert urllib.request.urlopen(req, timeout=5).status == 200

            spectra = 0
            while True:
                msg = json.loads(ws.recv(timeout=10))
                spectra += msg["type"] == "spectrum"
                if msg["type"] == "set_done":
                    break
            assert spectra == 3
            assert msg["current"]["status"] == "complete"
            assert (tmp_path / msg["current"]["folder"] / "meta.json").is_file()
    finally:
        server.should_exit = True
        thread.join(15)
    assert worker.software_off_sent
