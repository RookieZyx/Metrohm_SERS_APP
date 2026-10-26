# SERS App (Android phone UI) — interface system

Decisions from the design review of 2026-10-26. Applies to the phone layout (`web/phone.css`,
`web/phone.js`, active with `body.android`); the PC page (`web/styles.css`) keeps its own layout but
shares the colour tokens.

## Direction and feel
- **Who:** a researcher at the lab bench, probe on the SERS chip in one hand, phone in the other;
  many short cycles of *measure → read the result*.
- **Must answer at a glance:** Is the MIRA ready? Is a set running? What was detected?
- **Feel:** calm instrument readout — quiet structure, one loud thing per screen (the result),
  colour only where it means something (substance identity, status, warnings).

## Signature
The **screening rings A–E** in the PC substance colours (`--tA`…`--tE`, identity only, never the
result) with a **verdict line** above them. Keep them on every result view (Measure, set screen).

## Hierarchy (focal pattern)
- Result views: **verdict first** (`.verdict`, 20 px/600) → rings → stats line → spectrum.
  The results card is ordered before the spectrum card (`order: -1`).
- Verdict texts: "No substance detected" · "Unknown signal" (critical colour) + "not explained by
  the library" · detected = `tag(letter)` + name + share % (tabular) · traces as one secondary line
  "trace (uncertain): …".
- Rings: detected → substance colour, name 600/ink; not detected → quiet (`.target.quiet`: lighter
  track, "–" instead of "0%", label "n.d." muted); inconclusive → all grey "?" + "uncertain".
- Status line: one statement in the pill — Ready / Measuring n/3 / Connecting / Not connected /
  Busy / Error; the message only when it adds information.
- Explanations live behind `details.howto` ("ⓘ How to read", "How screening works",
  "How peaks are measured"); a one-line stats summary stays visible.

## Type scale (~1.25 ratio, tokens on `body.android`)
`--fs-label 12` · `--fs-body 14` · `--fs-em 16` (inputs, emphasis, wide buttons) ·
`--fs-title 20` (verdict, set title, dialog title, device state) · `--fs-hero 28` (scan counter).
No literal font sizes in phone.css. Weight and colour (`--ink` / `--ink-2` / `--muted`) do the
tiering before size. Large type gets `letter-spacing: -.01em`; numbers that change get
`tabular-nums`.

**One section-label style** for every heading (`.module h2`, `h3`, `.sec-title`, `.analysis-box h3`):
12 px / 600 / uppercase / `letter-spacing: .06em` / `--ink-2`. The only large text is the set name
and the verdict.

## Colour (tokens from styles.css, light + dark)
`--page`, `--surface` (cards), `--ink`, `--ink-2`, `--muted`, `--grid`, `--border` (rgba), `--accent`
(the one action colour), semantic `--good` / `--warning` / `--critical`, substances `--tA…--tE`.
Simulator mode: `--warning` tint on the status line, `.sim-banner`, "SIM" tag in History.
No hard-coded hex in new UI code.

## Depth, spacing, radius
- Depth: **borders only** (`1px solid var(--border)`), no shadows except the modal.
- Spacing: base 4 px; card padding 12 px, gaps 12 px between cards, 8–10 px inside groups.
- Radius scale: 6–8 px inputs/segments · 10 px buttons/summary rows · 12–14 px cards ·
  20 px dialog · 22 px round icon buttons.

## Component patterns
- **Icon button** (`.icon-btn`): 44×44 hit area, 22 px SVG, stroke 1.8, `currentColor`, round,
  pressed tint `color-mix(--ink 8%)`. Icons are inline SVG — never Unicode glyphs.
- **Folded parameter line** (`.p-summary`): one row "Laser 3 · 1 s · 1 avg · raster on · preset ·
  name" + pencil icon; folds after a set, tap to unfold.
- **Start confirmation**: "The laser will fire 3 times (Class 3B)", duration, parameters, sample
  name; primary "Fire laser". Simulator: "Run simulation", no laser text.
- **Bottom tab bar**: 4 tabs, active = accent text + 14 % accent pill behind the icon; device dot
  mirrors the connection state.
- **Long substance names**: soft hyphens at syllables (`breakable()` in phone.js); the WebView has
  no hyphenation dictionary.
