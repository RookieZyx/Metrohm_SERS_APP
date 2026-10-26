"""
Test 2: one sample, 3 scans in a row, same spot (the real use case).
Laser level 3, integration 1 s — same as Test 1. Do NOT move the sample.
Close MIRA Cal DS first.
"""
import hashlib, json, re, sys, time
import numpy as np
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
    ok = hashlib.sha1(data[:size]).hexdigest() == data[size:size + 40].decode().lower()
    return json.loads(data[:size])[0], ok

port = next((p.device for p in list_ports.comports() if p.vid == 0x08B0), None) or sys.exit("MIRA not found")
if input("Laser will fire 3 times. Goggles on, tip attached, sample in place? Type YES: ").strip() != "YES":
    sys.exit("Aborted")

specs = []
with serial.Serial(port, 2_000_000, timeout=0.1) as ser:
    time.sleep(0.3)
    for c in ("software on", "laserpwr config 3", "raster config on", "averages 1",
              "int_time auto off", "int_time 1"):
        cmd(ser, c, 30)
    t_all = time.time()
    for i in range(1, 4):
        t0 = time.time()
        reply = cmd(ser, "start", 120)
        t1 = time.time()
        s, ok = download(ser)
        t2 = time.time()
        json.dump(s, open(f"test2_rep{i}.json", "w"), indent=1)
        specs.append(np.array(s["Intensities"]))
        print(f"scan {i}: start {t1 - t0:5.1f}s  download {t2 - t1:4.1f}s  reply={reply!r}  "
              f"SHA1 {'OK' if ok else 'BAD'}  Scan#{s['ScanNumber']}  {s['AcquireDateTime']}  LdTemp={s['LdTemp']}")
    total = time.time() - t_all
    cmd(ser, "software off", 30)

Y = np.vstack(specs)
x = 400 + np.arange(Y.shape[1])
print(f"\nTotal for 3 scans: {total:.1f}s")
for wn in (1077, 1584):
    v = Y[:, wn - 400]
    print(f"{wn} cm-1: scan1..3 = {v.round(0).tolist()}  RSD = {v.std(ddof=1) / v.mean() * 100:.1f}%  "
          f"scan1->scan3 change = {(v[2] - v[0]) / v[0] * 100:+.1f}%")
np.savetxt("test2_triplicate.csv", np.column_stack([x, Y.T, Y.mean(0), Y.std(0, ddof=1)]),
           delimiter=",", header="wavenumber,rep1,rep2,rep3,mean,sd", comments="", fmt="%.2f")
print("Saved test2_rep1..3.json and test2_triplicate.csv")
