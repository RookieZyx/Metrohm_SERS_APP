"""Peak analysis maths (CLAUDE.md v1.2) on synthetic spectra with known answers + real fixtures."""
from __future__ import annotations

import json

import numpy as np
import pytest

from sers.analysis import (
    BUILTIN_PRESETS,
    Preset,
    Window,
    _solve_pentadiagonal,
    als_baseline,
    analyse_set,
    noise_sigma,
    peak_in_window,
    suggest_peaks,
)
from sers.mira.simulator import FIXTURES_DIR

X = 400.0 + np.arange(1901)


def gauss(center: float, height: float, fwhm: float = 19.0) -> np.ndarray:
    return height * np.exp(-4 * np.log(2) * (X - center) ** 2 / fwhm ** 2)


def fixture(i: int) -> np.ndarray:
    d = json.loads((FIXTURES_DIR / f"test2_rep{i}.json").read_text(encoding="utf-8"))
    return np.asarray(d["Intensities"], dtype=float)


W1077 = Window("1077", 1050, 1100)


# --------------------------------------------------------------------------- one peak

def test_peak_on_sloped_baseline_subpixel() -> None:
    # True peak at 1077.3 cm-1, height 3000 counts, on a sloped fluorescence background.
    y = 800 + 0.6 * (X - 400) + gauss(1077.3, 3000)
    r = peak_in_window(X, y, W1077, int_time=2.0)
    assert r.fit == "parabola"
    assert r.position == pytest.approx(1077.3, abs=0.15)
    # Edge anchors sit on the Gaussian tails (~1 % of the height), so allow 2 %.
    assert r.height_counts == pytest.approx(3000, rel=0.02)
    assert r.height_cps == pytest.approx(r.height_counts / 2.0)


def test_slope_does_not_change_height() -> None:
    flat = peak_in_window(X, 500 + gauss(1077, 2000), W1077, 1.0)
    steep = peak_in_window(X, 500 + 3.0 * (X - 400) + gauss(1077, 2000), W1077, 1.0)
    assert steep.height_counts == pytest.approx(flat.height_counts, rel=1e-6)


def test_parabola_less_biased_than_max_point_at_low_snr() -> None:
    """At low SNR the single max point is biased upwards by noise; the parabola less so."""
    rng = np.random.default_rng(1)
    true_h, par, mx = 60.0, [], []
    for _ in range(300):
        y = 500 + gauss(1077, true_h) + rng.normal(0, 10, X.size)
        r = peak_in_window(X, y, W1077, 1.0)
        par.append(r.height_counts)
        m = (X >= 1050) & (X <= 1100)
        xs, ys = X[m], y[m]
        bl = np.interp(xs, [xs[:3].mean(), xs[-3:].mean()], [ys[:3].mean(), ys[-3:].mean()])
        mx.append((ys - bl).max())
    assert abs(np.mean(par) - true_h) < abs(np.mean(mx) - true_h)


def test_fallback_to_max_when_peak_at_window_edge() -> None:
    y = 500 + 10.0 * (X - 400)  # straight ramp: no peak inside, maximum ends up at an edge
    y = y + gauss(1100, 500)  # tail rising into the right edge
    r = peak_in_window(X, y, W1077, 1.0)
    assert r.fit == "max"


def test_real_fixture_4mba() -> None:
    for i in (1, 2, 3):
        y = fixture(i)
        a = peak_in_window(X, y, Window("1077", 1050, 1100), 1.0)
        b = peak_in_window(X, y, Window("1584", 1560, 1610), 1.0)
        assert a.fit == b.fit == "parabola"
        assert a.position == pytest.approx(1077, abs=2)
        assert b.position == pytest.approx(1584, abs=2)
        assert a.height_counts > 1000 and b.height_counts > 1000


# --------------------------------------------------------------------------- validation

@pytest.mark.parametrize("w", [
    Window("", 1000, 1050), Window("x" * 31, 1000, 1050), Window("a", 1050, 1000),
    Window("a", 390, 450), Window("a", 2250, 2310), Window("a", 1000, 1005),
    Window("a", 1790, 1850),  # above the 1800 cm-1 analysis limit
    Window("a", float("nan"), 1050),
])
def test_bad_windows(w: Window) -> None:
    with pytest.raises(ValueError):
        w.validate()


def test_bad_presets() -> None:
    with pytest.raises(ValueError):
        Preset("", (W1077,)).validate()
    with pytest.raises(ValueError):
        Preset("p", ()).validate()
    with pytest.raises(ValueError):
        Preset("p", (W1077, Window("1077", 1500, 1550))).validate()  # duplicate label
    with pytest.raises(ValueError):
        Preset("p", tuple(Window(str(i), 400 + 50 * i, 440 + 50 * i) for i in range(21))).validate()


def test_builtin_4mba() -> None:
    p = BUILTIN_PRESETS[0].validate()
    assert p.name == "4-MBA"
    assert [(w.label, w.lo, w.hi) for w in p.windows] == [("1077", 1050, 1100), ("1584", 1560, 1610)]
    assert Preset.from_dict(p.to_dict()) == p


# --------------------------------------------------------------------------- a set

