"""
Test 1: can the computer make the MIRA take ONE spectrum?
Fires the laser once (level 3, 1 s integration). Close MIRA Cal DS first.
"""
import hashlib, json, re, sys, time
import serial
from serial.tools import list_ports

PROMPT = b"\r\n\r\n>"

def read_prompt(ser, timeout):
    buf, t0 = b"", time.time()
    while time.time() - t0 < timeout:
        c = ser.read(ser.in_waiting or 1)
        if c:
            buf += c
            if buf.endswith(PROMPT):
                break
    return buf

def cmd(ser, text, timeout=15):
    ser.reset_input_buffer()
    t0 = time.time()
    ser.write((text + "\r").encode())
    r = read_prompt(ser, timeout).decode("utf-8", "replace").replace("\r\n\r\n>", "").strip()
    print(f"{text:22} -> {r!r}  ({time.time() - t0:.1f}s)")
    return r

port = next((p.device for p in list_ports.comports() if p.vid == 0x08B0), None) or sys.exit("MIRA not found")
if input("Laser will fire once. Goggles on, tip attached, sample in place? Type YES: ").strip() != "YES":
    sys.exit("Aborted")

with serial.Serial(port, 2_000_000, timeout=0.1) as ser:
    time.sleep(0.3)
    cmd(ser, "id")
    cmd(ser, "software on", 30)
    cmd(ser, "laserpwr config 3")
    cmd(ser, "raster config on")
    cmd(ser, "averages 1")
    cmd(ser, "int_time auto off")
    cmd(ser, "int_time 1")
    cmd(ser, "start", 120)

    ser.reset_input_buffer()
    ser.write(b"downloadsha1 lastspectrum\r")
    size = int(re.search(rb"(\d+)", read_prompt(ser, 20)).group(1))
    ser.write(b"y")
    data = b""
    while len(data) < size + 46:
        data += ser.read(size + 46 - len(data))
    payload = data[:size]
    ok = hashlib.sha1(payload).hexdigest() == data[size:size + 40].decode().lower()
    s = json.loads(payload)[0]
    json.dump(s, open("test1_spectrum.json", "w"), indent=1)
    cmd(ser, "software off", 30)

print(f"\nSHA1 {'OK' if ok else 'MISMATCH'}")
print(f"ScanNumber={s['ScanNumber']}  AcquireDateTime={s['AcquireDateTime']}")
print(f"IntTime={s['IntTime']}  AutoInt={s['AutoInt']}  Laser={s['LaserPwrLevel']}")
print(f"Intensity max={max(s['Intensities']):.0f}  min={min(s['Intensities']):.0f}")
print("Saved test1_spectrum.json")
