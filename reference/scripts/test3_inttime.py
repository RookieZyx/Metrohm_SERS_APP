"""
Test 3: how does integration time affect measurement time and signal?
One scan each at int_time 0.5, 1, 2 (laser level 3). Same sample, same spot.
Close MIRA Cal DS first.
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
    ser.write((text + "\r").encode())
    return read_prompt(ser, timeout).decode("utf-8", "replace").replace("\r\n\r\n>", "").strip()

def download(ser):
    ser.reset_input_buffer()
    ser.write(b"downloadsha1 lastspectrum\r")
    size = int(re.search(rb"(\d+)", read_prompt(ser, 20)).group(1))
    ser.write(b"y")
    data = b""
    while len(data) < size + 46:
        data += ser.read(size + 46 - len(data))
    return json.loads(data[:size])[0]

port = next((p.device for p in list_ports.comports() if p.vid == 0x08B0), None) or sys.exit("MIRA not found")
if input("Laser will fire 3 times. Goggles on, tip attached, sample in place? Type YES: ").strip() != "YES":
    sys.exit("Aborted")

rows = []
with serial.Serial(port, 2_000_000, timeout=0.1) as ser:
    time.sleep(0.3)
    for c in ("software on", "laserpwr config 3", "raster config on", "averages 1", "int_time auto off"):
        cmd(ser, c, 30)
    for it in ("0.5", "1", "2"):
        r = cmd(ser, f"int_time {it}")
        t0 = time.time()
        reply = cmd(ser, "start", 180)
        dt = time.time() - t0
        s = download(ser)
        json.dump(s, open(f"test3_int{it}.json", "w"), indent=1)
        y = s["Intensities"]
        rows.append((it, dt, s["IntTime"], y[1077 - 400], y[1584 - 400]))
        print(f"int_time {it:>3}: set-reply={r!r}  start={dt:5.1f}s  reply={reply!r}  "
              f"IntTime(json)={s['IntTime']}  1077={y[677]:.0f}  1584={y[1184]:.0f}")
    cmd(ser, "software off", 30)

print("\nSummary (relative to int_time 1):")
ref = rows[1]
for it, dt, jt, a, b in rows:
    print(f"  int {it:>3}: time {dt:5.1f}s ({dt - ref[1]:+5.1f}s)   1077 x{a / ref[3]:.2f}   1584 x{b / ref[4]:.2f}")
