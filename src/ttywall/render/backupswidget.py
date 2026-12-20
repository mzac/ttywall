"""The core ``backups`` widget (issue #49): the newest good backup of every backup job, across all sources.

The convention a source follows (no plugin API change): an item that describes one backup job carries the labels
``backup`` (the job's name, up to 60 characters) and ``backup_last_ok`` (epoch seconds of its newest good backup;
absent or empty when there never was one). The item's own severity is not used: the widget measures the age itself, so
the limits are the store's ``problems.backups`` (core/backups.py, the same ones that raise the problems) unless the
box sets its own ``warn_age``/``crit_age``, which then change the box only. Jobs with the same name from several sources are one job, with the newest
time of them all. The ``kubernetes`` source publishes such items for the CronJobs named in its ``backup_cronjobs``
option.

Options (``OPTIONS_SCHEMA``): ``sources`` (source ids to read; default every source), ``warn_age`` (default ``26h``) and
``crit_age`` (default ``50h``) as seconds or ``30m`` / ``26h`` / ``2d``, ``jobs`` (per job: ``match`` a case-insensitive
glob of the job name, ``label``, ``warn_age``, ``crit_age``; the first match wins) and ``hide_ok``. A job that never had
a good backup is crit. Rows are sorted worst first, then oldest first. The border follows the worst job (red double for
crit, amber for warn) or, when all are fine, the stale or failed state of the sources read. Text from sources is
sanitised by the canvas.
"""

from __future__ import annotations

import fnmatch
import math
from dataclasses import dataclass
from typing import Any, Mapping

from ttywall.core.severity import Severity
from ttywall.core.state import SourceState, Store
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, sanitize

LABEL_JOB = "backup"
LABEL_LAST_OK = "backup_last_ok"
DEFAULT_WARN = 26 * 3600.0
DEFAULT_CRIT = 50 * 3600.0
MAX_JOBS = 200
MAX_NAME = 60
_DURATION = r"^\s*\d+(\.\d+)?\s*[smhd]?\s*$"
_AGE = {"oneOf": [{"type": "number", "minimum": 0}, {"type": "string", "pattern": _DURATION, "maxLength": 16}]}
OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "sources": {"type": "array", "maxItems": 40, "items": {"type": "string", "maxLength": 64}},
        "warn_age": _AGE,
        "crit_age": _AGE,
        "hide_ok": {"type": "boolean"},
        "jobs": {
            "type": "array", "maxItems": 100,
            "items": {"type": "object", "additionalProperties": False, "required": ["match"],
                      "properties": {"match": {"type": "string", "maxLength": 80},
                                     "label": {"type": "string", "maxLength": MAX_NAME},
                                     "warn_age": _AGE, "crit_age": _AGE}},
        },
    },
}


def shown_sources(options: Mapping[str, Any] | None) -> set[str]:
    """Source ids a box names (empty when it reads every source)."""
    return {s for s in (options or {}).get("sources") or () if isinstance(s, str) and s}


def _seconds(v: Any, default: float) -> float:
    from ttywall.config import ConfigError, parse_duration

    if v is None:
        return default
    try:
        return parse_duration(v)
    except ConfigError:
        return default


@dataclass
class Job:
    name: str
    last_ok: float | None
    source: str
    live: bool  # the source that reported the newest backup is fresh
    key: str = ""  # "<source>|<item key>" of that item: the keyboard's row key (a problem key when it is one)
    sev: Severity = Severity.OK
    age: float | None = None


def _limits(options: Mapping[str, Any], name: str, policy: Any = None) -> tuple[str, float, float]:
    warn, crit = policy.limits(name) if policy is not None else (DEFAULT_WARN, DEFAULT_CRIT)
    warn = _seconds(options.get("warn_age"), warn)
    crit = _seconds(options.get("crit_age"), crit)
    label = name
    for j in options.get("jobs") or ():
        if isinstance(j, Mapping) and fnmatch.fnmatchcase(name.lower(), str(j.get("match", "")).lower()):
            label = sanitize(str(j.get("label") or name))[:MAX_NAME]
            return label, _seconds(j.get("warn_age"), warn), _seconds(j.get("crit_age"), crit)
    return label, warn, crit


