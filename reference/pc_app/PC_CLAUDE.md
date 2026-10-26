# SERS_App — CLAUDE.md

## What this project is
A Windows desktop web app that drives a **Metrohm MIRA DS handheld Raman spectrometer** over USB
for SERS measurements. One click on the PC measures **one sample three times at the same spot**,
then shows the three spectra plus their mean ± SD. A phone on the same Wi-Fi can watch progress
and results in its browser.

The user is a biomedical-engineering PhD researcher (SERS biosensing). The app runs on the lab PC
that is physically connected to the MIRA. You (Claude Code) also run on that PC.

**Read `docs/PROTOCOL.md` before touching any device code.** It contains the verified serial
protocol, the command whitelist, data formats and measured timings.

## Version 1 scope (build this)
1. **Connect** to the MIRA on start-up (auto-detect COM port by USB VID `0x08B0`), send `software on`.
2. **Parameters panel (PC only)**, adjustable, with defaults:
   - Laser power level: 1–5, default **3**
   - Integration time (s): default **1**, allow 0.1–10 in the UI
   - Averages: default **1** (1–10)
   - Raster: on/off, default **on**
   - Show an estimated duration for a 3-scan set: `3 × (14.5 + 1.65 × int_time + 4.2 × (averages − 1))` s
     (label it "estimate"). (Changed 2026-10-25: averages 2 measured 63 s/set; the old
     `1.65 × int_time × averages` gave 53 s. The 4.2 s per extra average was measured at int 1 s only.)
3. **"Start measurement" button (PC only)** → runs exactly 3 acquisitions (`start` + `downloadsha1 lastspectrum`) with the current parameters.
   - Live progress: "scan 2 / 3", elapsed time, estimated remaining time.
   - Each spectrum appears on the plot as soon as it is downloaded.
   - A "Cancel" button stops after the current scan (never interrupt a running `start`).
4. **Result view**: three raw spectra overlaid + mean spectrum with ±SD shaded band. x axis
   "Raman shift (cm⁻¹)", y axis "Intensity (counts)". Show the parameters used next to the plot.
   No baseline correction / smoothing / peak analysis in v1 (peak analysis comes in v1.2).
5. **Saving (automatic)** — one folder per measurement set:
   ```
   data/<YYYYMMDD_HHMMSS>_<name>/
       rep1.json  rep2.json  rep3.json   # full device JSON, unmodified
       result.csv                        # wavenumber,rep1,rep2,rep3,mean,sd
       meta.json                         # name, created, params, scan numbers, device serial, durations
   ```
   Default `<name>` = `sample`.
6. **History list** of saved sets (newest first); click to view. **Rename** a set (updates `meta.json`
   and renames the folder; sanitise to `[A-Za-z0-9_-]`, keep the timestamp prefix).
7. **Phone view**: same page, read-only. Live progress and results pushed over WebSocket.
8. **Clean shutdown**: on exit (Ctrl+C, window close, exception) always attempt `software off`
   and close the port. Remind the user in the console that the MIRA will then ask for its PIN.

## Version 1.1 scope — desktop app (agreed 2026-10-25, build this next)
Version 1 (above) is done and passed the hardware check. v1.1 turns it into a Windows desktop
program. All v1 behaviour stays; the UI stays **English**.
1. **Double-click `SERS_App.exe`** (PyInstaller one-folder build + desktop shortcut). No Python
   install needed on the PC; **no console window**.
2. **Native window via pywebview** (Edge WebView2, ships with Windows 11) showing the same page.
   The local web server still runs inside the program, so the phone view keeps working.
