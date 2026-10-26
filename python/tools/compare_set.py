"""Compare a set measured on the phone with the same analysis run on the Mac (milestone 6).

Usage (from python/):  python tools/compare_set.py <set folder> [presets.json]

Reads the raw ``rep*.json`` of a set folder copied from the phone, recomputes the peak
analysis (preset from the set's meta.json) and the screening (panel from meta.json) with the
Mac's numpy, and compares every number with what the phone saved. Nothing is written.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sers.analysis import analyse_set  # noqa: E402
from sers.presets import get_preset  # noqa: E402
from sers.storage import read_reps  # noqa: E402
from sers.unmixing import unmix  # noqa: E402

SKIP = {"analysed", "created", "folder"}  # timestamps / names, not results


def diffs(phone, mac, path="", out=None):
    """Every numeric difference between two JSON-like trees: [(path, phone, mac, |Δ|)]."""
    out = [] if out is None else out
    if isinstance(phone, dict) and isinstance(mac, dict):
        for k in sorted(set(phone) | set(mac)):
            if k not in SKIP:
                diffs(phone.get(k), mac.get(k), f"{path}.{k}", out)
    elif isinstance(phone, list) and isinstance(mac, list) and len(phone) == len(mac):
        for i, (a, b) in enumerate(zip(phone, mac)):
            diffs(a, b, f"{path}[{i}]", out)
    elif isinstance(phone, (int, float)) and isinstance(mac, (int, float)) \
            and not isinstance(phone, bool) and not isinstance(mac, bool):
        out.append((path, phone, mac, abs(float(phone) - float(mac))))
    elif phone != mac:
        out.append((path, phone, mac, None))
    return out


def report(name: str, phone: dict | None, mac: dict | None) -> bool:
    if phone is None and mac is None:
        print(f"{name}: not on the phone, skipped")
        return True
    d = diffs(phone, mac)
    num = [x for x in d if x[3] is not None]
    other = [x for x in d if x[3] is None]
    worst = max(num, key=lambda x: x[3] / max(abs(x[1]), 1e-12), default=None)
    rel = worst[3] / max(abs(worst[1]), 1e-12) if worst else 0.0
    print(f"{name}: {len(num)} numbers compared, max relative difference {rel:.2e}"
          + (f" at {worst[0]} (phone {worst[1]}, Mac {worst[2]})" if worst and worst[3] else ""))
    for p, a, b, _ in other:
        print(f"  DIFFERENT {p}: phone {a!r} vs Mac {b!r}")
    return not other and rel < 1e-6


def main() -> int:
    folder = Path(sys.argv[1])
    presets_path = Path(sys.argv[2]) if len(sys.argv) > 2 else folder.parent.parent / "presets.json"
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    p = meta["params"]
    x, reps = read_reps(folder)
    dur = meta.get("durations") or {}
    print(f"{meta['folder'] if 'folder' in meta else folder.name}: status {meta.get('status')}, "
          f"{len(reps)} scans, laser {p['laser_power']}, {p['int_time']} s, {p['averages']} avg, "
          f"raster {'on' if p['raster'] else 'off'}, total {dur.get('total_s', '?')} s, "
          f"device {(meta.get('device') or {}).get('serial')}"
          + (" (SIMULATOR)" if (meta.get("device") or {}).get("simulated") else ""))

    ok = True
    a_phone = meta.get("analysis")
    a_mac = None
    if a_phone:
        preset = get_preset(a_phone["preset"], presets_path)
        a_mac = json.loads(json.dumps(analyse_set(x, reps, preset, float(p["int_time"])),
                                      default=lambda o: o.tolist() if hasattr(o, "tolist") else o))
        for s in a_phone["summary"]:
            print(f"  peak {s['label']}: {s['position']['mean']:.1f} ± {s['position']['sd']:.1f} cm-1, "
                  f"height {s['height_counts']['mean']:.0f} ± {s['height_counts']['sd']:.0f}, "
                  f"RSD {s['height_counts']['rsd_percent']:.1f} %")
    ok &= report("peak analysis", a_phone, a_mac)

    u_phone = meta.get("unmixing")
    u_mac = None
    if u_phone:
        u_mac = json.loads(json.dumps(unmix(x, np.mean(reps, axis=0), u_phone["panel"]),
                                      default=lambda o: o.tolist() if hasattr(o, "tolist") else o))
        print(f"  screening: residual/noise {u_phone['residual_ratio']}, "
              f"{'INCONCLUSIVE' if u_phone['inconclusive'] else 'conclusive'}; " + ", ".join(
                  f"{t['target']} {t['status']} t={t['t_value']:.1f} {t['share_percent']:.0f}%"
                  for t in u_phone["targets"]))
    ok &= report("screening", u_phone, u_mac)
    print("RESULT:", "phone == Mac" if ok else "DIFFERENCES (see above)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
