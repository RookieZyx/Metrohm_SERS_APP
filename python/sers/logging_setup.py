"""Logging to ``<log dir>/<YYYY-MM-DD>.log`` (all device commands and replies) plus the console.

The default log dir is ``Documents\\SERS_App\\logs``. In the windowed exe there is no
console (``sys.stderr`` is None), so only the file handler is added.
"""
from __future__ import annotations

import logging
import sys
from datetime import date
from pathlib import Path

from .paths import LOG_DIR

_FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


class DropClientResets(logging.Filter):
    """Drop asyncio's "ConnectionResetError [WinError 10054]" tracebacks.

    Windows' proactor event loop logs one whenever a browser or phone drops its
    connection abruptly. It is harmless and only makes the log look broken.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        exc = record.exc_info[1] if record.exc_info else None
        return not (record.name == "asyncio" and isinstance(exc, ConnectionResetError))


def setup_logging(log_dir: Path = LOG_DIR, console_level: int = logging.WARNING) -> Path:
    """Configure the root logger once; return the log file path."""
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{date.today():%Y-%m-%d}.log"
    root = logging.getLogger()
    if not any(getattr(h, "_sers_app", False) for h in root.handlers):
        fh = logging.FileHandler(path, encoding="utf-8")
        fh.setFormatter(logging.Formatter(_FORMAT))
        fh.setLevel(logging.INFO)
        handlers: list[logging.Handler] = [fh]
        if sys.stderr is not None:
            ch = logging.StreamHandler()
            ch.setFormatter(logging.Formatter("%(levelname)s: %(message)s"))
            ch.setLevel(console_level)
            handlers.append(ch)
        for h in handlers:
            h.addFilter(DropClientResets())
            h._sers_app = True  # type: ignore[attr-defined]
            root.addHandler(h)
        root.setLevel(logging.INFO)
    return path
