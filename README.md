# SERS_Android

An Android app that drives a **Metrohm MIRA DS** handheld Raman spectrometer over
**classic Bluetooth** for SERS (surface-enhanced Raman spectroscopy) measurements, and
analyses the spectra on the phone.

It replaces the earlier Windows desktop app (v1.3) and keeps all of its functions:
one tap = 3 scans at the same spot, mean ± SD, automatic saving, history, peak analysis
with presets, and a blind test that screens a sample against five pesticide standards.

![Phone UI overview](docs/phone_mockups/overview.png)

## Features

- **Measure**: set laser power (1–5), integration time, averages, raster and an optional
  pause between scans; a confirmation step before the laser fires; live progress and
  spectrum; cancel after the current scan.
- **Results**: 3 spectra + mean ± SD, saved automatically with the raw device data.
- **Peak analysis**: named peak presets (built-in `4-MBA`: 1077 and 1584 cm⁻¹),
  "Suggest peaks", ALS baseline view; position, height and RSD per peak.
- **Screening (blind test)**: full-spectrum NNLS unmixing against embedded standards,
  shown as rings A–E with a share (%) and a status per substance —
  *detected*, *trace*, *not detected* or *inconclusive*.

  | Ring | Substance |
  |---|---|
  | A | Acetamiprid |
  | B | Chlorantraniliprole |
  | C | Milbemycin oxime |
  | D | Spirotetramat |
  | E | Thiram |

- **History**: open, rename, re-analyse, delete (moved to trash, recoverable).
- **Share / export**: send one set or all sets as a zip (e-mail, OneDrive, …).
- **Device**: connection state, choose the MIRA, reconnect, Bluetooth Mode instructions;
  automatic reconnect every ~5 s.

## How it works

The validated Python analysis code runs **unchanged on the phone** (via
[Chaquopy](https://chaquo.com/chaquopy/)), and the existing web UI runs in a WebView.
Numerical code is deliberately not ported to Kotlin, so results match the desktop app.

```
web/ (HTML/JS UI in a WebView)
   │  window.SersBridge.request(...)            ▲ window.__sersResolve / __sersEvent
   ▼                                            │
app/ (Kotlin: MainActivity, SersBridge, SersRuntime, BluetoothTransport)
   │  sers.android_api.handle(method, path, body)
   ▼
python/sers/ (Python core: protocol, device, measurement, analysis, unmixing, storage)
   │  BluetoothBackend → RFCOMM socket (SPP)
   ▼
Metrohm MIRA DS
```

| Path | Contents |
|---|---|
| `app/` | Android module (Kotlin): single Activity + WebView, JS↔Kotlin↔Python bridge, Bluetooth transport, share/export |
| `python/sers/` | Python core: MIRA protocol and device, measurement sets, storage, peak analysis, unmixing, presets, worker, simulator, `android_api.py` route table |
| `python/tests/` | pytest suite (runs on a computer, no hardware needed) |
| `python/fixtures/` | Real device spectra used by the simulator and tests (do not modify) |
| `python/tools/compare_set.py` | Recompute a set measured on the phone on a computer and compare every number |
| `web/` | UI (HTML/JS/CSS, Plotly), packaged into the APK as assets |
| `docs/PROTOCOL.md` | Verified MIRA DS serial / Bluetooth protocol notes |
| `docs/phone_mockups/`, `docs/pc_mockups/` | UI mock-ups |
| `reference/` | Read-only copy of the desktop app and probe scripts, for reference |

## Requirements

- An Android phone (Android 10 / API 29 or later; developed on Android 16) with classic Bluetooth.
  iPhones cannot be used: the MIRA uses Bluetooth SPP, not BLE.
- A Metrohm MIRA DS paired with the phone.
- To build: Android Studio with Android SDK 36, and Python 3.11.

## Build and install

```bash
# Python 3.11 environment (also used by Chaquopy as buildPython)
python3.11 -m venv .venv
.venv/bin/pip install numpy pyserial pytest

# Build and install a debug build on a phone connected over USB (USB debugging on)
./gradlew installDebug
```

Debug builds start in **simulate mode** (no instrument, spectra from `python/fixtures/`).
Switch it off on the **Device** tab. The emulator has no Bluetooth, so use simulate mode there.

## Connecting the MIRA

1. Once: pair the MIRA in Android Settings → Bluetooth (device `MIRA DS …`).
2. On the MIRA, log in, then **System Settings → Transfer Data → Enable Bluetooth**.
   The screen shows **"Bluetooth Mode"**.
3. Open the app; it connects by itself (bonded devices only, no scanning).

A set of 3 scans takes about 98 s over Bluetooth (≈ 48 s over USB), because spectra are
downloaded in 500-byte packets with a SHA1 check per packet. See `docs/PROTOCOL.md` §8.

## Laser safety

`start` fires a **Class 3B laser** (785 nm). The app:

- fires only after the user taps Start **and** confirms;
- never starts on connect or launch, and never retries `start` automatically;
- sends only whitelisted commands (`python/sers/mira/protocol.py`); commands that could
  change calibration or factory data are never sent.

Wear laser goggles, keep the probe on the sample and do not look into the beam.

## Tests

```bash
cd python
../.venv/bin/python -m pytest -q
```

The tests use the built-in simulator and fixtures, so no instrument is needed.
`test_unmixing_validation.py` additionally needs the raw standard spectra folder
(`pesticides Raman raw data/`, not in the repository).

Compare a set measured on the phone with the same analysis on a computer:

```bash
cd python
python tools/compare_set.py <set folder> [presets.json]
```

There is also a command-line smoke test: `python -m sers.cli --simulate`.

## Data on the phone

Saved under `Android/data/ch.sers.android/files/SERS_App/` — the same layout and file
formats as the desktop app:

```
SERS_App/
  data/<YYYYMMDD_HHMMSS>_<name>/
    rep1.json rep2.json rep3.json   # exact device payloads
    result.csv                      # wavenumber, rep1, rep2, rep3, mean, sd
    meta.json
    peaks.csv                       # peak analysis (if a preset was used)
    targets.csv                     # screening result
  presets.json
  logs/
  exports/                          # zips created by Share / Export all
  trash/                            # deleted sets
```

Raw files are never modified.