3. **Device detection on start-up, shown clearly in the window.** Every control (parameters,
   Start, rename) stays disabled until the device is ready:

   | State | Shown in the window | Controls |
   |---|---|---|
   | `detecting` | "Detecting device ..." | disabled |
   | `no_device` | "No device found" + hints: check the USB cable, is the MIRA switched on | disabled |
   | `busy` | "Device in use" + hint: close MIRA Cal DS | disabled |
   | `initializing` | "Initializing ..." (`id`, `sync configuration get`, `software on`) | disabled |
   | `idle` | "Connected", serial number | enabled |
   | `measuring` | scan i / 3 (as v1) | Cancel only |
   | `disconnected` | "Device disconnected" (USB unplugged while running) | disabled |
   | `error` | message (e.g. initialization failed, device error during a set) | disabled except Detect again |

   - `no_device` = no serial port with VID `0x08B0`. `busy` = port found but cannot be opened.
   - **Automatic re-detection every 2 s** while `no_device`, `busy` or `disconnected`; when the
     MIRA appears it goes straight to `initializing`. Plus a manual **"Detect again"** button.
     `error` is not retried automatically (manual button only).
   - While `idle`, unplugging is noticed by polling the port list (no device commands are sent).
     If the USB is pulled during a set, the set stops, completed scans are saved (`status: error`).
4. **Closing the window = quitting the program.** Always ask for confirmation first. The dialog
   says that `software off` will be sent and the MIRA will then ask for its PIN. If a set is
   running, the dialog says so; on confirm, finish the current scan, then `software off` and
   close the port (same rules as v1 clean shutdown).
5. **Only one instance.** Starting the exe a second time shows "SERS App is already running"
   and exits.
