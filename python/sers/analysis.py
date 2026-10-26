"""Peak analysis (CLAUDE.md v1.2): peak windows, local baseline, parabola fit, statistics,
peak suggestions and an ALS baseline for display. numpy only (no SciPy).

Method, per window and per spectrum:
  1. local linear baseline through the window edges; each edge anchor is the mean of
     ``EDGE_POINTS`` points (x and y), to reduce noise;
  2. the point of maximum ``intensity - baseline`` inside the window;
  3. a parabola fitted to the baseline-corrected top ±``FIT_HALF`` points; position and
     height are its vertex. Falls back to the maximum point if the fit is not a downward
     parabola or its vertex lies outside the fitted points;
  4. counts/s = height / int_time. The device *averages* its internal averages (verified
     2026-10-25: averages 2 gave the same heights and 1/√2 of the noise), so they are never
     divided out.
Spectra are never modified; this only reads them.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

# Analysis range (user, 2026-10-25): only 400-1800 cm-1 is meaningful; above 1800 there is
# nothing of interest and the MIRA shows an instrument artefact at ~2094 cm-1.
X_MIN, X_MAX = 400.0, 1800.0
EDGE_POINTS = 3
FIT_HALF = 4
MIN_WINDOW_POINTS = 2 * EDGE_POINTS + 5  # room for both edges and a peak between them
MAX_WINDOWS = 20
MAX_LABEL_LEN = 30
MAX_PRESET_NAME_LEN = 40

ALS_LAM = 1e5
ALS_P = 0.01
ALS_ITER = 10

METHOD = {
    "baseline": f"linear between window edges (mean of {EDGE_POINTS} points each)",
    "peak": f"parabola fit to top ±{FIT_HALF} points (baseline-corrected); max point as fallback",
    "counts_per_s": "height_counts / int_time",
    "statistics": "mean, SD (ddof=1) and RSD % over reps",
}


# --------------------------------------------------------------------------- windows & presets

@dataclass(frozen=True)
class Window:
    """A peak window in cm⁻¹."""

    label: str
    lo: float
    hi: float

    def validate(self) -> "Window":
        """Raise ValueError if the window is unusable; return self."""
        if not self.label or len(self.label) > MAX_LABEL_LEN or not self.label.isprintable():
            raise ValueError(f"window label must be 1-{MAX_LABEL_LEN} printable characters")
        if not (math.isfinite(self.lo) and math.isfinite(self.hi)):
            raise ValueError(f"window {self.label!r}: limits must be numbers")
        if not X_MIN <= self.lo < self.hi <= X_MAX:
            raise ValueError(f"window {self.label!r}: need {X_MIN:.0f} <= lo < hi <= {X_MAX:.0f} "
                             f"cm-1 (got {self.lo}-{self.hi})")
        if self.hi - self.lo < MIN_WINDOW_POINTS - 1:
            raise ValueError(f"window {self.label!r}: must be at least "
                             f"{MIN_WINDOW_POINTS - 1} cm-1 wide")
        return self

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Preset:
    """A named list of peak windows (single-analyte peak analysis, v1.2)."""

    name: str
    windows: tuple[Window, ...]

    def validate(self) -> "Preset":
        """Raise ValueError if the preset is unusable; return self."""
        name = self.name.strip()
        if not name or len(name) > MAX_PRESET_NAME_LEN or not name.isprintable():
            raise ValueError(f"preset name must be 1-{MAX_PRESET_NAME_LEN} printable characters")
        if not 1 <= len(self.windows) <= MAX_WINDOWS:
            raise ValueError(f"a preset needs 1-{MAX_WINDOWS} windows")
        labels = [w.validate().label for w in self.windows]
        if len(set(labels)) != len(labels):
            raise ValueError("window labels must be unique within a preset")
        return self

    def to_dict(self) -> dict:
        return {"name": self.name, "windows": [w.to_dict() for w in self.windows]}

    @classmethod
    def from_dict(cls, d: dict) -> "Preset":
        """Tolerant loader: extra keys from older versions (targets, references) are ignored."""
        return cls(str(d["name"]).strip(),
                   tuple(Window(str(w["label"]).strip(), float(w["lo"]), float(w["hi"]))
                         for w in d["windows"])).validate()


BUILTIN_PRESETS = (
    Preset("4-MBA", (Window("1077", 1050, 1100), Window("1584", 1560, 1610))),
)


# --------------------------------------------------------------------------- one peak

@dataclass
class PeakResult:
    label: str
    lo: float
    hi: float
    position: float  # cm⁻¹
    height_counts: float  # baseline-corrected
    height_cps: float  # counts / int_time
    fit: str  # "parabola" or "max"

    def to_dict(self) -> dict:
        return asdict(self)


def peak_in_window(x: np.ndarray, y: np.ndarray, window: Window, int_time: float) -> PeakResult:
    """Measure the peak inside ``window`` (see module docstring for the method)."""
    m = (x >= window.lo) & (x <= window.hi)
    xs, ys = x[m], y[m]
    if len(xs) < MIN_WINDOW_POINTS:
        raise ValueError(f"window {window.label!r} has only {len(xs)} points")
    xl, yl = xs[:EDGE_POINTS].mean(), ys[:EDGE_POINTS].mean()
    xr, yr = xs[-EDGE_POINTS:].mean(), ys[-EDGE_POINTS:].mean()
    corrected = ys - (yl + (yr - yl) * (xs - xl) / (xr - xl))
    i = int(np.argmax(corrected))
    position, height, fit = float(xs[i]), float(corrected[i]), "max"

    lo, hi = max(0, i - FIT_HALF), min(len(xs), i + FIT_HALF + 1)
    if hi - lo >= 5:
        dx = xs[lo:hi] - xs[i]
        a, b, c = np.polyfit(dx, corrected[lo:hi], 2)
        if a < 0:
            xv = -b / (2 * a)
            if dx[0] <= xv <= dx[-1]:
                position, height, fit = float(xs[i] + xv), float(c - b * b / (4 * a)), "parabola"
    return PeakResult(window.label, window.lo, window.hi, position, height,
                      height / float(int_time), fit)


# --------------------------------------------------------------------------- a whole set

def _stats(values: list[float]) -> dict:
    v = np.asarray(values, dtype=float)
    mean = float(v.mean())
    sd = float(v.std(ddof=1)) if len(v) >= 2 else None
    rsd = (100.0 * sd / mean) if sd is not None and mean != 0 else None
    return {"mean": mean, "sd": sd, "rsd_percent": rsd}


def analyse_set(x: np.ndarray, reps: list[np.ndarray], preset: Preset, int_time: float) -> dict:
    """Measure every window in every rep; summarise over reps.

    Returns ``{"preset", "windows", "int_time", "method", "reps": [[PeakResult dict, ...], ...],
    "summary": [{"label", "lo", "hi", "position", "height_counts", "height_cps"}, ...]}``
    where position/height entries are ``{"mean", "sd", "rsd_percent"}`` (sd/rsd None if 1 rep).
    """
    preset.validate()
    if not reps:
        raise ValueError("no spectra to analyse")
    per_rep = [[peak_in_window(x, y, w, int_time) for w in preset.windows] for y in reps]
    summary = []
    for j, w in enumerate(preset.windows):
        col = [rep[j] for rep in per_rep]
        summary.append({
            "label": w.label, "lo": w.lo, "hi": w.hi,
            "position": _stats([r.position for r in col]),
            "height_counts": _stats([r.height_counts for r in col]),
            "height_cps": _stats([r.height_cps for r in col]),
        })
    out = {
        "preset": preset.name,
        "windows": [w.to_dict() for w in preset.windows],
        "int_time": float(int_time),
        "method": METHOD,
        "reps": [[r.to_dict() for r in rep] for rep in per_rep],
        "summary": summary,
    }
    return out


# --------------------------------------------------------------------------- suggest peaks

NOISE_LAG = 3  # points; the device interpolates 1024 pixels onto 1901 points, so neighbouring
               # points are correlated (lag-1 autocorrelation ~0.8, lag-3 ~0.2 in real data)


def noise_sigma(y: np.ndarray, lag: int = NOISE_LAG) -> float:
    """Robust single-point noise estimate: MAD of lagged second differences.

    ``y[i+L] - 2 y[i] + y[i-L]`` with L = ``lag``; a lag > 1 avoids the strong
    point-to-point correlation of the interpolated spectrum (lag 1 underestimates ~3×).
    """
    y = np.asarray(y, dtype=float)
    d2 = y[2 * lag:] - 2 * y[lag:len(y) - lag] + y[:len(y) - 2 * lag]
    return float(1.4826 * np.median(np.abs(d2 - np.median(d2))) / math.sqrt(6))


def suggest_peaks(x: np.ndarray, y: np.ndarray, n: int = 8, half_width: float = 25.0,
                  wlen: float = 30.0, min_snr: float = 8.0,
                  noise_span: float = 100.0) -> list[Window]:
    """Propose up to ``n`` windows (±``half_width`` cm⁻¹) around the most prominent peaks.

    ±25 cm⁻¹ ≈ 1.3 × the FWHM of the 4-MBA bands (~19 cm⁻¹): narrower windows put the
    baseline anchors on the peak's own tails (±15 gave ~25 % lower heights on real data).

    - Prominence is measured within ±``wlen`` cm⁻¹: a SERS band (FWHM ~10-30 cm⁻¹) keeps
      nearly its full height over that distance, a broad fluorescence hump only a few counts.
    - A peak must exceed ``min_snr`` × the *local* noise (±``noise_span`` cm⁻¹), because the
      detector noise grows towards the ends of the spectrum. Pure noise reaches up to ~7σ
      over ±30 cm⁻¹ (white or device-like correlated noise), hence the default of 8.
    - Peaks whose window would not fit inside the spectrum are ignored; suggestions are at
      least ``2 × half_width`` apart. Returned sorted by position; labels = rounded positions.
    """
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    keep = (x >= X_MIN) & (x <= X_MAX)  # analysis range only
    x, y = x[keep], y[keep]
    step = float(np.median(np.diff(x)))
    k = max(1, int(round(3 / step)))  # local maximum over ±3 cm⁻¹
    w = max(1, int(round(wlen / step)))
    span = max(10, int(round(noise_span / step)))
    candidates = []
    for i in range(k, len(y) - k):
        if not (x[0] + half_width <= x[i] <= x[-1] - half_width):
            continue
        seg = y[i - k:i + k + 1]
        if y[i] < seg.max() or y[i] == y[i - 1]:
            continue
        left = y[max(0, i - w):i]
        right = y[i + 1:i + 1 + w]
        if not len(left) or not len(right):
            continue
        prominence = y[i] - max(left.min(), right.min())
        local_noise = noise_sigma(y[max(0, i - span):i + span + 1])
        if prominence >= min_snr * local_noise:
            candidates.append((prominence, float(x[i])))
    chosen: list[float] = []
    for _, pos in sorted(candidates, reverse=True):
        if all(abs(pos - c) >= 2 * half_width for c in chosen):
            chosen.append(pos)
        if len(chosen) == n:
            break
    return [Window(str(int(round(pos))), float(round(pos - half_width)),
                   float(round(pos + half_width))) for pos in sorted(chosen)]


# --------------------------------------------------------------------------- ALS baseline

def _solve_pentadiagonal(d0: np.ndarray, d1: np.ndarray, d2: np.ndarray,
                         b: np.ndarray) -> np.ndarray:
    """Solve A z = b for symmetric positive-definite pentadiagonal A (LDLᵀ).

    ``d0`` main diagonal (n), ``d1`` first off-diagonal (n-1), ``d2`` second (n-2).
    """
    n = len(d0)
    d = np.empty(n)
    l1 = np.zeros(n)  # L[i, i-1]
    l2 = np.zeros(n)  # L[i, i-2]
    for i in range(n):
        if i >= 2:
            l2[i] = d2[i - 2] / d[i - 2]
        if i >= 1:
            s = d1[i - 1] - (l2[i] * d[i - 2] * l1[i - 1] if i >= 2 else 0.0)
            l1[i] = s / d[i - 1]
        d[i] = d0[i] - (l1[i] ** 2 * d[i - 1] if i >= 1 else 0.0) \
            - (l2[i] ** 2 * d[i - 2] if i >= 2 else 0.0)
    z = np.empty(n)
    for i in range(n):  # forward: L u = b
        z[i] = b[i] - (l1[i] * z[i - 1] if i >= 1 else 0.0) - (l2[i] * z[i - 2] if i >= 2 else 0.0)
    z /= d  # D v = u
    for i in range(n - 1, -1, -1):  # backward: Lᵀ z = v
        if i + 1 < n:
            z[i] -= l1[i + 1] * z[i + 1]
        if i + 2 < n:
            z[i] -= l2[i + 2] * z[i + 2]
    return z


def als_baseline(y: np.ndarray, lam: float = ALS_LAM, p: float = ALS_P,
                 niter: int = ALS_ITER) -> np.ndarray:
    """Asymmetric least squares baseline (Eilers & Boelens). Display only.

    Minimises Σ wᵢ(yᵢ − zᵢ)² + λ Σ(Δ²z)², with wᵢ = p above the baseline, 1 − p below.
    """
    y = np.asarray(y, dtype=float)
    n = len(y)
    if n < 5:
        return y.copy()
    # λ·DᵀD for second differences (pentadiagonal)
    c0 = np.full(n, 6.0)
    c0[[0, -1]] = 1.0
    c0[[1, -2]] = 5.0
    c1 = np.full(n - 1, -4.0)
    c1[[0, -1]] = -2.0
    c2 = np.ones(n - 2)
    w = np.ones(n)
    z = y
    for _ in range(niter):
        z = _solve_pentadiagonal(w + lam * c0, lam * c1, lam * c2, w * y)
        w = np.where(y > z, p, 1 - p)
    return z
