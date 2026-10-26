"use strict";
// SERS App page: live state over WebSocket, control via REST, Plotly result view.

const N_SCANS = 3;

// What the Device card shows for each worker state (CLAUDE.md v1.1).
const DEVICE_VIEW = {
  detecting:    { title: "Detecting device ...", hints: [] },
  no_device:    { title: "No device found",
                  hints: ["Check the USB cable.", "Is the MIRA switched on?",
                          "Detecting again automatically every 2 s."] },
  busy:         { title: "Device in use",
                  hints: ["Close MIRA Cal DS - only one program can use the MIRA.",
                          "Detecting again automatically every 2 s."] },
  initializing: { title: "Initializing ...", hints: [] },
  idle:         { title: "Connected", hints: [] },
  measuring:    { title: "Connected - measuring", hints: [] },
  disconnected: { title: "Device disconnected",
                  hints: ["Plug the USB cable back in.", "Detecting again automatically every 2 s."] },
  error:        { title: "Error", hints: ["Click Detect again to retry."] },
  offline:      { title: "App not reachable", hints: ["Retrying ..."] },
};

// Android with a real MIRA: Bluetooth instead of USB (PROTOCOL.md §8). The worker's message
// (Bluetooth off, not paired, Bluetooth Mode steps, ...) is shown as the first hint.
const BT_DEVICE_VIEW = {
  no_device:    { title: "MIRA not connected",
                  hints: ["Trying again automatically every 5 s."] },
  disconnected: { title: "MIRA disconnected",
                  hints: ["Reconnecting automatically every 5 s."] },
  error:        { title: "Error", hints: ["Tap Detect again to retry."] },
};
const isBluetooth = () => !!(window.SersBridge && window.SersBridge.isBluetooth && window.SersBridge.isBluetooth());
const DETECT_AGAIN_STATES = ["no_device", "busy", "disconnected", "error"];
const $ = (id) => document.getElementById(id);

const app = {
  state: "detecting",
  simulated: false,
  message: "",
  progress: {},
  params: null,
  current: null,      // set being measured / last measured (from the worker)
  view: null,         // what the plot shows: {source: "current"|"history", folder, ...}
  clockOffset: 0,     // server_time - local time, seconds
  progressAt: 0,      // local time (s) when progress was last received
  history: [],
  canControl: false,  // set by the server: true only on the PC (127.0.0.1)
};

// ------------------------------------------------------------------ helpers

const now = () => Date.now() / 1000;

function fmtSeconds(s) {
  if (s == null || !isFinite(s)) return "-";
  s = Math.max(0, s);
  if (s < 60) return `${s.toFixed(0)} s`;
  return `${Math.floor(s / 60)} min ${String(Math.round(s % 60)).padStart(2, "0")} s`;
}

function fmtCreated(iso) {
  return iso ? iso.replace("T", " ") : "";
}

function estimateSet(p) {
  // Same model as Params.set_estimate_s (PROTOCOL.md §6); + the link's extra time per scan
  // (Bluetooth packet download, §8.1), sent by the server in the snapshot.
  return N_SCANS * (14.5 + 1.65 * p.int_time + 4.2 * (p.averages - 1) + (app.scanExtraS || 0))
    + (N_SCANS - 1) * (p.pause_s || 0);
}

function toast(msg, ms = 4000) {
  const el = $("toast");
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(toast.t);
  toast.t = setTimeout(() => { el.hidden = true; }, ms);
}

// On Android the page talks to the Python core through window.SersBridge (Kotlin) instead of
// HTTP: request(id, method, path, body) -> window.__sersResolve(id, status, json).
const bridge = window.SersBridge || null;
const pending = new Map();
let nextRequestId = 0;

window.__sersResolve = (id, status, text) => {
  const p = pending.get(id);
  if (!p) return;
  pending.delete(id);
  let data = null;
  try { data = JSON.parse(text); } catch (_) { /* empty body */ }
  p.resolve({ ok: status >= 200 && status < 300, status, statusText: "", data });
};

function bridgeRequest(method, url, body) {
  return new Promise((resolve) => {
    const id = ++nextRequestId;
    pending.set(id, { resolve });
    bridge.request(id, method, url, body ? JSON.stringify(body) : "");
  });
}

