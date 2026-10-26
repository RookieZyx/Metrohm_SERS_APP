"use strict";
// Analysis UI: blind-test screening (CLAUDE.md v1.3: standards library, panel, rings A–E) and
// peak presets (v1.2: editor, Suggest, re-analyse, results table, plot overlays), plus the
// ALS baseline-corrected view.
// Loaded before app.js; uses its globals (app, $, api, toast, renderView, ...) only inside functions.

const peaks = {
  presets: [],          // peak presets: [{name, windows: [{label, lo, hi}]}]
  active: null,         // active peak preset for the next sets (null = none)
  selected: null,       // peak preset selected in the Analysis panel
  editor: null,         // {oldName} while the editor is open
  library: [],          // standards: [{letter, name, peaks, provenance}]
  libraryVersion: null,
  screening: [],        // letters screened in the next sets ([] = off)
  baselineOn: false,
  baseline: { key: null, data: null, lam: null, p: null, pending: null },
};

// ------------------------------------------------------------------ helpers

function fmtNum(v, digits = 0) {
  return v == null || !isFinite(v) ? "-" : Number(v).toFixed(digits);
}

function fmtMeanSd(s, digits = 0) {
  if (!s) return "-";
  return s.sd == null ? fmtNum(s.mean, digits) : `${fmtNum(s.mean, digits)} ± ${fmtNum(s.sd, digits)}`;
}

function el(tag, props = {}, ...children) {
  const e = document.createElement(tag);
  Object.assign(e, props);
  e.append(...children);
  return e;
}

function tag(letter) {
  return el("span", { className: `tag ${letter ? "t" + letter : "tnone"}`, textContent: letter || "–" });
}

function presetByName(name) {
  return peaks.presets.find((p) => name && p.name.toLowerCase() === name.toLowerCase()) || null;
}

// ------------------------------------------------------------------ screening library (v1.3)

async function loadLibrary() {
  try {
    const res = await api("GET", "/api/library");
    peaks.library = res.substances;
    peaks.libraryVersion = res.version;
    peaks.screening = res.screening;
  } catch (e) {
    peaks.library = [];
    toast(`Standards library: ${e.message}`);
  }
  renderLibrary();
}

function renderLibrary() {
  const ul = $("lib-list");
  ul.replaceChildren();
  if (!peaks.library.length) ul.append(el("li", { className: "small muted", textContent: "No standards library." }));
  for (const s of peaks.library) {
    const cb = el("input", { type: "checkbox", checked: peaks.screening.includes(s.letter) });
    cb.disabled = app.state === "measuring";
    cb.addEventListener("change", onScreeningChange);
    cb.dataset.letter = s.letter;
    const text = el("span", { className: "ltext" }, el("span", { className: "lname", textContent: s.name }),
                    el("span", { className: "lpeaks", textContent: `${s.peaks.join(", ")} cm⁻¹` }));
    ul.append(el("li", {}, el("label", {}, cb, tag(s.letter), text)));
  }
  $("lib-info").textContent = peaks.libraryVersion
    ? `Library ${peaks.libraryVersion}: mean of ${(peaks.library[0] || {}).provenance ? peaks.library[0].provenance.n_spectra : "?"} spectra at the highest concentration per substance.`
    : "";
  const names = peaks.library.filter((s) => peaks.screening.includes(s.letter)).map((s) => s.letter);
  $("screen-summary").textContent = names.length ? `${names.join(" ")} (${names.length} standard${names.length === 1 ? "" : "s"})` : "off";
  $("btn-rescreen").disabled = !names.length || app.state === "measuring";
}

async function onScreeningChange() {
  const letters = [...document.querySelectorAll("#lib-list input[type=checkbox]")]
    .filter((c) => c.checked).map((c) => c.dataset.letter);
  try {
    const res = await api("POST", "/api/screening", { letters });
    peaks.screening = res.screening;
  } catch (e) {
    toast(e.message);
  }
  renderLibrary();
}

async function onRescreen() {
  const v = app.view;
  if (!v || !v.folder) return;
  try {
    const res = await api("POST", `/api/sets/${encodeURIComponent(v.folder)}/unmix`, { letters: peaks.screening });
    applyUnmixing(res.folder, res.unmixing);
    toast("Screening updated");
  } catch (e) {
    toast(e.message);
  }
}

