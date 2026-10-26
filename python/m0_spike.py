"""Milestone 0 feasibility check: run ``sers.unmixing`` on the fixture spectra.

Runs unchanged on the Mac (``python m0_spike.py``) and on the phone (via Chaquopy), so the
two outputs can be compared number by number. Temporary — removed after milestone 0.
"""
from __future__ import annotations

import json
import platform
import sys

import numpy as np

from sers.analysis import als_baseline
from sers.mira.device import parse_spectrum_payload
from sers.mira.simulator import FIXTURES_DIR
from sers.standards.importer import LIBRARY_PATH
from sers.unmixing import load_library, unmix


def run() -> dict:
    """Mean of the three fixture reps → unmix against the full library (A–E)."""
    reps, x = [], None
    for i in (1, 2, 3):
        _, x, y = parse_spectrum_payload((FIXTURES_DIR / f"test2_rep{i}.json").read_bytes())
        reps.append(y)
    mean = np.mean(reps, axis=0)
    r = unmix(x, mean)
    return {
        "platform": f"{platform.system()} {platform.machine()}",
        "python": sys.version.split()[0],
        "numpy": np.__version__,
        "fixtures_dir": str(FIXTURES_DIR),
        "library_path": str(LIBRARY_PATH),
        "library_substances": [s["letter"] + " " + s["name"] for s in load_library()["substances"]],
        "points": int(x.size),
        "mean_checksum": round(float(mean.sum()), 6),
        "als_checksum": repr(float(als_baseline(mean).sum())),  # full precision
        "r2": round(r["r2"], 6),
        "residual_ratio": round(r["residual_ratio"], 6),
        "inconclusive": r["inconclusive"],
        "targets": [{"target": t["target"], "t_value": round(t["t_value"], 6),
                     "share_percent": t["share_percent"] if t["share_percent"] is None
                     else round(t["share_percent"], 4), "status": t["status"]}
                    for t in r["targets"]],
    }


def run_json() -> str:
    return json.dumps(run(), indent=1)


if __name__ == "__main__":
    print(run_json())