6. **Phone address shown in the window** (PC only), since there is no console any more.
7. **Data and logs** for the exe: `Documents\SERS_App\data\` and `Documents\SERS_App\logs\`
   (outside the build folder, so rebuilding can never delete measurements). `--data-dir` still works.
8. **Never start a measurement automatically** — not on start-up, not when the device is
   detected. Start remains a click on the PC (Device rules).
9. **Move the existing data**: the real sets in `SERS_App_setup\data\` move to
   `Documents\SERS_App\data\` (copy, verify every file, then delete the old copies).

## Version 1.2 scope — peak analysis (agreed 2026-10-25, after v1.1)
The analyte will not always be 4-MBA, so peak positions differ per substance.
1. **Analyte presets**: named lists of peak windows, each `{label, lo, hi}` in cm⁻¹
   (400 ≤ lo < hi ≤ 1800 — see "Analysis range" below). Stored in `Documents\SERS_App\presets.json`. Built-in example
   "4-MBA": `1077` = 1050–1100, `1584` = 1560–1610. Create / edit / delete presets (PC only).
   Choose the active preset (or "none") before Start; every set records which preset it used.
2. **Peak in each window (automatic)**: local linear baseline = straight line between the window
   edges (each edge = mean of 3 points, to reduce noise). Find the point of maximum
   `intensity − baseline` inside the window, then fit a **parabola to the top ±4 points**
   (baseline-corrected); peak position and height = the parabola vertex. Fall back to the
   maximum point if the fit is not a downward parabola or its vertex leaves the fitted points.
   Report per window and per rep:
   - peak position (cm⁻¹)
   - baseline-corrected peak height in **counts**, and in **counts/s** = counts ÷ int_time.
     Device averages are **averaged, not summed** (verified 2026-10-25, PROTOCOL.md §6), so
     never divide by averages.
   - across the 3 reps: mean ± SD (ddof = 1) and RSD % of the per-rep heights.
3. **Suggest peaks**: a button that finds prominent peaks over the whole spectrum of the viewed
   set (numpy only — no SciPy) and proposes windows (default ±25 cm⁻¹, top 8 by
   prominence, local noise threshold 8σ). (Changed from ±15 on 2026-10-25: on real 4-MBA data ±15
   put the baseline anchors on the peak tails and gave ~25 % lower heights; ±25 ≈ 1.3 × FWHM.)
   The user accepts, edits or discards them, then saves them as a preset.
4. **Display**: shade the windows and mark the peak positions on the plot; a results table
   (label, position, mean height ± SD, RSD %, counts and counts/s). The phone sees it read-only.
5. **Saving**: `peaks.csv` in the set folder (`label,lo,hi,rep,position,height_counts,height_cps`)
   and an `analysis` block in `meta.json` (preset name, windows, summary). Raw files
   (`repN.json`, `result.csv`) are never changed by analysis.
6. **Re-analyse** a saved set from History with another preset (PC only); this rewrites only
   `peaks.csv` and the `analysis` block.
   Peak heights depend on the window width — compare heights only between sets analysed with
   the same preset.
7. **"Baseline-corrected view" toggle** (display only): whole-spectrum baseline by asymmetric
   least squares (ALS, numpy only), applied to the plotted spectra when switched on. It never
   changes saved files or the peak heights (those always use the local window baseline). Show
   the ALS parameters next to the plot when it is on. Do **not** use the device's
   `BaselineIntensities` (it follows the peaks: at 1077 cm⁻¹ it was 3889 of 4570 counts).
8. **No smoothing** (decided 2026-10-25: Savitzky–Golay 7–15 points changed the 1077/1584 peak
   heights by < 1 %, measured directly on real data). Noise (corrected 2026-10-25): ≈ 20–25 counts
   at 1800–1950 cm⁻¹ and ≈ 40 counts at 2100–2250 cm⁻¹ (from rep-to-rep differences); adjacent
   points are strongly correlated (lag-1 autocorrelation ≈ 0.8, because 1024 pixels are
   interpolated onto 1901 points), so lag-1 noise estimates read ~3× too low — `analysis.noise_sigma`
   uses lag 3. Main peaks are still ~100–150× the noise. Revisit only with real weak data.

## Analysis range (user, 2026-10-25)
Only **400–1800 cm⁻¹** is meaningful for this work; above 1800 there is nothing of interest and
the MIRA shows an **instrument artefact at ~2094 cm⁻¹** ("machine noise", not a sample band).
So: plots show 400–1800 only, peak windows and Suggest are limited to 400–1800, the library's
characteristic peaks are ≤ 1800 and the screening fit uses 400–1800 (ALS baseline is still
estimated on the whole spectrum, then cropped).

## Version 1.3 scope — blind test by full-spectrum unmixing (revised 2026-10-25)
Real use is a **blind test**: an unknown sample is measured and the app reports which of the
known substances are present and their **relative share**, as a ring chart. No blank /
positive-control references are measured. History: the first v1.3 design (blank/positive
references, Positive/Negative) and a peak-window share design were both dropped on 2026-10-25;
on the user's standards the peak-window share gave 31.5 % false positives (Thiram 1380 overlaps
Milbemycin oxime 1376 and is 15–30× stronger) vs 2.9 % for full-spectrum unmixing.
1. **Standards library (embedded)**: SERS spectra of 5 pesticides supplied by the user
   (`SERS_App/pesticides Raman raw data/*.xlsx`: per substance 5 sheets 0.01–100 ppm, each
   1901 points 400–2300 cm⁻¹ × 120 spectra, already baseline-corrected). An import tool builds
   `app/standards/library.json` (bundled into the exe; the raw Excel files are never modified
   and not bundled): per substance the mean spectrum of the 100 ppm sheet (shape, unit-norm),
   its main characteristic peaks (for plot markers) and provenance (file, sheet, n, date).
   Substances (A–E, alphabetical): Acetamiprid, Chlorantraniliprole, Milbemycin oxime,
   Spirotetramat, Thiram. More standards can be imported later the same way.
   Facts from the user (2026-10-25): measured on **this MIRA** with the default parameters
   (laser 3, 1 s, raster on) and the **same substrate** as the blind tests; the original
   baseline-correction method is **unknown** — hence both the standards and the test spectra
   go through the same ALS. The files' 6th "concentration" (missing) is the **blank substrate**;
   its spectrum was supplied the same day and is used as the background component (item 3).
2. **Panel**: which library substances take part (default: all 5, letters A–E).
3. **Test spectrum**: mean of the set's reps → baseline removed by ALS (`analysis.als_baseline`,
   whole spectrum) → cropped to 400–1800 → **non-negative least squares** fit with the panel's
   standard shapes (renormalised to unit norm within 400–1800) + the **sensor background** +
   a constant/linear/quadratic term (numpy only).
   **Sensor background** (`pesticides Raman raw data/Sensor background.csv`, one raw spectrum of
   the blank sensor, supplied 2026-10-25): stored in the library as `background`; it is a fit
   component that is never reported. Within 400–1800 it has bands at 501 (strong), 607, 665,
   772, 923, 1013, 1146 and 1268 cm⁻¹ — several next to pesticide peaks (Spirotetramat 492,
   Thiram 1146, Chlorantraniliprole 1267). Without it, 89 of 98 simulated blanks were
   "positive". The standards contain none of these bands nor the 2094 artefact, so they were
   evidently background-subtracted. Only one background spectrum exists (noise σ ≈ 49):
   more background spectra (different sensors/spots) averaged would make this more robust.
4. **Detection**: t = coefficient ÷ standard error; the SE uses the residual variance × 3
   (adjacent points are correlated, ~1/3 effective points). **Detected if t ≥ 5** ("balanced").
   The fit also has an unconstrained constant + linear + quadratic term: ALS leaves the noise of
   flat spectra slightly above zero, which otherwise made blanks "positive".
   Validated on held-out standards on the **real sensor background** (×0.6–1.4) with
   sensor-level noise (σ 57 per scan, 3-scan means), fit 400–1800 + background component:
   1.8 % false positives, 0/98 blanks positive, detection 100 % at 100 ppm, 99 % at 10 ppm,
   86 % at 1 ppm, 53 % at 0.1 ppm, 33 % at 0.01 ppm (`tests/test_unmixing_validation.py`).
   (The sensor's own fluorescence makes real spectra ~4× noisier than the standards, hence the
   lower low-ppm detection than in an earlier, background-free check.)
5. **Relative share** `x% = c_i / Σ c_detected × 100` over detected substances; undetected show
   0 % and "not detected"; none detected → "No substance detected". Validated share error
   (on the sensor background): median 2.6, 90th percentile 10 percentage points.
   **Trace rule** (2026-10-25): detected but share < **5 %** → status "trace" (uncertain), shown
   as "◐ trace"; shares unchanged. Reason: small shares are where the false positives sit (a
   Thiram-only sample also gave 3.9 % "Spirotetramat").
6. **Inconclusive check** (replaces an R² note, 2026-10-25): if residual RMS ÷ the spectrum's
   noise σ > **10**, the spectrum contains signal the library cannot explain (e.g. an unknown
   substance) → rings grey with "?" and "Unknown signal — not explained by the library"; the
   computed values are still saved and shown on hover. Why: NNLS attributes unknown signal to
   the most similar standard (4-MBA → "100 % Spirotetramat", t = 12); ratio 28 for 4-MBA vs
   ≤ 7 for library samples and ≈ 1.3 for blanks. R² is informational only (≈ 0 or negative for
   noise-dominated low-ppm/blank spectra). Weak unknowns (ratio 3–5) are not caught.
7. **Caveat in the UI**: x% is the share of SERS **signal** in standard-shape units, not of
   concentration (substances differ in SERS response; Thiram is 15–30× stronger).
8. **Saving**: `targets.csv` (`target,name,coefficient,t_value,detected,share_percent,status`) and an
   `unmixing` block in `meta.json` (library version, panel, method, thresholds, residual/noise,
   R², inconclusive). Re-screening a saved set recomputes it. Raw files never change.
9. Colours identify the substance (fixed per letter A–E: categorical slots 1–5), never the
   result; "detected" / "not detected" always written as text.
10. Peak presets (v1.2: windows, heights, peaks.csv) stay as they are for single-analyte work
   such as 4-MBA; the v1.3 references, x% vs references and Positive/Negative are removed.

## UI design (v1.3, after the target backend works)
- **PC**: modules in a **left navigation bar** — Device, Measure, Analysis (presets/targets,
  references, Suggest, baseline view), History. Clicking a module shows its controls in a panel
  next to the bar; the spectrum and the results stay visible in the main area.
- **Phone** (read-only): only **one status line** (sample name, state / "scan 2 / 3") plus two
  parts: (1) the **spectrum**, (2) the **target chart**: five coloured rings labelled
  **A B C D E**, each showing **x%** (relative share) and "detected" / "not detected".
  Nothing else on the phone.
- Propose the visual design first (mock-up screenshots), agree with the user, then implement.
  UI text stays English.

## Out of scope (later versions — do not build yet)
- v2: start a measurement from the phone.
- Positive/negative calls against blank / positive-control references (built, then removed
  2026-10-25 — not needed for blind tests), calibration curves / concentrations, and response
  factors to turn signal shares into concentration shares.
- Bluetooth, mobile native apps, remote access outside the LAN, user accounts.
- Launching the program automatically when the USB is plugged in, or at Windows log-in.
- **Never** (safety, not just scope): starting a measurement on USB plug-in, on program start or
  on any trigger other than the user clicking Start on the PC.

## Architecture
- **Python 3.11+**, **FastAPI + uvicorn** (+ `websockets`), **pyserial**, **numpy**; v1.1 adds
  **pywebview** (window) and **PyInstaller** (build). Frontend: a single static page
  (`app/static/index.html` + vanilla JS) using **Plotly.js vendored locally** (`app/static/vendor/plotly.min.js`, no CDN at runtime).
- **One device worker thread** owns the serial port. All device access goes through it; HTTP handlers
  only enqueue jobs. Only one measurement set can run at a time (reject a second Start with a clear message).
- State machine (v1.1): `detecting → no_device | busy | initializing → idle → measuring(i/3) → idle`,
  plus `disconnected` (unplugged) and `error`; see the v1.1 table. Broadcast every state
  change and every new spectrum to all WebSocket clients.
- **Control vs view**: control endpoints (start, cancel, set params, rename, reconnect/detect again) accept requests
  **only from 127.0.0.1**. Requests from other LAN addresses (the phone) are read-only. The page hides
  control widgets when not on localhost.
  Control requests must also carry the header `X-SERS-Control: 1` and, if an `Origin` header is
  present, it must be 127.0.0.1/localhost — so a web page from another site open on the PC cannot
  fire the laser. Never add CORS headers that would allow it.
- **Desktop shell (v1.1)**: `app/desktop.py` starts the worker + uvicorn in a background thread and
  opens a **pywebview** window on `http://127.0.0.1:8000`. `python -m app` (browser mode, console)
  stays available for development. Packaging: **PyInstaller** (one-folder, windowed), spec file in the repo.
- Server binds to `0.0.0.0:8000`. On start, print both `http://127.0.0.1:8000` and `http://<LAN IPv4>:8000`.
- Suggested layout:
  ```
  app/
    mira/protocol.py      # framing, sized download, SHA1 check, command whitelist
    mira/device.py        # MiraDevice: connect, configure, acquire_one, close
    mira/simulator.py     # FakeMira serial backend for development (see Testing)
    measurement.py        # 3-scan set runner, mean/SD, saving
    storage.py            # folders, meta.json, csv, rename, history
    server.py             # FastAPI routes + WebSocket
    static/               # index.html, app.js, styles.css, vendor/plotly.min.js
  tests/
  fixtures/               # real device JSON captured during testing
  reference/              # the verified test scripts from the investigation (read-only examples)
  docs/PROTOCOL.md
  ```

## Device rules (non-negotiable)
- Use **only** the whitelisted commands in `docs/PROTOCOL.md §4.1`. Implement the whitelist in
  `protocol.py` and raise if anything else is sent. Never send a §4.3 command, even to "test".
- `start` fires a **Class 3B laser**. It may only be sent as part of a measurement the user started
  by clicking Start on the PC. Never auto-retry `start`; on error, stop the set and report it.
- Always send `int_time auto off` before setting `int_time`.
- Always do the `y` handshake for sized downloads and verify SHA1; treat a mismatch as an error.
- Timeouts: simple commands 15 s, `software on/off` 30 s, `start` 120 s, downloads 30 s.
- `software on` once per session, `software off` once on shutdown. Do not toggle between sets
  (each `software off` forces a PIN login on the device).
- After a USB unplug, `software off` cannot be sent. On re-plug the app opens the port again and
  sends `software on` again. **Verified harmless** (2026-10-25, PROTOCOL.md §6): the device accepts
  it and shows "Connected". Reconnecting never sends `software off` first.

## Development & testing
- **You must not fire the laser on your own.** Any command or script that would send `start` to the
  real instrument must be run by the user, or you must ask first and wait for explicit approval.
- Develop against `mira/simulator.py`: a fake serial backend that implements the framing exactly
  (prompt, sized download, `y` handshake, SHA1) and serves spectra from `fixtures/*.json`, with a
  configurable delay for `start` (default 2 s; real ≈ 15 s). Select it with `--simulate`.
- Unit tests (pytest) for: framing parser, sized download + SHA1, whitelist enforcement, mean/SD and
  CSV output, rename/sanitising, localhost-only control.
- Hardware check (user runs it): `python -m app` → measure the 4-MBA sample with defaults → expect
  peaks at ~1077 and ~1584 cm⁻¹, ~48 s per set, files saved, phone shows the result.
- Windows is the target OS (paths, Ctrl+C handling, firewall prompt on first run).
- v1.1 simulator scenarios (no hardware): device not plugged in, port busy, plugged in later,
  unplugged while idle, unplugged during a set, initialization failure. Unit tests for each
  state transition, auto re-detection and the manual "Detect again".
- v1.1 hardware check (user runs it; **no laser**): start the exe with the MIRA unplugged →
  "No device found"; plug in → "Initializing ..." → "Connected"; unplug → "Device disconnected";
  plug in again → reconnects (this verifies `software on` on re-plug); start with MIRA Cal DS
  open → "Device in use"; close the window → confirmation → MIRA shows its PIN screen.

## Environment
- Conda env **`sersapp`** (Python 3.11). Install with `pip install -r requirements.txt`.
- Tests: `python -m pytest -q` from the project root (this folder).
- `websockets` is required: without it uvicorn silently rejects WebSocket connections
  (FastAPI's TestClient does not notice — `tests/test_live_server.py` does).
- The console on this PC uses the GBK code page: keep console output ASCII (UI and files are UTF-8).
- **Build the exe** (from the project root; close any running SERS_App.exe first):
  `python -m PyInstaller packaging/SERS_App.spec --noconfirm --distpath dist --workpath build`
  → `dist/SERS_App/SERS_App.exe` (one-folder, windowed, ~70 MB). Then
  `powershell -ExecutionPolicy Bypass -File packaging\make_shortcut.ps1` (desktop shortcut "SERS App").
  The exe accepts the same flags as `python -m app.desktop` (`--simulate`, `--sim-unplugged`, `--port`, ...).
- **Rebuild the standards library** (after new standards): `pip install openpyxl` (development
  only), then `python -m app.standards.importer "../pesticides Raman raw data"
  --background "../pesticides Raman raw data/Sensor background.csv"` → writes
  `app/standards/library.json`; rebuild the exe. `tests/test_unmixing_validation.py` re-validates
  on the raw files when they are present (skipped otherwise).
- Never test the exe (or anything that sends `software on/off`) against the real MIRA yourself:
  `software off` forces a PIN login on the device. Use `--simulate`; the real run is the user's.

## Conventions
- Small, readable modules; type hints; docstrings on public functions.
- Log every device command and reply (excluding payload bytes) to `<log dir>/<date>.log`
  (default `Documents\SERS_App\logs`; data default `Documents\SERS_App\data`, see `app/paths.py`).
- Never modify files in `fixtures/` or `reference/`.
- UI text in English, concise; units always shown.
- Before large changes, outline the plan in a few lines and wait for confirmation.

## Milestones (do them in order, stop for review after each)
1. ✅ `protocol.py` + `simulator.py` + unit tests (no hardware).
2. ✅ `device.py` + `measurement.py` + `storage.py`, CLI smoke test in simulate mode.
3. ✅ FastAPI server + PC page (params, Start/Cancel, progress, plot, history, rename) in simulate mode.
4. ✅ Phone read-only view via WebSocket; localhost-only control enforcement.
5. ✅ User runs the hardware check on the real MIRA; fix issues. (Passed 2026-10-25: set 49.3 s,
   1077/1584 cm⁻¹ RSD 0.8/1.6 %, cancel and `software off` OK.)

v1.1 (desktop app):
6. ✅ Device detection states + auto/manual re-detection + unplug handling (worker, simulator
   scenarios, page status screens, disabled controls), in simulate mode.
7. ✅ pywebview desktop window: close confirmation, clean shutdown, single instance, phone address
   in the window, data/logs in `Documents\SERS_App\`.
8. PyInstaller build → `SERS_App.exe` + desktop shortcut; test the exe in simulate mode.
9. ✅ User runs the v1.1 hardware check (no laser); fix issues; record re-plug behaviour in PROTOCOL.md.
   (Passed 2026-10-25: no device → plug → Connected; unplug → Device disconnected; re-plug →
   reconnects, `software on` again harmless; close → `software off`, PIN screen. "Device in use"
   with MIRA Cal DS was **not** reproduced on hardware — skipped by the user; simulator-tested only.)

v1.2 (peak analysis):
10. ✅ `app/analysis.py` (windows, local baseline, parabola peak fit, counts/s, rep statistics,
    suggest peaks, ALS baseline) + presets storage + `peaks.csv`/meta + unit tests.
11. Page: preset selector and editor, Suggest peaks, plot markers, results table, re-analyse
    from History, baseline-corrected view toggle; phone shows results read-only. Rebuild the exe.
12. ✅ User hardware check (fires the laser — user runs it): 4-MBA with the "4-MBA" preset;
    averages 2 vs 1 to settle the averages rule; fix issues. (Passed 2026-10-25: 4-MBA preset,
    1077/1584 RSD 1.2/2.0 %; averages are averaged, not summed; Suggest, baseline view and phone OK.)

v1.3 (targets & UI):
13. ✅ Targets A–D in presets, target signal, references, x%, call, `targets.csv`/meta, API +
    tests. (References / call later removed by milestone 15.)
14. ✅ UI redesign: mock-ups agreed (rings, variant B); PC left navigation bar + phone view
    (status line, spectrum, ABCD rings); responsive for the lab PC's ~1280 px screen. Exe rebuilt.
15. Blind test by unmixing: standards import tool + `app/standards/library.json`; NNLS with
    t-test detection (t ≥ 5, noise ×3) and relative share; inconclusive check; 5 rings A–E; panel =
    choice of library substances; `targets.csv`/meta; remove references / Positive-Negative;
    tests incl. the held-out validation; rebuild the exe.
16. User check on the real MIRA (fires the laser): blind samples (single pesticides, mixtures,
    blank substrate) on PC and phone; confirm the standards' baseline correction matches ALS;
    check the inconclusive threshold (residual/noise 10) on real samples; fix issues.