function applyUnmixing(folder, unmixing) {
  const v = app.view;
  if (v && v.folder === folder) {
    v.unmixing = unmixing;
    v.unmixingError = null;
    if (v.meta) v.meta.unmixing = unmixing;
  }
  if (app.current && app.current.folder === folder) {
    app.current.unmixing = unmixing;
    app.current.unmixing_error = null;
  }
  renderView();
  loadHistory();
}

// ------------------------------------------------------------------ rings (PC + phone)

function ringSvg(t, inconclusive) {
  const size = 100, r = 42, c = 2 * Math.PI * r;
  const pct = inconclusive ? null : t.share_percent;
  const frac = pct == null ? 0 : pct / 100;
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${size} ${size}`);
  svg.setAttribute("width", "92");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `${t.target} ${t.name}: ${inconclusive ? "inconclusive" : Math.round(pct) + " %"}`);
  const mk = (tagName, attrs, text) => {
    const e = document.createElementNS(ns, tagName);
    for (const [k, val] of Object.entries(attrs)) e.setAttribute(k, val);
    if (text != null) e.textContent = text;
    svg.append(e);
  };
  mk("circle", { cx: 50, cy: 50, r, fill: "none", stroke: "var(--grid)", "stroke-width": 9 });
  if (frac > 0) {
    mk("circle", { cx: 50, cy: 50, r, fill: "none", stroke: `var(--t${t.target})`, "stroke-width": 9,
                   "stroke-linecap": frac >= 1 ? "butt" : "round",
                   "stroke-dasharray": `${(c * frac).toFixed(2)} ${c.toFixed(2)}`, transform: "rotate(-90 50 50)" });
  }
  mk("text", { x: 50, y: 37, "text-anchor": "middle", "font-size": 15, "font-weight": 700, fill: "var(--ink-2)" }, t.target);
  mk("text", { x: 50, y: 63, "text-anchor": "middle", "font-size": 22, "font-weight": 700, fill: "var(--ink)" },
     inconclusive ? "?" : `${Math.round(pct)}%`);
  return svg;
}

function renderTargets(v) {
  const box = $("targets");
  const note = $("screen-note");
  const foot = $("screen-foot");
  box.replaceChildren();
  note.textContent = "";
  note.className = "screen-note";
  foot.textContent = "";
  const u = v && v.unmixing;
  if (!v || !v.reps.length) {
    box.append(el("p", { className: "empty", textContent: v && v.status === "running" ? "Measuring ..." : "No measurement yet." }));
    return;
  }
  if (v.status === "running") {
    box.append(el("p", { className: "empty", textContent: "The result appears when the set is complete." }));
    return;
  }
  if (v.unmixingError) {
    box.append(el("p", { className: "error", textContent: v.unmixingError }));
    return;
  }
  if (!u) {
    box.append(el("p", { className: "empty", textContent: app.canControl
      ? "Not screened. Check standards under Analysis → Screening, then re-screen."
      : "This set was not screened." }));
    return;
  }
  const inconclusive = !!u.inconclusive;
  if (inconclusive) note.textContent = "Unknown signal — not explained by the library";
  else if (!u.any_detected) { note.textContent = "No substance detected"; note.className = "screen-note ok"; }
  for (const t of u.targets) {
    const st = t.status || (t.detected ? "detected" : "not detected");
    const status = inconclusive
      ? el("div", { className: "call none", textContent: "uncertain" })
      : el("div", { className: `call ${st === "detected" ? "pos" : st === "trace" ? "trace" : "neg"}`,
                    textContent: { detected: "▲ detected", trace: "◐ trace", "not detected": "● not detected" }[st],
                    title: st === "trace" ? `Detected, but below ${u.trace_share} % of the signal: uncertain (trace)` : "" });
    const node = el("div", { className: `target${inconclusive ? " inconclusive" : ""}` },
      ringSvg(t, inconclusive), el("div", { className: "tname", textContent: t.name, title: t.name }), status);
    node.title = `${t.name}: t = ${fmtNum(t.t_value, 1)}` + (t.detected ? `, share ${fmtNum(t.share_percent, 1)} %` : "") +
      (inconclusive ? " (inconclusive)" : "");
    box.append(node);
  }
  foot.textContent = `Detected if t ≥ ${u.t_threshold}; "trace" = detected but < ${u.trace_share} % (uncertain); ` +
    `x% = share of the detected substances' SERS signal ` +
    `(not of concentration). Residual / noise ${fmtNum(u.residual_ratio, 1)} (> ${u.unexplained_ratio} = inconclusive), ` +
    `R² ${fmtNum(u.r2, 2)}. Library ${u.library_version}.`;
}

