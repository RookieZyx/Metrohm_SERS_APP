"""Log filter: drop asyncio's harmless client-reset tracebacks, keep everything else."""
from __future__ import annotations

import logging

from sers.logging_setup import DropClientResets


def record(name: str, exc: BaseException | None) -> logging.LogRecord:
    exc_info = (type(exc), exc, None) if exc else None
    return logging.LogRecord(name, logging.ERROR, __file__, 1,
                             "Exception in callback _ProactorBasePipeTransport._call_connection_lost(None)",
                             None, exc_info)


def test_drops_asyncio_connection_reset() -> None:
    f = DropClientResets()
    assert f.filter(record("asyncio", ConnectionResetError(10054, "reset"))) is False


def test_keeps_everything_else() -> None:
    f = DropClientResets()
    assert f.filter(record("asyncio", OSError("other"))) is True
    assert f.filter(record("asyncio", None)) is True
    assert f.filter(record("mira.protocol", ConnectionResetError(10054, "reset"))) is True
    assert f.filter(record("mira.worker", None)) is True
