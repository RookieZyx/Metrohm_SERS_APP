"""FakeMira: an in-memory serial backend that behaves like the MIRA DS (PROTOCOL.md §3–§5).

Implements the subset of ``serial.Serial`` used by :class:`sers.mira.protocol.MiraProtocol`.
Framing is reproduced exactly: CR-terminated commands, ``\\r\\n\\r\\n>`` prompt, sized
downloads with the ``y`` handshake and a trailing SHA1. Spectra are served from
``fixtures/test2_rep*.json`` in rotation, with metadata updated to the current settings.

Simulator-only choices (not verified on the device): ``start`` is refused with
``SYNTAX?`` unless ``software on`` was sent; the byte between SHA1 and prompt is ``\\n``.

:class:`SimBackend` adds plug / unplug / port-busy scenarios for the device worker.
"""
from __future__ import annotations

import copy
import hashlib
import json
import threading
import time
from datetime import datetime
from pathlib import Path

import serial

from .backend import PortBusy, PortGone
from .protocol import PROMPT

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures"
ID_REPLY = "Mira        SERIAL# 192600200802531   V8.0.118"


class FakeMiraSerial:
    """Fake serial port emulating the MIRA DS command interface.

    Args:
        start_delay: seconds ``start`` blocks before replying (real device ≈ 15 s).
        fixtures_dir: folder containing ``test2_rep*.json`` and ``mira_config.json``.
        timeout: read timeout in seconds, like ``serial.Serial.timeout``.
        interlock_blocked: if True, ``start`` replies ``SYNTAX?`` (fault injection).
        corrupt_sha1: if True, sized downloads send a wrong SHA1 (fault injection).
        broken_id: if True, ``id`` returns garbage (initialization failure).
        bluetooth_mode: the MIRA is in Bluetooth Mode: ``start`` works without
            ``software on`` (PROTOCOL §8, A3). Over USB it replies ``SYNTAX?``.
        packet_bad_sha: ``{packet index: n}`` — send that packet of a ``downloadpacket``
            with a wrong SHA1 the first ``n`` times (fault injection, PROTOCOL §8.1).
        packet_short: ``{packet index: n}`` — send that packet 10 bytes short ``n`` times.
    """

    def __init__(
        self,
        start_delay: float = 2.0,
        fixtures_dir: Path | str = FIXTURES_DIR,
        timeout: float = 0.1,
        interlock_blocked: bool = False,
        corrupt_sha1: bool = False,
        broken_id: bool = False,
        bluetooth_mode: bool = False,
        packet_bad_sha: dict[int, int] | None = None,
        packet_short: dict[int, int] | None = None,
    ) -> None:
        self.start_delay = start_delay
        self.timeout = timeout
        self.interlock_blocked = interlock_blocked
        self.corrupt_sha1 = corrupt_sha1
        self.broken_id = broken_id
        self.bluetooth_mode = bluetooth_mode
        self.packet_bad_sha = dict(packet_bad_sha or {})
        self.packet_short = dict(packet_short or {})
        self.is_open = True
        self.unplugged = False

        fixtures_dir = Path(fixtures_dir)
        self._spectra = [
            json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(fixtures_dir.glob("test2_rep*.json"))
        ]
        if not self._spectra:
            raise FileNotFoundError(f"no test2_rep*.json fixtures in {fixtures_dir}")
        self._config_payload = (fixtures_dir / "mira_config.json").read_bytes()

        # Device state
        self.software_mode = False
        self.laser_power = 3
        self.raster = True
        self.averages = 1
        self.int_time_auto = False
        self.int_time = 1.0
        self.scan_number = int(self._spectra[-1]["ScanNumber"])
        self.last_spectrum: dict | None = copy.deepcopy(self._spectra[-1])
        self.laser_fires = 0
        self.received: list[str] = []  # every command line received, for tests

        self._lock = threading.Lock()
        self._line = b""
        self._out = bytearray()  # bytes ready to be read
        self._pending: list[tuple[float, bytes]] = []  # (ready_at, data), time-ordered
        self._awaiting_y: bytes | None = None  # download body waiting for the handshake
        self._packet: dict | None = None  # packet download in progress (PROTOCOL §8.1)
        self.packet_handshakes: list[str] = []  # 'y' / 'r' / 'n' received in packet mode
        self.packets_sent: list[int] = []  # packet index of every packet sent (incl. resends)

    # ------------------------------------------------------------ serial.Serial API

    def unplug(self) -> None:
        """Simulate pulling the USB cable: every further port operation fails."""
        self.unplugged = True

    def _check_link(self) -> None:
        if self.unplugged:
            raise serial.SerialException("device disconnected (simulated USB unplug)")

    @property
    def in_waiting(self) -> int:
        self._check_link()
        with self._lock:
            self._release_pending()
            return len(self._out)

    def write(self, data: bytes) -> int:
        """Accept host bytes; each CR-terminated line is processed as one command."""
        self._check_link()
        with self._lock:
            for b in data:
                byte = bytes([b])
                if self._packet is not None:
                    self._packet_byte(byte)
                    continue
                if self._awaiting_y is not None:
                    # Device waits for 'y' and ignores anything else (PROTOCOL.md §3).
                    if byte == b"y":
                        self._queue(self._awaiting_y)
                        self._awaiting_y = None
                    continue
                if byte == b"\r":
                    line, self._line = self._line, b""
                    self._handle(line.decode("ascii", "replace"))
                else:
                    self._line += byte
        return len(data)

    def read(self, size: int = 1) -> bytes:
        """Return up to ``size`` bytes, waiting at most ``timeout`` seconds for the first."""
        deadline = time.monotonic() + (self.timeout or 0)
        while True:
            self._check_link()
            with self._lock:
                self._release_pending()
                if self._out:
                    chunk = bytes(self._out[:size])
                    del self._out[:size]
                    return chunk
                next_ready = self._pending[0][0] if self._pending else None
            now = time.monotonic()
            if now >= deadline:
                return b""
            wake = deadline if next_ready is None else min(deadline, next_ready)
            time.sleep(max(0.0, min(wake - now, 0.01)))

    def reset_input_buffer(self) -> None:
        """Discard bytes already available to read (pending delayed replies are kept)."""
        self._check_link()
        with self._lock:
            self._release_pending()
            self._out.clear()

    def close(self) -> None:
        self.is_open = False

    # ------------------------------------------------------------ internals

    def _release_pending(self) -> None:
        now = time.monotonic()
        while self._pending and self._pending[0][0] <= now:
            self._out += self._pending.pop(0)[1]

    def _queue(self, data: bytes, delay: float = 0.0) -> None:
        # Replies come out in order: a reply never overtakes an earlier delayed one.
        ready = time.monotonic() + delay
        if self._pending:
            ready = max(ready, self._pending[-1][0])
        self._pending.append((ready, data))

    def _reply(self, body: str = "", delay: float = 0.0) -> None:
        self._queue((f"\r\n{body}" if body else "").encode() + PROMPT, delay)

    def _start_download(self, payload: bytes) -> None:
        sha = hashlib.sha1(payload).hexdigest()
        if self.corrupt_sha1:
            sha = ("0" if sha[0] != "0" else "1") + sha[1:]
        self._reply(str(len(payload)))
        self._awaiting_y = payload + sha.encode("ascii") + b"\n" + PROMPT

    def _handle(self, cmd: str) -> None:
        self.received.append(cmd)
        parts = cmd.split()
        if cmd == "id":
            self._reply("???" if self.broken_id else ID_REPLY)
        elif cmd == "software on":
            self.software_mode = True
            self._reply()
        elif cmd == "software off":
            self.software_mode = False
            self._reply()
        elif len(parts) == 3 and parts[:2] == ["laserpwr", "config"] and parts[2] in ("1", "2", "3", "4", "5"):
            self.laser_power = int(parts[2])
            self._reply()
        elif len(parts) == 3 and parts[:2] == ["raster", "config"] and parts[2] in ("on", "off"):
            self.raster = parts[2] == "on"
            self._reply()
        elif len(parts) == 2 and parts[0] == "averages" and parts[1].isdigit():
            self.averages = int(parts[1])
            self._reply()
        elif len(parts) == 3 and parts[:2] == ["int_time", "auto"] and parts[2] in ("on", "off"):
            self.int_time_auto = parts[2] == "on"
            self._reply()
        elif len(parts) == 2 and parts[0] == "int_time" and _is_float(parts[1]):
            self.int_time = float(parts[1])
            self._reply()
        elif cmd == "start":
            if self.interlock_blocked or not (self.software_mode or self.bluetooth_mode):
                self._reply("SYNTAX?")
            else:
                self.laser_fires += 1
                self.last_spectrum = self._make_spectrum()
                self._reply("lastspectrum", delay=self.start_delay)
        elif cmd == "downloadsha1 lastspectrum":
            payload = json.dumps([self.last_spectrum], separators=(",", ":")).encode("utf-8")
            self._start_download(payload)
        elif cmd == "sync configuration get":
            self._start_download(self._config_payload)
        elif len(parts) == 3 and parts[0] == "downloadpacket" and parts[1].isdigit() \
                and parts[2] == "lastspectrum":
            payload = json.dumps([self.last_spectrum], separators=(",", ":")).encode("utf-8")
            self._reply(str(len(payload)))
            self._packet = {"payload": payload, "size": int(parts[1]), "pos": 0, "cur": None,
                            "index": 0}
        else:
            self._reply("SYNTAX?")

    # -- packet download (PROTOCOL §8.1) --------------------------------------------

    def _packet_byte(self, byte: bytes) -> None:
        """Host handshake in packet mode: 'y' next (or end), 'r' resend, 'n' abort."""
        pk = self._packet
        assert pk is not None
        if byte not in (b"y", b"r", b"n"):
            return  # ignored, like the 'y' wait of a sized download
        self.packet_handshakes.append(byte.decode())
        if byte == b"n":
            self._packet = None
            self._queue(PROMPT)
            return
        if byte == b"y" and pk["cur"] is not None:
            pk["pos"] += pk["cur"]
            pk["index"] += 1
        if byte == b"y" and pk["pos"] >= len(pk["payload"]) and pk["cur"] is not None:
            self._packet = None  # final 'y' after the last packet: the real MIRA sends nothing (§8.1)
            return
        data = pk["payload"][pk["pos"]:pk["pos"] + pk["size"]]
        pk["cur"] = len(data)
        self._send_packet(pk["index"], data)

    def _send_packet(self, index: int, data: bytes) -> None:
        self.packets_sent.append(index)
        sha = hashlib.sha1(data).hexdigest()
        if self.packet_bad_sha.get(index, 0) > 0:
            self.packet_bad_sha[index] -= 1
            sha = ("0" if sha[0] != "0" else "1") + sha[1:]
        if self.packet_short.get(index, 0) > 0:
            self.packet_short[index] -= 1
            data = data[:-10]
        self._queue(data + sha.encode("ascii") + b"\n")

    def _make_spectrum(self) -> dict:
        self.scan_number += 1
        base = self._spectra[(self.laser_fires - 1) % len(self._spectra)]
        spec = copy.deepcopy(base)
        # Signal is linear in integration time; device averages are averaged, not summed
        # (PROTOCOL.md §6), so they do not change the intensity.
        scale = self.int_time / float(base["IntTime"])
        spec["Intensities"] = [v * scale for v in base["Intensities"]]
        spec["ScanNumber"] = self.scan_number
        spec["Name"] = f"Scan {self.scan_number}"
        spec["IntTime"] = self.int_time
        spec["Averages"] = self.averages
        spec["AutoInt"] = self.int_time_auto
        spec["LaserPwrLevel"] = self.laser_power
        spec["AcquireDateTime"] = datetime.now().strftime("%m/%d/%Y  %H:%M:%S")
        return spec