async function httpRequest(method, url, body) {
  const headers = method === "GET" ? {} : { "X-SERS-Control": "1" };
  if (body) headers["Content-Type"] = "application/json";
  const res = await fetch(url, {
    method,
    headers,
    body: body ? JSON.stringify(body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty body */ }
  return { ok: res.ok, status: res.status, statusText: res.statusText, data };
}

async function api(method, url, body) {
  const res = await (bridge ? bridgeRequest : httpRequest)(method, url, body);
  const data = res.data;
  if (!res.ok) {
    let detail = data && data.detail;
    if (Array.isArray(detail)) detail = detail.map((d) => d.msg).join("; ");
    throw new Error(detail || `${res.status} ${res.statusText}`);
  }
  return data;
}

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

// ------------------------------------------------------------------ module navigation (PC)

const MODULES = ["device", "measure", "analysis", "history"];

function showModule(name) {
  if (!MODULES.includes(name)) name = "measure";
  for (const b of document.querySelectorAll(".rail-item")) b.classList.toggle("active", b.dataset.module === name);
  for (const sec of document.querySelectorAll(".module")) sec.hidden = sec.dataset.panel !== name;
  try { localStorage.setItem("sers.module", name); } catch (_) { /* private mode */ }
}

// ------------------------------------------------------------------ parameters form

function readForm() {
  return {
    laser_power: parseInt($("p-laser").value, 10),
    int_time: parseFloat($("p-int").value),
    averages: parseInt($("p-avg").value, 10),
    raster: $("p-raster").checked,
    pause_s: parseFloat($("p-pause").value || "0"),
  };
}

function validateForm(p) {
  if (!(p.int_time >= 0.1 && p.int_time <= 10)) return "Integration time must be 0.1-10 s.";
  if (!(Number.isInteger(p.averages) && p.averages >= 1 && p.averages <= 10)) return "Averages must be 1-10.";
  if (!(p.pause_s >= 0 && p.pause_s <= 10)) return "Pause between scans must be 0-10 s.";
  return null;
}

function writeForm(p) {
  const active = document.activeElement;
  const set = (el, v) => { if (el !== active) el.value = v; };
  set($("p-laser"), String(p.laser_power));
  set($("p-int"), String(p.int_time));
  set($("p-avg"), String(p.averages));
  $("p-raster").checked = p.raster;
  set($("p-pause"), String(p.pause_s ?? 0));
  updateEstimate();
}

function updateEstimate() {
  const p = readForm();
  const err = validateForm(p);
  $("estimate").textContent = err ? "-" : fmtSeconds(estimateSet(p));
  $("form-error").hidden = !err;
  $("form-error").textContent = err || "";
  return !err;
}

let paramsTimer = null;
function onParamsChanged() {
  if (!updateEstimate()) return;
  clearTimeout(paramsTimer);
  paramsTimer = setTimeout(async () => {
    try {
      await api("POST", "/api/params", readForm());
    } catch (e) {
      toast(e.message);
    }
  }, 300);
}

// ------------------------------------------------------------------ state & progress

function applyState(msg) {
  if (msg.state !== undefined) app.state = msg.state;
  if (msg.message !== undefined) app.message = msg.message;
  if (msg.progress !== undefined) {
    app.progress = msg.progress || {};
    app.progressAt = now();
  }
  if (msg.server_time) app.clockOffset = msg.server_time - now();
  if (msg.device) renderDevice(msg.device);
  renderStatus();
  renderProgress();
}

function renderDevice(d) {
  if (!d || !d.serial) { $("device-info").textContent = ""; return; }
  $("device-info").textContent = d.simulated
    ? `SIMULATOR (S/N ${d.serial}, FW ${d.firmware})`
    : `S/N ${d.serial} | FW ${d.firmware} | ${d.port}`;
}

function renderStatus() {
  const pill = $("status-pill");
  pill.className = `pill pill-${app.state}`;
  pill.textContent = app.state.replace("_", " ");
  $("status-msg").textContent = app.message;

  const bt = isBluetooth();
  const view = (bt && BT_DEVICE_VIEW[app.state]) || DEVICE_VIEW[app.state] || { title: app.state, hints: [] };
  $("device-title").textContent = view.title;
  const hints = [...view.hints];
  const showMessage = bt ? ["no_device", "error", "disconnected"] : ["error", "disconnected"];
  if (showMessage.includes(app.state) && app.message && app.message !== view.title) {
    hints.unshift(app.message);
  }
  $("device-hints").replaceChildren(...hints.map((h) => {
    const li = document.createElement("li"); li.textContent = h; return li;
  }));
  $("btn-detect").hidden = !DETECT_AGAIN_STATES.includes(app.state);
  $("btn-choose-mira").hidden = !bt || app.state === "measuring";
  $("sim-tools").hidden = !app.simulated;

  // Controls work only when the device is ready (CLAUDE.md v1.1).
  const measuring = app.state === "measuring";
  const ready = app.state === "idle";
  $("btn-start").disabled = !ready;
  $("btn-start").hidden = measuring;
  $("btn-cancel").hidden = !measuring;
  $("btn-cancel").disabled = !!(app.progress && app.progress.cancel_requested);
  const pausing = pauseLeft() != null;
  // In a pause, Cancel takes effect at once (no further scan); otherwise after the running scan.
  $("btn-cancel").textContent = pausing ? "Cancel set (no more scans)" : "Cancel after this scan";
  $("btn-next").hidden = !pausing;
  $("btn-next").disabled = !pausing;
  for (const el of $("params-form").elements) el.disabled = !ready;
  $("btn-rename").disabled = !ready;
  $("rename-input").disabled = !ready;
  renderSetTools(app.view);  // Suggest / Analyse depend on the state too

  renderLibrary();  // checkboxes are locked while measuring
  const dot = { idle: "ok", measuring: "work", detecting: "work", initializing: "work",
                busy: "busy", error: "err" }[app.state] || "";
  $("rail-device-dot").className = `rail-dot ${dot}`;
  renderPhoneStatus();
}

function renderPhoneStatus() {
  const pill = $("ps-pill");
  const p = app.progress || {};
  let text = app.state.replace("_", " ");
  if (app.state === "measuring") text = `scan ${Math.max(p.index || 0, 1)} / ${p.n || N_SCANS}`;
  else if (app.state === "idle") text = app.current && app.current.status && app.current.status !== "running" ? "Done" : "Ready";
  pill.className = `pill pill-${app.state}`;
  pill.textContent = text;
  $("ps-name").textContent = (app.view && app.view.name) || "SERS App";
}

function renderProgress() {
  const p = app.progress || {};
  const measuring = app.state === "measuring";
  if (!p.n) {
    $("progress-scan").textContent = "-";
    $("progress-elapsed").textContent = "-";
    $("progress-remaining").textContent = "-";
    $("progress-bar").style.width = "0";
    return;
  }
  const since = measuring ? now() - app.progressAt : 0;
  const elapsed = measuring && p.started_at
    ? now() + app.clockOffset - p.started_at
    : p.elapsed_s;
  const remaining = measuring ? Math.max(0, p.remaining_s - since) : 0;
  const shown = Math.max(p.index || 0, 1);
  const left = pauseLeft();
  $("progress-scan").textContent = left != null
    ? `waiting - scan ${(p.index || 0) + 1} in ${Math.ceil(left)} s`
    : measuring
    ? `scan ${shown} / ${p.n}`
    : `${(app.current && app.current.reps.length) || 0} / ${p.n} scans`;
  $("progress-elapsed").textContent = fmtSeconds(elapsed);
  $("progress-remaining").textContent = measuring ? fmtSeconds(remaining) : "-";
  const frac = measuring && elapsed + remaining > 0 ? elapsed / (elapsed + remaining) : (measuring ? 0 : 1);
  $("progress-bar").style.width = `${Math.min(100, frac * 100).toFixed(1)}%`;
}

setInterval(() => { if (app.state === "measuring") renderProgress(); }, 250);

// ------------------------------------------------------------------ view (plot + details)

function viewFromCurrent(c) {
  return {
    source: "current",
    folder: c.folder,
    name: c.name,
    status: c.status,
    error: c.error,
    params: c.params,
    meta: c.meta,
    x: c.x,
    reps: c.reps.map((r) => r.y),
    scanNumbers: c.reps.map((r) => r.scan_number),
    mean: c.mean,
    sd: c.sd,
    totalS: c.total_s,
    preset: c.preset,
    analysis: c.analysis || null,
    analysisError: c.analysis_error || null,
    unmixing: c.unmixing || null,
    unmixingError: c.unmixing_error || null,
  };
}

function viewFromSaved(d) {
  const m = d.meta;
  return {
    source: "history",
    folder: m.folder,
    name: m.name,
    status: m.status,
    error: m.error,
    params: m.params,
    meta: m,
    x: d.x,
    reps: d.reps,
    scanNumbers: m.scan_numbers,
    mean: d.mean,
    sd: d.sd,
    totalS: m.durations && m.durations.total_s,
    preset: m.analysis ? m.analysis.preset : null,
    analysis: m.analysis || null,
    analysisError: null,
    unmixing: m.unmixing || null,
    unmixingError: null,
  };
}

function showView(v) {
  app.view = v;
  renderView();
  renderHistory();
}

function renderView() {
  const v = app.view;
  if (!v) return;
  const running = v.status === "running";
  $("view-title").textContent = v.name || "sample";
  const sub = [];
  if (v.meta && v.meta.created) sub.push(fmtCreated(v.meta.created));
  if (v.folder) sub.push(v.folder);
  if (running) sub.push("measuring ...");
  else if (v.status && v.status !== "complete") sub.push(v.status.toUpperCase() + (v.error ? `: ${v.error}` : ""));
  $("view-sub").textContent = sub.join(" | ");

  $("rename-form").hidden = !v.folder;
  if (v.folder && document.activeElement !== $("rename-input")) $("rename-input").value = v.name;

  renderParamsUsed(v);
  renderPlot(v);
  renderAnalysis(v);
  renderTargets(v);
  renderSetTools(v);
  renderPhoneStatus();
}

function renderParamsUsed(v) {
  const p = v.params || {};
  const m = v.meta || {};
  const rows = [
    ["Laser power", p.laser_power != null ? `level ${p.laser_power}` : "-"],
    ["Integration", p.int_time != null ? `${p.int_time} s` : "-"],
    ["Averages", p.averages ?? "-"],
    ["Raster", p.raster == null ? "-" : (p.raster ? "on" : "off")],
    ["Scans", `${v.reps.length} / ${N_SCANS}`],
    ["Scan numbers", (v.scanNumbers || []).join(", ") || "-"],
    ["Total time", v.totalS != null ? fmtSeconds(v.totalS) : "-"],
  ];
  const presetName = v.analysis ? v.analysis.preset : v.preset;
  rows.push(["Peak preset", presetName || "none"]);
  rows.push(["Screening", v.unmixing ? v.unmixing.panel.join(" ") : "off"]);
  if (peaks.baselineOn) {
    const b = peaks.baseline;
    rows.push(["Baseline view", b.lam ? `ALS λ = ${b.lam.toExponential(0)}, p = ${b.p}` : "computing ..."]);
  }
  if (m.device && m.device.serial) rows.push(["Device S/N", m.device.serial]);
  if (m.device && m.device.simulated) rows.push(["Source", "SIMULATOR (not real data)"]);
  if (v.mean == null && v.reps.length && !(v.status === "running")) rows.push(["Mean ± SD", "needs ≥ 2 scans"]);
  const dl = $("view-params");
  dl.replaceChildren();
  for (const [k, val] of rows) {
    const dt = document.createElement("dt"); dt.textContent = k;
    const dd = document.createElement("dd"); dd.textContent = val;
    dl.append(dt, dd);
  }
}

function renderPlot(v) {
  const ink = cssVar("--ink"), ink2 = cssVar("--ink-2"), grid = cssVar("--grid"), axis = cssVar("--axis");
  const series = [cssVar("--series-1"), cssVar("--series-2"), cssVar("--series-3")];
  const traces = [];
  const corr = correctedSpectra(v);  // ALS baseline-corrected view (display only), or null
  // Only 400-1800 cm-1 is meaningful (user); the rest (e.g. the ~2094 artefact) is not plotted.
  const xAll = v.x || [];
  const i0 = Math.max(0, xAll.findIndex((q) => q >= 400));
  const iEnd = xAll.findIndex((q) => q > 1800);
  const cut = (arr) => (arr ? arr.slice(i0, iEnd < 0 ? arr.length : iEnd) : arr);
  const x = cut(xAll);
  const reps = (corr ? corr.reps : v.reps).map(cut);
  const mean = cut(corr ? corr.mean : v.mean);
  const sd = cut(v.sd);
  const hasMean = mean && sd && reps.length >= 2;
  const compact = !app.canControl || document.body.classList.contains("android");  // phone: mean ± SD only, no legend

  if (hasMean) {
    const lo = mean.map((m, i) => m - sd[i]);
    const hi = mean.map((m, i) => m + sd[i]);
    traces.push({ x, y: lo, mode: "lines", line: { width: 0 }, hoverinfo: "skip",
                  showlegend: false, legendgroup: "sd" });
    traces.push({ x, y: hi, mode: "lines", line: { width: 0 }, fill: "tonexty",
                  fillcolor: cssVar("--band"), name: "± SD", legendgroup: "sd", hoverinfo: "skip" });
  }
  if (!(compact && hasMean)) reps.forEach((y, i) => {
    traces.push({ x, y, mode: "lines", name: `rep ${i + 1}`,
                  line: { width: 1.2, color: series[i % series.length] },
                  opacity: hasMean ? 0.75 : 1,
                  hovertemplate: "%{y:.0f}" });
  });
  if (hasMean) {
    traces.push({ x, y: mean, mode: "lines", name: "mean",
                  line: { width: 2, color: ink }, hovertemplate: "%{y:.0f}" });
  }
  const markers = compact ? null : peakMarkers(v, x, hasMean ? mean : reps[0]);
  if (markers) traces.push(markers);

  const layout = {
    margin: compact ? { l: 46, r: 8, t: 8, b: 40 } : { l: 70, r: 16, t: 36, b: 56 },
    paper_bgcolor: "rgba(0,0,0,0)",
    plot_bgcolor: "rgba(0,0,0,0)",
    font: { family: "system-ui, -apple-system, Segoe UI, sans-serif", color: ink2, size: compact ? 10 : 12 },
    showlegend: !compact,
    hovermode: "x unified",
    legend: { orientation: "h", x: 0, y: 1.02, yanchor: "bottom" },
    xaxis: { title: { text: "Raman shift (cm⁻¹)" }, gridcolor: grid, linecolor: axis,
             zeroline: false, range: [400, 1800] },  // analysis range
    yaxis: { title: { text: compact ? "" : (corr ? "Intensity − ALS baseline (counts)" : "Intensity (counts)") },
             gridcolor: grid, linecolor: axis, zeroline: !!corr, zerolinecolor: axis,
             rangemode: corr ? "normal" : "tozero" },
    shapes: windowShapes(v),
    uirevision: `${v.folder || v.source}|${peaks.baselineOn}`,  // keep zoom while spectra arrive
  };
  if (!x.length) {
    layout.annotations = [{ text: v.status === "running" ? "Waiting for scan 1 ..." : "No spectra",
                            showarrow: false, xref: "paper", yref: "paper", x: 0.5, y: 0.5,
                            font: { size: 14, color: ink2 } }];
  }
  Plotly.react("plot", traces, layout, { responsive: true, displaylogo: false,
                                          displayModeBar: compact ? false : "hover" });
}

// ------------------------------------------------------------------ history

async function loadHistory() {
  try {
    app.history = await api("GET", "/api/history");
  } catch (e) {
    toast(`History: ${e.message}`);
    return;
  }
  renderHistory();
}

function renderHistory() {
  const ul = $("history");
  ul.replaceChildren();
  if (!app.history.length) {
    const li = document.createElement("li");
    li.className = "empty";
    li.textContent = "No saved sets yet";
    ul.append(li);
    return;
  }
  for (const m of app.history) {
    const li = document.createElement("li");
    if (app.view && app.view.folder === m.folder) li.classList.add("active");
    const left = document.createElement("div");
    const name = document.createElement("div");
    name.className = "name";
    name.textContent = m.name;
    left.append(name);
    // Detected substances as coloured letters, then trace / peak preset as text.
    const line = el("div", { className: "tag-line" });
    if (m.unmixing) {
      const det = m.unmixing.targets.filter((t) => t.detected && t.status !== "trace").map((t) => t.target);
      const tr = m.unmixing.targets.filter((t) => t.status === "trace").map((t) => t.target);
      if (m.unmixing.inconclusive) line.append("screen: ?");
      else if (det.length) line.append(...det.map(tag));
      else line.append("no substance detected");
      if (tr.length) line.append(` trace ${tr.join(" ")}`);
    }
    if (m.analysis && m.analysis.preset) line.append(`${m.unmixing ? " · " : ""}peaks: ${m.analysis.preset}`);
    if (line.childNodes.length) left.append(line);
    if (m.device && m.device.simulated) {
      left.append(el("div", { className: "tag-sim", textContent: "SIM - simulator, not a real measurement" }));
    }
    if (m.status && m.status !== "complete") {
      const tag = document.createElement("div");
      tag.className = "tag-warn";
      tag.textContent = `${m.status} (${m.n_completed}/${m.n_planned})`;
      left.append(tag);
    }
    const when = document.createElement("div");
    when.className = "when";
    when.textContent = fmtCreated(m.created);
    li.append(left, when);
    li.addEventListener("click", () => openSet(m.folder));
    ul.append(li);
  }
}

async function openSet(folder) {
  if (app.current && app.current.folder === folder) {
    showView(viewFromCurrent(app.current));
    return;
  }
  try {
    showView(viewFromSaved(await api("GET", `/api/sets/${encodeURIComponent(folder)}`)));
  } catch (e) {
    toast(e.message);
  }
}

function renderPhoneUrl(url) {
  for (const id of ["phone-url", "top-phone-url"]) {
    const el = $(id);
    el.hidden = !url;
    if (!url) continue;
    el.replaceChildren("Phone (same Wi-Fi): ");
    const b = document.createElement("strong");
    b.textContent = url;
    el.append(b);
  }
}

// ------------------------------------------------------------------ control vs view

function setControlMode(canControl) {
  app.canControl = canControl;
  document.body.classList.toggle("viewer", !canControl);
  $("viewer-badge").hidden = canControl;
}

// ------------------------------------------------------------------ WebSocket

function handleMessage(msg) {
  switch (msg.type) {
    case "snapshot":
      setControlMode(!!msg.can_control);
      app.simulated = !!msg.simulated;
      app.scanExtraS = msg.scan_extra_s || 0;  // before writeForm: it updates the estimate
      renderPhoneUrl(msg.phone_url);
      app.current = msg.current;  // before applyState: progress text uses it
      applyState(msg);
      app.params = msg.params;
      writeForm(msg.params);
      peaks.active = msg.preset;
      renderPresets();
      if (msg.screening) { peaks.screening = msg.screening; renderLibrary(); }
      if (app.current && (!app.view || app.view.source === "current" || app.current.status === "running")) {
        showView(viewFromCurrent(app.current));
      }
      break;
    case "state":
      applyState(msg);
      break;
    case "params":
      app.params = msg.params;
      writeForm(msg.params);
      break;
    case "preset":
      peaks.active = msg.preset;
      if (msg.preset) peaks.selected = msg.preset;  // Analysis panel follows the chosen preset
      renderPresets();
      break;
    case "screening":
      peaks.screening = msg.screening;
      renderLibrary();
      break;
    case "unmixing_changed":
      applyUnmixing(msg.folder, msg.unmixing);
      break;
    case "presets_changed":
      loadPresets();
      break;
    case "analysis_changed":
      applyAnalysis(msg.folder, msg.analysis);
      break;
    case "set_started":
      app.current = msg.current;
      showView(viewFromCurrent(app.current));
      break;
    case "spectrum": {
      if (!app.current) break;
      app.current.x = msg.x;
      if (!app.current.reps.some((r) => r.index === msg.rep.index)) app.current.reps.push(msg.rep);
      if (!app.view || app.view.source === "current") showView(viewFromCurrent(app.current));
      renderProgress();
      break;
    }
    case "set_done":
      app.current = msg.current;
      if (!app.view || app.view.source === "current") showView(viewFromCurrent(app.current));
      if (msg.current.status === "error") toast(`Measurement stopped: ${msg.current.error}`, 8000);
      else if (msg.current.analysis_error) toast(msg.current.analysis_error, 8000);
      else if (msg.current.unmixing_error) toast(msg.current.unmixing_error, 8000);
      break;
    case "history_changed":
      if (msg.deleted) {  // moved to trash (Android): forget it everywhere
        if (app.current && app.current.folder === msg.deleted) app.current = null;
        if (app.view && app.view.folder === msg.deleted) app.view = null;
      }
      if (msg.renamed && app.view && app.view.folder === msg.renamed.from) {
        app.view.folder = msg.renamed.to;
        app.view.name = msg.renamed.to.slice(16);
        if (app.view.meta) { app.view.meta.folder = app.view.folder; app.view.meta.name = app.view.name; }
        renderView();
      }
      if (msg.renamed && app.current && app.current.folder === msg.renamed.from) {
        app.current.folder = msg.renamed.to;
        app.current.name = msg.renamed.to.slice(16);
      }
      loadHistory();
      break;
  }
}

function connectWs() {
  if (bridge) {
    // Worker events arrive as window.__sersEvent(json); the first one is a snapshot.
    window.__sersEvent = (text) => handleMessage(JSON.parse(text));
    bridge.subscribe();
    return;
  }
  const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.onmessage = (ev) => handleMessage(JSON.parse(ev.data));
  ws.onclose = () => {
    applyState({ state: "offline", message: "Lost connection to the app - retrying ..." });
    setTimeout(connectWs, 2000);
  };
}

// ------------------------------------------------------------------ controls

async function onStart() {
  if (!updateEstimate()) return;
  const name = $("p-name").value.trim() || "sample";
  // Android: "The laser will fire 3 times" must be confirmed first (phone.js).
  if (window.sersConfirmStart && !(await window.sersConfirmStart(name, readForm()))) return;
  $("btn-start").disabled = true;
  try {
    // The new set and its spectra arrive over the WebSocket (set_started, spectrum, ...).
    applyState(await api("POST", "/api/start", { name, params: readForm() }));
  } catch (e) {
    toast(e.message);
    renderStatus();
  }
}

async function onCancel() {
  $("btn-cancel").disabled = true;
  try {
    await api("POST", "/api/cancel");
  } catch (e) {
    toast(e.message);
  }
}

// Between scans: end the pause now (the next scan fires at once).
async function onNext() {
  $("btn-next").disabled = true;
  try {
    await api("POST", "/api/next");
  } catch (e) {
    toast(e.message);
  }
}

// Seconds left in the pause between scans, or null when not pausing.
function pauseLeft() {
  const until = app.state === "measuring" && app.progress && app.progress.waiting_until;
  return until ? Math.max(0, until - (now() + app.clockOffset)) : null;
}

async function onDetect() {
  try {
    await api("POST", "/api/detect");
  } catch (e) {
    toast(e.message);
  }
}

async function onSim(ev) {
  const action = ev.target.dataset.sim;
  if (!action) return;
  try {
    await api("POST", `/api/sim/${action}`);
  } catch (e) {
    toast(e.message);
  }
}

async function onRename(ev) {
  ev.preventDefault();
  const v = app.view;
  if (!v || !v.folder) return;
  const name = $("rename-input").value.trim();
  if (!name) return;
  try {
    const res = await api("POST", `/api/sets/${encodeURIComponent(v.folder)}/rename`, { name });
    v.folder = res.folder;
    v.name = res.name;
    if (v.meta) { v.meta.folder = res.folder; v.meta.name = res.name; }
    $("rename-input").blur();
    renderView();
    toast(`Renamed to ${res.folder}`);
  } catch (e) {
    toast(e.message);
  }
}

function init() {
  for (const id of ["p-laser", "p-int", "p-avg", "p-raster", "p-pause"]) {
    $(id).addEventListener("change", onParamsChanged);
    $(id).addEventListener("input", updateEstimate);
  }
  $("params-form").addEventListener("submit", (e) => e.preventDefault());
  $("btn-start").addEventListener("click", onStart);
  $("btn-cancel").addEventListener("click", onCancel);
  $("btn-next").addEventListener("click", onNext);
  $("btn-detect").addEventListener("click", onDetect);
  $("btn-choose-mira").addEventListener("click", () => window.SersBridge.chooseMira());
  $("sim-tools").addEventListener("click", onSim);
  $("btn-refresh").addEventListener("click", loadHistory);
  $("rename-form").addEventListener("submit", onRename);
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", renderView);
  for (const b of document.querySelectorAll(".rail-item")) {
    b.addEventListener("click", () => showModule(b.dataset.module));
  }
  let saved = null;
  try { saved = localStorage.getItem("sers.module"); } catch (_) { /* private mode */ }
  showModule(saved || "measure");
  initPeaks();
  updateEstimate();
  loadHistory();
  connectWs();
}

init();
