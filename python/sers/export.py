"""Share / export of saved sets as zip files (Android, CLAUDE.md milestone 5).

The raw files are only read: a zip holds byte-for-byte copies (``rep1-3.json``,
``result.csv``, ``meta.json``, ``peaks.csv``, ``targets.csv``). Zips are written to an
``exports`` folder next to ``data``; older zips there are removed first, so the folder
only ever holds the latest export.
"""
from __future__ import annotations

import logging
import zipfile
from datetime import datetime
from pathlib import Path

from .storage import _FOLDER_RE, _check_folder

log = logging.getLogger("mira.export")


def _fresh_dir(out_dir: Path) -> None:
    """Create ``out_dir`` and delete earlier zips in it (nothing else)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.zip"):
        try:
            old.unlink()
        except OSError as exc:
            log.warning("could not remove old export %s: %s", old.name, exc)


def _add_folder(zf: zipfile.ZipFile, folder: Path, arc_prefix: str) -> int:
    """Add every file of ``folder`` (recursively) below ``arc_prefix``; returns the count."""
    n = 0
    for f in sorted(folder.rglob("*")):
        if f.is_file():
            zf.write(f, f"{arc_prefix}/{f.relative_to(folder).as_posix()}")
            n += 1
    return n


def zip_set(folder: str, data_dir: Path, out_dir: Path) -> Path:
    """Zip one saved set as ``<out_dir>/<folder>.zip`` (files inside ``<folder>/``).

    Raises ``ValueError`` for a name that is not a set folder, ``FileNotFoundError`` if the
    set does not exist.
    """
    src = _check_folder(folder, data_dir)
    _fresh_dir(out_dir)
    path = out_dir / f"{folder}.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        n = _add_folder(zf, src, folder)
    log.info("exported set %s (%d files, %d bytes)", folder, n, path.stat().st_size)
    return path


def zip_all(data_dir: Path, out_dir: Path, presets_path: Path | None = None,
            now: datetime | None = None) -> tuple[Path, int]:
    """Zip every saved set (``data/<folder>/...``) plus ``presets.json`` if present.

    Returns the zip path and the number of sets in it.
    """
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    _fresh_dir(out_dir)
    path = out_dir / f"SERS_App_export_{stamp}.zip"
    n_sets = 0
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if data_dir.is_dir():
            for p in sorted(data_dir.iterdir()):
                if p.is_dir() and _FOLDER_RE.fullmatch(p.name) and (p / "meta.json").is_file():
                    _add_folder(zf, p, f"data/{p.name}")
                    n_sets += 1
        if presets_path is not None and presets_path.is_file():
            zf.write(presets_path, "presets.json")
    log.info("exported all: %d sets (%d bytes)", n_sets, path.stat().st_size)
    return path, n_sets