def _is_float(s: str) -> bool:
    try:
        float(s)
    except ValueError:
        return False
    return True


class SimBackend:
    """Simulated USB link for the device worker: plug, unplug, port busy, broken device.

    All attributes may be changed at run time (tests, or the simulate-mode debug endpoints).
    """

    simulated = True
    PORT_NAME = "SIMULATOR"

    def __init__(self, start_delay: float = 2.0, plugged: bool = True, busy: bool = False,
                 broken_id: bool = False, **sim_kwargs) -> None:
        self.start_delay = start_delay
        self.plugged = plugged
        self.busy = busy
        self.broken_id = broken_id
        self.sim_kwargs = sim_kwargs
        self.ports: list[FakeMiraSerial] = []  # every port opened, newest last

    @property
    def port(self) -> FakeMiraSerial | None:
        return self.ports[-1] if self.ports else None

    def find(self) -> str | None:
        return self.PORT_NAME if self.plugged else None

    def open(self, name: str) -> FakeMiraSerial:
        if not self.plugged:
            raise PortGone("simulated device is unplugged")
        if self.busy:
            raise PortBusy("simulated: port held by another program")
        port = FakeMiraSerial(start_delay=self.start_delay, broken_id=self.broken_id,
                              **self.sim_kwargs)
        self.ports.append(port)
        return port

    def plug(self) -> None:
        self.plugged = True

    def unplug(self) -> None:
        self.plugged = False
        if self.port is not None:
            self.port.unplug()
