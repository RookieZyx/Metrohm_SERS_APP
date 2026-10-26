"""v1.3 screening by full-spectrum unmixing, on synthetic spectra built from the embedded library."""
from __future__ import annotations

import json

import numpy as np
import pytest

from sers.mira.simulator import FIXTURES_DIR
from sers.unmixing import T_THRESHOLD, library_info, load_library, nnls, unmix

X = 400.0 + np.arange(1901)
LIB = load_library()
IN_RANGE = (X >= 400) & (X <= 1800)


def _unit_in_range(shape) -> np.ndarray:
    """Shape scaled to unit norm within 400-1800 (the fit's units for amounts and shares)."""
    v = np.asarray(shape, dtype=float)
    return v / np.linalg.norm(v[IN_RANGE])


SHAPE = {s["letter"]: _unit_in_range(s["shape"]) for s in LIB["substances"]}
BACKGROUND = _unit_in_range(LIB["background"]["shape"])
KERNEL = np.array([1, 3, 5, 3, 1.0]) / np.sqrt(45)  # device-like correlated noise (lag-1 ~0.8)


def spectrum(amounts: dict[str, float], noise: float = 8.0, seed: int = 0,
             background: float = 0.0) -> np.ndarray:
    """Fluorescence-like baseline + sensor background + substances + correlated noise."""
    rng = np.random.default_rng(seed)
    y = 700 + 0.25 * (X - 400) + 300 * np.exp(-((X - 1200) / 700) ** 2) + background * BACKGROUND
    for letter, a in amounts.items():
        y = y + a * SHAPE[letter]
    return y + noise * np.convolve(rng.normal(size=X.size + 4), KERNEL, mode="valid")


def by_letter(r: dict) -> dict:
    return {t["target"]: t for t in r["targets"]}


def test_library_contents() -> None:
    info = library_info()
    assert [s["letter"] for s in info["substances"]] == ["A", "B", "C", "D", "E"]
    assert [s["name"] for s in info["substances"]] == [
        "Acetamiprid", "Chlorantraniliprole", "Milbemycin oxime", "Spirotetramat", "Thiram"]
    assert all("shape" not in s for s in info["substances"])
    for s in LIB["substances"]:
        assert len(s["shape"]) == 1901
        assert np.linalg.norm(s["shape"]) == pytest.approx(1.0, abs=1e-4)
        assert s["provenance"]["sheet"] == "100 ppm" and s["provenance"]["n_spectra"] == 120
    assert 1380 in next(s for s in LIB["substances"] if s["name"] == "Thiram")["peaks"]
    assert LIB["analysis_range"] == [400.0, 1800.0]
    assert all(p <= 1800 for s in LIB["substances"] for p in s["peaks"])  # 2178 dropped
    assert LIB["background"]["provenance"]["file"] == "Sensor background.csv"
    assert "background" not in info  # never shown


def test_sensor_background_alone_detects_nothing() -> None:
    """The sensor background has bands at 501, 1146, 1268 cm-1 ... near pesticide peaks."""
    for seed in range(4):
        r = unmix(X, spectrum({}, noise=28, seed=seed, background=7000))
        assert not r["any_detected"] and not r["inconclusive"]
        assert r["background"] and r["background_coefficient"] > 3000
        assert r["fit_range"] == [400.0, 1800.0]


def test_without_background_component_blanks_go_wrong() -> None:
    """Why the background is in the library: without it, a blank sensor looks 'positive'."""
    lib = {k: v for k, v in LIB.items() if k != "background"}
    hits = sum(unmix(X, spectrum({}, noise=28, seed=s, background=14000), library=lib)["any_detected"]
               for s in range(4))
    assert hits >= 3  # with the real background: 89 of 98 simulated blanks (validation run)


def test_pesticide_on_sensor_background() -> None:
    t = by_letter(unmix(X, spectrum({"E": 3000, "B": 1500}, noise=28, background=7000)))
    assert {k for k, v in t.items() if v["detected"]} == {"B", "E"}
    assert t["E"]["share_percent"] == pytest.approx(200 / 3, abs=10)  # p90 error ~10 pp here


def test_artefact_above_1800_is_ignored() -> None:
    """The ~2094 cm-1 instrument artefact lies outside the fit range."""
    artefact = 4000 * np.exp(-((X - 2094) / 6) ** 2)
    r1 = unmix(X, spectrum({"A": 800}))
    r2 = unmix(X, spectrum({"A": 800}) + artefact)
    assert by_letter(r1)["A"]["coefficient"] == pytest.approx(by_letter(r2)["A"]["coefficient"], rel=0.02)
    assert not r2["inconclusive"]


