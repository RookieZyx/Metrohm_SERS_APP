"""Blind-test screening by full-spectrum unmixing (CLAUDE.md v1.3). numpy only.

test spectrum (mean of the set's reps) → ALS baseline removed (whole spectrum) → cropped to the
analysis range 400–1800 cm⁻¹ → non-negative least squares with the panel's standard shapes
(renormalised to unit norm within the range) + the sensor background + a polynomial →
t-test per substance → relative share.

- the **sensor background** (library ``background`` entry) is a fit component that is never
  reported: within 400–1800 it has bands at 501, 607, 665, 772, 923, 1013, 1146 and 1268 cm⁻¹
  that overlap pesticide peaks. Without it 89 of 98 simulated blanks were "positive".
- only 400–1800 cm⁻¹ is used: above 1800 there is nothing of interest (user) and the MIRA
  shows an instrument artefact at ~2094 cm⁻¹.

- t = coefficient / SE, SE from the residual variance × ``NOISE_FACTOR`` (adjacent points of
  the interpolated spectrum are correlated: ~1/3 of the points are independent).
- the fit also contains a constant, linear and quadratic term (each as a +/− pair of
  non-negative columns, i.e. unconstrained): ALS is asymmetric and leaves the noise of a flat
  spectrum slightly *above* zero; without these terms that offset was absorbed by broad
  standards and blank samples were reported as positive.
- detected if t ≥ ``T_THRESHOLD``; share x% = c_i / Σ c_detected × 100.
- status "trace" (uncertain) if detected but its share is below ``TRACE_SHARE`` %: on the
  user's standards a strong Thiram sample also produced a 3.9 % "Spirotetramat" — small shares
  are where the ~3 % false positives sit. Shares are not changed (they still sum to 100 %).
- **inconclusive** if the residual is much larger than the spectrum's own noise
  (residual RMS / noise σ > ``UNEXPLAINED_RATIO``): signal the library cannot explain, e.g. an
  unknown substance. NNLS would otherwise attribute it to the most similar standard (4-MBA was
  reported as 100 % Spirotetramat, ratio 28; library samples ≤ 7, blanks ≈ 1.3). R² is only
  informational: it is near zero or negative for noise-dominated (low-ppm, blank) spectra.
Validated on held-out spectra of the user's standards (3-scan means): 2.9 % false positives,
0 % on blanks, share error median 1.8 percentage points.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import numpy as np

from .analysis import als_baseline, noise_sigma
from .standards.importer import LIBRARY_PATH

T_THRESHOLD = 5.0
NOISE_FACTOR = 3.0
UNEXPLAINED_RATIO = 10.0  # residual RMS / noise sigma above this -> inconclusive
TRACE_SHARE = 5.0  # detected with a share below this (%) -> status "trace"
DEFAULT_RANGE = (400.0, 1800.0)
METHOD = (f"NNLS full-spectrum unmixing with the embedded standards (ALS baseline, unit-norm "
          f"shapes); detected if t >= {T_THRESHOLD:g} (residual variance x {NOISE_FACTOR:g}); "
          f"share = coefficient / sum of detected coefficients")


@lru_cache(maxsize=4)
def _load(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_library(path: Path = LIBRARY_PATH) -> dict:
    """The standards library (cached)."""
    return _load(str(path))


def library_info(path: Path = LIBRARY_PATH) -> dict:
    """Library without the shapes (for the UI)."""
    lib = load_library(path)
    return {"version": lib["version"],
            "substances": [{k: v for k, v in s.items() if k != "shape"} for s in lib["substances"]]}


def nnls(A: np.ndarray, b: np.ndarray, max_iter: int = 500) -> np.ndarray:
    """Lawson–Hanson non-negative least squares: argmin ||A c − b|| with c ≥ 0."""
    k = A.shape[1]
    passive = np.zeros(k, dtype=bool)
    c = np.zeros(k)
    w = A.T @ b
    for _ in range(max_iter):
        if passive.all() or w[~passive].max() <= 1e-10:
            break
        passive[int(np.argmax(np.where(~passive, w, -np.inf)))] = True
        while True:
            z = np.zeros(k)
            z[passive] = np.linalg.lstsq(A[:, passive], b, rcond=None)[0]
            if (z[passive] > 0).all():
                c = z
                break
            neg = passive & (z <= 0)
            alpha = np.min(c[neg] / (c[neg] - z[neg]))
            c = c + alpha * (z - c)
            passive &= c > 1e-12
        w = A.T @ (b - A @ c)
    return c


def unmix(x: np.ndarray, y: np.ndarray, letters: list[str] | None = None,
          library: dict | None = None) -> dict:
    """Screen one (mean) spectrum against the library substances ``letters`` (default all).

    Returns ``{"method", "library_version", "panel", "t_threshold", "noise_factor", "r2",
    "residual_ratio", "inconclusive", "any_detected", "targets": [{"target", "name",
    "coefficient", "t_value", "detected", "share_percent", "status"}]}`` with status
    "detected", "trace" or "not detected".
    """
    lib = library or load_library()
    subs = [s for s in lib["substances"] if letters is None or s["letter"] in letters]
    if not subs:
        raise ValueError("the screening panel is empty")
    lo, hi = lib.get("analysis_range", DEFAULT_RANGE)
    x = np.asarray(x, dtype=float)
    lib_x = lib["x0"] + lib["step"] * np.arange(lib["points"])
    same_axis = x.shape == lib_x.shape and np.allclose(x, lib_x)

    def on_x(shape):
        return np.asarray(shape, float) if same_axis else np.interp(x, lib_x, shape, left=0.0, right=0.0)

    keep = (x >= lo) & (x <= hi)
    yc = np.asarray(y, dtype=float)
    yc = (yc - als_baseline(yc))[keep]  # baseline from the whole spectrum, then crop

    def unit(shape):
        v = on_x(shape)[keep]
        n = np.linalg.norm(v)
        return v / n if n > 0 else v

    shapes = np.array([unit(s["shape"]) for s in subs])
    bg = lib.get("background")
    bgs = np.array([unit(bg["shape"])]) if bg else np.zeros((0, len(yc)))
    k = len(subs)
    u = np.linspace(-1.0, 1.0, len(yc))
    poly = np.array([np.ones_like(u), u, u * u])  # residual offset / slow background
    A = np.vstack([shapes, bgs, poly, -poly]).T
    coef = nnls(A, yc)
    resid = yc - A @ coef
    c = coef[:k]
    bg_coef = float(coef[k]) if bg else 0.0
    # t-values from the equivalent unconstrained design: active substances (+ background) + poly
    act = np.flatnonzero(c > 0)
    D = np.vstack([shapes[act]] + ([bgs] if bg and bg_coef > 0 else []) + [poly]).T
    s2 = float(resid @ resid) / max(len(yc) - D.shape[1], 1) * NOISE_FACTOR
    t = np.zeros(k)
    if len(act):
        cov = s2 * np.linalg.pinv(D.T @ D)
        t[act] = c[act] / np.sqrt(np.diag(cov)[:len(act)])
    detected = t >= T_THRESHOLD
    total = float(c[detected].sum())
    ss_tot = float(((yc - yc.mean()) ** 2).sum())
    r2 = 1.0 - float(resid @ resid) / ss_tot if ss_tot > 0 else 0.0
    noise = noise_sigma(yc)
    ratio = float(np.std(resid) / noise) if noise > 0 else float("inf")
    targets = []
    for s, ci, ti, di in zip(subs, c, t, detected):
        share = round(100.0 * ci / total, 2) if di and total > 0 else 0.0
        status = "not detected" if not di else ("trace" if share < TRACE_SHARE else "detected")
        targets.append({"target": s["letter"], "name": s["name"], "coefficient": float(ci),
                        "t_value": float(ti), "detected": bool(di), "share_percent": share,
                        "status": status})
    return {"method": METHOD, "library_version": lib["version"],
            "panel": [s["letter"] for s in subs], "t_threshold": T_THRESHOLD,
            "noise_factor": NOISE_FACTOR, "r2": round(r2, 4),
            "residual_ratio": round(ratio, 2), "unexplained_ratio": UNEXPLAINED_RATIO,
            "trace_share": TRACE_SHARE, "fit_range": [float(lo), float(hi)],
            "background": bool(bg), "background_coefficient": round(bg_coef, 2),
            "inconclusive": ratio > UNEXPLAINED_RATIO,
            "any_detected": bool(detected.any()), "targets": targets}
