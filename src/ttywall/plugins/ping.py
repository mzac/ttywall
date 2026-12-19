"""ping plugin: reachability and latency of hosts you list (docs/plugins/ping.md).

Read-only towards the targets in the only way a ping can be: ICMP echo requests (unprivileged ICMP datagram
sockets, no root and no ``CAP_NET_RAW``) or, where the kernel does not allow those, a TCP connect to a port that
is closed again at once (no data is sent). Every poll sends ``count`` probes per target, at most
``MAX_CONCURRENT`` targets at a time.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import shlex
from collections import deque
from typing import Any, Mapping

from ttywall.plugin_api import Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._icmp import IcmpUnavailable, SockFactory, icmp_probes, open_icmp_socket, resolve
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, V_SPARK, Cell,
                                     ProblemsWidget, Tile, draw_table, draw_tiles, notice, parse_options, plan_columns, spark)

log = logging.getLogger(__name__)

SEVERITY_DEFAULTS = {"down": "crit", "slow": "warn", "loss": "warn"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
MAX_TARGETS = 50
MAX_CONCURRENT = 16
HISTORY = 240  # polls kept per target for the sparklines
TCP_PORTS = (443, 80)  # tried in turn when a target names no port
OPTIONS = {"method": ("icmp", "tcp"), "port": int, "warn_ms": float, "crit_ms": float, "loss_warn": float,
           "loss_crit": float}


# ---- TCP connect ----------------------------------------------------------------------------------------------


async def tcp_probe(addr: str, ports: tuple[int, ...], timeout: float, refused_is_alive: bool
                    ) -> tuple[float | None, int | None, str]:
    """One connect attempt per port in turn -> (ms or None, port that answered, how). The connection is closed at
    once without sending anything."""
    loop = asyncio.get_running_loop()
    refused = False
    for port in ports:
        started = loop.time()
        try:
            _r, w = await asyncio.wait_for(asyncio.open_connection(addr, port), timeout)
        except ConnectionRefusedError:
            if refused_is_alive:  # the host answered with a reset: it is up, only the port is closed
                return (loop.time() - started) * 1000, port, "reset"
            refused = True
            continue
        except (asyncio.TimeoutError, TimeoutError, OSError):
            continue
        ms = (loop.time() - started) * 1000
        w.close()
        try:
            await w.wait_closed()
        except OSError:
            pass
        return ms, port, "connect"
    return None, None, "refused" if refused else "timeout"


# ---- options ---------------------------------------------------------------------------------------------------


def parse_target(line: str, n: int) -> dict[str, Any]:
    """``[name=]host [method=icmp|tcp] [port=N] [warn_ms=N] [crit_ms=N] [loss_warn=N] [loss_crit=N]``"""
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
    name, host = name.strip(), host.strip()
    if not name or not host or any(c.isspace() or c in "/@#?" for c in host) or len(name) > 60 or not name.isprintable():
        raise ValueError(f"{where}: use 'host' or 'name=host'")
    opts = parse_options(shlex.join(parts[1:]), OPTIONS, where)
    if "port" in opts and not 0 < opts["port"] < 65536:
        raise ValueError(f"{where}: port must be 1-65535")
    for k in ("warn_ms", "crit_ms", "loss_warn", "loss_crit"):
        if k in opts and not opts[k] > 0:
            raise ValueError(f"{where}: {k} must be above 0")
    for k in ("loss_warn", "loss_crit"):
        if k in opts and opts[k] > 100:
            raise ValueError(f"{where}: {k} is a percentage (at most 100)")
    return {"name": name, "host": host, **opts}


def classify(avg: float | None, loss: float, warn_ms: float | None, crit_ms: float | None, loss_warn: float,
             loss_crit: float) -> tuple[str, str]:
    """-> (state 'ok'|'warn'|'crit', reason) for a poll in which at least one probe was answered."""
    if loss >= loss_crit:
        return "crit", f"{loss:g}% loss"
    if crit_ms is not None and avg is not None and avg >= crit_ms:
        return "crit", f"{avg:.0f} ms"
    if loss >= loss_warn:
        return "warn", f"{loss:g}% loss"
    if warn_ms is not None and avg is not None and avg >= warn_ms:
        return "warn", f"{avg:.0f} ms"
    return "ok", ""


class PingPlugin(Plugin):
    api = 1
    name = "ping"
    title = "Ping"
    category = "network"
    summary = "Reachability and round-trip time of hosts."
    keywords = ('icmp', 'latency', 'reachable')
    default_interval = 30.0
    secrets: Mapping[str, str] = {}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["targets"],
        "properties": {
            "targets": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": MAX_TARGETS,
                        "title": "Targets",
                        "description": "One per line: 'host' or 'name=host', then optional key=value pairs: "
                                       "method=icmp|tcp, port=443, warn_ms=100, crit_ms=500, loss_warn=20, "
                                       "loss_crit=50. Example: router=192.0.2.1 warn_ms=20",
                        "x-ttywall": {"order": 1}},
            "count": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3, "title": "Probes per poll",
                      "description": "Echo requests (or connects) per target and poll; loss and jitter come from them",
                      "x-ttywall": {"order": 2}},
            "fail_after": {"type": "integer", "minimum": 1, "maximum": 20, "default": 3, "title": "Failed polls in a row",
                           "description": "A target that answers nothing this many polls in a row is down",
                           "x-ttywall": {"order": 3}},
            "warn_ms": {"type": "number", "exclusiveMinimum": 0, "title": "Slow above (default)",
                        "description": "Average round trip that is a warning. Empty: latency is not judged",
                        "x-ttywall": {"order": 4, "unit": "ms"}},
            "crit_ms": {"type": "number", "exclusiveMinimum": 0, "title": "Very slow above (default)",
                        "description": "Average round trip that is critical. Empty: not judged",
                        "x-ttywall": {"order": 5, "unit": "ms"}},
            "loss_warn": {"type": "number", "minimum": 0, "maximum": 100, "default": 20, "title": "Loss warning",
                          "description": "Share of lost probes in one poll that is a warning",
                          "x-ttywall": {"order": 6, "unit": "%"}},
            "loss_crit": {"type": "number", "minimum": 0, "maximum": 100, "default": 60, "title": "Loss critical",
                          "description": "Share of lost probes in one poll that is critical (still some answers)",
                          "x-ttywall": {"order": 7, "unit": "%"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 8, "advanced": True}},
        },
    }

    # Tests set these to 0: spreading targets over the first moments of a poll and spacing probes of one target
    # keeps many targets from bursting.
    start_jitter = 0.5
    probe_gap = 0.2

    def __init__(self, sock_factory: SockFactory | None = None) -> None:
        self._factory: SockFactory = sock_factory or open_icmp_socket
        self._fails: dict[str, int] = {}
        self._hist: dict[str, deque[float | None]] = {}
        self._warned = False

    # -- one target

    async def _measure(self, ctx: Context, t: Mapping[str, Any], sem: asyncio.Semaphore) -> dict[str, Any]:
        count = int(ctx.config.get("count", 3))
        timeout = float(ctx.config.get("timeout") or 2.0)
        async with sem:
            if self.start_jitter:
                await asyncio.sleep(random.random() * self.start_jitter)
            try:
                family, addr = await resolve(t["host"])
            except (OSError, UnicodeError):
                return {"rtts": [None] * count, "method": t.get("method", "icmp"), "note": "cannot resolve the name"}
            method, note = t.get("method", "icmp"), ""
            if method == "icmp":
                try:
                    rtts = await icmp_probes(self._factory, family, addr, count, timeout, self.probe_gap)
                    return {"rtts": rtts, "method": "icmp", "note": ""}
                except IcmpUnavailable as e:
                    if not self._warned:
                        self._warned = True
                        log.warning("ping %s: ICMP %s; using TCP connect instead (docs/plugins/ping.md)", ctx.id, e)
                    method, note = "tcp", "ICMP not permitted, TCP connect used"
                except OSError:  # no route to the target
                    return {"rtts": [None] * count, "method": "icmp", "note": ""}
            ports = (t["port"],) if "port" in t else TCP_PORTS
            fallback = t.get("method", "icmp") == "icmp"
            rtts: list[float | None] = []
            how = ""
            for n in range(count):
                if n and self.probe_gap:
                    await asyncio.sleep(self.probe_gap)
                ms, _port, how = await tcp_probe(addr, ports, timeout, refused_is_alive=fallback and "port" not in t)
                rtts.append(ms)
            if how == "reset":
                note = "ICMP not permitted, TCP reset used"
            return {"rtts": rtts, "method": "tcp", "note": note}

    # -- poll

    def _targets(self, ctx: Context) -> list[dict[str, Any]]:
        lines = [str(x) for x in (ctx.config.get("targets") or []) if str(x).strip()]
        if not lines:
            raise ValueError("option targets needs at least one entry")
        if len(lines) > MAX_TARGETS:
            raise ValueError(f"at most {MAX_TARGETS} targets")
        out = [parse_target(line, n) for n, line in enumerate(lines, 1)]
        names = [t["name"] for t in out]
        if len(set(names)) != len(names):
            raise ValueError("option targets: names must be unique")
        return out

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        targets = self._targets(ctx)
        fail_after = int(ctx.config.get("fail_after", 3))
        d_warn, d_crit = ctx.config.get("warn_ms"), ctx.config.get("crit_ms")
        d_lw, d_lc = float(ctx.config.get("loss_warn", 20)), float(ctx.config.get("loss_crit", 60))
        sem = asyncio.Semaphore(MAX_CONCURRENT)
        results = await asyncio.gather(*(self._measure(ctx, t, sem) for t in targets))
        items: list[Item] = []
        rows: list[dict[str, Any]] = []
        seen = set()
        for t, r in zip(targets, results):
            name = t["name"]
            seen.add(name)
            got = [x for x in r["rtts"] if x is not None]
            lost = len(r["rtts"]) - len(got)
            loss = round(100.0 * lost / len(r["rtts"]), 1)
            avg = sum(got) / len(got) if got else None
            jitter = (sum(abs(b - a) for a, b in zip(got, got[1:])) / (len(got) - 1)) if len(got) > 1 else None
            hist = self._hist.setdefault(name, deque(maxlen=HISTORY))
            hist.append(round(avg, 1) if avg is not None else None)
            labels = {"kind": "target", "host": t["host"], "method": r["method"]}
            key, title = f"target/{name}", name
            if not got:
                n = self._fails[name] = self._fails.get(name, 0) + 1
                why = r["note"] if r["note"] == "cannot resolve the name" else "no reply"
                if n >= fail_after:
                    state = "down"
                    items.append(Item(key, title, Severity.parse(sev["down"]), f"{why} ({n} poll{'' if n == 1 else 's'} in a row)", labels=labels))
                else:
                    state = "pending"
                    items.append(Item(key, title, Severity.INFO, f"{why} ({n} of {fail_after})", labels=labels))
            else:
                self._fails.pop(name, None)
                state, reason = classify(avg, loss, t.get("warn_ms", d_warn), t.get("crit_ms", d_crit),
                                         float(t.get("loss_warn", d_lw)), float(t.get("loss_crit", d_lc)))
                head = f"{_ms(avg)} ms, {loss:g}% loss"
                if state == "ok":
                    items.append(Item(key, title, Severity.OK, head, labels=labels))
                else:
                    # crit is always critical; a warning follows the severity mapping of its cause
                    sv = Severity.CRIT if state == "crit" else Severity.parse(sev["slow" if reason.endswith("ms") else "loss"])
                    items.append(Item(key, title, sv, f"{head} ({reason})", labels=labels))
            rows.append({"name": name, "host": t["host"], "method": r["method"], "state": state, "note": r["note"],
                         "rtt": None if avg is None else round(avg, 1),
                         "min": round(min(got), 1) if got else None, "max": round(max(got), 1) if got else None,
                         "jitter": None if jitter is None else round(jitter, 1), "loss": loss,
                         "history": list(hist)})
        for k in [k for k in self._fails if k not in seen]:
            del self._fails[k]
        for k in [k for k in self._hist if k not in seen]:
            del self._hist[k]
        up = [r for r in rows if r["state"] in ("ok", "warn", "crit")]
        rtts = [r["rtt"] for r in up if r["rtt"] is not None]
        icmp = {r["method"] for r in rows}
        notes = sorted({r["note"] for r in rows if r["note"]})
        return Snapshot(items=tuple(items), facts={
            "targets": rows, "total": len(rows), "up": len(up),
            "down": sum(1 for r in rows if r["state"] == "down"),
            "avg_rtt": round(sum(rtts) / len(rtts), 1) if rtts else None,
            "icmp": "icmp" in icmp, "notes": notes,
            "strip": (f"{len(up)}/{len(rows)}" + (f" {sum(rtts) / len(rtts):.0f} ms" if rtts else "")) if rows else ""})

    async def test(self, ctx: Context) -> str:
        t = self._targets(ctx)[0]
        r = await self._measure(ctx, t, asyncio.Semaphore(1))
        got = [x for x in r["rtts"] if x is not None]
        if not got:
            raise ConnectionError(f"{t['name']} gave no reply ({r['note'] or r['method']})")
        extra = f"; {r['note']}" if r["note"] else ""
        return f"{t['name']} answered {len(got)} of {len(r['rtts'])} probes by {r['method']}, {sum(got) / len(got):.0f} ms{extra}"


# ---- widgets ---------------------------------------------------------------------------------------------------

STATE_WORD = {"ok": ("UP", C_GREEN), "warn": ("SLOW", C_YELLOW), "crit": ("BAD", C_RED), "down": ("DOWN", C_RED),
              "pending": ("?", C_YELLOW)}
STATE_ORDER = {"down": 0, "crit": 1, "pending": 2, "warn": 3, "ok": 4}


def _ms(v: float | None) -> str:
    return "-" if v is None else (f"{v:.0f}" if v >= 10 else f"{v:.1f}")


def _worst_first(rows: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Worst state first, then by name with numbers in natural order (ap2 before ap10)."""
    def natural(name: str) -> list[Any]:
        return [(0, int(p), "") if p.isdigit() else (1, 0, p.lower()) for p in re.split(r"(\d+)", name) if p]
    return sorted(rows, key=lambda r: (STATE_ORDER.get(r["state"], 9), natural(str(r["name"]))))


