"""MIRA DS serial protocol: framing, sized downloads, SHA1 check and command whitelist.

See ``docs/PROTOCOL.md`` (§3 framing, §4.1 whitelist). Every byte sent to the
device goes through :class:`MiraProtocol`, which refuses any command that is not
on the whitelist. The port object can be a ``serial.Serial`` or the simulator's
``FakeMiraSerial`` — anything with ``write``, ``read``, ``in_waiting`` and
``reset_input_buffer``.
"""
from __future__ import annotations

import hashlib
import logging
import re
import time
from typing import Protocol

log = logging.getLogger("mira.protocol")

VID = 0x08B0
BAUD = 2_000_000
PROMPT = b"\r\n\r\n>"
SHA1_HEX_LEN = 40
# After the payload: 40-char SHA1 + 1 unknown byte + 5-byte prompt (PROTOCOL.md §3).
DOWNLOAD_TRAILER_LEN = SHA1_HEX_LEN + 1 + len(PROMPT)

TIMEOUT_SIMPLE = 15.0
TIMEOUT_SOFTWARE = 30.0
TIMEOUT_START = 120.0
TIMEOUT_DOWNLOAD = 30.0

# Packet download over Bluetooth (PROTOCOL.md §8.1, from the official BluetoothNorthForkDeviceBridge).
PACKET_SIZE = 500                       # ReceivePacketSize of the official software
PACKET_TRAILER_LEN = SHA1_HEX_LEN + 1   # each packet: <data><40-char hex SHA1 of the data><1 byte>
PACKET_TIMEOUT = 10.0                   # per packet
PACKET_TOTAL_TIMEOUT = 120.0            # whole transfer
PACKET_MAX_RETRIES = 10                 # then the host sends 'n' (abort)
PACKET_WRONG_LENGTH_PENALTY = 5         # a packet of the wrong length counts 5 retries (official)
PACKET_END_TIMEOUT = 0.3                # after the final 'y' (the MIRA sends nothing there, §8.1)

INT_TIME_MIN = 0.01
INT_TIME_MAX = 100.0
AVERAGES_MAX = 10


# --------------------------------------------------------------------------- errors

class MiraError(Exception):
    """Base class for all device/protocol errors."""


class CommandNotAllowed(MiraError):
    """Raised before sending anything when a command is not on the §4.1 whitelist."""


class MiraTimeout(MiraError):
    """The device did not finish replying within the timeout."""


class MiraSyntaxError(MiraError):
    """The device answered ``SYNTAX?`` (unknown command, or interlock blocked ``start``)."""


class ProtocolError(MiraError):
    """The reply did not have the expected shape."""


class ChecksumError(MiraError):
    """SHA1 of a sized download did not match the checksum sent by the device."""


# --------------------------------------------------------------------------- whitelist

_NUMBER = r"\d+(?:\.\d+)?|\.\d+"

# Each entry is matched with re.fullmatch against the exact command text.
_SIMPLE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p)
    for p in (
        r"id",
        r"software (?:on|off)",
        r"laserpwr config [1-5]",
        r"raster config (?:on|off)",
        r"averages [1-9]\d*",
        r"int_time auto (?:on|off)",
        rf"int_time (?P<int_time>{_NUMBER})",
        r"start",
    )
)
SIZED_COMMANDS: frozenset[str] = frozenset({"sync configuration get", "downloadsha1 lastspectrum"})
# Read-only, no laser. Over Bluetooth instead of `downloadsha1 lastspectrum` (§8.1).
PACKET_COMMANDS: frozenset[str] = frozenset({f"downloadpacket {PACKET_SIZE} lastspectrum"})


def validate_command(cmd: str) -> None:
    """Raise :class:`CommandNotAllowed` unless ``cmd`` is exactly a §4.1 command.

    Numeric arguments are range-checked: laser power 1–5, averages 1–10,
    integration time 0.01–100 s.
    """
    if not isinstance(cmd, str):
        raise CommandNotAllowed(f"command must be str, got {type(cmd).__name__}")
    if cmd in SIZED_COMMANDS or cmd in PACKET_COMMANDS:
        return
    for pat in _SIMPLE_PATTERNS:
        m = pat.fullmatch(cmd)
        if not m:
            continue
        if cmd.startswith("averages ") and not 1 <= int(cmd.split()[1]) <= AVERAGES_MAX:
            raise CommandNotAllowed(f"averages out of range 1-{AVERAGES_MAX}: {cmd!r}")
        if m.groupdict().get("int_time") is not None:
            value = float(m.group("int_time"))
            if not INT_TIME_MIN <= value <= INT_TIME_MAX:
                raise CommandNotAllowed(
                    f"int_time out of range {INT_TIME_MIN}-{INT_TIME_MAX} s: {cmd!r}"
                )
        return
    raise CommandNotAllowed(f"command not on whitelist: {cmd!r}")


def default_timeout(cmd: str) -> float:
    """Timeout in seconds for a command, per CLAUDE.md device rules."""
    if cmd == "start":
        return TIMEOUT_START
    if cmd.startswith("software "):
        return TIMEOUT_SOFTWARE
    if cmd in SIZED_COMMANDS or cmd in PACKET_COMMANDS:
        return TIMEOUT_DOWNLOAD
    return TIMEOUT_SIMPLE


