"""Tests for sers.mira.protocol: whitelist, framing parser, sized download + SHA1."""
from __future__ import annotations

import hashlib
import json

import pytest

from sers.mira.protocol import (
    PROMPT,
    ChecksumError,
    CommandNotAllowed,
    MiraProtocol,
    MiraSyntaxError,
    MiraTimeout,
    ProtocolError,
    default_timeout,
    parse_reply,
    parse_size,
    split_download,
    validate_command,
    verify_sha1,
)
from sers.mira.simulator import FakeMiraSerial


class ScriptedPort:
    """Minimal port that returns pre-scripted reply bytes in small fragments."""

    def __init__(self, replies: list[bytes], chunk: int = 3) -> None:
        self.replies = list(replies)
        self.chunk = chunk
        self.written: list[bytes] = []
        self._out = b""

    @property
    def in_waiting(self) -> int:
        return min(len(self._out), self.chunk)

    def write(self, data: bytes) -> int:
        self.written.append(data)
        if self.replies:
            self._out += self.replies.pop(0)
        return len(data)

    def read(self, size: int = 1) -> bytes:
        n = min(size, self.chunk)
        chunk, self._out = self._out[:n], self._out[n:]
        return chunk

    def reset_input_buffer(self) -> None:
        self._out = b""


# --------------------------------------------------------------------------- whitelist

ALLOWED = [
    "id",
    "sync configuration get",
    "software on",
    "software off",
    "laserpwr config 1",
    "laserpwr config 5",
    "raster config on",
    "raster config off",
    "averages 1",
    "averages 10",
    "int_time auto on",
    "int_time auto off",
    "int_time 1",
    "int_time 0.5",
    "int_time 0.01",
    "int_time 100",
    "start",
    "downloadsha1 lastspectrum",
]

FORBIDDEN = [
    # PROTOCOL.md §4.3
    "factory reset",
    "eeprom read",
    "reboot",
    "cal get",
    "ycal set",
    "selftest",
    "laserpwr class 3",
    "ldtemp 30",
    "serialnum set 123",
    "Serialnum set 123",
    "name foo",
    "imagertype 1",
    "uploadpacket",
    "sync configuration add x",
    "sync configuration del x",
    "sync delall",
    "sh ls",
    "timezone 10",
    "datetime set 2026",
    "bluetooth on",
    "usbtest",
    "laserpwr on",
    "laserpwr off",
    "raster on",
    "raster off",
    # out-of-range / malformed variants of allowed commands
    "laserpwr config 0",
    "laserpwr config 6",
    "laserpwr config 12",
    "averages 0",
    "averages 11",
    "averages -1",
    "int_time 0.001",
    "int_time 101",
    "int_time -1",
    "int_time abc",
    "start ",
    " start",
    "START",
    "start\rreboot",
    "id\r",
    "downloadsha1 lastspectrum\rreboot",
    "status magsw",  # §4.2 is not on the whitelist either
    "",
]


@pytest.mark.parametrize("cmd", ALLOWED)
def test_whitelist_allows(cmd: str) -> None:
    validate_command(cmd)


@pytest.mark.parametrize("cmd", FORBIDDEN)
def test_whitelist_rejects(cmd: str) -> None:
    with pytest.raises(CommandNotAllowed):
        validate_command(cmd)


@pytest.mark.parametrize("cmd", ["reboot", "laserpwr on", "int_time 500"])
def test_forbidden_command_never_reaches_port(cmd: str) -> None:
    port = ScriptedPort([PROMPT])
    with pytest.raises(CommandNotAllowed):
        MiraProtocol(port).command(cmd)
    assert port.written == []


def test_default_timeouts() -> None:
    assert default_timeout("id") == 15
    assert default_timeout("int_time 1") == 15
    assert default_timeout("software on") == 30
    assert default_timeout("software off") == 30
    assert default_timeout("start") == 120
    assert default_timeout("downloadsha1 lastspectrum") == 30


# --------------------------------------------------------------------------- framing parser

def test_parse_reply_body_and_empty() -> None:
    assert parse_reply(b"\r\nMira  SERIAL# 1\r\n\r\n>") == "Mira  SERIAL# 1"
    assert parse_reply(b"\r\n\r\n>") == ""
    assert parse_reply(b"\r\nlastspectrum\r\n\r\n>") == "lastspectrum"