// ------------------------------------------------------------------ peak presets list & editor

async function loadPresets() {
  try {
    const res = await api("GET", "/api/presets");
    peaks.presets = res.presets;
    peaks.active = res.active;
  } catch (e) {
    toast(`Presets: ${e.message}`);
    return;
  }
  if (!presetByName(peaks.selected)) peaks.selected = peaks.active || (peaks.presets[0] || {}).name || null;
  renderPresets();
}

function fillPresetSelect(select, value, noneLabel) {
  const keep = value ?? "";
  select.replaceChildren(el("option", { value: "", textContent: noneLabel }));
  for (const p of peaks.presets) select.append(el("option", { value: p.name, textContent: p.name }));
  select.value = keep;
  if (select.value !== keep) select.value = "";
}

function renderPresets() {
  fillPresetSelect($("p-preset"), peaks.active, "None");
  const ul = $("preset-list");
  ul.replaceChildren();
  if (!peaks.presets.length) ul.append(el("li", { className: "empty", textContent: "No presets yet" }));
  for (const p of peaks.presets) {
    const info = `${p.windows.length} peak${p.windows.length === 1 ? "" : "s"}`;
    const li = el("li", {}, el("span", { textContent: p.name }), el("span", { className: "pcount", textContent: info }));
    if (peaks.selected && p.name === peaks.selected) li.classList.add("selected");
    li.addEventListener("click", () => { peaks.selected = p.name; renderPresets(); });
    ul.append(li);
  }
  const has = !!presetByName(peaks.selected);
  $("btn-edit-preset").disabled = !has;
  $("btn-delete-preset").disabled = !has;
  renderSetTools(app.view);
}

async function onActivePresetChange() {
  const name = $("p-preset").value || null;
  try {
    await api("POST", "/api/preset", { name });
  } catch (e) {
    toast(e.message);
    fillPresetSelect($("p-preset"), peaks.active, "None");
  }
}

async function deleteSelectedPreset() {
  const name = peaks.selected;
  if (!name || !confirm(`Delete preset "${name}"?\n\nSaved sets keep their analysis results.`)) return;
  try {
    await api("POST", `/api/presets/${encodeURIComponent(name)}/delete`);
    if (peaks.editor && peaks.editor.oldName === name) closeEditor();
    peaks.selected = null;
  } catch (e) {
    toast(e.message);
  }
}

function editorRow(w = { label: "", lo: "", hi: "" }) {
  const mk = (cls, value, type = "text") => {
    const i = el("input", { className: cls, value: value ?? "", type });
    if (type === "number") { i.step = "1"; i.min = "400"; i.max = "2300"; }
    i.addEventListener("input", previewEditor);
    return i;
  };
  const rm = el("button", { className: "btn btn-small", type: "button", textContent: "×", title: "Remove" });
  const tr = el("tr", {},
    el("td", {}, mk("pe-label", w.label)),
    el("td", {}, mk("pe-lo", w.lo, "number")),
    el("td", {}, mk("pe-hi", w.hi, "number")),
    el("td", {}, rm));
  rm.addEventListener("click", () => { tr.remove(); previewEditor(); });
  return tr;
}

function openEditor(name, windows, isNew = false) {
  peaks.editor = { oldName: isNew ? null : name };
  $("pe-name").value = name || "";
  $("pe-rows").replaceChildren(...(windows.length ? windows : [{}]).map(editorRow));
  $("pe-error").hidden = true;
  $("preset-editor").hidden = false;
  showModule("analysis");
  $("pe-name").focus();
  previewEditor();
}

function closeEditor() {
  peaks.editor = null;
  $("preset-editor").hidden = true;
  renderView();
}

function editorWindows() {
  return [...$("pe-rows").querySelectorAll("tr")].map((tr) => ({
    label: tr.querySelector(".pe-label").value.trim(),
    lo: parseFloat(tr.querySelector(".pe-lo").value),
    hi: parseFloat(tr.querySelector(".pe-hi").value),
  }));
}

let previewTimer = null;
function previewEditor() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(renderView, 150);
}

async function saveEditor(ev) {
  ev.preventDefault();
  const body = { name: $("pe-name").value.trim(), windows: editorWindows(),
                 old_name: peaks.editor ? peaks.editor.oldName : null };
  try {
    await api("POST", "/api/presets", body);
    peaks.selected = body.name;
    toast(`Preset "${body.name}" saved`);
    closeEditor();
  } catch (e) {
    $("pe-error").textContent = e.message;
    $("pe-error").hidden = false;
  }
}