def test_analyse_set_statistics() -> None:
    reps = [500 + gauss(1077, h) + gauss(1584, h / 2) for h in (1000.0, 1100.0, 1200.0)]
    a = analyse_set(X, reps, BUILTIN_PRESETS[0], int_time=0.5)
    assert a["preset"] == "4-MBA" and len(a["reps"]) == 3 and len(a["reps"][0]) == 2
    s = a["summary"][0]
    heights = [rep[0]["height_counts"] for rep in a["reps"]]
    assert s["height_counts"]["mean"] == pytest.approx(np.mean(heights))
    assert s["height_counts"]["sd"] == pytest.approx(np.std(heights, ddof=1))
    assert s["height_counts"]["rsd_percent"] == pytest.approx(
        100 * np.std(heights, ddof=1) / np.mean(heights))
    assert s["height_cps"]["mean"] == pytest.approx(np.mean(heights) / 0.5)
    assert a["method"]["counts_per_s"] == "height_counts / int_time"


def test_analyse_single_rep_has_no_sd() -> None:
    a = analyse_set(X, [500 + gauss(1077, 1000)], Preset("p", (W1077,)), 1.0)
    assert a["summary"][0]["height_counts"]["sd"] is None
    assert a["summary"][0]["height_counts"]["rsd_percent"] is None


def test_analyse_real_fixtures_repeatability() -> None:
    a = analyse_set(X, [fixture(i) for i in (1, 2, 3)], BUILTIN_PRESETS[0], 1.0)
    for s in a["summary"]:
        assert s["height_counts"]["rsd_percent"] < 5  # investigation: 0.8 % / 1.5 %


# --------------------------------------------------------------------------- suggest

def test_suggest_finds_4mba_peaks_in_fixture() -> None:
    windows = suggest_peaks(X, fixture(1))
    centers = [(w.lo + w.hi) / 2 for w in windows]
    assert 1 <= len(windows) <= 8
    assert any(abs(c - 1077) <= 3 for c in centers)
    assert any(abs(c - 1584) <= 3 for c in centers)
    assert centers == sorted(centers)
    assert all(b - a >= 50 for a, b in zip(centers, centers[1:]))
    for w in windows:
        w.validate()
        assert w.hi - w.lo <= 50


def test_suggest_ignores_noise_and_broad_background() -> None:
    rng = np.random.default_rng(0)
    background = 3000 * np.exp(-((X - 1300) / 600) ** 2)  # broad fluorescence hump
    assert suggest_peaks(X, background + rng.normal(0, 5, X.size)) == []
    windows = suggest_peaks(X, background + gauss(1000, 300) + rng.normal(0, 5, X.size))
    assert len(windows) == 1
    assert windows[0].lo + 10 <= 1000 <= windows[0].hi - 10  # peak well inside the window


def test_suggest_ignores_noisy_spectrum_end() -> None:
    rng = np.random.default_rng(4)
    noise = rng.normal(0, 1, X.size) * np.where(X > 2000, 12.0, 4.0)  # noisier high end
    windows = suggest_peaks(X, 600 + gauss(1077, 400) + noise)
    assert [w.label for w in windows] == ["1077"]


def test_suggest_skips_peaks_at_spectrum_edges() -> None:
    windows = suggest_peaks(X, 600 + gauss(410, 2000) + gauss(2290, 2000) + gauss(1200, 800))
    assert [w.label for w in windows] == ["1200"]


def test_noise_sigma() -> None:
    rng = np.random.default_rng(2)
    assert noise_sigma(1000 + rng.normal(0, 8, 5000)) == pytest.approx(8, rel=0.1)


# --------------------------------------------------------------------------- ALS

def test_pentadiagonal_solver_matches_dense() -> None:
    rng = np.random.default_rng(3)
    n = 40
    d0 = rng.uniform(10, 20, n)
    d1 = rng.uniform(-2, 2, n - 1)
    d2 = rng.uniform(-1, 1, n - 2)
    A = np.diag(d0) + np.diag(d1, 1) + np.diag(d1, -1) + np.diag(d2, 2) + np.diag(d2, -2)
    b = rng.normal(size=n)
    np.testing.assert_allclose(_solve_pentadiagonal(d0, d1, d2, b), np.linalg.solve(A, b),
                               rtol=1e-9, atol=1e-9)


def test_als_recovers_smooth_baseline() -> None:
    base = 1500 + 800 * np.exp(-((X - 900) / 700) ** 2) - 0.2 * (X - 400)
    y = base + gauss(1077, 2000) + gauss(1584, 1500) + gauss(520, 400)
    z = als_baseline(y)
    far = (np.abs(X - 1077) > 40) & (np.abs(X - 1584) > 40) & (np.abs(X - 520) > 40)
    assert np.max(np.abs(z[far] - base[far])) < 0.03 * np.ptp(base)
    corrected = y - z
    assert corrected[int(1077 - 400)] == pytest.approx(2000, rel=0.05)
    assert z.shape == y.shape


def test_als_is_fast_enough() -> None:
    import time

    t0 = time.perf_counter()
    als_baseline(fixture(1))
    assert time.perf_counter() - t0 < 2.0