def collect(store: Store, options: Mapping[str, Any], now: float) -> list[Job]:
    """The jobs the sources report, merged by name, with severity and age."""
    named = shown_sources(options)
    merged: dict[str, Job] = {}
    for sid in store.source_ids():
        if named and sid not in named:
            continue
        view = store.view(sid)
        live = view.status.state is SourceState.FRESH
        for it in view.items:
            name = sanitize(str(it.labels.get(LABEL_JOB, "")).strip())[:MAX_NAME]
            if not name or len(merged) >= MAX_JOBS and name not in merged:
                continue
            raw = it.labels.get(LABEL_LAST_OK, "")
            try:
                ts: float | None = float(raw) if str(raw).strip() else None
            except ValueError:
                ts = None
            if ts is not None and not math.isfinite(ts):
                ts = None
            cur = merged.get(name)
            if cur is None or (ts is not None and (cur.last_ok is None or ts > cur.last_ok)) \
                    or (ts == cur.last_ok and live and not cur.live):
                merged[name] = Job(name, ts, sid, live, f"{sid}|{it.key}")
    out = []
    for job in merged.values():
        label, warn, crit = _limits(options, job.name, store.policy.backups)
        job.name = label
        if job.last_ok is None:
            job.sev = Severity.CRIT
        else:
            job.age = max(0.0, now - job.last_ok)
            job.sev = Severity.CRIT if job.age >= crit else Severity.WARN if job.age >= warn else Severity.OK
        out.append(job)
    out.sort(key=lambda j: (-int(j.sev), -(j.age if j.age is not None else math.inf), j.name.lower()))
    return out


def border(store: Store, jobs: list[Job], options: Mapping[str, Any], phase: int) -> tuple[W.BorderStyle, str, int]:
    """(border style, right-hand title text, its colour) for the box."""
    sources = shown_sources(options) or set(store.source_ids())
    probs = [p for p in store.problems() if p.source_id in sources and p.synthetic]
    late = [j for j in jobs if j.sev is not Severity.OK]
    if any(j.sev is Severity.CRIT for j in jobs):
        return W.BorderStyle("double", W.C_RED, W.C_BLACK, True), f"{len(late)} late", W.C_RED
    if late:
        return W.border_style(W.BoxState.WARN, phase), f"{len(late)} late", W.C_AMBER
    if probs:
        return W.border_style(W.box_state(probs, store), phase), "stale", W.C_AMBER
    return W.border_style(W.BoxState.CALM, phase), ("all ok" if jobs else "none"), W.C_GREEN if jobs else W.C_DIM


_TAG = {Severity.OK: "ok", Severity.WARN: "warn", Severity.CRIT: "crit"}


def fmt_backup_age(seconds: float) -> str:
    """Age in at most 5 characters, in hours up to 99 h: limits are usually in hours (26 h, 50 h), and ``1d`` for a
    30 h old backup would hide that it is past a 26 h limit."""
    s = max(0, int(seconds))
    if s < 3600:
        return W.fmt_age(s)
    if s < 100 * 3600:
        return f"{s // 3600}h"
    return f"{s // 86400}d"


def draw_backups(canvas: Canvas, jobs: list[Job], options: Mapping[str, Any]) -> None:
    w, h = canvas.w, canvas.h
    if w <= 0 or h <= 0:
        return
    if options.get("hide_ok"):
        jobs = [j for j in jobs if j.sev is not Severity.OK]
    if not jobs:
        canvas.text_ellipsis(0, 0, "all backups fresh" if options.get("hide_ok") else "no backup jobs reported",
                             w, W.C_GREEN if options.get("hide_ok") else W.C_DIM)
        return
    # keyboard (17.8): every row is announced, and the list starts at canvas.scroll when the box was scrolled
    off = min(max(0, canvas.scroll), len(jobs) - 1)
    avail = jobs[off:]
    reserve = 1 if h >= 2 and (off > 0 or len(avail) > h) else 0
    shown = avail[: max(1, h - reserve)]
    if canvas.marker is not None:
        canvas.marker.keys, canvas.marker.first, canvas.marker.explicit = [j.key for j in jobs], off, True
    show_src = w >= 52
    for y, j in enumerate(shown):
        fg = W.C_RED if j.sev is Severity.CRIT else W.C_AMBER if j.sev is Severity.WARN else W.C_LIGHTGREEN
        dim = not j.live
        age = "never" if j.age is None else fmt_backup_age(j.age)
        tail = f"{age:>5} {_TAG[j.sev]:<4}"
        x = w - len(tail)
        canvas.text_ellipsis(max(0, x), y, tail, w, W.C_DIM if dim else fg, bold=j.sev is Severity.CRIT and not dim)
        room = max(0, x - 1)
        if show_src and room > 24:
            src = sanitize(j.source)[:12]
            canvas.text_ellipsis(x - 1 - len(src), y, src, 12, W.C_DIM)
            room -= len(src) + 1
        canvas.text_ellipsis(0, y, j.name, room, W.C_DIM if dim else W.C_GREY)
        canvas.row(y, j.key)
    if reserve and len(shown) < h:
        more = len(avail) - len(shown)
        note = f"+{more} more" if more else ""
        if off > 0:
            note = (note + "  " if note else "") + f"{off} above"
        canvas.text_ellipsis(0, len(shown), note, w, W.C_DIM)
