# MIRA DS serial protocol — verified notes

Everything here was reverse-engineered from the official MIRA Cal DS software
(`DeviceBridgeStandard.dll`, `DeviceBridge.dll`, NorthFork bridge) and then
**verified on the real instrument on 2026-10-25** unless marked *unverified*.

## 1. Instrument

| Item | Value |
|---|---|
| Model | Metrohm MIRA DS (handheld Raman, 785 nm, Class 3B laser) |
| Serial number | 192600200802531 |
| Firmware | V8.0.118 (FoxCreek), NorthFork 1.3.0.105, package "MIRA DS/XTR Release 8.0.3.56" |
| Firmware family | "NorthFork" (older family; the newer "BadgerCreek" command set does NOT apply) |
| Spectral range | 400–2300 cm⁻¹, 1901 points, 1 cm⁻¹ step (already X- and Y-calibrated by the device) |
| Detector | 1024 pixels |
| Laser power levels | 1–5 |
| Sampling tip | Always attached in our setup (Tip Type 1013) |

## 2. Physical link

- USB virtual COM port. Windows hardware ID `USB\VID_08B0&PID_2000`. Find it with
  `serial.tools.list_ports` → `p.vid == 0x08B0`. On the lab PC it is `COM3` (do not hard-code).
- **2 000 000 baud, 8 data bits, no parity, 1 stop bit.**
- Only one program can open the port. MIRA Cal DS must be closed.
- Bluetooth on this unit is *classic* Bluetooth SPP (PIN 9999), not BLE. Not used in this project.

## 3. Framing

**Simple command**
1. Host writes ASCII command + `\r` (CR only).
2. Device replies, terminated by the prompt `\r\n\r\n>`.
3. Reply body = everything before the prompt, stripped.
   - Empty body = accepted.
   - `SYNTAX?` = command not recognised (also returned by `start` when the interlock blocks acquisition).

**Sized download** (`sync configuration get`, `downloadsha1 lastspectrum`)
1. Host writes command + `\r`.
2. Device replies `\r\n<N>\r\n\r\n>`, where N = payload size in bytes.
3. Host writes the single byte `y` (**no CR**).
4. Device sends exactly **N + 46 bytes**: N payload bytes + 40-char lowercase hex SHA1 of the payload + 1 byte + 5-byte prompt.
5. Verify `hashlib.sha1(payload).hexdigest() == sha40.lower()`. Payload is UTF-8 JSON.

If step 3 is skipped, the device waits for `y` and ignores the next command.

## 4. Commands

### 4.1 Verified and allowed (the app may only use these)

| Command | Purpose | Reply / notes |
|---|---|---|
| `id` | Handshake | `Mira        SERIAL# 192600200802531   V8.0.118` |
| `sync configuration get` | Device config | Sized download → JSON (`FileType`, `SyncNames[]`) |
| `software on` | Enter PC-control mode | empty; device screen shows **"Connected"** |
| `software off` | Leave PC-control mode | empty; device returns to its **PIN login screen** |
| `laserpwr config <1-5>` | Laser power level | empty |
| `raster config on\|off` | Orbital raster scan | empty |
| `averages <n>` | Internal averages | empty (only `1` tested) |
| `int_time auto on\|off` | Auto integration | empty — we always use `off` |
| `int_time <seconds>` | Integration time | empty. **Unit = seconds** (verified). Allowed range in official code: 0.01–100 |
| `start` | **Fires the laser**, acquires one spectrum | Blocks until done, then replies `lastspectrum`. Takes ~15 s (see §6). Use a timeout ≥ 120 s |
| `downloadsha1 lastspectrum` | Download the spectrum just acquired | Sized download → JSON array with one spectrum object |

Standard acquisition sequence (verified):
```
software on                      (once per session)
laserpwr config 3
raster config on
averages 1
int_time auto off
int_time 1
start                            → 'lastspectrum'
downloadsha1 lastspectrum        → size, 'y', payload+sha1
... repeat start/download ...
software off                     (once, on exit)
```

