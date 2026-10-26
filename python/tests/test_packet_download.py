"""Packet download over Bluetooth (PROTOCOL.md §8.1) against the simulator."""
from __future__ import annotations

import json
import logging

import pytest

from sers.mira.device import PACKET_SPECTRUM_COMMAND, MiraDevice
from sers.mira.protocol import (
    PACKET_MAX_RETRIES,
    ChecksumError,
    CommandNotAllowed,
    MiraProtocol,
    MiraTimeout,
    ProtocolError,
    validate_command,
)
from sers.mira.simulator import FakeMiraSerial

CMD = "downloadpacket 500 lastspectrum"


def _sim(**kw) -> FakeMiraSerial:
    return FakeMiraSerial(start_delay=0.01, bluetooth_mode=True, **kw)


def _expected(sim: FakeMiraSerial) -> bytes:
    return json.dumps([sim.last_spectrum], separators=(",", ":")).encode("utf-8")


def test_whitelist_has_only_the_500_byte_form() -> None:
    validate_command(CMD)
    assert PACKET_SPECTRUM_COMMAND == CMD
    for bad in ("downloadpacket 1000 lastspectrum", "downloadpacket 500 config", "downloadpacket"):
        with pytest.raises(CommandNotAllowed):
            validate_command(bad)
    with pytest.raises(ProtocolError):
        MiraProtocol(_sim()).command(CMD)  # not a simple command


def test_normal_download_matches_downloadsha1_payload(caplog) -> None:
    sim = _sim()
    proto = MiraProtocol(sim)
    with caplog.at_level(logging.INFO, logger="mira.protocol"):
        payload = proto.packet_download(CMD)
    assert payload == _expected(sim)
    assert payload == proto.sized_download("downloadsha1 lastspectrum")  # same JSON as over USB
    n_packets = -(-len(payload) // 500)
    assert sim.packet_handshakes == ["y"] * (n_packets + 1)  # one per packet + the final 'y'
    assert sim.packets_sent == list(range(n_packets))
    assert sim._packet is None  # device left packet mode
    text = caplog.text
    # Like the real MIRA (§8.1, 2026-10-26): nothing comes after the final 'y'; it is logged.
    assert "after final 'y': b'' (0 bytes, no prompt)" in text
    assert f"{n_packets} packets (0 resent)" in text
    # The device is ready for the next command afterwards.
    assert proto.command("id").startswith("Mira")


def test_end_wait_is_short() -> None:
    """The MIRA sends nothing after the final 'y': the download must not wait long for it."""
    import time

    from sers.mira.protocol import PACKET_END_TIMEOUT

    assert PACKET_END_TIMEOUT <= 0.5
    sim = _sim()
    proto = MiraProtocol(sim)
    t0 = time.monotonic()
    proto.packet_download(CMD)
    assert time.monotonic() - t0 < PACKET_END_TIMEOUT + 1.0


def test_bad_sha1_once_is_resent_and_succeeds(caplog) -> None:
    sim = _sim(packet_bad_sha={3: 1})
    with caplog.at_level(logging.INFO, logger="mira.protocol"):
        payload = MiraProtocol(sim).packet_download(CMD)
    assert payload == _expected(sim)
    assert sim.packets_sent[:6] == [0, 1, 2, 3, 3, 4]  # packet 3 twice
    assert sim.packet_handshakes[:6] == ["y", "y", "y", "y", "r", "y"]
    assert "SHA1 mismatch" in caplog.text and "(1 resent)" in caplog.text


def test_gives_up_after_10_retries_and_sends_n() -> None:
    sim = _sim(packet_bad_sha={2: 99})
    proto = MiraProtocol(sim)
    with pytest.raises(ChecksumError, match="gave up after 10 retries at 1000/"):
        proto.packet_download(CMD)
    assert sim.packet_handshakes == ["y", "y", "y"] + ["r"] * PACKET_MAX_RETRIES + ["n"]
    assert sim._packet is None  # device aborted the transfer
    assert proto.command("id").startswith("Mira")  # and answers again


def test_short_packet_counts_five_retries() -> None:
    # One short packet: penalty 5, then 'r' → recovers.
    sim = _sim(packet_short={1: 1})
    payload = MiraProtocol(sim).packet_download(CMD, packet_timeout=0.2)
    assert payload == _expected(sim)
    assert sim.packet_handshakes[:4] == ["y", "y", "r", "y"]
    # Two short packets: 5 + 1 + 5 + 1 > 10 → abort (official behaviour).
    sim = _sim(packet_short={1: 2})
    with pytest.raises(MiraTimeout, match="packet length"):
        MiraProtocol(sim).packet_download(CMD, packet_timeout=0.2)
    assert sim.packet_handshakes == ["y", "y", "r", "n"]


def test_device_uses_packets_only_when_asked() -> None:
    bt = MiraDevice(port=_sim(), port_name="bt", pc_control=False, packet_download=True)
    bt.connect()
    spec = bt.acquire_one()
    assert CMD in bt.proto.port.received and "downloadsha1 lastspectrum" not in bt.proto.port.received
    assert len(spec.y) == 1901

    usb_port = FakeMiraSerial(start_delay=0.01)
    usb = MiraDevice(port=usb_port, port_name="COM3")  # USB default: downloadsha1
    usb.connect()
    usb.acquire_one()
    assert "downloadsha1 lastspectrum" in usb_port.received and CMD not in usb_port.received
