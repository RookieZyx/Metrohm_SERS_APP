"""Static phone mock-ups (412 px wide) for milestone 4. Writes docs/phone_mockups/*.html."""
import csv, math, pathlib, sys
OUT = pathlib.Path(sys.argv[1]); rows = list(csv.DictReader(open(sys.argv[2])))
xs = [float(r["wavenumber"]) for r in rows]; ms = [float(r["mean"]) for r in rows]; sds = [float(r["sd"]) for r in rows]

def spectrum(w=372, h=200, windows=(), baseline=False):
    x0, x1 = 400, 2300; y1 = max(ms) * 1.08
    def X(x): return 34 + (x - x0) / (x1 - x0) * (w - 44)
    def Y(y): return h - 26 - y / y1 * (h - 36)
    pts = [(x, m) for x, m in zip(xs, ms) if x0 <= x <= x1][::3]
    if baseline:
        base = sorted(ms)[len(ms)//5]; pts = [(x, max(0, m - base * (1.1 - (x - 400) / 4000))) for x, m in pts]
    line = " ".join(f"{X(x):.1f},{Y(m):.1f}" for x, m in pts)
    up = [(x, m + s) for x, m, s in zip(xs, ms, sds) if x0 <= x <= x1][::3]
    lo = [(x, m - s) for x, m, s in zip(xs, ms, sds) if x0 <= x <= x1][::3]
    band = "" if baseline else "M" + " L".join(f"{X(x):.1f},{Y(m):.1f}" for x, m in up) + " L" + " L".join(f"{X(x):.1f},{Y(m):.1f}" for x, m in reversed(lo)) + "Z"
    g = "".join(f'<line x1="{X(t):.1f}" x2="{X(t):.1f}" y1="8" y2="{h-26}" stroke="var(--grid)"/><text x="{X(t):.1f}" y="{h-12}" font-size="10" text-anchor="middle" fill="var(--ink-2)">{t}</text>' for t in (500, 1000, 1500, 2000))
    g += "".join(f'<line x1="34" x2="{w-10}" y1="{Y(t):.1f}" y2="{Y(t):.1f}" stroke="var(--grid)"/><text x="30" y="{Y(t)+3:.1f}" font-size="10" text-anchor="end" fill="var(--ink-2)">{t}</text>' for t in range(0, int(y1), 1000))
    win = "".join(f'<rect x="{X(a):.1f}" width="{X(b)-X(a):.1f}" y="8" height="{h-34}" fill="var(--t{c})" opacity=".16"/>' for a, b, c in windows)
    return (f'<svg viewBox="0 0 {w} {h}" width="100%">{g}{win}<path d="{band}" fill="var(--band)"/>'
            f'<polyline points="{line}" fill="none" stroke="var(--ink)" stroke-width="1.3"/>'
            f'<text x="{w/2+12}" y="{h-1}" font-size="10" text-anchor="middle" fill="var(--ink-2)">Raman shift (cm⁻¹)</text></svg>')

def ring(letter, pct, inconclusive=False, size=58):
    r, c = 42, 2 * math.pi * 42; frac = 0 if (inconclusive or pct is None) else pct / 100
    arc = (f'<circle cx="50" cy="50" r="{r}" fill="none" stroke="var(--t{letter})" stroke-width="9" stroke-linecap="{"butt" if frac >= 1 else "round"}" '
           f'stroke-dasharray="{c*frac:.2f} {c:.2f}" transform="rotate(-90 50 50)"/>') if frac > 0 else ""
    txt = "?" if inconclusive else f"{round(pct)}%"
    return (f'<svg viewBox="0 0 100 100" width="{size}"{" style=opacity:.55" if inconclusive else ""}><circle cx="50" cy="50" r="{r}" fill="none" stroke="var(--grid)" stroke-width="9"/>{arc}'
            f'<text x="50" y="37" text-anchor="middle" font-size="15" font-weight="700" fill="var(--ink-2)">{letter}</text>'
            f'<text x="50" y="63" text-anchor="middle" font-size="22" font-weight="700" fill="var(--ink)">{txt}</text></svg>')

TARGETS = [("A", "Acetamiprid", 72, "detected"), ("B", "Chlorantraniliprole", 0, "not detected"),
           ("C", "Milbemycin oxime", 25, "detected"), ("D", "Spirotetramat", 3, "trace"), ("E", "Thiram", 0, "not detected")]
CALL = {"detected": ('pos', '▲ detected'), "trace": ('trace', '◐ trace'), "not detected": ('neg', '● not detected')}
def rings(inconclusive=False):
    cells = "".join(f'<div class="target">{ring(l, p, inconclusive)}<div class="tname">{n}</div>'
                    f'<div class="call {"none" if inconclusive else CALL[s][0]}">{"uncertain" if inconclusive else CALL[s][1]}</div></div>' for l, n, p, s in TARGETS)
    return f'<div class="targets">{cells}</div>'

PEAKS = """<table class="peaks"><tr><th>Peak</th><th>Position (cm⁻¹)</th><th>Height (counts)</th><th>RSD</th></tr>
<tr><td>1077</td><td>1076.6 ± 0.1</td><td>3616 ± 38</td><td>1.0 %</td></tr>
<tr><td>1584</td><td>1584.0 ± 0.3</td><td>2628 ± 37</td><td>1.4 %</td></tr></table>"""

ICON = {"measure": '<circle cx="12" cy="12" r="8"/><path d="M10 9l5 3-5 3z"/>',
        "analysis": '<path d="M3 20h18"/><path d="M5 16l4-7 3 4 3-8 4 11"/>',
        "history": '<circle cx="12" cy="12" r="8"/><path d="M12 8v4l3 2"/>',
        "device": '<rect x="6" y="3" width="12" height="18" rx="2"/><circle cx="12" cy="16" r="1.5"/><path d="M9 7h6"/>'}
def tabs(active, dot="ok"):
    out = ""
    for k in ("measure", "analysis", "history", "device"):
        d = f'<span class="tdot {dot}"></span>' if k == "device" else ""
        out += f'<button class="tab{" active" if k == active else ""}">{d}<svg viewBox="0 0 24 24">{ICON[k]}</svg>{k.capitalize()}</button>'
    return f'<nav class="tabbar">{out}</nav>'

def status(state="idle", text="Connected", name="MIRA DS …2531"):
    return (f'<header class="status"><span class="pill pill-{state}">{state}</span><span class="smsg">{text}</span>'
            f'<span class="sdev">{name}</span></header>')

CSS = """
:root{--page:#f9f9f7;--surface:#fcfcfb;--ink:#0b0b0b;--ink-2:#52514e;--muted:#898781;--grid:#e1e0d9;--border:rgba(11,11,11,.10);
--band:rgba(11,11,11,.12);--accent:#2a78d6;--good:#0ca30c;--warning:#fab219;--critical:#d03b3b;
--tA:#2a78d6;--tB:#eb6834;--tC:#1baf7a;--tD:#eda100;--tE:#e87ba4;--rail:#1b2a3a;font-family:Roboto,system-ui,sans-serif}
*{box-sizing:border-box}body{margin:0;background:#e8e7e2;font-size:14px;color:var(--ink)}
.phone{width:412px;height:892px;background:var(--page);position:relative;overflow:hidden;display:flex;flex-direction:column}
.status{display:flex;align-items:center;gap:8px;padding:10px 14px;background:var(--surface);border-bottom:1px solid var(--border)}
.pill{display:inline-flex;align-items:center;gap:6px;padding:2px 10px;border-radius:999px;border:1px solid var(--border);font-weight:600;font-size:13px}
.pill:before{content:"";width:8px;height:8px;border-radius:50%;background:var(--muted)}
.pill-idle:before{background:var(--good)}.pill-measuring:before{background:var(--accent)}.pill-disconnected:before{background:var(--muted)}
.smsg{color:var(--ink-2);font-size:13px;flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.sdev{color:var(--muted);font-size:12px}
.scroll{flex:1;overflow:hidden;padding:12px 12px 16px}
.card{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:12px;margin-bottom:12px}
h2{font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:var(--ink-2);margin:0 0 8px}
.settitle{display:flex;align-items:baseline;gap:8px;margin-bottom:4px}.settitle b{font-size:16px}.sub{color:var(--muted);font-size:12px}
.params{display:grid;grid-template-columns:1fr 1fr;gap:8px 10px}
.params label{display:flex;flex-direction:column;font-size:12px;color:var(--ink-2);gap:3px}
.params .full{grid-column:1/-1}
.in{border:1px solid var(--border);border-radius:8px;padding:8px 10px;background:#fff;font-size:15px;color:var(--ink);display:flex;justify-content:space-between}
.est{font-size:13px;color:var(--ink-2);margin:10px 0 0}.est b{color:var(--ink)}
.btn{border:1px solid var(--border);background:var(--surface);border-radius:10px;padding:8px 12px;font-size:14px;color:var(--ink);font-weight:500}
.btn.primary{background:var(--accent);color:#fff;border:none;font-weight:600}.btn.wide{width:100%;padding:14px;font-size:16px;margin-top:10px}
.btn.small{padding:6px 10px;font-size:13px}.btn.ghost{color:var(--critical)}
.targets{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:2px}
.target{display:flex;flex-direction:column;align-items:center;text-align:center;gap:2px}
.tname{font-size:10.5px;color:var(--ink-2);line-height:1.15;min-height:26px;overflow-wrap:anywhere;max-width:100%}
.call{font-size:11px;font-weight:600}.call.pos{color:var(--critical)}.call.trace{color:#b07800}.call.neg{color:var(--ink-2);font-weight:500}.call.none{color:var(--muted)}
.note{font-size:11px;color:var(--muted);margin:8px 0 0}
table.peaks{width:100%;border-collapse:collapse;font-size:12.5px}table.peaks th{color:var(--muted);font-weight:500;text-align:right;padding:4px}
table.peaks td{text-align:right;padding:5px 4px;border-top:1px solid var(--border)}table.peaks td:first-child,table.peaks th:first-child{text-align:left}
.tabbar{display:flex;background:var(--surface);border-top:1px solid var(--border);padding:6px 0 10px}
.tab{flex:1;border:none;background:none;display:flex;flex-direction:column;align-items:center;gap:2px;font-size:12px;color:var(--muted);position:relative}
.tab svg{width:24px;height:24px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.tab.active{color:var(--accent);font-weight:600}.tab.active svg{background:rgba(42,120,214,.12);border-radius:12px;padding:2px 14px;width:56px;box-sizing:border-box}
.tdot{position:absolute;top:0;left:56%;width:8px;height:8px;border-radius:50%}.tdot.ok{background:var(--good)}.tdot.off{background:var(--muted)}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.check{display:flex;align-items:center;gap:8px;font-size:13px}.box{width:18px;height:18px;border-radius:4px;border:1.5px solid var(--ink-2);display:inline-flex;align-items:center;justify-content:center;font-size:12px}
.box.on{background:var(--accent);border-color:var(--accent);color:#fff}
.lib{list-style:none;padding:0;margin:0}.lib li{display:flex;align-items:center;gap:10px;padding:7px 0;border-top:1px solid var(--border);font-size:14px}
.tag{width:20px;height:20px;border-radius:50%;color:#fff;font-size:11px;font-weight:700;display:inline-flex;align-items:center;justify-content:center}
.preset{display:flex;justify-content:space-between;padding:9px 0;border-top:1px solid var(--border)}.preset.sel{font-weight:600}
.hist{list-style:none;margin:0;padding:0}.hist li{background:var(--surface);border:1px solid var(--border);border-radius:12px;padding:10px 12px;margin-bottom:8px}
.hist .t{display:flex;justify-content:space-between;align-items:baseline}.hist b{font-size:15px}.chips{display:flex;gap:4px;margin-top:6px;align-items:center;font-size:12px;color:var(--ink-2)}
.chip{font-size:11px;font-weight:700;padding:1px 7px;border-radius:999px;color:#fff}
.topbar{display:flex;align-items:center;gap:10px;padding:10px 12px;background:var(--surface);border-bottom:1px solid var(--border)}
.topbar b{font-size:16px;flex:1}.icon{font-size:20px;color:var(--ink-2)}
.dim{position:absolute;inset:0;background:rgba(0,0,0,.45);display:flex;align-items:center;justify-content:center}
.dialog{background:var(--surface);border-radius:20px;padding:22px;width:340px;box-shadow:0 10px 40px rgba(0,0,0,.3)}
.dialog h3{margin:0 0 10px;font-size:20px;display:flex;gap:8px;align-items:center}.dialog p{color:var(--ink-2);margin:6px 0;line-height:1.4}
.dialog .acts{display:flex;justify-content:flex-end;gap:8px;margin-top:16px}
.warn{color:#fff;background:var(--critical);border-radius:6px;padding:0 6px;font-size:13px}
.bar{height:6px;background:var(--grid);border-radius:3px;margin:8px 0}.bar i{display:block;height:100%;width:45%;background:var(--accent);border-radius:3px}
.kv{display:grid;grid-template-columns:auto 1fr;gap:4px 12px;font-size:13px;margin:0}.kv dt{color:var(--ink-2)}.kv dd{margin:0}
ol.steps{margin:6px 0 0;padding-left:20px;color:var(--ink-2);font-size:13px;line-height:1.5}
.legend{font-size:11px;color:var(--ink-2);display:flex;gap:10px;margin:2px 0 0 4px}
.seg{display:flex;border:1px solid var(--border);border-radius:8px;overflow:hidden;font-size:12px}.seg span{padding:5px 10px}.seg .on{background:rgba(42,120,214,.12);color:var(--accent);font-weight:600}
"""

def page(name, body):
    (OUT / f"{name}.html").write_text(f'<!doctype html><meta charset="utf-8"><style>{CSS}</style><div class="phone">{body}</div>', encoding="utf-8")

PARAMS = """<div class="params">
<label>Laser power<span class="in">3 <span>▾</span></span></label><label>Integration time (s)<span class="in">1</span></label>
<label>Averages<span class="in">1</span></label><label>Raster<span class="in">On <span>▾</span></span></label>
<label>Peak preset<span class="in">4-MBA <span>▾</span></span></label><label>Sample name<span class="in">chip3_spot1</span></label></div>
<p class="est">Screening: <b>A B C D E</b> · Duration for 3 scans: <b>48 s</b></p>"""
WIN = ((1050, 1100, "A"), (1560, 1610, "B"))

# 1 Measure (done)
page("1_measure", status("idle", "Done in 49 s") + f"""<div class="scroll">
<div class="card">{PARAMS}<button class="btn primary wide">Start measurement</button></div>
<div class="card"><div class="settitle"><b>chip3_spot1</b><span class="sub">3/3 scans · 20:56</span></div>
<div class="legend"><span>━ mean</span><span>▬ ± SD</span><span style="margin-left:auto">rep 1–3 hidden</span></div>{spectrum(windows=WIN)}</div>
<div class="card"><h2>Screening</h2>{rings()}</div>
<div class="card"><h2>Peaks · 4-MBA</h2>{PEAKS}</div></div>""" + tabs("measure"))

# 2 Start confirmation
page("2_confirm", status("idle", "Connected") + f"""<div class="scroll"><div class="card">{PARAMS}<button class="btn primary wide">Start measurement</button></div></div>
<div class="dim"><div class="dialog"><h3><span class="warn">⚠</span> Start measurement?</h3>
<p><b>The laser will fire 3 times</b> (Class 3B), about 48 s in total, at the same spot.</p>
<p>Laser power 3 · 1 s · 1 average · raster on<br>Sample: <b>chip3_spot1</b></p>
<p style="font-size:13px">Keep the probe on the sample and do not look into the beam.</p>
<div class="acts"><button class="btn">Cancel</button><button class="btn primary">Fire laser</button></div></div></div>""" + tabs("measure"))

# 3 Measuring
page("3_measuring", status("measuring", "Scan 2 of 3 …") + f"""<div class="scroll">
<div class="card"><div class="settitle"><b>chip3_spot1</b><span class="sub">measuring</span></div>
<p style="font-size:22px;font-weight:700;margin:4px 0">Scan 2 / 3</p><div class="bar"><i></i></div>
<dl class="kv"><dt>Elapsed</dt><dd>22 s</dd><dt>Remaining (estimate)</dt><dd>26 s</dd></dl>
<button class="btn wide ghost">Cancel after this scan</button>
<p class="note">Keep the app open and the phone near the MIRA until the set is done.</p></div>
<div class="card"><h2>Spectrum (scan 1)</h2>{spectrum()}</div>
<div class="card"><h2>Screening</h2><p class="note" style="font-size:13px">The result appears when the set is complete.</p></div></div>""" + tabs("measure"))

# 4 Analysis
page("4_analysis", status("idle", "Connected") + f"""<div class="scroll">
<div class="card"><div class="settitle"><b>chip3_spot1</b><span class="sub">viewed set · 20:56</span></div>
<div class="row" style="justify-content:space-between"><div class="seg"><span class="on">Raw</span><span>Baseline (ALS)</span></div><button class="btn small">Suggest peaks</button></div>
{spectrum(h=170, windows=WIN, baseline=True)}</div>
<div class="card"><h2>Screening standards</h2><ul class="lib">""" +
"".join(f'<li><span class="box on">✓</span><span class="tag" style="background:var(--t{l})">{l}</span>{n}</li>' for l, n, *_ in TARGETS) +
f"""</ul><div class="row" style="margin-top:8px"><button class="btn small">Re-screen viewed set</button></div></div>
<div class="card"><h2>Peak presets</h2><div class="preset sel"><span>4-MBA</span><span class="sub">2 peaks · active</span></div>
<div class="preset"><span>Thiram check</span><span class="sub">3 peaks</span></div>
<div class="row" style="margin-top:6px"><button class="btn small">New</button><button class="btn small">Edit</button><button class="btn small">Delete</button>
<span style="flex:1"></span><button class="btn small primary">Apply to set</button></div></div></div>""" + tabs("analysis"))

# 5 History
def hitem(name, when, chips, status_txt=""):
    cs = "".join(f'<span class="chip" style="background:var(--t{c})">{c}</span>' for c in chips) or '<span>no substance detected</span>'
    return f'<li><div class="t"><b>{name}</b><span class="sub">{when}</span></div><div class="chips">{cs}<span style="flex:1"></span>{status_txt}</div></li>'
page("5_history", status("idle", "Connected") + f"""<div class="topbar"><b>History</b><span class="sub">5 sets</span><button class="btn small">Export all</button></div><div class="scroll"><ul class="hist">
{hitem("chip3_spot1", "26 Oct 20:56", "ACD", "4-MBA")}{hitem("chip3_spot2", "26 Oct 20:57", "AC")}
{hitem("blank_chip3", "26 Oct 21:09", "")}{hitem("thiram_10ppm", "26 Oct 21:12", "E")}
{hitem("m2_cancel", "26 Oct 20:57", "", '<span style="color:var(--critical)">cancelled · 2/3</span>')}</ul></div>""" + tabs("history"))

# 6 Set detail (from History)
page("6_set", status("idle", "Connected") + f"""<div class="topbar"><span class="icon">←</span><b>chip3_spot1</b><span class="icon">✎</span><span class="icon">⇪</span></div><div class="scroll">
<p class="sub" style="margin:0 0 8px">26 Oct 2026 20:56 · laser 3 · 1 s · 1 avg · raster · 3/3 scans · 20261026_205629_chip3_spot1</p>
<div class="card">{spectrum(windows=WIN)}</div>
<div class="card"><h2>Screening</h2>{rings()}<p class="note">x% = share of the detected substances' SERS signal (not concentration). Detected if t ≥ 5; trace &lt; 5 %.</p></div>
<div class="card"><h2>Peaks · 4-MBA</h2>{PEAKS}</div></div>""" + tabs("history"))

# 7 Device
page("7_device", status("idle", "Connected") + """<div class="scroll">
<div class="card"><h2>MIRA</h2><p style="font-size:18px;font-weight:600;margin:2px 0 8px"><span style="color:var(--good)">●</span> Connected</p>
<dl class="kv"><dt>Device</dt><dd>MIRA DS 192600200802531</dd><dt>Serial</dt><dd>192600200802531</dd><dt>Firmware</dt><dd>8.0.118</dd><dt>Link</dt><dd>Bluetooth (SPP)</dd></dl>
<div class="row" style="margin-top:12px"><button class="btn small">Choose MIRA …</button><button class="btn small">Reconnect</button></div></div>
<div class="card"><h2>Bluetooth Mode (on the MIRA)</h2><ol class="steps"><li>Log in on the MIRA (PIN).</li><li>System Settings → Transfer Data → <b>Enable Bluetooth</b>.</li>
<li>The screen shows <b>"Bluetooth Mode"</b>. Keep the phone within 10 m.</li><li>The app connects by itself (retries every 5 s).</li></ol>
<p class="note">First time only: pair "MIRA DS …" in Android Settings → Bluetooth (PIN 1234).</p></div>
<div class="card"><h2>Not connected? (example)</h2><p style="margin:0;color:var(--ink-2);font-size:13px"><span class="pill pill-disconnected">disconnected</span>&nbsp; Cannot connect to MIRA DS 192600200802531. On the MIRA: log in → System Settings → Transfer Data → Enable Bluetooth …</p></div>
</div>""" + tabs("device"))