### 4.2 Read-only status, unverified (not needed — tip is always attached)
`status magsw` (interlock), `status one_wire` (smart tip).

### 4.3 FORBIDDEN — never send
These exist in the firmware but can alter calibration, factory data or hardware state:
`factory …`, `eeprom …`, `reboot`, `cal …`, `ycal …`, `selftest …`, `laserpwr class …`, `ldtemp …`,
`serialnum set …`, `Serialnum set …`, `name …`, `imagertype …`, `uploadpacket …`, `sync … add|del|delall|tar …`,
`sh …`, `timezone …`, `datetime set …`, `bluetooth …`, `usbtest …`, `laserpwr <on|off>` (direct laser on/off),
`raster <on|off>` (direct, as opposed to `raster config`).
The app must use a whitelist (§4.1), never a blacklist.

## 5. Data formats

### 5.1 Spectrum JSON (from `downloadsha1 lastspectrum`, element `[0]`)
Key fields:

| Field | Example | Meaning |
|---|---|---|
| `ScanNumber` | 11472 | Device scan counter (increments per acquisition) |
| `AcquireDateTime` | `"10/25/2026  15:35:59"` | Device clock, MM/dd/yyyy, two spaces before time |
| `FirstWavenumber` | 400 | x of first point |
| `ResolutionFactor` | 1 | x step |
| `IntensitiesCount` | 1901 | number of points |
| `Intensities` | [1901 floats] | **Processed spectrum to display** (dark-subtracted, X/Y calibrated) |
| `BaselineIntensities` | [1901] | Device baseline estimate |
| `PixelIntensities`, `PixelRefIntensities` | [1024] | Raw detector counts and dark reference |
| `IntTime` | 1 | seconds |
| `AutoInt`, `Averages`, `LaserPwrLevel` | false, 1, 3 | acquisition settings actually used |
| `LdTemp`, `PcbTemp`, `ITemp` | 29.79 | °C |
| `CalParameters`, `YCalParameters` | 5 floats each | device calibration (already applied) |
| `Tip` | object | sampling tip info |

x axis: `x = FirstWavenumber + arange(IntensitiesCount) * ResolutionFactor`.

### 5.2 Config JSON (`sync configuration get`)
`{"FileType": 10, "SyncNames": [{"Name": ..., "Description": ..., "Version": ...}, ...]}`.
Values live in `Description` (strings) or `Version` (numbers as strings), e.g.
`SerialNumber`→Description, `PixelCount`→Version "1024", `LaserPowers`→Version "5",
`LowerRange`/`UpperRange`→Version "400"/"2300", `DeviceName`→"Mira DS 192600200802531".

## 6. Measured behaviour (2026-10-25, 4-MBA SERS sample, laser level 3)

| Test | Result |
|---|---|
| Single acquisition | Works. `start` ≈ 15–16 s, download 0.3–0.6 s, SHA1 OK |
| 3 repeats, same spot, int 1 s | 15.6 / 15.2 / 15.7 s; **set of 3 ≈ 48 s** |
| Repeatability | 1077 cm⁻¹ RSD 0.8 %, 1584 cm⁻¹ RSD 1.5 % |
| Photo-damage | None: scan1→scan3 +1.6 % / +3.0 % |
| Integration time | 0.5 / 1 / 2 s → `start` 14.4 / 16.1 / 17.7 s; signal ×0.51 / ×1.00 / ×2.01 (linear) |
| Timing model | `start_time ≈ 14.5 s + 1.65 × int_time` (averages = 1) |
| Temperature | LdTemp stable 29.7–29.8 °C |
| 4-MBA peak positions | 1077 and 1584 cm⁻¹ (index = wavenumber − 400) |
| Exit without `software off` | Device stays on "Connected" until a later `software off` |
| After `software off` | Device shows PIN login; after PIN it works normally; MIRA Cal DS reconnects normally |
| Network | Phone on **UniSydney** Wi-Fi can open `http://<PC IPv4>:8000` served by the PC |
| USB unplug while in PC mode | COM port disappears from the port list; no `software off` possible (v1.1 check, 2026-10-25) |
| Averages 2 vs 1 (int 1 s, same spot, v1.2 check, 2026-10-25) | **Averaged, not summed**: 1077/1584 heights 3620/2755 vs 3613/2723 counts (×1.00/×1.01); noise 17.4 vs 24.8 counts (×0.70 ≈ 1/√2); JSON `Averages` = 2. `start` 19.5–19.9 s vs 15.2–15.7 s (≈ +4.2 s per extra average at int 1 s) |
| Re-plug, then `software on` again | **Harmless**: device replies empty (accepted), `id` works, screen shows "Connected" normally (v1.1 check, 2026-10-25) |

