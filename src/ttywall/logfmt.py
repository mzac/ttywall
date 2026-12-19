"""Log output format: ``text`` (default) or ``json``, one object per line (``TTYWALL_LOG_FORMAT``).

JSON keys: ``time`` (UTC, ISO 8601), ``level``, ``logger``, ``message``, ``source`` (the source/plugin instance
where the record names one) and ``exc`` (exception type only: a traceback may hold secrets). Every line is passed
through the same redaction as the log tail, so a credential in a message never reaches stdout.
"""

from __future__ import annotations

import datetime as _dt
import json
import logging
import re

TEXT_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
_PLUGIN = re.compile(r"^plugin (\S+?)(?::| failed|\s)")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        from ttywall.core.scheduler import redact

        msg = record.getMessage()
        src = getattr(record, "source", None)
        if not src:
            m = _PLUGIN.match(msg)
            src = m.group(1) if m else None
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
