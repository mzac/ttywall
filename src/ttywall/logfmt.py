"""Log output format: ``text`` (default) or ``json``, one object per line (``TTYWALL_LOG_FORMAT``).

JSON keys: ``time`` (UTC, ISO 8601), ``level``, ``logger``, ``message``, ``source`` (the plugin instance id when
the line comes from a plugin task: ``current_source``, set by the scheduler in the task's context, so a plugin's own
loggers get it too) and ``exc`` (exception type only: a traceback may hold secrets). Every line is passed through the
same redaction as the log tail, so a credential in a message never reaches stdout.
"""

from __future__ import annotations

import contextvars
import datetime as _dt
import json
import logging

TEXT_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
# set by the scheduler at the start of each plugin task; asyncio copies the context into tasks it starts
current_source: contextvars.ContextVar[str | None] = contextvars.ContextVar("ttywall_log_source", default=None)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        from ttywall.core.scheduler import redact

        msg = record.getMessage()
        src = getattr(record, "source", None) or current_source.get()  # format() runs in the caller's context
        obj: dict[str, object] = {
            "time": _dt.datetime.fromtimestamp(record.created, _dt.timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(msg, (), limit=2000),
        }
        if src:
            obj["source"] = str(src)
        if record.exc_info and record.exc_info[0] is not None:
            obj["exc"] = record.exc_info[0].__name__
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def setup(level: str, fmt: str | None = None) -> None:
    """Configure the root logger. An unknown format falls back to text."""
    logging.basicConfig(level=level, format=TEXT_FORMAT)
    if (fmt or "").lower() == "json":
        for h in logging.getLogger().handlers:
            h.setFormatter(JsonFormatter())