async function onSuggest() {
  const v = app.view;
  if (!v || !v.folder) { toast("Open a saved set first."); return; }
  try {
    const res = await api("GET", `/api/sets/${encodeURIComponent(v.folder)}/suggest`);
    if (!res.windows.length) { toast("No clear peaks found."); return; }
    openEditor("", res.windows, true);
    toast(`${res.windows.length} peaks suggested (from ${res.source}). Edit them, name the preset and save.`, 6000);
  } catch (e) {
    toast(e.message);
  }
}

async function onAnalyse() {
  const v = app.view;
  if (!v || !v.folder) return;
  const preset = $("an-preset").value || null;
  try {
    const res = await api("POST", `/api/sets/${encodeURIComponent(v.folder)}/analyse`, { preset });
    applyAnalysis(res.folder, res.analysis);
    toast(preset ? `Analysed with "${preset}"` : "Peak analysis removed");
  } catch (e) {
    toast(e.message);
  }
}

function applyAnalysis(folder, analysis) {
  const v = app.view;
  if (v && v.folder === folder) {
    v.analysis = analysis;
    v.analysisError = null;
    v.preset = analysis ? analysis.preset : null;
    if (v.meta) v.meta.analysis = analysis;
  }
  if (app.current && app.current.folder === folder) {
    app.current.analysis = analysis;
    app.current.analysis_error = null;
  }
  renderView();
  loadHistory();
}

function renderSetTools(v) {
  const usable = !!(v && v.folder && v.status !== "running");
  $("set-tools").hidden = !usable;
  $("set-tools-hint").hidden = usable;
  const busy = app.state === "measuring" || (v && v.status === "running");
  $("btn-suggest").disabled = busy || !usable;
  $("btn-analyse").disabled = busy;
  $("btn-rescreen").disabled = busy || !peaks.screening.length;
  if (document.activeElement !== $("an-preset")) {
    fillPresetSelect($("an-preset"), v && v.analysis ? v.analysis.preset : (peaks.active || ""), "No peak preset");
  }
}

// ------------------------------------------------------------------ peak results table (PC)

function renderAnalysis(v) {
  const box = $("analysis-box");
  box.replaceChildren();
  if (!v || v.status === "running") return;
  if (v.analysisError) {
    box.append(el("p", { className: "error", textContent: v.analysisError }));
    return;
  }
  const a = v.analysis;
  if (!a) return;
  const head = el("tr", {}, ...["Peak", "Position (cm⁻¹)", "Height (counts)", "RSD", "Height (counts/s)", "Fit"]
    .map((t) => el("th", { textContent: t })));
  const rows = a.summary.map((s, j) => {
    const fallback = a.reps.filter((rep) => rep[j].fit !== "parabola").length;
    return el("tr", {},
      el("td", {}, el("span", { textContent: s.label }),
        el("span", { className: "range", textContent: `${fmtNum(s.lo)}–${fmtNum(s.hi)}` })),
      el("td", { textContent: fmtMeanSd(s.position, 1) }),
      el("td", { textContent: fmtMeanSd(s.height_counts) }),
      el("td", { textContent: s.height_counts.rsd_percent == null ? "-" : `${fmtNum(s.height_counts.rsd_percent, 1)} %` }),
      el("td", { textContent: fmtMeanSd(s.height_cps) }),
      el("td", { textContent: fallback ? `max point (${fallback}/${a.reps.length})` : "parabola" }));
  });
  box.append(
    el("h3", { textContent: `Peaks - preset "${a.preset}"` }),
    el("table", {}, el("thead", {}, head), el("tbody", {}, ...rows)),
    el("p", { className: "note", textContent:
      `Mean ± SD over ${a.reps.length} scan${a.reps.length === 1 ? "" : "s"}. ` +
      "Height = baseline-corrected (straight line between the window edges); counts/s = counts ÷ integration time." +
      (a.analysed ? ` Analysed ${fmtCreated(a.analysed)}.` : "") }));
}

// ------------------------------------------------------------------ plot overlays

function overlayWindows(v) {
  // While editing a preset, preview the editor's windows; otherwise show the analysis windows.
  if (peaks.editor) {
    return { windows: editorWindows().filter((w) => isFinite(w.lo) && isFinite(w.hi) && w.hi > w.lo),
             preview: true };
  }
  return { windows: v.analysis ? v.analysis.windows : [], preview: false };
}

