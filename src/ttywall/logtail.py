"""The last log lines in memory, redacted when they are taken (About page, ``GET /api/v1/system/log``)."""

from __future__ import annotations

import collections
import logging
import threading

LINES = 200
_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


class TailHandler(logging.Handler):
    def __init__(self, lines: int = LINES) -> None:
        super().__init__()
        self._buf: collections.deque[str] = collections.deque(maxlen=lines)
        self._lock2 = threading.Lock()
        self.setFormatter(logging.Formatter(_FORMAT))

    def emit(self, record: logging.LogRecord) -> None:
        from ttywall.core.scheduler import redact

        try:
            # redacted before it is stored: a secret never sits in this buffer
            line = redact(self.format(record), (), limit=2000)
        except Exception:  # noqa: BLE001 logging must never raise
            return
        with self._lock2:
            self._buf.append(line)

    def lines(self, n: int = LINES) -> list[str]:
        with self._lock2:
            return list(self._buf)[-max(0, n):]


_handler: TailHandler | None = None


def install() -> TailHandler:
    global _handler
    if _handler is None:
        _handler = TailHandler()
        logging.getLogger().addHandler(_handler)
    return _handler


def tail(n: int = LINES) -> list[str]:
    return _handler.lines(n) if _handler is not None else []