# --------------------------------------------------------------------------- parsing

def parse_reply(raw: bytes) -> str:
    """Return the reply body: everything before the trailing prompt, stripped."""
    if not raw.endswith(PROMPT):
        raise ProtocolError(f"reply does not end with prompt: {raw[-40:]!r}")
    return raw[: -len(PROMPT)].decode("utf-8", "replace").strip()


def parse_size(body: str) -> int:
    """Parse the payload size announced at the start of a sized download."""
    if not re.fullmatch(r"\d+", body):
        raise ProtocolError(f"expected payload size, got {body!r}")
    return int(body)


def split_download(data: bytes, size: int) -> tuple[bytes, str]:
    """Split the ``size + 46`` bytes after the ``y`` handshake into (payload, sha1 hex)."""
    expected = size + DOWNLOAD_TRAILER_LEN
    if len(data) != expected:
        raise ProtocolError(f"download length {len(data)} != expected {expected}")
    if not data.endswith(PROMPT):
        raise ProtocolError(f"download does not end with prompt: {data[-10:]!r}")
    payload = data[:size]
    sha = data[size : size + SHA1_HEX_LEN].decode("ascii", "replace")
    return payload, sha


def verify_sha1(payload: bytes, sha_hex: str) -> None:
    """Raise :class:`ChecksumError` if ``sha1(payload)`` differs from ``sha_hex``."""
    actual = hashlib.sha1(payload).hexdigest()
    if actual != sha_hex.lower():
        raise ChecksumError(f"SHA1 mismatch: computed {actual}, device sent {sha_hex!r}")


# --------------------------------------------------------------------------- transport

class SerialLike(Protocol):
    """Subset of ``serial.Serial`` used by :class:`MiraProtocol`."""

    @property
    def in_waiting(self) -> int: ...

    def write(self, data: bytes) -> int | None: ...

    def read(self, size: int = 1) -> bytes: ...

    def reset_input_buffer(self) -> None: ...


