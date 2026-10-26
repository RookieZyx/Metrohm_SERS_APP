"""MiraDevice: connect, configure, acquire one spectrum, close (PROTOCOL.md §4.1 sequence)."""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import asdict, dataclass

import numpy as np

from .protocol import (
    BAUD,
    PACKET_SIZE,
    TIMEOUT_START,
    VID,
    MiraError,
    MiraProtocol,
    MiraTimeout,
    ProtocolError,
    SerialLike,
)

# Bluetooth spectrum download (PROTOCOL §8.1); whitelisted in protocol.py.
PACKET_SPECTRUM_COMMAND = f"downloadpacket {PACKET_SIZE} lastspectrum"

log = logging.getLogger("mira.device")

# Timing model from PROTOCOL.md §6: start ≈ 14.5 s + 1.65 s × int_time, plus ≈ 4.2 s per
# extra average (measured at int_time 1 s only).
START_OVERHEAD_S = 14.5
START_PER_INT_S = 1.65
START_PER_EXTRA_AVERAGE_S = 4.2
PAUSE_MAX_S = 10.0  # pause between the scans of a set (user adjusts the probe; laser off)


@dataclass(frozen=True)
class Params:
    """Acquisition parameters for one measurement set (UI ranges from CLAUDE.md)."""

    laser_power: int = 3
    int_time: float = 1.0
    averages: int = 1
    raster: bool = True
    pause_s: float = 0.0  # wait between scans (laser off); the next scan then fires automatically

    def validate(self) -> "Params":
        """Raise ``ValueError`` if any value is outside the allowed UI range; return self."""
        if not (isinstance(self.laser_power, int) and 1 <= self.laser_power <= 5):
            raise ValueError(f"laser power must be 1-5, got {self.laser_power!r}")
        if not 0.1 <= float(self.int_time) <= 10:
            raise ValueError(f"integration time must be 0.1-10 s, got {self.int_time!r}")
        if not (isinstance(self.averages, int) and 1 <= self.averages <= 10):
            raise ValueError(f"averages must be 1-10, got {self.averages!r}")
        if not isinstance(self.raster, bool):
            raise ValueError(f"raster must be true/false, got {self.raster!r}")
        if not 0 <= float(self.pause_s) <= PAUSE_MAX_S:
            raise ValueError(f"pause between scans must be 0-{PAUSE_MAX_S:g} s, got {self.pause_s!r}")
        return self

    def scan_estimate_s(self, extra_s: float = 0.0) -> float:
        """Estimated duration of one scan (start + download), in seconds.

        ``extra_s``: additional time per scan of the link (Bluetooth packet download, §8.1).
        """
        return (START_OVERHEAD_S + START_PER_INT_S * self.int_time
                + START_PER_EXTRA_AVERAGE_S * (self.averages - 1) + extra_s)

    def set_estimate_s(self, n_scans: int = 3, extra_s: float = 0.0) -> float:
        """Estimated set duration: ``n × (14.5 + 1.65 × int_time + 4.2 × (averages − 1) + extra)``
        plus ``(n − 1) × pause_s`` seconds."""
        return n_scans * self.scan_estimate_s(extra_s) + max(0, n_scans - 1) * float(self.pause_s)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Spectrum:
    """One acquired spectrum: the unmodified device payload plus parsed arrays."""

    raw: bytes  # exact bytes of the downloadsha1 payload (a JSON array with one object)
    data: dict  # element [0] of the payload
    x: np.ndarray  # Raman shift, cm⁻¹
    y: np.ndarray  # Intensities (processed spectrum), counts
    start_s: float  # duration of the `start` command
    download_s: float  # duration of the download

    @property
    def scan_number(self) -> int | None:
        return self.data.get("ScanNumber")


def parse_spectrum_payload(payload: bytes) -> tuple[dict, np.ndarray, np.ndarray]:
    """Parse a ``downloadsha1 lastspectrum`` payload into (spectrum dict, x, y)."""
    try:
        doc = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"spectrum payload is not valid JSON: {exc}") from exc
    spec = doc[0] if isinstance(doc, list) and doc else doc
    if not isinstance(spec, dict) or "Intensities" not in spec:
        raise ProtocolError("spectrum payload has no 'Intensities'")
    y = np.asarray(spec["Intensities"], dtype=float)
    count = int(spec.get("IntensitiesCount", len(y)))
    if count != len(y):
        raise ProtocolError(f"IntensitiesCount {count} != {len(y)} intensities")
    x = float(spec["FirstWavenumber"]) + np.arange(count) * float(spec["ResolutionFactor"])
    return spec, x, y


def find_port() -> str:
    """Return the COM port of the first USB device with the MIRA vendor ID (0x08B0)."""
    from serial.tools import list_ports

    for p in list_ports.comports():
        if p.vid == VID:
            return p.device
    raise MiraError("MIRA not found (no USB device with VID 08B0). Is it plugged in and on?")


