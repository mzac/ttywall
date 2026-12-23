"""ntp plugin: health of time servers, and of ttywall's own clock (docs/plugins/ntp.md).

Read-only in the only way a time query can be: plain SNTP client requests (mode 3, version 4, UDP 123). It never
configures a server. One request per target and poll (default every 64 seconds, never below 16, with a little
jitter), at most 8 targets at a time. A kiss-o'-death answer (RATE, DENY, RSTR) is honoured: the target is left
alone for a long while, longer each time.
"""

from __future__ import annotations

import asyncio
import logging
import random
import shlex
import statistics
import time
from collections import deque
from typing import Any, AsyncIterator, Callable, Mapping

from ttywall.plugin_api import Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, V_SPARK, Cell,
                                     draw_table, notice, parse_options, plan_columns, spark)
from ttywall.plugins._sntp import KISS_BACKOFF, KISS_STOP, KissOfDeath, SntpError, query as sntp_query

log = logging.getLogger(__name__)

SEVERITY_DEFAULTS = {"down": "crit", "unsynced": "crit", "offset": "warn", "stratum": "warn", "kiss": "warn",
                     "own_clock": "warn"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
MAX_TARGETS = 20
MAX_CONCURRENT = 8
MIN_INTERVAL = 16.0         # seconds: asking a time server more often than this is rude
HISTORY = 120               # polls kept per target (sparklines, jitter)
OPTIONS = {"port": int, "version": int, "warn_ms": float, "crit_ms": float, "expected_stratum": int}
BACKOFF_MAX = 3600.0
STOP_BACKOFF = 3600.0       # DENY / RSTR: ask again after an hour at the earliest
LOCKED, FREE_RUN, UNKNOWN = "locked", "free-run", "unknown"


# ---- options ---------------------------------------------------------------------------------------------------


def parse_target(line: str, n: int) -> dict[str, Any]:
    """``[name=]host [port=123] [version=4] [warn_ms=N] [crit_ms=N] [expected_stratum=N]``; an IPv6 address is
    written bare (``2001:db8::1``) or in brackets."""
    where = f"option targets, line {n}"
    try:
        parts = shlex.split(line)
    except ValueError:
        raise ValueError(f"{where}: unbalanced quotes") from None
    if not parts:
        raise ValueError(f"{where}: empty")
    name, sep, host = parts[0].partition("=")
    if not sep:
        name, host = parts[0], parts[0]
    name, host = name.strip(), host.strip().strip("[]")
    if not name or not host or any(c.isspace() or c in "/@#?" for c in host) or len(name) > 60 or not name.isprintable():
        raise ValueError(f"{where}: use 'host' or 'name=host'")
    opts = parse_options(shlex.join(parts[1:]), OPTIONS, where)
    if "port" in opts and not 0 < opts["port"] < 65536:
        raise ValueError(f"{where}: port must be 1-65535")
    if "version" in opts and opts["version"] not in (3, 4):
        raise ValueError(f"{where}: version must be 3 or 4")
    for k in ("warn_ms", "crit_ms"):
        if k in opts and not opts[k] > 0:
            raise ValueError(f"{where}: {k} must be above 0")
    if "expected_stratum" in opts and not 1 <= opts["expected_stratum"] <= 15:
        raise ValueError(f"{where}: expected_stratum must be 1-15")
    return {"name": name, "host": host, **opts}


def jitter_of(values: list[float | None]) -> float | None:
    """RMS of the differences of consecutive offsets (the way ntpd defines jitter), ms; None below 3 samples."""
    v = [x for x in values if x is not None]
    if len(v) < 3:
        return None
    return round((sum((b - a) ** 2 for a, b in zip(v, v[1:])) / (len(v) - 1)) ** 0.5, 3)


def lock_state(rows: list[Mapping[str, Any]], median_ms: float | None, limit_ms: float) -> str:
    """``locked``: a synchronised server answered and ttywall's clock is within ``limit_ms`` of the median. ``free-run``:
    no usable reference (nothing answers for good, or only unsynchronised servers) or the clock is further off.
    ``unknown``: nothing is known yet (the first polls)."""
    if any(r["state"] in ("ok", "warn", "crit") for r in rows):
        return LOCKED if median_ms is not None and abs(median_ms) <= limit_ms else FREE_RUN
    return UNKNOWN if all(r["state"] == "pending" for r in rows) else FREE_RUN


class NtpPlugin(Plugin):
    api = 1
    name = "ntp"
    title = "NTP"
    category = "time"
    page_scenes = ("clock",)
    summary = "Clock offset and lock against an NTP server."
    keywords = ('sntp', 'time sync', 'offset', 'lock')
    default_interval = 64.0
    secrets: Mapping[str, str] = {}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["targets"],
        "properties": {
            "targets": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": MAX_TARGETS,
                        "title": "Servers",
                        "description": "One per line: 'host' or 'name=host', then optional key=value pairs: port=123, "
                                       "version=4, warn_ms=50, crit_ms=500, expected_stratum=1. Example: gps=ntp1.example.net expected_stratum=1",
                        "x-ttywall": {"order": 1}},
            "fail_after": {"type": "integer", "minimum": 1, "maximum": 20, "default": 3, "title": "Failed polls in a row",
                           "description": "A server that does not answer this many polls in a row is unreachable",
                           "x-ttywall": {"order": 2}},
            "warn_ms": {"type": "number", "exclusiveMinimum": 0, "default": 100, "title": "Offset warning",
                        "description": "Difference between the server's clock and ttywall's that is a warning",
                        "x-ttywall": {"order": 3, "unit": "ms"}},
            "crit_ms": {"type": "number", "exclusiveMinimum": 0, "default": 1000, "title": "Offset critical",
                        "description": "Difference that is critical",
                        "x-ttywall": {"order": 4, "unit": "ms"}},
            "expected_stratum": {"type": "integer", "minimum": 1, "maximum": 15, "title": "Expected stratum (default)",
                                 "description": "A server with a higher stratum is a warning (e.g. 1 for a GPS box that fell back to network time). Empty: not judged",
                                 "x-ttywall": {"order": 5}},
            "check_own_clock": {"type": "boolean", "default": True, "title": "Check ttywall's own clock",
                                "description": "Compare the clock of the ttywall host with the median of the servers",
                                "x-ttywall": {"order": 6}},
            "own_clock_ms": {"type": "number", "exclusiveMinimum": 0, "default": 500, "title": "Own clock tolerance",
                             "description": "Difference of ttywall's clock from the servers' median that is a problem, and the limit for the NTP lock lamp",
                             "x-ttywall": {"order": 7, "unit": "ms"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 8, "advanced": True}},
        },
    }

    # Tests set these to 0: a spread of the first moments of a poll and of the interval keeps many instances from bursting.
    start_jitter = 1.0
    interval_jitter = 0.1

    def __init__(self, query: Callable[..., Any] | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        self._query = query or sntp_query
        self._clock = clock
        self._fails: dict[str, int] = {}
        self._hist: dict[str, deque[float | None]] = {}
        self._dhist: dict[str, deque[float | None]] = {}
        self._backoff_until: dict[str, float] = {}
        self._kiss_n: dict[str, int] = {}
        self._kiss_code: dict[str, str] = {}

    # -- poll loop with jitter

    async def collect(self, ctx: Context) -> AsyncIterator[Snapshot]:
        while True:
            yield await self.poll(ctx)
            await asyncio.sleep(ctx.interval * (1.0 + random.uniform(-self.interval_jitter, self.interval_jitter)))

    def _targets(self, ctx: Context) -> list[dict[str, Any]]:
        lines = [str(x) for x in (ctx.config.get("targets") or []) if str(x).strip()]
        if not lines:
            raise ValueError("option targets needs at least one entry")
        if len(lines) > MAX_TARGETS:
            raise ValueError(f"at most {MAX_TARGETS} servers")
        out = [parse_target(line, n) for n, line in enumerate(lines, 1)]
        names = [t["name"] for t in out]
        if len(set(names)) != len(names):
            raise ValueError("option targets: names must be unique")
        return out

    # -- one target

    async def _ask(self, ctx: Context, t: Mapping[str, Any], sem: asyncio.Semaphore) -> dict[str, Any]:
        name = t["name"]
        if self._backoff_until.get(name, 0.0) > self._clock():
            return {"kind": "backoff", "code": self._kiss_code.get(name, "RATE"),
                    "left": self._backoff_until[name] - self._clock()}
        timeout = float(ctx.config.get("timeout") or 2.0)
        async with sem:
            if self.start_jitter:
                await asyncio.sleep(random.random() * self.start_jitter)
            try:
                r = await self._query(t["host"], t.get("port", 123), version=t.get("version", 4), timeout=timeout)
            except KissOfDeath as e:
                if e.code not in KISS_BACKOFF and e.code not in KISS_STOP:   # INIT, STEP, ...: not synchronised, no back-off
                    return {"kind": "unsync", "why": f"kiss code {e.code}"}
                n = self._kiss_n[name] = self._kiss_n.get(name, 0) + 1
                wait = STOP_BACKOFF if e.code in KISS_STOP else min(BACKOFF_MAX, max(ctx.interval, MIN_INTERVAL) * 2 ** n)
                self._backoff_until[name] = self._clock() + wait
                self._kiss_code[name] = e.code
                return {"kind": "kiss", "code": e.code, "left": wait}
            except SntpError as e:
                return {"kind": "unsync", "why": str(e)}
            except (ConnectionError, OSError) as e:
                return {"kind": "none", "why": str(e) or "no reply"}
        self._kiss_n.pop(name, None)
        self._kiss_code.pop(name, None)
        return {"kind": "reply", "r": r}

    # -- poll

    async def poll(self, ctx: Context) -> Snapshot:
        if ctx.interval < MIN_INTERVAL:
            raise ValueError(f"the interval must be at least {MIN_INTERVAL:g} seconds (time servers are not to be hammered)")
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        targets = self._targets(ctx)
        fail_after = int(ctx.config.get("fail_after", 3))
        d_warn, d_crit = float(ctx.config.get("warn_ms", 100)), float(ctx.config.get("crit_ms", 1000))
        d_exp = ctx.config.get("expected_stratum")
        own_ms = float(ctx.config.get("own_clock_ms", 500))
        sem = asyncio.Semaphore(MAX_CONCURRENT)
        results = await asyncio.gather(*(self._ask(ctx, t, sem) for t in targets))
        items: list[Item] = []
        rows: list[dict[str, Any]] = []
        seen = set()
        for t, res in zip(targets, results):
            name = t["name"]
            seen.add(name)
            row, item = self._judge(t, res, ctx, sev, fail_after, float(t.get("warn_ms", d_warn)),
                                    float(t.get("crit_ms", d_crit)), t.get("expected_stratum", d_exp))
            rows.append(row)
            items.append(item)
        for d in (self._fails, self._hist, self._dhist, self._backoff_until, self._kiss_n, self._kiss_code):
            for k in [k for k in d if k not in seen]:
                del d[k]
        usable = [r for r in rows if r["state"] in ("ok", "warn", "crit") and r["offset_ms"] is not None]
        median = round(statistics.median(r["offset_ms"] for r in usable), 3) if usable else None
        if ctx.config.get("check_own_clock", True) and median is not None:
            bad = abs(median) > own_ms
            sv = Severity.parse(sev["own_clock"]) if bad else Severity.OK
            behind = "behind" if median > 0 else "ahead of"
            items.append(Item("clock/ttywall", "ttywall's own clock", sv,
                              f"{abs(median):.0f} ms {behind} the servers (median of {len(usable)})" if bad
                              else f"within {own_ms:g} ms of the servers ({median:+.1f} ms)", labels={"kind": "own_clock"}))
        lock = lock_state(rows, median, own_ms)
        facts = self._facts(rows, usable, median, lock)
        return Snapshot(items=tuple(items), facts=facts)

    def _judge(self, t: Mapping[str, Any], res: Mapping[str, Any], ctx: Context, sev: Mapping[str, str], fail_after: int,
               warn_ms: float, crit_ms: float, expected: int | None) -> tuple[dict[str, Any], Item]:
        name, host = t["name"], t["host"]
        hist = self._hist.setdefault(name, deque(maxlen=HISTORY))
        dhist = self._dhist.setdefault(name, deque(maxlen=HISTORY))
        key, labels = f"target/{name}", {"kind": "target", "host": host}
        row: dict[str, Any] = {"name": name, "host": host, "port": t.get("port", 123), "state": "pending", "stratum": None,
                               "refid": "", "offset_ms": None, "delay_ms": None, "jitter_ms": None, "root_delay_ms": None,
                               "root_dispersion_ms": None, "leap": 0, "note": "", "history": [], "delay_history": []}
        kind = res["kind"]
        if kind == "backoff" or kind == "kiss":
            code = res["code"]
            mins = max(1, round(res["left"] / 60))
            row.update(state="backoff", note=f"{code}: not asking for {mins} min")
            hist.append(None)
            dhist.append(None)
            row["history"], row["delay_history"] = list(hist), list(dhist)
            return row, Item(key, name, Severity.parse(sev["kiss"]),
                             f"the server says {code}: backing off for {mins} min", labels=labels)
        if kind in ("none",):
            hist.append(None)
            dhist.append(None)
            n = self._fails[name] = self._fails.get(name, 0) + 1
            row["history"], row["delay_history"] = list(hist), list(dhist)
            why = res["why"]
            if n >= fail_after:
                row.update(state="down", note=why)
                return row, Item(key, name, Severity.parse(sev["down"]), f"{why} ({n} poll{'' if n == 1 else 's'} in a row)", labels=labels)
            row.update(state="pending", note=why)
            return row, Item(key, name, Severity.INFO, f"{why} ({n} of {fail_after})", labels=labels)
        self._fails.pop(name, None)
        if kind == "unsync":
            hist.append(None)
            dhist.append(None)
            row.update(state="unsync", note=res["why"], history=list(hist), delay_history=list(dhist))
            return row, Item(key, name, Severity.parse(sev["unsynced"]), f"unsynchronised ({res['why']})", labels=labels)
        r = res["r"]
        off_ms, delay_ms = r.offset * 1000.0, r.delay * 1000.0
        hist.append(round(off_ms, 3))
        dhist.append(round(delay_ms, 3))
        row.update(stratum=r.stratum, refid=r.refid, offset_ms=round(off_ms, 3), delay_ms=round(delay_ms, 3),
                   jitter_ms=jitter_of(list(hist)), root_delay_ms=round(r.root_delay * 1000, 3),
                   root_dispersion_ms=round(r.root_dispersion * 1000, 3), leap=r.leap, history=list(hist),
                   delay_history=list(dhist), version=r.version, precision_ms=round(r.precision * 1000, 6))
        if r.stratum >= 16 or r.leap == 3:
            row["state"] = "unsync"
            row["note"] = "stratum 16" if r.stratum >= 16 else "leap indicator: alarm"
            return row, Item(key, name, Severity.parse(sev["unsynced"]),
                             f"unsynchronised ({row['note']})", labels=labels)
        reasons: list[str] = []
        level = Severity.OK
        state = "ok"
        a = abs(off_ms)
        if a >= crit_ms:
            level, state = Severity.CRIT, "crit"
            reasons.append(f"offset {off_ms:+.1f} ms (critical at {crit_ms:g})")
        elif a >= warn_ms:
            level, state = Severity.parse(sev["offset"]), "warn"
            reasons.append(f"offset {off_ms:+.1f} ms (warning at {warn_ms:g})")
        if expected is not None and r.stratum > int(expected):
            level = max(level, Severity.parse(sev["stratum"]))
            state = "warn" if state == "ok" else state
            reasons.append(f"stratum {r.stratum}, expected {expected} or lower")
        if r.leap in (1, 2):
            level = max(level, Severity.INFO)
            reasons.append("leap second pending (" + ("insert" if r.leap == 1 else "delete") + ")")
        row["state"] = state
        head = f"{off_ms:+.1f} ms, delay {delay_ms:.1f} ms, stratum {r.stratum}" + (f" via {r.refid}" if r.refid else "")
        return row, Item(key, name, level, head + (f" - {'; '.join(reasons)}" if reasons else ""), labels=labels)

    @staticmethod
    def _facts(rows: list[dict[str, Any]], usable: list[dict[str, Any]], median: float | None, lock: str) -> dict[str, Any]:
        synced = [r for r in rows if r["state"] in ("ok", "warn", "crit")]
        best = min(synced, key=lambda r: (r["stratum"], abs(r["offset_ms"]))) if synced else None
        max_off = max((abs(r["offset_ms"]) for r in usable), default=None)
        total = len(rows)
        if synced:
            text = f"{len(synced)}/{total} synced"
            if max_off is not None:
                text += f", max offset {max_off:.1f} ms" if max_off < 100 else f", max offset {max_off:.0f} ms"
            text += f", stratum {best['stratum']}" + (f" via {best['refid']}" if best["refid"] else "")
        else:
            text = f"0/{total} synced" + ("" if any(r["state"] != "pending" for r in rows) else " (waiting for the first answers)")
        return {"targets": rows, "total": total, "synced": len(synced), "reachable": sum(1 for r in rows if r["stratum"] is not None),
                "max_offset_ms": None if max_off is None else round(max_off, 3), "offset_ms": median,
                "stratum": best["stratum"] if best else None, "refid": best["refid"] if best else "",
                "best": best["name"] if best else "", "lock": lock, "summary": text}

    async def test(self, ctx: Context) -> str:
        t = self._targets(ctx)[0]
        try:
            r = await self._query(t["host"], t.get("port", 123), version=t.get("version", 4), timeout=float(ctx.config.get("timeout") or 2.0))
        except KissOfDeath as e:
            raise ConnectionError(f"{t['name']} answered with the kiss-o'-death code {e.code}") from None
        except SntpError as e:
            raise ConnectionError(f"{t['name']} answered, but: {e}") from None
        return (f"{t['name']}: stratum {r.stratum}{' via ' + r.refid if r.refid else ''}, offset {r.offset * 1000:+.1f} ms, "
                f"delay {r.delay * 1000:.1f} ms")


# ---- widgets ---------------------------------------------------------------------------------------------------

STATE_WORD = {"ok": ("SYNC", C_GREEN), "warn": ("OFF", C_YELLOW), "crit": ("BAD", C_RED), "down": ("DOWN", C_RED),
              "pending": ("?", C_YELLOW), "unsync": ("UNSYNC", C_RED), "backoff": ("WAIT", C_YELLOW)}
STATE_ORDER = {"down": 0, "unsync": 1, "crit": 2, "backoff": 3, "pending": 4, "warn": 5, "ok": 6}


def _ms(v: float | None, sign: bool = False) -> str:
    if v is None:
        return "-"
    a = abs(v)
    s = f"{v:+.0f}" if sign and a >= 100 else f"{v:+.1f}" if sign else f"{v:.0f}" if a >= 100 else f"{v:.1f}"
    return s


def _worst_first(rows: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return sorted(rows, key=lambda r: (STATE_ORDER.get(r["state"], 9), str(r["name"]).lower()))


class ListWidget:
    """One row per server: state, stratum, reference, offset, delay, jitter and an offset sparkline. A column that
    has nothing to show is left out."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("targets")
        if not rows:
            notice(canvas, view, "no data")
            return
        stale = view.status.state.value != "fresh"
        rows = _worst_first(rows)
        spark_w = min(30, max(10, canvas.w - 62)) if canvas.w >= 72 else 0
        cols = [Column("SERVER", 6, 9, max_width=24), Column("STATE", 4, 10), Column("ST", 2, 8, "r"),
                Column("REF", 3, 5, max_width=10), Column("OFFSET", 7, 9, "r"), Column("DELAY", 6, 6, "r"),
                Column("JITTER", 7, 3, "r")]
        if spark_w:
            cols.append(Column("OFFSET HISTORY", spark_w, 4))
        cells = []
        for r in rows:
            word, fg = ("STALE", C_GREY) if stale else STATE_WORD.get(r["state"], ("?", C_GREY))
            hot = C_GREY if stale else (C_WHITE if r["state"] == "ok" else fg)
            line = [Cell(r["name"], C_WHITE), Cell(word, fg, True),
                    Cell("-" if r["stratum"] is None else str(r["stratum"]), C_DIM if stale else C_WHITE),
                    Cell(r["refid"] or "-", C_DIM),
                    Cell(_ms(r["offset_ms"], True) + " ms" if r["offset_ms"] is not None else "-", hot),
                    Cell(_ms(r["delay_ms"]) + " ms" if r["delay_ms"] is not None else "-", C_GREY),
                    Cell(_ms(r["jitter_ms"]) + " ms" if r["jitter_ms"] is not None else "-", C_DIM)]
            if spark_w:
                line.append(Cell(" " * spark_w))
            cells.append(tuple(line))
        draw_table(canvas, tuple(cols), cells, hide_empty=False)
        if spark_w and canvas.h > 1:
            room = canvas.h - 1
            shown = len(rows) if len(rows) <= room else max(0, room - 1)
            plan = plan_columns(cols, cells, canvas.w)
            x = 0
            for i, w in plan:
                if cols[i].title == "OFFSET HISTORY":
                    for y, r in enumerate(rows[:shown], 1):
                        vals = [v for v in r["history"] if v is not None]
                        if len(vals) < 2:
                            continue
                        series = [vals[0] if v is None else v for v in r["history"]]
                        spark(canvas, x, y, w, series, V_SPARK if r["state"] in ("ok", "warn") else C_RED, unit="ms",
                              min_span=1.0)
                x += w + 2


class SummaryWidget:
    """``4/4 synced, max offset 0.8 ms, stratum 1 via GPS``, then the servers that are not fine, worst first."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if not f.get("total"):
            notice(canvas, view, "no data")
            return
        stale = view.status.state.value != "fresh"
        lock = f.get("lock", UNKNOWN)
        fg = C_GREY if stale else (C_GREEN if lock == LOCKED else C_RED if lock == FREE_RUN else C_YELLOW)
        canvas.text_ellipsis(0, 0, f["summary"], canvas.w, fg, bold=True)
        y = 1
        if y < canvas.h and canvas.h >= 3:
            word = {LOCKED: "NTP LOCK", FREE_RUN: "NTP FREE-RUN"}.get(lock, "NTP ?")
            extra = f"  clock {f['offset_ms']:+.1f} ms" if f.get("offset_ms") is not None else ""
            canvas.text_ellipsis(0, y, word + extra, canvas.w, fg)
            y += 1
        bad = [r for r in _worst_first(f["targets"]) if r["state"] != "ok"]
        room = canvas.h - y
        for r in bad[: max(0, room if len(bad) <= room else room - 1)]:
            word, wfg = STATE_WORD.get(r["state"], ("?", C_GREY))
            note = f"  {r['note']}" if r["note"] else ""
            canvas.text_ellipsis(0, y, f"{word:<7}{r['name']}{note}", canvas.w, C_GREY if stale else wfg)
            y += 1
        if len(bad) > room > 1:
            canvas.text_ellipsis(0, y, f"+{len(bad) - (room - 1)} more", canvas.w, C_DIM)


NtpPlugin.widgets = {"list": ListWidget, "summary": SummaryWidget}
ListWidget.size_hints = SizeHints((40, 3), (80, 8), None, "both")
SummaryWidget.size_hints = SizeHints((30, 2), (50, 6), None, "both")
