"""
Test 5: does the MIRA recover if our program exits without "software off"?
NO LASER. Close MIRA Cal DS first.
"""
import sys, time
import serial
from serial.tools import list_ports

PROMPT = b"\r\n\r\n>"

def cmd(ser, text, timeout=30):
    ser.reset_input_buffer()
    ser.write((text + "\r").encode())
    buf, t0 = b"", time.time()
    while time.time() - t0 < timeout:
        c = ser.read(ser.in_waiting or 1)
        if c:
            buf += c
            if buf.endswith(PROMPT):
                break
    r = buf.decode("utf-8", "replace").replace("\r\n\r\n>", "").strip()
    print(f"  {text:14} -> {r!r}")

port = next((p.device for p in list_ports.comports() if p.vid == 0x08B0), None) or sys.exit("MIRA not found")

print("Step 1: send 'software on', then close the port WITHOUT 'software off' (simulated crash)")
with serial.Serial(port, 2_000_000, timeout=0.1) as ser:
    time.sleep(0.3)
    cmd(ser, "id")
    cmd(ser, "software on")
input("\n>>> Look at the MIRA screen and try its buttons. Note what you see, then press Enter...")

print("\nStep 2: reconnect and send 'software off' (recovery)")
with serial.Serial(port, 2_000_000, timeout=0.1) as ser:
    time.sleep(0.3)
    cmd(ser, "id")
    cmd(ser, "software off")
input("\n>>> Look at the MIRA screen and try its buttons again. Note what you see, then press Enter...")
print("\nStep 3: now open MIRA Cal DS and check that it connects normally.")
