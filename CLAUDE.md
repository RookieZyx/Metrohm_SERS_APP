# SERS_Android — CLAUDE.md

## What this project is
An **Android app** (phone: Android 16) that drives a **Metrohm MIRA DS handheld Raman spectrometer
over classic Bluetooth** for SERS work. It **replaces** the finished Windows desktop app (v1.3) and
must keep **all of its functions**: adjustable parameters, one tap = 3 scans at the same spot,
3 spectra + mean ± SD, automatic saving, history, rename, peak presets & analysis, Suggest peaks,
ALS baseline view, and the blind test by full-spectrum unmixing (5 pesticides, rings A–E).
New on Android: **share/export** of saved sets.

The user is a biomedical-engineering PhD researcher. Development happens on the user's **MacBook
(Apple silicon)** with Android Studio; the phone is connected by USB with USB debugging on.

## The approach (decided — do not re-architect)
**Reuse the validated Python core unchanged, run it on the phone with Chaquopy, and reuse the web UI
in a WebView.** Only three things are new: a Bluetooth transport, a JS↔Kotlin↔Python bridge that
replaces FastAPI/WebSocket, and a phone layout.

| Part | Where | Status |
|---|---|---|
| Python core `python/sers/` (protocol, device, measurement, storage, analysis, unmixing, presets, worker, standards, simulator) | copied from the PC app, package renamed `app` → `sers` | **reuse; change only where listed below** |
| Python tests `python/tests/` | run on the Mac | 210 pass |
| Web UI `web/` (index.html, app.js, peaks.js, styles.css, vendor/plotly.min.js) | copied from the PC app | reuse; adapt transport + layout |
| FastAPI server / pywebview / PyInstaller | `reference/pc_app/` | **not used on Android** (pydantic-core has no Android wheels) |

Why: the analysis numbers (peak fits, ALS, NNLS unmixing, t ≥ 5 detection, 1.8 % false positives,
inconclusive ratio 10) were validated in Python. Re-implementing them in Kotlin would need
re-validation. **Never port numerical code to Kotlin.**

## Read first
- `docs/PROTOCOL.md` — verified serial protocol; **§8 = Bluetooth** (SPP UUID, PIN 1234, Bluetooth Mode,
  *no* `software on/off` over Bluetooth).
- `reference/pc_app/server.py` — the PC routes; `android_api.py` must reproduce their behaviour.
- `reference/pc_app/PC_CLAUDE.md` — the full PC spec (358 lines). **Do not read it whole**: grep the
  section you need (v1.2 peak analysis, v1.3 unmixing, UI design, device rules).

## Project layout (target)
```
SERS_Android/
  CLAUDE.md
  docs/PROTOCOL.md, docs/pc_mockups/
  python/                 # Chaquopy source root AND a normal Python project for pytest on the Mac
    sers/                 # the core (package)
      android_api.py      # NEW: route table replacing FastAPI (method, path, body) -> (status, json)
      mira/bt_backend.py  # NEW: BluetoothBackend + SerialLike wrapper around the Kotlin socket
    fixtures/             # real device JSON (simulator data) — never modify
    tests/                # pytest
    pytest.ini
  web/                    # UI, packaged into the APK as assets
  app/                    # Android Studio module (Kotlin): MainActivity, WebView, bridge, Bluetooth, share
  reference/              # read-only: pc_app/ (server.py, desktop.py, backend.py, PC tests, PC_CLAUDE.md), scripts/
```

## Required changes to the Python core (keep them small, keep all existing tests green)
1. `paths.py`: if env var `SERS_APP_HOME` is set, `APP_HOME = Path(SERS_APP_HOME)`; otherwise current behaviour.
   Kotlin sets it to `getExternalFilesDir(null)/SERS_App` **before** importing `sers`.
2. `mira/device.py`: add a flag so the Bluetooth path never sends `software on` / `software off`
   (e.g. `MiraDevice(..., pc_control=False)`; default `True` keeps USB behaviour and tests).
3. `mira/bt_backend.py` (new): `BluetoothBackend.find()` / `.open()` per the `Backend` protocol in
   `reference/pc_app/backend.py`; the returned object implements `SerialLike`
   (`in_waiting`, `write`, `read(size)` with ~0.1 s timeout semantics like pyserial, `reset_input_buffer`)
   by calling the Kotlin transport. Map "Bluetooth off / not paired" → `no_device`,
   "connect failed (MIRA not in Bluetooth Mode / out of range)" → a clear message with the steps
   from PROTOCOL §8, socket dropped → `disconnected`.
4. `worker.py`: unplug detection currently polls the USB port list; for Bluetooth use the transport's
   connection state instead. Auto re-detection: attempt reconnect every ~5 s (connects are slow).
5. `android_api.py` (new): every route of `reference/pc_app/server.py` as a plain function table, same
   JSON shapes, same validation and error messages (HTTP-like status codes). No FastAPI, no pydantic.
   Port the API tests in `reference/pc_app/test_server.py`, `test_peaks_api.py`, `test_screening_flow.py`
   to call `handle()` directly. Drop PC-only concepts: localhost/Origin/`X-SERS-Control` checks
   (everything on the phone is local), desktop window, single-instance, LAN address.
6. Worker events (previously WebSocket broadcasts) go to a listener that Kotlin registers; same messages.

## Bridge (replaces HTTP + WebSocket)
- Load the UI with `WebViewAssetLoader` from `https://appassets.androidplatform.net/assets/web/index.html`
  (not `file://`).
- Kotlin `@JavascriptInterface request(id, method, path, bodyJson)` → background thread →
  `sers.android_api.handle(...)` → `window.__sersResolve(id, status, json)` via `evaluateJavascript` on the UI thread.
