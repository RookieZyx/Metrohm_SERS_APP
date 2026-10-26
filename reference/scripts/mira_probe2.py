"""
MIRA read-only probe v2 (firmware V8.x / "NorthFork")
-----------------------------------------------------
Sends only read-only commands:
  1. id                          -> handshake
  2. sync configuration get      -> device config (model, pixel count, calibration)
  3. downloadsha1 lastspectrum   -> downloads the LAST spectrum already stored on the device

It does NOT turn the laser on or start an acquisition.
Close MIRA Cal DS before running.
"""
import hashlib
import json
import re
import sys
import time

import serial
from serial.tools import list_ports

VID = 0x08B0
BAUD = 2_000_000
PROMPT = b"\r\n\r\n>"


def find_port():
    for p in list_ports.comports():
        if p.vid == VID:
            return p.device
    sys.exit("No MIRA device found (VID 08B0).")


def read_until(ser, end=PROMPT, timeout=15, idle=1.0):
    """Read until `end` appears, or until the line goes quiet for `idle` seconds."""
    buf = b""
    t0 = last = time.time()
    while time.time() - t0 < timeout:
        chunk = ser.read(ser.in_waiting or 1)
        if chunk:
            buf += chunk
            last = time.time()
            if end and buf.endswith(end):
                break
        elif buf and time.time() - last > idle:
            break
    return buf


def sized_download(ser, cmd, name):
    """Protocol used by the official software:
       send cmd -> device replies '<size>' + prompt -> host writes 'y' (no CR)
       -> device sends <size> data bytes + 40-char SHA1 + 1 byte + prompt (5 bytes)."""
    ser.reset_input_buffer()
    ser.write((cmd + "\r").encode("ascii"))
    first = read_until(ser, timeout=20, idle=5.0)
    print(f"\n=== {cmd} : first reply ===")
    print(repr(first[:200]))
    m = re.search(rb"(\d+)", first)
    if not m:
        print("No size announced; nothing to download.")
        return b""
    size = int(m.group(1))
    total = size + 41 + 5
    print(f"Device announced {size} bytes, sending 'y' ...")
    ser.write(b"y")
    data = b""
    t0 = time.time()
    while len(data) < total and time.time() - t0 < 30:
        data += ser.read(total - len(data))
    print(f"Received {len(data)} / {total} bytes")
    payload, sha = data[:size], data[size:size + 40]
    ok = hashlib.sha1(payload).hexdigest().lower() == sha.decode("ascii", "replace").lower()
    print(f"SHA1 check: {'OK' if ok else 'mismatch'}  (device sha={sha!r})")
    with open(f"{name}_raw.bin", "wb") as f:
        f.write(data)
    print(f"Saved raw bytes to {name}_raw.bin")
    print("--- preview (first 600 chars) ---")
    print(payload[:600].decode("utf-8", "replace"))
    return payload


def main():
    port = find_port()
    print(f"Using {port}")
    with serial.Serial(port, BAUD, timeout=0.1) as ser:
        time.sleep(0.3)
        ser.write(b"id\r")
        print(read_until(ser).decode("utf-8", "replace"))

        cfg = sized_download(ser, "sync configuration get", "mira_config")
        txt = cfg.decode("utf-8", "replace")
        j = re.search(r"[\[{].*[\]}]", txt, re.S)
        if j:
            try:
                with open("mira_config.json", "w", encoding="utf-8") as f:
                    json.dump(json.loads(j.group(0)), f, indent=2)
                print("Parsed JSON saved to mira_config.json")
            except json.JSONDecodeError:
                pass

        sized_download(ser, "downloadsha1 lastspectrum", "mira_lastspectrum")


if __name__ == "__main__":
    main()
