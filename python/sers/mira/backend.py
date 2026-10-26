"""Finding and opening the MIRA's serial port (real hardware or simulator).

A backend answers two questions for the device worker:
  ``find()``  — is a MIRA plugged in? (port name or None; sends nothing to the device)
  ``open()``  — open that port, raising :class:`PortBusy` if another program holds it.

Optional (Bluetooth, see ``bt_backend.py``):
  ``pc_control``      — False: never send ``software on`` / ``software off`` (default True).
  ``packet_download`` — True: download spectra in 500-byte packets (Bluetooth, PROTOCOL
                         §8.1) instead of ``downloadsha1`` (default False).
  ``scan_extra_s``    — extra seconds per scan for the time estimates (default 0).
  ``link_alive()``    — is the link opened last still up? Used instead of ``find()`` to
                         notice a lost device, because a bonded Bluetooth device is always
                         "found". Must not send anything to the device.
Both ``find()`` and ``open()`` may raise :class:`NotReachable` with a message for the user.
"""
from __future__ import annotations

import logging
import time
from typing import Protocol

from .protocol import BAUD, VID, SerialLike

log = logging.getLogger("mira.backend")


class PortBusy(Exception):
    """The port exists but cannot be opened (e.g. MIRA Cal DS has it open)."""


class PortGone(Exception):
    """The port disappeared (unplugged) before or while opening it."""


class NotReachable(Exception):
    """The device is known but could not be reached (e.g. MIRA not in Bluetooth Mode).

    The message is shown to the user; the worker keeps re-detecting.
    """


class Backend(Protocol):
    simulated: bool

    def find(self) -> str | None: ...

    def open(self, name: str) -> SerialLike: ...


def classify_open_error(exc: Exception) -> Exception:
    """Map a pyserial open failure to :class:`PortBusy` / :class:`PortGone` when recognisable."""
    text = str(exc)
    if "PermissionError" in text or "Access is denied" in text or "拒绝访问" in text:
        return PortBusy(text)
    if "FileNotFoundError" in text or "cannot find the file" in text or "找不到" in text:
        return PortGone(text)
    return exc


class SerialBackend:
    """The real USB virtual COM port (VID 0x08B0)."""

    simulated = False

    def find(self) -> str | None:
        """Return the COM port of the first USB device with the MIRA vendor ID, or None."""
        from serial.tools import list_ports

        for p in list_ports.comports():
            if p.vid == VID:
                return p.device
        return None

    def open(self, name: str) -> SerialLike:
        """Open ``name`` at 2 Mbaud (8N1). Raises PortBusy / PortGone when recognisable."""
        import serial

        try:
            port = serial.Serial(name, BAUD, timeout=0.1)
        except serial.SerialException as exc:
            raise classify_open_error(exc) from exc
        time.sleep(0.3)  # as in the verified reference scripts
        return port