function windowShapes(v) {
  const { windows, preview } = overlayWindows(v);
  const accent = cssVar("--accent");
  const shapes = windows.map((w) => ({
    type: "rect", xref: "x", yref: "paper", x0: w.lo, x1: w.hi, y0: 0, y1: 1, layer: "below",
    fillcolor: accent, opacity: preview ? 0.06 : 0.1,
    line: preview ? { color: accent, width: 1, dash: "dot" } : { width: 0 } }));
  // Characteristic peaks of the substances detected by screening, in their colour.
  const u = v.unmixing;
  if (!peaks.editor && u && !u.inconclusive) {
    for (const t of u.targets.filter((t) => t.detected && t.status !== "trace")) {
      const s = peaks.library.find((x) => x.letter === t.target);
      if (!s) continue;
      for (const p of s.peaks) {
        shapes.push({ type: "line", xref: "x", yref: "paper", x0: p, x1: p, y0: 0, y1: 1, layer: "below",
                      line: { color: cssVar(`--t${t.target}`), width: 1.5, dash: "dash" }, opacity: 0.7 });
      }
    }
  }
  return shapes;
}

function peakMarkers(v, x, curve) {
  if (peaks.editor || !v.analysis || !curve || !x.length) return null;
  const xs = [], ys = [], text = [], hover = [];
  for (const s of v.analysis.summary) {
    const pos = s.position.mean;
    const i = Math.max(0, Math.min(x.length - 1, Math.round(pos - x[0])));
    xs.push(pos);
    ys.push(curve[i]);
    text.push(s.label);
    hover.push(`${s.label}: ${fmtNum(pos, 1)} cm⁻¹<br>height ${fmtMeanSd(s.height_counts)} counts`);
  }
  return { x: xs, y: ys, text, hovertext: hover, hoverinfo: "text", mode: "markers+text",
           textposition: "top center", name: "peaks", showlegend: false, cliponaxis: false,
           marker: { symbol: "triangle-down", size: 9, color: cssVar("--ink") },
           textfont: { color: cssVar("--ink-2"), size: 11 } };
}

// ------------------------------------------------------------------ baseline-corrected view

function baselineKey(v) {
  return `${v.folder || v.source}|${v.reps.length}|${v.mean ? 1 : 0}`;
}

// Returns {reps, mean} with the ALS baseline subtracted, or null while it is being computed.
function correctedSpectra(v) {
  if (!peaks.baselineOn || !v.reps.length) return null;
  const key = baselineKey(v);
  const b = peaks.baseline;
  if (b.key === key && b.data) {
    const sub = (y, z) => y.map((val, i) => val - z[i]);
    return { reps: v.reps.map((y, i) => sub(y, b.data[i])),
             mean: v.mean ? sub(v.mean, b.data[v.reps.length]) : null };
  }
  if (b.pending !== key) {
    b.pending = key;
    const spectra = v.mean ? [...v.reps, v.mean] : [...v.reps];
    api("POST", "/api/baseline", { spectra })
      .then((res) => {
        Object.assign(b, { key, data: res.baselines, lam: res.lam, p: res.p, pending: null });
        if (app.view && baselineKey(app.view) === key) renderView();
      })
      .catch((e) => { b.pending = null; toast(`Baseline: ${e.message}`); });
  }
  return null;
}

function onBaselineToggle() {
  peaks.baselineOn = $("tg-baseline").checked;
  renderView();
}

// ------------------------------------------------------------------ wiring

function initPeaks() {
  $("p-preset").addEventListener("change", onActivePresetChange);
  $("btn-new-preset").addEventListener("click", () => openEditor("", [], true));
  $("btn-edit-preset").addEventListener("click", () => {
    const p = presetByName(peaks.selected);
    if (p) openEditor(p.name, p.windows, false);
  });
  $("btn-delete-preset").addEventListener("click", deleteSelectedPreset);
  $("pe-add").addEventListener("click", () => { $("pe-rows").append(editorRow()); previewEditor(); });
  $("pe-cancel").addEventListener("click", closeEditor);
  $("pe-name").addEventListener("input", () => { $("pe-error").hidden = true; });
  $("preset-editor").addEventListener("submit", saveEditor);
  $("btn-suggest").addEventListener("click", onSuggest);
  $("btn-analyse").addEventListener("click", onAnalyse);
  $("btn-rescreen").addEventListener("click", onRescreen);
  $("btn-screen-edit").addEventListener("click", () => showModule("analysis"));
  $("tg-baseline").addEventListener("change", onBaselineToggle);
  loadLibrary();
  loadPresets();
}
