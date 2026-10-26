"use strict";
// Android phone layout (CLAUDE.md milestone 4): bottom tabs Measure / Analysis / History /
// Device, a set screen opened from History, folded parameters after a set, and the
// "The laser will fire 3 times" confirmation before Start.
//
// Active only inside the app (window.SersBridge); the PC page is unchanged. The page logic
// (app.js, peaks.js) is reused: this file wraps a few of its global functions and arranges
// the existing elements with CSS (body.android, data-tab, set-open, ...).

(() => {
  if (!window.SersBridge) return;
  const body = document.body;
  body.classList.add("android");
  setControlMode(true);  // everything on the phone is local (can_control is always true)

  const phone = {
    tab: "measure",
    setOpen: false,       // History: a set screen is open
    expanded: false,      // Measure: parameters unfolded although a set exists
    lastSetKey: null,     // fold again when a new set starts
    confirm: null,        // resolve() of the open start confirmation
    hadNoSet: true,       // the result cards were hidden (plot needs a resize when shown)
  };

  // ---------------------------------------------------------------- tabs

  const baseShowModule = showModule;
  showModule = function (name) {  // eslint-disable-line no-global-assign
    baseShowModule(name);
    phone.tab = MODULES.includes(name) ? name : "measure";
    if (phone.tab !== "history") phone.setOpen = false;
    // Measure shows the set being measured / measured last, not a set opened from History.
    if (phone.tab === "measure" && app.current && (!app.view || app.view.source !== "current")) {
      showView(viewFromCurrent(app.current));
    }
    layout();
  };

  for (const b of document.querySelectorAll("#tabbar .tab")) {
    b.addEventListener("click", () => {
      if (b.dataset.tab === "history") phone.setOpen = false;
      showModule(b.dataset.tab);
      window.scrollTo(0, 0);
    });
  }

  function layout() {
    body.dataset.tab = phone.tab;
    body.classList.toggle("set-open", phone.tab === "history" && phone.setOpen);
    for (const b of document.querySelectorAll("#tabbar .tab")) b.classList.toggle("active", b.dataset.tab === phone.tab);
    renderPhone();
    resizePlot();  // the plot's container changed (tab / set screen)
  }

  // Plotly measures its container when drawing; a plot drawn while hidden gets a default
  // width, so re-measure whenever it may have become visible.
  function resizePlot() {
    requestAnimationFrame(() => { try { Plotly.Plots.resize("plot"); } catch (_) { /* no plot yet */ } });
  }

  // ---------------------------------------------------------------- History → set screen

  const baseOpenSet = openSet;
  openSet = async function (folder) {  // eslint-disable-line no-global-assign
    await baseOpenSet(folder);
    if (app.view && app.view.folder === folder) {
      phone.setOpen = true;
      body.classList.remove("renaming");
      showModule("history");
      window.scrollTo(0, 0);
    }
  };

  function closeSet() {
    phone.setOpen = false;
    body.classList.remove("renaming");
    layout();
  }

  $("set-back").addEventListener("click", closeSet);
  $("set-rename").addEventListener("click", () => {
    const on = body.classList.toggle("renaming");
    if (on) { $("rename-input").focus(); $("rename-input").select(); }
  });
  $("rename-form").addEventListener("submit", () => body.classList.remove("renaming"));
  $("set-head").append($("rename-form"));  // the rename field sits under the set title

  // ---------------------------------------------------------------- share / export (milestone 5)

  // Python zips (raw files are only read), Kotlin opens the Android share sheet.
  async function shareZip(url, what) {
    toast(`Preparing ${what} ...`, 2000);
    try {
      const res = await api("POST", url);
      SersBridge.shareFile(res.path);
    } catch (e) {
      toast(e.message);
    }
  }
  $("set-share").addEventListener("click", () => {
    const v = app.view;
    if (v && v.folder) shareZip(`/api/sets/${encodeURIComponent(v.folder)}/export`, `${v.folder}.zip`);
  });
  $("btn-export-all").addEventListener("click", () => shareZip("/api/export", "a zip of all sets"));

  // Delete = move to SERS_App/trash/ (recoverable); asks first, not during a set.
  $("set-delete").addEventListener("click", async () => {
    const v = app.view;
    if (!v || !v.folder) return;
    if (!confirm(`Delete "${v.name}"?\n\nIt disappears from History. The files are moved to ` +
                 `the app's trash folder (SERS_App/trash) and can still be recovered.`)) return;
    try {
      await api("POST", `/api/sets/${encodeURIComponent(v.folder)}/delete`);
      closeSet();
      await loadHistory();
      toast(`Deleted ${v.name} (moved to trash)`);
    } catch (e) {
      toast(e.message);
    }
  });

  // ---------------------------------------------------------------- Analysis: raw / baseline

  $("an-tools").append($("btn-suggest"));
  const setBaseline = (on) => {
    $("tg-baseline").checked = on;
    onBaselineToggle();
  };
  $("seg-raw").addEventListener("click", () => setBaseline(false));
  $("seg-als").addEventListener("click", () => setBaseline(true));

  // ---------------------------------------------------------------- Measure: folded parameters

  $("p-summary").addEventListener("click", () => {
    if (app.state === "measuring") return;
    phone.expanded = true;
    renderPhone();
  });

  function paramsLine() {
    const p = readForm();
    const bits = [`Laser ${p.laser_power}`, `${p.int_time} s`, `${p.averages} avg`, `raster ${p.raster ? "on" : "off"}`];
    if (p.pause_s > 0) bits.push(`pause ${p.pause_s} s`);
    if (peaks.active) bits.push(peaks.active);
    bits.push($("p-name").value.trim() || "sample");
    return bits.join(" · ");
  }

  // ---------------------------------------------------------------- start confirmation

  window.sersConfirmStart = (name, p) => new Promise((resolve) => {
    const sim = app.simulated;
    $("cs-title").lastChild.textContent = sim ? " Start simulated set?" : " Start measurement?";
    $("cs-laser").hidden = sim;
    $("cs-safety").hidden = sim;
    $("cs-sim").hidden = !sim;
    $("cs-fire").textContent = sim ? "Run simulation" : "Fire laser";
    $("cs-time").textContent = fmtSeconds(estimateSet(p));
    // Pauses: the laser is off, but the next scan then fires by itself (safety note).
    $("cs-pause").hidden = sim || !(p.pause_s > 0);
    $("cs-pause").textContent = `Between scans it waits ${p.pause_s} s (laser off) so you can adjust the probe - ` +
      "then the laser fires again automatically. Keep hands out of the beam path when the countdown ends.";
    $("cs-params").replaceChildren(
      `Laser power ${p.laser_power} · ${p.int_time} s · ${p.averages} average${p.averages === 1 ? "" : "s"}` +
      ` · raster ${p.raster ? "on" : "off"}`, document.createElement("br"), "Sample: ",
      el("b", { textContent: name }));
    phone.confirm = resolve;
    $("confirm-start").hidden = false;
  });

  function answerConfirm(ok) {
    const resolve = phone.confirm;
    phone.confirm = null;
    $("confirm-start").hidden = true;
    if (resolve) resolve(ok);
  }
  $("cs-cancel").addEventListener("click", () => answerConfirm(false));
  $("cs-fire").addEventListener("click", () => answerConfirm(true));

  // ---------------------------------------------------------------- Android back gesture

  // Called by Kotlin before closing the app; true = handled here.
  window.__sersBack = () => {
    if (phone.confirm) { answerConfirm(false); return true; }
    if (peaks.editor) { closeEditor(); return true; }
    if (body.classList.contains("renaming")) { body.classList.remove("renaming"); return true; }
    if (phone.tab === "history" && phone.setOpen) { closeSet(); return true; }
    if (phone.tab !== "measure") { showModule("measure"); return true; }
    return false;
  };

  // ---------------------------------------------------------------- device details

  const baseRenderDevice = renderDevice;
  renderDevice = function (d) {  // eslint-disable-line no-global-assign
    baseRenderDevice(d);
    const rows = d && d.serial ? [
      ["Device", d.simulated ? "SIMULATOR" : d.port],
      ["Serial", d.serial],
      ["Firmware", d.firmware],
      ["Link", d.simulated ? "simulated" : "Bluetooth (SPP)"],
    ] : [];
    $("dev-kv").replaceChildren(...rows.flatMap(([k, v]) => [el("dt", { textContent: k }), el("dd", { textContent: v })]));
    // Status line: the short device name only.
    $("device-info").textContent = !d || !d.serial ? "" : d.simulated ? "SIMULATOR" : `…${String(d.serial).slice(-4)}`;
  };

  // Debug builds: the simulate-mode switch (native dialog) lives on the Device tab.
  if (SersBridge.isDebug && SersBridge.isDebug()) {
    const b = el("button", { id: "btn-debug", className: "btn btn-small", type: "button",
                             textContent: "Debug: simulate mode ..." });
    b.addEventListener("click", () => SersBridge.debugMenu());
    document.querySelector(".module[data-panel=device]").append(b);
  }

  // ---------------------------------------------------------------- render hooks

  // One statement in the status line (the pill colour carries the state); the message only
  // when it adds something ("Done in 98 s", an error, the Bluetooth steps).
  const STATUS_LABEL = { idle: "Ready", detecting: "Connecting", initializing: "Connecting",
                         no_device: "Not connected", disconnected: "Not connected",
                         busy: "Busy", error: "Error", offline: "App starting" };
  function statusLine() {
    const p = app.progress || {};
    const left = pauseLeft();
    $("status-pill").textContent = left != null
      ? `Waiting ${Math.ceil(left)} s`
      : app.state === "measuring"
      ? `Measuring ${Math.max(p.index || 0, 1)}/${p.n || N_SCANS}`
      : STATUS_LABEL[app.state] || app.state.replace("_", " ");
    const quiet = ["Connected", "Detecting device ...", "Initializing ..."].includes(app.message)
      || (app.state === "measuring" && /^(Measuring|Waiting) /.test(app.message));
    $("status-msg").textContent = quiet ? "" : app.message;
  }
  const baseRenderProgress = renderProgress;
  renderProgress = function () {  // eslint-disable-line no-global-assign
    baseRenderProgress();
    statusLine();
  };

  const baseRenderStatus = renderStatus;
  renderStatus = function () {  // eslint-disable-line no-global-assign
    baseRenderStatus();
    statusLine();
    $("tab-device-dot").className = `tab-dot ${$("rail-device-dot").className.replace("rail-dot", "").trim()}`;
    renderPhone();
  };

  // Explanations are useful once, noise for the 50th set: fold them behind "How to read".
  function howTo(label, ...nodes) {
    const d = el("details", { className: "howto" }, el("summary", { textContent: label }));
    nodes[0].before(d);
    d.append(...nodes);
    return d;
  }
  const anNotes = document.querySelector(".module[data-panel=analysis] > p.note");
  howTo("How screening works", anNotes, $("lib-info"));

  // Results card: verdict (the focal point) above the rings; short stats + folded legend below.
  const verdict = el("div", { id: "verdict", className: "verdict" });
  $("targets").before(verdict);
  const stats = el("span", { className: "screen-stats" });
  const meta = el("div", { className: "screen-meta" }, stats);
  $("screen-foot").after(meta);
  meta.append(howTo("How to read", $("screen-foot")));

  // Soft hyphens so long substance names wrap between syllables in the narrow ring columns
  // (the WebView has no hyphenation dictionary for `hyphens: auto`).
  const SYLLABLES = { "Acetamiprid": "Aceta-miprid", "Chlorantraniliprole": "Chlor-antra-nili-prole",
                      "Spirotetramat": "Spiro-tetra-mat", "Milbemycin oxime": "Milbe-mycin oxime" };
  function breakable(name) {
    const s = SYLLABLES[name];
    if (s) return s.replace(/-/g, "\u00ad");
    return name.replace(/\w{10,}/g, (w) => w.replace(/(.{5})(?=.{3})/g, "$1\u00ad"));
  }

  const baseRenderTargets = renderTargets;
  renderTargets = function (v) {  // eslint-disable-line no-global-assign
    baseRenderTargets(v);
    const u = v && v.status !== "running" && !v.unmixingError ? v.unmixing : null;
    verdict.replaceChildren();
    verdict.className = "verdict";
    meta.hidden = !u;
    if (!u) return;
    const trace = u.targets.filter((t) => t.status === "trace");
    const hits = u.targets.filter((t) => t.detected && t.status !== "trace");
    if (u.inconclusive) {
      verdict.classList.add("unknown");
      verdict.append(el("strong", { textContent: "Unknown signal" }),
                     el("span", { className: "verdict-sub", textContent: "not explained by the library" }));
    } else if (hits.length) {
      verdict.classList.add("hit");
      for (const t of hits) {
        verdict.append(el("span", { className: "verdict-item" }, tag(t.target),
          el("strong", { textContent: t.name }),
          el("span", { className: "verdict-share", textContent: `${Math.round(t.share_percent)} %` })));
      }
    } else {
      verdict.append(el("strong", { textContent: "No substance detected" }));
    }
    if (trace.length) {
      verdict.append(el("span", { className: "verdict-sub",
        textContent: `trace (uncertain): ${trace.map((t) => t.name).join(", ")}` }));
    }
    // Rings: detected ones carry the colour, the rest step back ("–" instead of "0%", "n.d.").
    const nodes = [...$("targets").querySelectorAll(".target")];
    u.targets.forEach((t, i) => {
      const node = nodes[i];
      const name = node && node.querySelector(".tname");
      if (name) name.textContent = breakable(t.name);
      if (!node || u.inconclusive) return;
      const st = t.status || (t.detected ? "detected" : "not detected");
      node.classList.toggle("quiet", st === "not detected");
      node.classList.toggle("hit", st === "detected");
      if (st === "not detected") {
        const label = node.querySelectorAll("svg text")[1];
        if (label) label.textContent = "–";
        const call = node.querySelector(".call");
        if (call) { call.textContent = "n.d."; call.title = "not detected"; }
      }
    });
    stats.textContent = `Residual/noise ${fmtNum(u.residual_ratio, 1)} · R² ${fmtNum(u.r2, 2)}`;
  };

  const baseRenderAnalysis = renderAnalysis;
  renderAnalysis = function (v) {  // eslint-disable-line no-global-assign
    baseRenderAnalysis(v);
    const note = $("analysis-box").querySelector(":scope > p.note");
    if (note) howTo("How peaks are measured", note);
  };

  const baseRenderView = renderView;
  renderView = function () {  // eslint-disable-line no-global-assign
    baseRenderView();
    renderPhone();
  };

  function renderPhone() {
    const c = app.current;
    // Fold the parameters once a set exists; a new set folds them again.
    const key = c ? `${c.folder || ""}|${c.status}` : null;
    if (c && c.status === "running" && key !== phone.lastSetKey) phone.expanded = false;
    phone.lastSetKey = key;
    const folded = app.state === "measuring" || (!!c && !phone.expanded);
    body.classList.toggle("params-folded", folded);
    body.dataset.state = app.state;
    body.classList.toggle("simulated", !!app.simulated);
    $("sim-banner").hidden = !app.simulated;
    $("p-summary").textContent = paramsLine();
    if (app.state !== "measuring") {
      const pen = el("span", { className: "edit" });
      pen.innerHTML = '<svg viewBox="0 0 24 24"><path d="M4 20h4L19 9l-4-4L4 16z"/><path d="M14 6l4 4"/></svg>';
      $("p-summary").append(pen);
    }
    if (body.classList.toggle("no-set", !app.view) === false && phone.hadNoSet) resizePlot();
    phone.hadNoSet = !app.view;

    const v = app.view;
    $("set-title").textContent = v ? v.name || "sample" : "";
    $("set-share").disabled = !(v && v.folder);
    $("set-delete").disabled = !(v && v.folder) || app.state === "measuring";
    $("btn-export-all").disabled = app.state === "measuring";
    const p = (v && v.params) || {};
    const sub = [];
    if (v && v.meta && v.meta.created) sub.push(fmtCreated(v.meta.created));
    if (p.laser_power != null) sub.push(`laser ${p.laser_power} · ${p.int_time} s · ${p.averages} avg · raster ${p.raster ? "on" : "off"}`);
    if (v) sub.push(`${v.reps.length}/${N_SCANS} scans`);
    if (v && v.status && !["complete", "running"].includes(v.status)) sub.push(v.status);
    if (v && v.meta && v.meta.device && v.meta.device.simulated) sub.unshift("SIMULATOR (not real data)");
    if (v && v.folder) sub.push(v.folder);
    $("set-sub").textContent = sub.join(" · ");
    $("seg-raw").classList.toggle("on", !peaks.baselineOn);
    $("seg-als").classList.toggle("on", peaks.baselineOn);
  }

  // When a set starts while another tab is open, Measure is where it shows.
  const baseHandleMessage = handleMessage;
  handleMessage = function (msg) {  // eslint-disable-line no-global-assign
    baseHandleMessage(msg);
    if (msg.type === "set_started" && phone.tab !== "measure") showModule("measure");
  };

  showModule(phone.tab);
})();