def test_parse_reply_requires_prompt() -> None:
    with pytest.raises(ProtocolError):
        parse_reply(b"\r\nhalf a reply")


def test_parse_size() -> None:
    assert parse_size("82008") == 82008
    for bad in ("", "SYNTAX?", "12a", "-5"):
        with pytest.raises(ProtocolError):
            parse_size(bad)


def _download_bytes(payload: bytes, sha: str | None = None) -> bytes:
    sha = sha or hashlib.sha1(payload).hexdigest()
    return payload + sha.encode() + b"\n" + PROMPT


def test_split_and_verify_download() -> None:
    payload = b'[{"a":1}]'
    data = _download_bytes(payload)
    assert len(data) == len(payload) + 46
    got, sha = split_download(data, len(payload))
    assert got == payload
    verify_sha1(got, sha)
    verify_sha1(got, sha.upper())  # case-insensitive


def test_split_download_wrong_length() -> None:
    with pytest.raises(ProtocolError):
        split_download(b"short", 100)


def test_verify_sha1_mismatch() -> None:
    with pytest.raises(ChecksumError):
        verify_sha1(b"payload", "0" * 40)


# --------------------------------------------------------------------------- MiraProtocol (scripted)

def test_command_fragmented_reply() -> None:
    port = ScriptedPort([b"\r\nMira        SERIAL# 192600200802531   V8.0.118\r\n\r\n>"], chunk=2)
    assert MiraProtocol(port).command("id").startswith("Mira")
    assert port.written == [b"id\r"]


def test_command_syntax_error() -> None:
    port = ScriptedPort([b"\r\nSYNTAX?\r\n\r\n>"])
    with pytest.raises(MiraSyntaxError):
        MiraProtocol(port).command("start")


def test_command_timeout() -> None:
    port = ScriptedPort([b"\r\npartial"])
    with pytest.raises(MiraTimeout):
        MiraProtocol(port).command("id", timeout=0.2)


def test_command_rejects_sized_and_vice_versa() -> None:
    proto = MiraProtocol(ScriptedPort([]))
    with pytest.raises(ProtocolError):
        proto.command("downloadsha1 lastspectrum")
    with pytest.raises(ProtocolError):
        proto.sized_download("id")


def test_sized_download_handshake_scripted() -> None:
    payload = json.dumps([{"ScanNumber": 1}]).encode()
    port = ScriptedPort([f"\r\n{len(payload)}\r\n\r\n>".encode(), _download_bytes(payload)])
    assert MiraProtocol(port).sized_download("downloadsha1 lastspectrum") == payload
    assert port.written == [b"downloadsha1 lastspectrum\r", b"y"]  # 'y' without CR


def test_sized_download_bad_sha_scripted() -> None:
    payload = b"[1,2,3]"
    port = ScriptedPort([b"\r\n7\r\n\r\n>", _download_bytes(payload, "f" * 40)])
    with pytest.raises(ChecksumError):
        MiraProtocol(port).sized_download("downloadsha1 lastspectrum")


def test_sized_download_truncated_times_out() -> None:
    port = ScriptedPort([b"\r\n100\r\n\r\n>", b"x" * 50])
    with pytest.raises(MiraTimeout):
        MiraProtocol(port).sized_download("downloadsha1 lastspectrum", timeout=0.2)


# --------------------------------------------------------------------------- against the simulator

def test_full_sequence_with_simulator() -> None:
    sim = FakeMiraSerial(start_delay=0.05)
    proto = MiraProtocol(sim)
    assert "SERIAL# 192600200802531" in proto.command("id")
    cfg = json.loads(proto.sized_download("sync configuration get"))
    assert cfg["FileType"] == 10
    for cmd in ("software on", "laserpwr config 3", "raster config on", "averages 1",
                "int_time auto off", "int_time 1"):
        assert proto.command(cmd) == ""
    assert proto.command("start") == "lastspectrum"
    spectra = json.loads(proto.sized_download("downloadsha1 lastspectrum"))
    assert isinstance(spectra, list) and len(spectra) == 1
    s = spectra[0]
    assert s["IntensitiesCount"] == len(s["Intensities"]) == 1901
    assert s["FirstWavenumber"] == 400
    assert proto.command("software off") == ""


def test_simulator_corrupt_sha_detected() -> None:
    proto = MiraProtocol(FakeMiraSerial(corrupt_sha1=True))
    with pytest.raises(ChecksumError):
        proto.sized_download("downloadsha1 lastspectrum")