def test_nnls_matches_bruteforce() -> None:
    rng = np.random.default_rng(0)
    A = np.abs(rng.normal(size=(60, 4)))
    b = A @ np.array([2.0, 0.0, 1.0, 0.0]) + rng.normal(0, 0.05, 60)
    c = nnls(A, b)
    best = None  # brute force over active sets
    for mask in range(1, 16):
        cols = [i for i in range(4) if mask >> i & 1]
        z = np.linalg.lstsq(A[:, cols], b, rcond=None)[0]
        if (z >= 0).all():
            full = np.zeros(4)
            full[cols] = z
            err = np.linalg.norm(A @ full - b)
            if best is None or err < best[0]:
                best = (err, full)
    np.testing.assert_allclose(c, best[1], atol=1e-8)


def test_single_substance() -> None:
    r = unmix(X, spectrum({"E": 3000}))
    t = by_letter(r)
    assert [k for k, v in t.items() if v["detected"]] == ["E"]
    assert t["E"]["share_percent"] == 100.0 and t["E"]["t_value"] >= T_THRESHOLD
    assert t["E"]["coefficient"] == pytest.approx(3000, rel=0.05)
    assert r["any_detected"] and not r["inconclusive"]


def test_mixture_shares() -> None:
    amounts = {"A": 600, "C": 300, "D": 200}
    truth = {k: 100 * a / sum(amounts.values()) for k, a in amounts.items()}
    exact = by_letter(unmix(X, spectrum(amounts, noise=0.5)))
    for k in amounts:  # (almost) noise-free: shares follow the amounts
        assert exact[k]["share_percent"] == pytest.approx(truth[k], abs=3)
    t = by_letter(unmix(X, spectrum(amounts)))
    assert {k for k, v in t.items() if v["detected"]} == {"A", "C", "D"}
    for k in amounts:  # noisy: within the validated error range (90th pct 6.9 pp)
        assert t[k]["share_percent"] == pytest.approx(truth[k], abs=8)
    assert sum(v["share_percent"] for v in t.values()) == pytest.approx(100, abs=0.1)
    assert t["B"]["share_percent"] == 0 and t["E"]["share_percent"] == 0


def test_overlapping_thiram_does_not_create_milbemycin() -> None:
    """Thiram 1380 overlaps Milbemycin oxime 1376 — the peak-window method failed here."""
    t = by_letter(unmix(X, spectrum({"E": 20000}, noise=10)))
    assert not t["C"]["detected"] and t["E"]["detected"]


def test_trace_rule() -> None:
    """Detected substances with a share below 5 % are reported as "trace" (uncertain)."""
    r = unmix(X, spectrum({"E": 20000, "A": 500}, noise=4))
    t = by_letter(r)
    assert t["A"]["detected"] and t["A"]["share_percent"] < 5
    assert t["A"]["status"] == "trace" and t["E"]["status"] == "detected"
    assert sum(v["share_percent"] for v in t.values()) == pytest.approx(100, abs=0.1)  # unchanged
    for v in t.values():  # status always follows the rule
        expected = "not detected" if not v["detected"] else ("trace" if v["share_percent"] < 5 else "detected")
        assert v["status"] == expected


def test_blank_detects_nothing() -> None:
    for seed in range(5):
        r = unmix(X, spectrum({}, seed=seed))
        assert not r["any_detected"]
        assert all(t["share_percent"] == 0 for t in r["targets"])
        assert not r["inconclusive"]


def test_panel_subset_and_errors() -> None:
    r = unmix(X, spectrum({"A": 500, "E": 500}), letters=["A", "E"])
    assert [t["target"] for t in r["targets"]] == ["A", "E"] and r["panel"] == ["A", "E"]
    with pytest.raises(ValueError):
        unmix(X, spectrum({}), letters=["Z"])


def test_shifted_axis_is_interpolated() -> None:
    x2 = X + 0.5
    y = np.interp(x2, X, spectrum({"B": 800}))
    t = by_letter(unmix(x2, y))
    assert t["B"]["detected"] and t["B"]["share_percent"] == 100.0


def test_unknown_substance_is_inconclusive() -> None:
    """4-MBA is not in the library: NNLS alone would report it as Spirotetramat."""
    ys = [json.loads((FIXTURES_DIR / f"test2_rep{i}.json").read_text(encoding="utf-8"))["Intensities"]
          for i in (1, 2, 3)]
    r = unmix(X, np.mean(ys, axis=0))
    assert r["inconclusive"] and r["residual_ratio"] > 10


def test_library_mixture_is_not_inconclusive() -> None:
    r = unmix(X, spectrum({"A": 2000, "B": 1500, "E": 5000}))
    assert not r["inconclusive"] and r["residual_ratio"] < 3
