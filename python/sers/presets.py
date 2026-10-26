"""Analyte presets (named peak-window lists) stored in ``Documents\\SERS_App\\presets.json``.

The file is created with the built-in "4-MBA" example the first time it is read.
Names are unique (case-insensitive).
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from .analysis import BUILTIN_PRESETS, Preset
from .paths import APP_HOME

log = logging.getLogger("mira.presets")

PRESETS_PATH = APP_HOME / "presets.json"


def load_presets(path: Path = PRESETS_PATH) -> list[Preset]:
    """All presets, in file order. Creates the file with the built-ins if it is missing."""
    if not path.exists():
        save_presets(list(BUILTIN_PRESETS), path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    presets = []
    for d in doc.get("presets", []):
        try:
            presets.append(Preset.from_dict(d))
        except (KeyError, TypeError, ValueError) as exc:
            log.warning("skipping invalid preset %r: %s", d.get("name"), exc)
    return presets


def save_presets(presets: list[Preset], path: Path = PRESETS_PATH) -> None:
    """Write all presets atomically."""
    names = [p.validate().name.lower() for p in presets]
    if len(set(names)) != len(names):
        raise ValueError("preset names must be unique")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"presets": [p.to_dict() for p in presets]}, indent=2,
                              ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def get_preset(name: str, path: Path = PRESETS_PATH) -> Preset:
    """The preset called ``name`` (case-insensitive); KeyError if there is none."""
    for p in load_presets(path):
        if p.name.lower() == name.strip().lower():
            return p
    raise KeyError(f"no preset named {name!r}")


def upsert_preset(preset: Preset, path: Path = PRESETS_PATH,
                  old_name: str | None = None) -> list[Preset]:
    """Create ``preset`` (``old_name=None``), or replace the preset called ``old_name``.

    Creating never overwrites: a name that already exists (case-insensitive) raises
    ValueError, as does renaming onto another preset's name. KeyError if ``old_name``
    does not exist.
    """
    preset.validate()
    presets = load_presets(path)
    new_key = preset.name.lower()
    old_key = old_name.strip().lower() if old_name else None
    if old_key is not None and old_key not in {p.name.lower() for p in presets}:
        raise KeyError(f"no preset named {old_name!r}")
    for p in presets:
        if p.name.lower() == new_key and p.name.lower() != old_key:
            raise ValueError(f"a preset named {p.name!r} already exists")
    if old_key is None:
        out = presets + [preset]
    else:
        out = [preset if p.name.lower() == old_key else p for p in presets]
    save_presets(out, path)
    return out


def delete_preset(name: str, path: Path = PRESETS_PATH) -> list[Preset]:
    """Remove the preset called ``name``; KeyError if there is none."""
    presets = load_presets(path)
    keep = [p for p in presets if p.name.lower() != name.strip().lower()]
    if len(keep) == len(presets):
        raise KeyError(f"no preset named {name!r}")
    save_presets(keep, path)
    return keep
