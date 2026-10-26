"""Where the app keeps its files: ``Documents\\SERS_App\\{data,logs}`` (CLAUDE.md v1.1).

Kept outside the program/build folder so rebuilding or updating the exe can never
delete measurements. On Android, Kotlin sets ``SERS_APP_HOME`` (to
``getExternalFilesDir(null)/SERS_App``) before importing ``sers``.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import sys
from pathlib import Path

log = logging.getLogger("mira.paths")

_FOLDERID_DOCUMENTS = "FDD39AD0-238F-46AF-ADB4-6C85480369C7"


def documents_dir() -> Path:
    """The user's Documents folder (follows OneDrive/folder redirection on Windows)."""
    if sys.platform == "win32":
        try:
            import ctypes
            import uuid
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                            ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

            guid = GUID.from_buffer_copy(uuid.UUID(_FOLDERID_DOCUMENTS).bytes_le)
            out = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(
                    ctypes.byref(guid), 0, None, ctypes.byref(out)) == 0:
                path = Path(out.value)
                ctypes.windll.ole32.CoTaskMemFree(out)
                return path
        except Exception as exc:  # fall back below
            log.warning("SHGetKnownFolderPath failed: %s", exc)
    return Path.home() / "Documents"


def app_home() -> Path:
    """``$SERS_APP_HOME`` if set (Android), else ``Documents/SERS_App``."""
    env = os.environ.get("SERS_APP_HOME")
    return Path(env) if env else documents_dir() / "SERS_App"


APP_HOME = app_home()
DATA_DIR = APP_HOME / "data"
LOG_DIR = APP_HOME / "logs"


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def move_tree_verified(src: Path, dst: Path) -> list[Path]:
    """Move every file under ``src`` to the same relative place under ``dst``.

    Copies all files first and verifies each copy by SHA-256; only when every file
    is verified are the originals deleted. A destination file that already exists
    with identical content is accepted; with different content the move stops
    (``FileExistsError``) before anything is deleted. Returns the moved files (relative).
    """
    files = sorted(p for p in src.rglob("*") if p.is_file())
    moved = []
    for f in files:
        rel = f.relative_to(src)
        target = dst / rel
        if target.exists():
            if _sha256(target) != _sha256(f):
                raise FileExistsError(f"{target} exists with different content")
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, target)
            if _sha256(target) != _sha256(f):
                raise OSError(f"verification failed for {target}")
        moved.append(rel)
    for f in files:  # all verified: remove originals
        f.unlink()
    for d in sorted((p for p in src.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
        d.rmdir()
    src.rmdir()
    log.info("moved %d files from %s to %s", len(moved), src, dst)
    return moved