class MiraProtocol:
    """Whitelisted command/reply exchange over an open serial port.

    Not thread-safe: exactly one thread (the device worker) should own an instance.
    """

    def __init__(self, port: SerialLike) -> None:
        self.port = port

    # -- low level ------------------------------------------------------------

    def _send(self, cmd: str) -> None:
        validate_command(cmd)
        self.port.reset_input_buffer()
        self.port.write((cmd + "\r").encode("ascii"))

    def _read_until_prompt(self, timeout: float, what: str) -> bytes:
        buf = b""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            chunk = self.port.read(self.port.in_waiting or 1)
            if chunk:
                buf += chunk
                if buf.endswith(PROMPT):
                    return buf
        raise MiraTimeout(f"no prompt after {timeout:.0f} s for {what!r} (got {buf[-60:]!r})")

    def _read_exact(self, n: int, timeout: float, what: str) -> bytes:
        buf = b""
        deadline = time.monotonic() + timeout
        while len(buf) < n and time.monotonic() < deadline:
            buf += self.port.read(n - len(buf))
        if len(buf) < n:
            raise MiraTimeout(f"received {len(buf)}/{n} bytes after {timeout:.0f} s for {what!r}")
        return buf

    # -- public ---------------------------------------------------------------

    def command(self, cmd: str, timeout: float | None = None) -> str:
        """Send a whitelisted simple command and return the reply body.

        Raises :class:`MiraSyntaxError` if the device answers ``SYNTAX?``.
        """
        if cmd in SIZED_COMMANDS or cmd in PACKET_COMMANDS:
            raise ProtocolError(f"{cmd!r} is a download; use sized_download() / packet_download()")
        timeout = default_timeout(cmd) if timeout is None else timeout
        t0 = time.monotonic()
        log.info("> %s", cmd)
        self._send(cmd)
        body = parse_reply(self._read_until_prompt(timeout, cmd))
        log.info("< %r (%.2f s)", body, time.monotonic() - t0)
        if body == "SYNTAX?":
            raise MiraSyntaxError(f"device replied SYNTAX? to {cmd!r}")
        return body

    def wait_for_prompt(self, timeout: float) -> str:
        """Read (without sending anything) until the next prompt and return its body.

        Used to collect the reply of a command whose wait was interrupted, e.g. a
        ``start`` still running when the program is asked to quit.
        """
        body = parse_reply(self._read_until_prompt(timeout, "<pending reply>"))
        log.info("< (late) %r", body)
        return body

    def sized_download(self, cmd: str, timeout: float | None = None) -> bytes:
        """Run a sized download (size → ``y`` handshake → payload + SHA1) and return the payload.

        The SHA1 is always verified; a mismatch raises :class:`ChecksumError`.
        ``timeout`` applies separately to the size reply and to the data transfer.
        """
        if cmd not in SIZED_COMMANDS:
            raise ProtocolError(f"{cmd!r} is not a sized-download command")
        timeout = default_timeout(cmd) if timeout is None else timeout
        t0 = time.monotonic()
        log.info("> %s", cmd)
        self._send(cmd)
        body = parse_reply(self._read_until_prompt(timeout, cmd))
        if body == "SYNTAX?":
            log.info("< 'SYNTAX?'")
            raise MiraSyntaxError(f"device replied SYNTAX? to {cmd!r}")
        size = parse_size(body)
        log.info("< size %d, sending 'y'", size)
        self.port.write(b"y")  # handshake byte, no CR
        data = self._read_exact(size + DOWNLOAD_TRAILER_LEN, timeout, cmd)
        payload, sha = split_download(data, size)
        verify_sha1(payload, sha)
        log.info("< %d bytes, SHA1 ok (%.2f s)", size, time.monotonic() - t0)
        return payload

    def _read_upto(self, n: int, timeout: float) -> bytes:
        """Up to ``n`` bytes, stopping early only when ``timeout`` runs out."""
        buf = b""
        deadline = time.monotonic() + timeout
        while len(buf) < n and time.monotonic() < deadline:
            buf += self.port.read(n - len(buf))
        return buf

    def packet_download(self, cmd: str, timeout: float | None = None,
                        packet_timeout: float = PACKET_TIMEOUT,
                        total_timeout: float = PACKET_TOTAL_TIMEOUT) -> bytes:
        """Packet download over Bluetooth (PROTOCOL.md §8.1); returns the same payload as
        ``downloadsha1``.

        After the size reply the host asks for each packet with ``y`` (next) or ``r`` (resend
        the same packet). Each packet is ``<data><40-char hex SHA1 of data><1 byte>`` and is
        checked on its own. More than :data:`PACKET_MAX_RETRIES` retries → ``n`` (abort) and
        :class:`ChecksumError` / :class:`MiraTimeout`. When all data is in, a final ``y``.
        """
        if cmd not in PACKET_COMMANDS:
            raise ProtocolError(f"{cmd!r} is not a packet-download command")
        packet = int(cmd.split()[1])
        timeout = default_timeout(cmd) if timeout is None else timeout
        t0 = time.monotonic()
        log.info("> %s", cmd)
        self._send(cmd)
        body = parse_reply(self._read_until_prompt(timeout, cmd))
        if body == "SYNTAX?":
            log.info("< 'SYNTAX?'")
            raise MiraSyntaxError(f"device replied SYNTAX? to {cmd!r}")
        size = parse_size(body)
        log.info("< size %d, packets of %d", size, packet)

        received = bytearray()
        last_ok, retries, n_packets, n_resent = True, 0, 0, 0
        last_problem = ""
        while len(received) < size:
            if time.monotonic() - t0 > total_timeout:
                self.port.write(b"n")
                raise MiraTimeout(f"packet download not done after {total_timeout:.0f} s "
                                  f"({len(received)}/{size} bytes) for {cmd!r}")
            if last_ok:
                self.port.write(b"y")
                retries = 0
            else:
                retries += 1
                if retries > PACKET_MAX_RETRIES:
                    self.port.write(b"n")
                    log.warning("packet download aborted ('n') at %d/%d bytes: %s",
                                len(received), size, last_problem)
                    exc = MiraTimeout if "length" in last_problem else ChecksumError
                    raise exc(f"packet download gave up after {PACKET_MAX_RETRIES} retries at "
                              f"{len(received)}/{size} bytes for {cmd!r}: {last_problem}")
                self.port.write(b"r")
                n_resent += 1
            chunk = min(packet, size - len(received))
            want = chunk + PACKET_TRAILER_LEN
            data = self._read_upto(want, packet_timeout)
            if len(data) != want:
                last_ok = False
                retries += PACKET_WRONG_LENGTH_PENALTY
                last_problem = f"packet length {len(data)} != {want}"
                log.warning("packet at %d: %s, asking again", len(received), last_problem)
                self.port.reset_input_buffer()  # drop a partial packet before 'r'
                continue
            sha = data[chunk:chunk + SHA1_HEX_LEN].decode("ascii", "replace")
            if hashlib.sha1(data[:chunk]).hexdigest() != sha.lower():
                last_ok = False
                last_problem = f"packet SHA1 mismatch at {len(received)}"
                log.warning("%s, asking again ('r')", last_problem)
                continue
            received += data[:chunk]
            n_packets += 1
            last_ok = True

        self.port.write(b"y")  # final handshake (official code)
        end = b""
        deadline = time.monotonic() + PACKET_END_TIMEOUT
        while time.monotonic() < deadline and not end.endswith(PROMPT):
            end += self.port.read(self.port.in_waiting or 1)
        # The exact trailing bytes are not documented yet (§8.1): log them (no payload).
        log.info("< after final 'y': %r (%d bytes%s)", end[:120], len(end),
                 "" if end.endswith(PROMPT) else ", no prompt")
        log.info("< %d bytes in %d packets (%d resent), SHA1 ok per packet (%.2f s)",
                 size, n_packets, n_resent, time.monotonic() - t0)
        return bytes(received)
