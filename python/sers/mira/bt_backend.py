"""The MIRA over classic Bluetooth (SPP/RFCOMM), PROTOCOL.md §8.

The socket itself lives in Kotlin (``BluetoothTransport``): a reader thread fills a buffer
so ``available()`` and timed reads work. This module wraps it as a :class:`Backend` for the
device worker and as a pyserial-like port (:class:`SerialLike`) for :class:`MiraProtocol`.

Differences from USB:
  - ``pc_control = False``: ``software on`` / ``software off`` are never sent over Bluetooth.
  - ``packet_download = True``: spectra come with ``downloadpacket 500 lastspectrum`` (§8.1).
  - a lost device is noticed with ``link_alive()`` (a bonded device is always "found").
  - "known but unreachable" (MIRA not in Bluetooth Mode, out of range) raises
    :class:`NotReachable` with the steps for the user; the worker keeps retrying.
"""
from __future__ import annotations

import logging
from typing import Protocol

from .backend import NotReachable

log = logging.getLogger("mira.bt")

READ_TIMEOUT_S = 0.1  # same as the pyserial port (``timeout=0.1``)

BLUETOOTH_MODE_STEPS = (
    "On the MIRA: log in → System Settings → Transfer Data → Enable Bluetooth "
    "(the screen shows 'Bluetooth Mode'). Keep the phone within 10 m."
)

# Transport.problem() codes → message shown in the device status line.
PROBLEMS = {
    "no_adapter": "This phone has no Bluetooth.",
    "off": "Bluetooth is off. Turn it on in Android settings.",
    "no_permission": "Bluetooth permission missing. Allow 'Nearby devices' for this app.",
    "not_paired": ("No paired MIRA. Pair 'MIRA DS …' once in Android Settings → Bluetooth "
                   "(PIN 1234)."),
    "several": "Several MIRAs are paired. Choose one on the Device tab.",
}


class LinkLost(OSError):
    """The Bluetooth socket was closed or dropped (like ``serial.SerialException`` on unplug)."""


class BtTransport(Protocol):
    """The Kotlin side (``BluetoothTransport``); a fake in the tests.

    No method raises: failures are reported through return values so nothing has to cross
    the Java/Python boundary as an exception.
    """

    def find_mira(self) -> str | None:
        """Name of the chosen bonded MIRA, or None (then ``problem()`` says why)."""

    def problem(self) -> str | None:
        """Why ``find_mira()`` returned None: a key of :data:`PROBLEMS`."""

    def connect(self, name: str) -> str | None:
        """Open the RFCOMM socket to ``name``. None on success, else the error text."""

    def is_connected(self) -> bool: ...

    def available(self) -> int:
        """Bytes waiting in the receive buffer."""

    def read(self, max_bytes: int, timeout_ms: int) -> bytes | None:
        """Up to ``max_bytes``, waiting at most ``timeout_ms`` for the first byte.

        ``b""`` on timeout; None if the link is lost.
        """

    def write(self, data: bytes) -> bool:
        """Send ``data``; False if the link is lost."""

    def close(self) -> None: ...


class BtSerial:
    """:class:`SerialLike` over a :class:`BtTransport` (pyserial semantics, timeout 0.1 s)."""

    def __init__(self, transport: BtTransport, timeout: float = READ_TIMEOUT_S) -> None:
        self._t = transport
        self.timeout = timeout
        self.is_open = True

    def _check(self) -> None:
        if not self.is_open or not self._t.is_connected():
            raise LinkLost("Bluetooth link lost")

    @property
    def in_waiting(self) -> int:
        self._check()
        return int(self._t.available())

    def read(self, size: int = 1) -> bytes:
        self._check()
        data = self._t.read(size, int(self.timeout * 1000))
        if data is None:
            raise LinkLost("Bluetooth link lost")
        return bytes(data)

    def write(self, data: bytes) -> int:
        self._check()
        if not self._t.write(bytes(data)):
            raise LinkLost("Bluetooth link lost")
        return len(data)

    def reset_input_buffer(self) -> None:
        self._check()
        n = int(self._t.available())
        if n:
            self._t.read(n, 0)

    def close(self) -> None:
        if self.is_open:
            self.is_open = False
            self._t.close()


class BluetoothBackend:
    """:class:`Backend` for the bonded MIRA over Bluetooth."""

    simulated = False
    pc_control = False  # PROTOCOL §8: never `software on` / `software off` over Bluetooth
    packet_download = True  # PROTOCOL §8.1: `downloadsha1` stalls after ~4.5 kB over Bluetooth
    scan_extra_s = 15.5     # per scan: ~118 packets × ~130 ms + 0.3 s end wait (measured, §8.1)

    def __init__(self, transport: BtTransport) -> None:
        self.transport = transport
        self._port: BtSerial | None = None

    def find(self) -> str | None:
        """The bonded MIRA's name. Raises :class:`NotReachable` if Bluetooth can't be used."""
        name = self.transport.find_mira()
        if name:
            return str(name)
        problem = self.transport.problem()
        raise NotReachable(PROBLEMS.get(str(problem), f"Bluetooth problem: {problem}"))

    def open(self, name: str) -> BtSerial:
        """Connect the socket. Raises :class:`NotReachable` with the Bluetooth Mode steps."""
        if self._port is not None:
            self._port.close()
            self._port = None
        error = self.transport.connect(name)
        if error is not None:
            log.info("connect to %s failed: %s", name, error)
            raise NotReachable(f"Cannot connect to {name}. {BLUETOOTH_MODE_STEPS}")
        log.info("connected to %s", name)
        self._port = BtSerial(self.transport)
        return self._port

    def link_alive(self) -> bool:
        """True while the socket opened last is up (sends nothing to the device)."""
        return self._port is not None and self._port.is_open and bool(
            self.transport.is_connected())