class MiraDevice:
    """High-level MIRA driver. Must be used from a single thread.

    Args:
        simulate: use the in-memory simulator instead of a real serial port.
        start_delay: simulator only — seconds each ``start`` takes.
        port: an already-open serial-like object (overrides ``simulate``).
        port_name: name of ``port`` for display/logs (e.g. ``COM3``).
        pc_control: send ``software on`` after connecting (and ``software off`` on close).
            ``False`` over Bluetooth (PROTOCOL §8): neither command is ever sent.
        packet_download: download spectra with ``downloadpacket 500 lastspectrum``
            (Bluetooth, PROTOCOL §8.1) instead of ``downloadsha1 lastspectrum`` (USB).
    """

    def __init__(
        self,
        simulate: bool = False,
        start_delay: float = 2.0,
        port: SerialLike | None = None,
        port_name: str | None = None,
        pc_control: bool = True,
        packet_download: bool = False,
    ) -> None:
        self.simulate = simulate
        self.start_delay = start_delay
        self._port = port
        self._proto: MiraProtocol | None = None
        self.port_name: str | None = port_name
        self.pc_control = pc_control
        self.packet_download = packet_download
        self.serial_number: str | None = None
        self.firmware: str | None = None
        self.software_on = False
        self._start_in_flight = False

    @property
    def connected(self) -> bool:
        return self._proto is not None

    @property
    def proto(self) -> MiraProtocol:
        if self._proto is None:
            raise MiraError("device is not connected")
        return self._proto

    def connect(self) -> None:
        """Open the port, identify the device and send ``software on`` (once per session).

        Without ``pc_control`` (Bluetooth) only ``id`` and the config read are sent.
        """
        if self._port is None:
            if self.simulate:
                from .simulator import FakeMiraSerial

                self._port = FakeMiraSerial(start_delay=self.start_delay)
                self.port_name = "SIMULATOR"
            else:
                import serial

                self.port_name = find_port()
                self._port = serial.Serial(self.port_name, BAUD, timeout=0.1)
                time.sleep(0.3)
        else:
            self.port_name = self.port_name or "external"
        log.info("connecting on %s", self.port_name)
        self._proto = MiraProtocol(self._port)
        try:
            ident = self.proto.command("id")
            m = re.search(r"SERIAL#\s*(\S+)\s+V(\S+)", ident)
            if not m:
                raise ProtocolError(f"unexpected id reply: {ident!r}")
            self.serial_number, self.firmware = m.group(1), m.group(2)
            self._read_config()
            if self.pc_control:
                self.proto.command("software on")
                self.software_on = True
        except Exception:
            self.close()
            raise
        log.info("connected: serial %s, firmware %s", self.serial_number, self.firmware)

    def _read_config(self) -> None:
        cfg = json.loads(self.proto.sized_download("sync configuration get").decode("utf-8"))
        for item in cfg.get("SyncNames", []):
            if item.get("Name") == "SerialNumber" and item.get("Description"):
                self.serial_number = item["Description"]

    def configure(self, params: Params) -> None:
        """Send the acquisition settings. ``int_time auto off`` always precedes ``int_time``."""
        params.validate()
        p = self.proto
        p.command(f"laserpwr config {params.laser_power}")
        p.command(f"raster config {'on' if params.raster else 'off'}")
        p.command(f"averages {params.averages}")
        p.command("int_time auto off")
        p.command(f"int_time {float(params.int_time):g}")

    def acquire_one(self) -> Spectrum:
        """Fire the laser once (``start``) and download the spectrum. Never retries.

        Only call this as part of a measurement explicitly started by the user.
        """
        t0 = time.monotonic()
        self._start_in_flight = True
        try:
            reply = self.proto.command("start")
        except MiraTimeout:
            raise  # the device may still be acquiring; close() will wait for it
        except KeyboardInterrupt:
            raise  # flag stays set on purpose: the device is still acquiring (see close())
        except Exception:
            self._start_in_flight = False  # device answered, or the link is gone (unplugged)
            raise
        self._start_in_flight = False
        t1 = time.monotonic()
        if reply != "lastspectrum":
            raise MiraError(f"unexpected reply to start: {reply!r}")
        if self.packet_download:  # Bluetooth: large sized downloads stall (PROTOCOL §8.1)
            payload = self.proto.packet_download(PACKET_SPECTRUM_COMMAND)
        else:
            payload = self.proto.sized_download("downloadsha1 lastspectrum")
        t2 = time.monotonic()
        data, x, y = parse_spectrum_payload(payload)
        return Spectrum(raw=payload, data=data, x=x, y=y, start_s=t1 - t0, download_s=t2 - t1)

    def close(self, software_off: bool = True) -> None:
        """Send ``software off`` (if ``software on`` was sent) and close the port. Idempotent.

        ``software_off=False`` only closes the port (used to reconnect without forcing
        a PIN login on the MIRA).
        """
        try:
            if self._proto is not None and self.software_on and software_off:
                if self._start_in_flight:
                    # A start was interrupted mid-wait; let it finish so the next
                    # reply we read really belongs to `software off`.
                    log.warning("waiting for running start to finish before software off")
                    try:
                        self._proto.wait_for_prompt(TIMEOUT_START)
                    except Exception as exc:
                        log.error("start did not finish: %s", exc)
                    self._start_in_flight = False
                try:
                    self._proto.command("software off")
                    self.software_on = False
                except Exception as exc:  # still close the port
                    log.error("software off failed: %s", exc)
        finally:
            if self._port is not None:
                try:
                    self._port.close()
                except Exception as exc:
                    log.error("closing port failed: %s", exc)
            self._port = None
            self._proto = None