## 7. Safety
- `start` is the only command that fires the laser. It must only be sent after an explicit user action on the PC.
- Never retry `start` automatically after an error.
- On any exception during a session, still attempt `software off` before closing the port.

## 8. Bluetooth (classic SPP) — verified 2026-10-26 with an Android 16 phone

| Item | Value |
|---|---|
| Transport | **Classic Bluetooth SPP** (RFCOMM), *not* BLE. iPhones cannot use it; Android can. |
| SPP UUID | `00001101-0000-1000-8000-00805F9B34FB` (standard Serial Port Profile) |
| Device name | `MIRA DS 192600200802531` (model + serial) as bonded on the Android 16 phone — all caps; match case-insensitively on the prefix `Mira DS` |
| Pairing PIN | **1234** on this unit (the manual's default 9999 did not apply) |
| Enabling | Bluetooth is **off by default**. On the MIRA, logged in: menu → **System Settings → Transfer Data → [Enable Bluetooth]** → screen shows **"Bluetooth Mode"**. Must be repeated per session (to be confirmed). |
| Range / power | ≤ 10 m. Android may drop Bluetooth when the phone sleeps → keep the screen on while connected. |
| Disconnect on device | MIRA offers **[Disconnect Bluetooth]**. |

Verified with the "Serial Bluetooth Terminal" app (no USB cable attached):
- **A1** `id` → `Mira        SERIAL# 192600200802531   V8.0.118` — same framing as USB (`\r` in, `\r\n\r\n>` out).
- **A2** `sync configuration get` → `3617` + prompt; then `y` (no CR) → full JSON + SHA1 + prompt. Fast (well under 1 s).
- **A3** acquisition **without `software on`**: `laserpwr config 3`, `raster config on`, `averages 1`,
  `int_time auto off`, `int_time 1` (each empty reply), `start` → `lastspectrum` after ~15 s;
  `downloadsha1 lastspectrum` → `57341`, `y` → full spectrum JSON, `AcquireDateTime` correct, transfer took a few seconds at most.
- The `y` is consumed once. A stray `y` sent later stays in the device's input buffer and is prepended to
  the next command (→ `SYNTAX?`). Clear it with a lone `\r` (expect `SYNTAX?`).

**Bluetooth rules (differ from USB):**
- **Never send `software on` or `software off` over Bluetooth.** Not needed (A3), and `software off`
  sends the device back to its PIN login, which also ends Bluetooth Mode.
- The official software's Bluetooth bridge (`BluetoothNorthForkDeviceBridge.DeviceConnect`) also skips
  `software on`, which matches A3.
- Everything else (whitelist §4.1, sized download, SHA1, timeouts) is identical to USB.

**Android app, milestone 3 (2026-10-26, Android 16 phone, no laser):**
- Connect: socket ~1 s, `id` reply ~0.5-0.8 s, `sync configuration get` (3617 bytes) ~0.6 s.
- MIRA **[Disconnect Bluetooth]** while idle: the app notices within one poll (~5 s), shows
  "MIRA disconnected", and reconnects by itself once Bluetooth Mode is enabled again.
- Right after Bluetooth Mode is re-enabled, the socket may connect while the MIRA is not ready:
  it answered `id` with `AT\r` and no prompt (15 s timeout) twice; the 3rd attempt (~40 s after the
  first socket) worked. Harmless (the worker retries), only slow.
- Phone Bluetooth off → "Bluetooth is off" within ~5 s; on again → reconnects (~6 s).
- Walking away: the link held (no drop logged) in the test - range was larger than the nominal 10 m.
- App closed (socket closed, no `software off`): the MIRA keeps showing **"Bluetooth Mode"**;
  reopening the app reconnects without touching the MIRA. Bluetooth Mode survives reconnects.

Not yet verified: behaviour when the phone sleeps or the link drops during `start` (milestone 6).

### 8.1 Large downloads over Bluetooth MUST use packet mode (found 2026-10-26)
**Symptom:** over Bluetooth, `downloadsha1 lastspectrum` + `y` stalls after a few KB
(app: `MiraTimeout received 4547/58344 bytes after 30s`; the terminal also stopped mid-`Intensities`).
`sync configuration get` (3617 bytes) still works because it is smaller than the stall point.

**Cause / fix (from the official software):** `BluetoothNorthForkDeviceBridge.DownloadSpectrum` never uses
`downloadsha1`; it sends **`downloadpacket <packet> lastspectrum`** with `ReceivePacketSize = 500`
(`BaseNorthForkDeviceBridge.get_ReceivePacketSize`), handled by `PInvokeCommunications.StandardPacketData`:

```
host:   downloadpacket 500 lastspectrum\r
device: \r\n<N>\r\n\r\n>                         N = total payload bytes (same parsing as before)
received = 0, last_ok = True, retries = 0
while received < N:
    if last_ok:  host writes "y" (no CR); retries = 0
    else:        host writes "r" (no CR) = resend the same packet; retries += 1
                 if retries > 10: host writes "n" (abort) -> error
    chunk  = min(500, N - received)
    device sends exactly chunk + 41 bytes:  <chunk data><40-char hex SHA1 of THIS chunk><1 byte>
    if got exactly chunk+41 bytes and sha1(data).hexdigest() == sha40 (case-insensitive):
        append data; received += chunk; last_ok = True
    elif wrong length:  last_ok = False; retries += 5      (official behaviour)
    else (bad SHA1):    last_ok = False
after the loop: received must equal N; host writes a final "y" (no CR).
```
- The payload is the **same JSON** as `downloadsha1 lastspectrum` (same `DeviceSpectrumParser.Parse` in the
  official code) → parse it exactly as before.
- After the final `y`, read and discard anything until the prompt `\r\n\r\n>` (short timeout, e.g. 2 s) or
  clear the input buffer before the next command. *(Exact trailing bytes not yet observed — log them.)*
- Per-packet read timeout: use ~10 s; overall the official code uses its long "XtrAcquire" timeout.
- Add `downloadpacket 500 lastspectrum` to the **whitelist** (read-only, no laser). Keep `downloadsha1 lastspectrum` for USB.
- **Verified 2026-10-26 22:55 (app, Android 16 phone, laser 3, 1 s, no sample):** 3 scans, each
  `downloadpacket 500 lastspectrum` → 117–118 packets, **0 resent**, SHA1 ok per packet, about
  15 s of transfer per spectrum (~130 ms per packet, stop-and-wait) + the 2 s end wait below.
  **After the final `y` the device sent nothing** (0 bytes, no prompt within 2 s); the next `start`
  worked normally. Payload parsed as before; screening on the Mac identical (rel. diff ≤ 1e-9).
  A set (3 scans) took 98 s over Bluetooth vs ~48 s over USB.
  → The app now waits only 0.3 s after the final `y` (was 2 s) and adds 15.5 s per scan to
  the time estimate over Bluetooth (`BluetoothBackend.scan_extra_s`).
- Unverified: whether `sync configuration get` also has a packet form over Bluetooth (`sync configuration get {0}`
  exists in the firmware). It works unpacketed at 3617 bytes; if it ever grows past ~4 KB, revisit.