class ListWidget:
    """One row per target: state, round trip, loss, jitter and a sparkline of the latest polls. A column that has
    nothing to show (no loss anywhere, no jitter) is left out."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("targets")
        if not rows:
            notice(canvas, view, "no data")
            return
        stale = view.status.state.value != "fresh"
        rows = _worst_first(rows)
        any_loss = any(r["loss"] for r in rows)
        any_jitter = any(r["jitter"] for r in rows)
        any_method = len({r["method"] for r in rows}) > 1
        spark_w = 0
        if canvas.w >= 56:
            spark_w = min(30, max(10, canvas.w - 50))
        cols = [Column("TARGET", 6, 9, max_width=28), Column("STATE", 4, 10), Column("RTT", 6, 8, "r")]
        if any_loss:
            cols.append(Column("LOSS", 5, 6, "r"))
        if any_jitter:
            cols.append(Column("JITTER", 7, 3, "r"))
        if any_method:
            cols.append(Column("VIA", 4, 2))
        if spark_w:
            cols.append(Column("HISTORY", spark_w, 4))
        cells = []
        for r in rows:
            word, fg = ("STALE", C_GREY) if stale else STATE_WORD.get(r["state"], ("?", C_GREY))
            line = [Cell(r["name"], C_WHITE), Cell(word, fg, True), Cell(_ms(r["rtt"]) + " ms" if r["rtt"] is not None else "-",
                                                                          C_GREY if stale else C_WHITE)]
            if any_loss:
                line.append(Cell(f"{r['loss']:g}%", C_YELLOW if r["loss"] and not stale else C_DIM))
            if any_jitter:
                line.append(Cell("-" if r["jitter"] is None else _ms(r["jitter"]) + " ms", C_DIM))
            if any_method:
                line.append(Cell(r["method"], C_DIM))
            if spark_w:
                line.append(Cell(" " * spark_w))
            cells.append(tuple(line))
        # the HISTORY cells are blank placeholders the sparklines are drawn into: keep the column
        draw_table(canvas, tuple(cols), cells, hide_empty=False)
        if spark_w and canvas.h > 1:
            room = canvas.h - 1  # below the header; with more rows than room the last line is "+N more"
            shown = len(rows) if len(rows) <= room else max(0, room - 1)
            self._sparks(canvas, rows[:shown], cols, cells)

    @staticmethod
    def _sparks(canvas: Canvas, rows: list[Mapping[str, Any]], cols: list[Column], cells: list[Any]) -> None:
        plan = plan_columns(cols, cells, canvas.w)
        x = 0
        for i, w in plan:
            if cols[i].title == "HISTORY":
                for y, r in enumerate(rows, 1):
                    vals = [v for v in r["history"] if v is not None]
                    if len(vals) < 2:
                        continue
                    top = max(vals)
                    series = [top if v is None else v for v in r["history"]]
                    spark(canvas, x, y, w, series, V_SPARK if r["state"] != "down" else C_RED)
            x += w + 2


class SummaryWidget:
    """'12/12 up, avg 3 ms' with the worst targets underneath when there is room."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if not f.get("total"):
            notice(canvas, view, "no data")
            return
        stale = view.status.state.value != "fresh"
        down, total = f["down"], f["total"]
        text = f"{f['up']}/{total} up"
        if f.get("avg_rtt") is not None:
            text += f", avg {f['avg_rtt']:.0f} ms"
        fg = C_GREY if stale else (C_GREEN if not down else C_RED)
        canvas.text_ellipsis(0, 0, text, canvas.w, fg, bold=True)
        y = 1
        bad = [r for r in _worst_first(f["targets"]) if r["state"] != "ok"]
        room = canvas.h - 1
        for r in bad[: max(0, room if len(bad) <= room else room - 1)]:
            word, wfg = STATE_WORD.get(r["state"], ("?", C_GREY))
            canvas.text_ellipsis(0, y, f"{word:<5}{r['name']}", canvas.w, C_GREY if stale else wfg)
            y += 1
        if len(bad) > room and room >= 2:
            canvas.text_ellipsis(0, y, f"+{len(bad) - (room - 1)} more", canvas.w, C_DIM)
        elif not bad and y < canvas.h and f.get("notes"):
            canvas.text_ellipsis(0, y, f["notes"][0], canvas.w, C_DIM)


class TilesWidget:
    """A grid of up/down tiles, worst first: name, state and round trip, and the loss (or the TCP method) under it."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("targets")
        if not rows:
            notice(canvas, view, "no data")
            return
        stale = view.status.state.value != "fresh"
        tiles = []
        for r in _worst_first(rows):
            word, fg = STATE_WORD.get(r["state"], ("?", C_GREY))
            value = word if r["rtt"] is None else f"{word} {_ms(r['rtt'])} ms"
            note = f"{r['loss']:g}% loss" if r["loss"] and r["state"] != "down" else (
                "via tcp" if r["method"] == "tcp" else "")
            tiles.append(Tile(str(r["name"]), "STALE" if stale else value, C_GREY if stale else fg, note))
        draw_tiles(canvas, tiles, 16)


PingPlugin.widgets = {"list": ListWidget, "summary": SummaryWidget, "tiles": TilesWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
ListWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
SummaryWidget.size_hints = SizeHints((24, 3), (40, 6), (80, 20), "both")
TilesWidget.size_hints = SizeHints((16, 3), (64, 9), None, "both")