- Worker listener → `window.__sersEvent(json)` (same payloads the page got over `/ws`).
- `web/app.js`: change only the `api()` function and the WebSocket setup to use `window.SersBridge`;
  everything else in the page stays. `canControl` is always true on Android.
- Never call Python on the UI thread. One worker thread owns the device (as on the PC).

## Android specifics
- Kotlin, single Activity + WebView, minSdk 29, target/compile SDK = Android 16 (API 36).
- Chaquopy (Gradle plugin), Python **3.11**, `pip { install("numpy") }`; ABIs `arm64-v8a` (phone) and
  `x86_64` (emulator). Bundle `python/` as the Chaquopy source dir (fixtures and
  `sers/standards/library.json` must be readable at runtime — verify in milestone 0).
- Bluetooth: pair the MIRA once in Android Settings (PIN 1234); the app uses **bonded devices only**
  (no scanning) → runtime permission `BLUETOOTH_CONNECT` only. Pick the bonded device whose name starts
  with `Mira DS`; if several, let the user choose once and remember it.
- RFCOMM: `createRfcommSocketToServiceRecord(SPP UUID)`; a reader thread fills a buffer so `in_waiting`
  and timed reads work.
- Keep the screen on while connected (`FLAG_KEEP_SCREEN_ON`); warn if the app goes to the background
  during a set.
- Storage: `getExternalFilesDir(null)/SERS_App/{data,logs,presets.json}` (same folder layout and file
  formats as the PC: rep1-3.json, result.csv, meta.json, peaks.csv, targets.csv).
- **Share / export**: in History, "Share" a set → zip its folder → `FileProvider` → `ACTION_SEND`
  (e-mail, OneDrive, …). Also "Export all" as one zip. Raw files are never modified.
- Simulate mode (debug builds only): use `SimBackend` from `mira/simulator.py`, toggled in a debug menu.
  The emulator has no Bluetooth — develop UI and flows in simulate mode.

## Phone UI
- One app for everything (no read-only view any more). English UI.
- Base it on the existing page; replace the PC left navigation bar with a **bottom tab bar**:
  **Measure** (status line, parameters, Start/Cancel, spectrum, results), **Analysis** (presets, Suggest,
  baseline view, screening panel A–E + rings), **History** (list, open, rename, re-analyse, share),
  **Device** (connection state, chosen MIRA, Bluetooth Mode instructions, reconnect).
- The spectrum and the rings (A–E, x %, detected / not detected / trace / "?" inconclusive) must stay
  as on the PC; colours per substance as on the PC.
- **Make mock-ups first** (static HTML screenshots at phone width ~412 px), agree with the user,
  then implement.
- Start shows a confirmation ("The laser will fire 3 times") before the set begins.

## Device rules (non-negotiable — carried over from the PC app)
- Only whitelisted commands (PROTOCOL §4.1); the whitelist lives in `protocol.py`. Never send §4.3 commands.
- `start` fires a **Class 3B laser**: only after the user taps Start and confirms. Never auto-retry,
  never start on connect / app launch / any other trigger.
- `int_time auto off` before `int_time`. `y` handshake + SHA1 on every sized download.
- Timeouts: simple 15 s, `start` 120 s, downloads 30 s.
- **Over Bluetooth: no `software on`, no `software off`.**

## Development rules
- **You must not fire the laser.** Anything that would send `start` to the real MIRA is run by the user,
  or you ask first and wait for explicit approval. Connecting / `id` / config reads also need the user
  (the MIRA must be put into Bluetooth Mode by hand).
- Python changes: run `cd python && python -m pytest -q` on the Mac first; build the APK only when needed.
- Build/install from the command line: `./gradlew installDebug`; read errors from the output; keep
  Gradle output short (`-q` / `--console=plain`, tail the failure).
- Do not open large files whole: `web/vendor/plotly.min.js`, `python/fixtures/*.json`,
  `python/sers/standards/library.json`, `reference/pc_app/PC_CLAUDE.md` — grep or read slices.
- Never modify `python/fixtures/` or `reference/`.
- Before large changes, outline the plan in a few lines and wait for confirmation.
- Small modules, type hints / KDoc, log every device command and reply (no payload bytes) to the logs folder.

## Environment (Mac)
- Android Studio (latest stable) with Android SDK 36; `adb` on PATH; phone in USB-debugging mode.
- Python 3.11 for pytest and as Chaquopy's `buildPython`
  (`python3.11 -m venv .venv && .venv/bin/pip install numpy pyserial pytest`).
- Initialise git with a `.gitignore` for Android (`build/`, `.gradle/`, `local.properties`, `.venv/`,
  `__pycache__/`) and push to a private GitHub repo.

## Milestones (in order; stop for review after each; `/clear` between milestones)
0. **Feasibility spike**: empty Android Studio project + Chaquopy + WebView. In the app: import numpy,
   run `sers.unmixing` on the fixtures and show the result next to the value the Mac's pytest gives;
   open the RFCOMM socket to the MIRA and send `id` (user runs this part). Stop if anything fails.
1. Python changes 1–6 above + `android_api.py` + ported API tests — all on the Mac (pytest).
2. Kotlin bridge + WebView loading `web/` + simulate mode: full measure → analyse → screen → history →
   rename flow working on the phone/emulator with the existing (PC) layout.
3. Bluetooth transport + device states on the phone. User hardware check **without laser**: connect,
   `id`, config, MIRA off/out of range, reconnect, app closed → what the MIRA shows (record in PROTOCOL §8).
4. Phone UI: mock-ups → user agrees → implement bottom tabs; Start confirmation.
5. Share / export.
6. User hardware check **with laser**: 4-MBA set with defaults (~48 s, peaks ~1077/1584 cm⁻¹, RSD like PC),
   4-MBA preset analysis, a blind sample; compare numbers with the PC app on the same files.
