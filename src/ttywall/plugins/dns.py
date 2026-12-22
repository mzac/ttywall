"""dns plugin: resolver probes (docs/plugins/dns.md).

Sends one query per resolver and configured name (UDP, an ``A`` or ``AAAA`` question with recursion desired) with a
small built-in DNS client, and judges the answer: none, an error code, a wrong address, or slow. Read-only towards
the resolvers in the only way a DNS probe can be: an ordinary lookup, which lands in their query logs, so the
interval is slow (60 s) and every probe is one datagram. No zone transfers, no updates, no other query types.
"""

from __future__ import annotations

import asyncio
import ipaddress
import random
import struct
from typing import Any, Mapping, Sequence

from ttywall.plugin_api import Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, SEV_FG, Cell, ProblemsWidget,
                                     draw_table, meter_row, notice)

SEVERITY_DEFAULTS = {"no_answer": "crit", "error": "warn", "slow": "info"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
RCODES = {0: "NOERROR", 1: "FORMERR", 2: "SERVFAIL", 3: "NXDOMAIN", 4: "NOTIMP", 5: "REFUSED"}
QTYPE_A, QTYPE_AAAA = 1, 28
MAX_PROBES = 40


# ---- a minimal DNS client ------------------------------------------------------------------------------------------


def encode_name(name: str) -> bytes:
    name = name.rstrip(".")
    if not name or len(name) > 253 or not name.isascii() or not name.isprintable():
        raise ValueError("a name to resolve must be printable ASCII, at most 253 characters")
    out = b""
    for label in name.split("."):
        if not 0 < len(label) <= 63 or " " in label:
            raise ValueError("a name to resolve has an empty or too long label")
        out += bytes([len(label)]) + label.encode("ascii")
    return out + b"\x00"


def build_query(txid: int, name: str, qtype: int) -> bytes:
    """One standard recursive query: header, one question, no other sections."""
    return struct.pack("!HHHHHH", txid, 0x0100, 1, 0, 0, 0) + encode_name(name) + struct.pack("!HH", qtype, 1)


def _skip_name(data: bytes, pos: int) -> int:
    while True:
        if pos >= len(data):
            raise ValueError("truncated name")
        n = data[pos]
        if n == 0:
            return pos + 1
        if n & 0xC0 == 0xC0:
            if pos + 2 > len(data):
                raise ValueError("truncated pointer")
            return pos + 2
        if n & 0xC0:
            raise ValueError("bad label")
        pos += 1 + n


def parse_response(data: bytes, txid: int) -> tuple[int, list[str]]:
    """-> (rcode, addresses of the A and AAAA records). ``ValueError`` when it is no answer to this query."""
    if len(data) < 12:
        raise ValueError("short datagram")
    rid, flags, qd, an, _ns, _ar = struct.unpack("!HHHHHH", data[:12])
    if rid != txid or not flags & 0x8000:
        raise ValueError("not the answer to our query")
    rcode = flags & 0x0F
    pos = 12
    for _ in range(qd):
        pos = _skip_name(data, pos) + 4
    addrs: list[str] = []
    for _ in range(min(an, 64)):
        pos = _skip_name(data, pos)
        if pos + 10 > len(data):
            raise ValueError("truncated record")
        rtype, _cls, _ttl, rdlen = struct.unpack("!HHIH", data[pos:pos + 10])
        pos += 10
        rdata = data[pos:pos + rdlen]
        if len(rdata) != rdlen:
            raise ValueError("truncated record data")
        pos += rdlen
        if rtype == QTYPE_A and rdlen == 4:
            addrs.append(str(ipaddress.IPv4Address(rdata)))
        elif rtype == QTYPE_AAAA and rdlen == 16:
            addrs.append(str(ipaddress.IPv6Address(rdata)))
    return rcode, addrs


class _Once(asyncio.DatagramProtocol):
    def __init__(self, fut: "asyncio.Future[bytes]") -> None:
        self.fut = fut

    def datagram_received(self, data: bytes, addr: Any) -> None:
        if not self.fut.done():
            self.fut.set_result(data)

    def error_received(self, exc: Exception) -> None:
        if not self.fut.done():
            self.fut.set_exception(ConnectionError("the resolver refused the datagram"))


async def query(host: str, port: int, name: str, qtype: int, timeout: float) -> tuple[int, list[str], float]:
    """One lookup -> (rcode, addresses, milliseconds). ``TimeoutError``/``ConnectionError``/``OSError`` when there is
    no answer, ``ValueError`` when the answer is not a DNS answer to this question."""
    loop = asyncio.get_running_loop()
    txid = random.SystemRandom().getrandbits(16)
    packet = build_query(txid, name, qtype)
    fut: asyncio.Future[bytes] = loop.create_future()
    started = loop.time()
    transport, _ = await asyncio.wait_for(loop.create_datagram_endpoint(lambda: _Once(fut), remote_addr=(host, port)),
                                          timeout)
    try:
        transport.sendto(packet)
        data = await asyncio.wait_for(fut, max(0.05, timeout - (loop.time() - started)))
    finally:
        transport.close()
    ms = (loop.time() - started) * 1000
    rcode, addrs = parse_response(data, txid)
    return rcode, addrs, ms


def parse_resolver(text: str) -> tuple[str, int]:
    s = str(text).strip()
    host, port = s, 53
    if s.startswith("["):
        host, _, rest = s[1:].partition("]")
        if rest.startswith(":"):
            port = int(rest[1:]) if rest[1:].isdigit() else 0
        elif rest:
            port = 0
    elif s.count(":") == 1:
        host, _, p = s.partition(":")
        port = int(p) if p.isdigit() else 0
    if not host or not 0 < port < 65536 or any(c.isspace() or c in "/@#?" for c in host):
        raise ValueError("option resolvers: use 'address', 'address:port' or '[ipv6]:port'")
    return host, port


def parse_name(text: str) -> tuple[str, str | None]:
    """'example.com' or 'example.com=192.0.2.10' (the address the answer must contain) -> (name, expected)."""
    name, sep, want = str(text).strip().partition("=")
    name, want = name.strip(), want.strip()
    encode_name(name)
    if sep:
        try:
            ipaddress.ip_address(want)
        except ValueError:
            raise ValueError("option names: the part after '=' must be an IP address") from None
    return name, (str(ipaddress.ip_address(want)) if sep else None)


class DnsPlugin(Plugin):
    api = 1
    name = "dns"
    title = "DNS resolvers"
    category = "dns"
    summary = "Resolve names against chosen DNS servers and check answers."
    keywords = ('resolver', 'lookup', 'dig')
    default_interval = 60.0
    secrets: Mapping[str, str] = {}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["resolvers", "names"],
        "properties": {
            "resolvers": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 10,
                          "title": "Resolvers",
                          "description": "One per line: 'address' or 'address:port' (IPv6: '[2001:db8::53]:53'), "
                                         "e.g. 192.0.2.53",
                          "x-ttywall": {"order": 1}},
            "names": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 10,
                      "default": ["example.com"], "title": "Names to resolve",
                      "description": "One per line. Add '=address' to require that address in the answer "
                                     "(nas.example.net=192.0.2.10). Use one internal and one external name. "
                                     "Every name is asked of every resolver each time",
                      "x-ttywall": {"order": 2}},
            "fail_after": {"type": "integer", "minimum": 1, "maximum": 20, "default": 3, "title": "Failures in a row",
                           "description": "How many times in a row a resolver may stay silent before it is a problem",
                           "x-ttywall": {"order": 3}},
            "slow_ms": {"type": "integer", "minimum": 1, "default": 200, "title": "Slow above",
                        "description": "An answer slower than this is reported (info by default)",
                        "x-ttywall": {"order": 4, "unit": "ms"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 5, "advanced": True}},
        },
    }

    def __init__(self) -> None:
        self._silent: dict[str, int] = {}  # probe key -> how many polls in a row got no answer

    @staticmethod
    def _probes(ctx: Context) -> list[tuple[str, int, str, str, str | None]]:
        resolvers = [parse_resolver(r) for r in (ctx.config.get("resolvers") or []) if str(r).strip()]
        names = [parse_name(n) for n in (ctx.config.get("names") or []) if str(n).strip()]
        if not resolvers or not names:
            raise ValueError("options resolvers and names need at least one entry")
        if len(resolvers) * len(names) > MAX_PROBES:
            raise ValueError(f"at most {MAX_PROBES} probes (resolvers times names)")
        out = []
        for host, port in resolvers:
            rname = host if port == 53 else f"{host}:{port}"
            for n, want in names:
                out.append((host, port, rname, n, want))
        return out

    async def _probe(self, ctx: Context, host: str, port: int, name: str, want: str | None) -> dict[str, Any]:
        timeout = float(ctx.config.get("timeout") or 2.0)
        qtype = QTYPE_AAAA if want and ":" in want else QTYPE_A
        try:
            rcode, addrs, ms = await query(host, port, name, qtype, timeout)
        except (asyncio.TimeoutError, TimeoutError):
            return {"result": "silent", "detail": f"no answer in {timeout:g}s"}
        except (ConnectionError, OSError):
            return {"result": "silent", "detail": "no answer (connection refused or unreachable)"}
        except ValueError:
            return {"result": "bad", "detail": "malformed answer"}
        res: dict[str, Any] = {"ms": round(ms, 1), "addrs": addrs[:4]}
        if rcode != 0:
            return {**res, "result": "error", "detail": RCODES.get(rcode, f"rcode {rcode}")}
        if want is not None and want not in addrs:
            got = ", ".join(addrs[:2]) or "no address"
            return {**res, "result": "bad", "detail": f"wrong answer: {got}"}
        if not addrs and want is None:
            return {**res, "result": "bad", "detail": "empty answer"}
        return {**res, "result": "ok", "detail": f"{', '.join(addrs[:2])} in {ms:.0f} ms"}

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        fail_after = int(ctx.config.get("fail_after", 3))
        slow = float(ctx.config.get("slow_ms", 200))
        probes = self._probes(ctx)
        results = await asyncio.gather(*(self._probe(ctx, h, p, n, w) for h, p, _r, n, w in probes))
        items: list[Item] = []
        per: dict[str, dict[str, Any]] = {}
        seen = set()
        for (_h, _p, rname, name, _w), r in zip(probes, results):
            key = f"probe/{rname}/{name}"
            seen.add(key)
            labels = {"resolver": rname, "name": name, "kind": "probe"}
            title = f"{rname} {name}"
            res = r["result"]
            if res == "silent":
                n = self._silent[key] = self._silent.get(key, 0) + 1
                if n >= fail_after:
                    items.append(Item(key, title, Severity.parse(sev["no_answer"]), f"{r['detail']} ({n} times in a row)",
                                      labels=labels))
                else:
                    items.append(Item(key, title, Severity.INFO, f"{r['detail']} ({n} of {fail_after})", labels=labels))
            else:
                self._silent.pop(key, None)
                if res in ("error", "bad"):
                    items.append(Item(key, title, Severity.parse(sev["error"]), r["detail"], labels=labels))
                elif r["ms"] > slow:
                    items.append(Item(key, title, Severity.parse(sev["slow"]), f"slow: {r['detail']}", labels=labels))
                else:
                    items.append(Item(key, title, Severity.OK, r["detail"], labels=labels))
            p = per.setdefault(rname, {"resolver": rname, "probes": 0, "answered": 0, "ok": 0, "ms": []})
            p["probes"] += 1
            p["answered"] += "ms" in r
            p["ok"] += res == "ok"
            if "ms" in r:
                p["ms"].append(r["ms"])
        for k in [k for k in self._silent if k not in seen]:
            del self._silent[k]  # a probe that is no longer configured
        rows = [{"resolver": p["resolver"], "probes": p["probes"], "answered": p["answered"], "ok": p["ok"],
                 "ms": round(sum(p["ms"]) / len(p["ms"]), 1) if p["ms"] else None} for p in per.values()]
        return Snapshot(items=tuple(items), facts={"resolvers": rows, "probes": len(items),
                                                   "failing": sum(1 for i in items if i.severity >= Severity.WARN)})

    async def test(self, ctx: Context) -> str:
        host, port, rname, name, want = self._probes(ctx)[0]
        r = await self._probe(ctx, host, port, name, want)
        if r["result"] == "silent":
            raise ConnectionError(f"{rname} gave no answer for {name}")
        return f"{rname} answered {name}: {r['detail']}"


# ---- widgets ---------------------------------------------------------------------------------------------------


def _state(row: Mapping[str, Any]) -> tuple[str, int]:
    if not row["answered"]:
        return "DOWN", C_RED
    if row["ok"] < row["probes"]:
        return "DEGRADED", C_YELLOW
    return "UP", C_GREEN


class SummaryWidget:
    """One row per resolver: state, probes answered, average answer time; a last line with the totals."""

    COLUMNS = (Column("RESOLVER", 8, 9, max_width=30), Column("STATE", 5, 10), Column("OK", 3, 8, "r"),
               Column("AVG MS", 6, 5, "r"))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("resolvers")
        if not rows:
            notice(canvas, view, "no data")
            return
        stale = view.status.state.value != "fresh"
        cells = []
        for r in rows:
            word, fg = _state(r)
            if stale:
                word, fg = "STALE", C_GREY
            cells.append((Cell(r["resolver"], C_WHITE), Cell(word, fg, True), Cell(f"{r['ok']}/{r['probes']}", C_WHITE),
                          Cell("-" if r["ms"] is None else f"{r['ms']:g}", C_GREY if stale else C_WHITE)))
        used = draw_table(canvas, self.COLUMNS, cells)
        if used < canvas.h:
            down = sum(1 for r in rows if not r["answered"])
            if down == len(rows):
                text, fg = "NO RESOLVER ANSWERS", C_RED
            elif down or view.facts.get("failing"):
                text, fg = f"{len(rows) - down} of {len(rows)} resolvers answer, {view.facts.get('failing', 0)} probes failing", C_YELLOW
            else:
                text, fg = f"all {len(rows)} resolvers answer", C_GREEN
            canvas.text_ellipsis(0, canvas.h - 1 if canvas.h - 1 > used else used, text, canvas.w, fg, bold=fg != C_GREEN)


class ProbesWidget:
    """Every probe (resolver and name) with its result, problems first."""

    COLUMNS = (Column("RESOLVER", 8, 9, max_width=24), Column("NAME", 8, 8, max_width=32), Column("RESULT", 6, 10),
               Column("DETAIL", 10, 3))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        probes: Sequence[Item] = sorted((i for i in view.items if i.key.startswith("probe/")),
                                        key=lambda i: (-int(i.severity), i.title))
        if not probes:
            notice(canvas, view, "no data")
            return
        word = {Severity.OK: ("OK", C_GREEN), Severity.INFO: ("NOTE", C_DIM), Severity.WARN: ("WARN", C_YELLOW),
                Severity.CRIT: ("DOWN", C_RED)}
        rows = []
        for i in probes:
            w, fg = word.get(i.severity, ("?", C_GREY))
            rows.append((Cell(i.labels.get("resolver", ""), C_WHITE), Cell(i.labels.get("name", ""), C_WHITE),
                         Cell(w, fg, i.severity >= Severity.WARN), Cell(i.detail, C_GREY)))
        draw_table(canvas, self.COLUMNS, rows)


class TimesWidget:
    """One bar per resolver: its average answer time in the last poll, scaled to the slowest one."""

    FLOOR_MS = 50.0  # the full bar is at least this long, so a few milliseconds do not look slow

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("resolvers")
        if not rows:
            notice(canvas, view, "no data")
            return
        stale = view.status.state.value != "fresh"
        worst: dict[str, Severity] = {}
        for i in view.items:
            res = i.labels.get("resolver", "")
            if i.key.startswith("probe/"):
                worst[res] = max(worst.get(res, Severity.OK), i.severity)
        top = max([self.FLOOR_MS] + [r["ms"] for r in rows if r["ms"] is not None])
        shown = rows if len(rows) <= canvas.h else rows[: max(0, canvas.h - 1)]
        name_w = max(len(r["resolver"]) for r in rows)
        for y, r in enumerate(shown):
            if r["answered"]:
                fg, text = SEV_FG.get(worst.get(r["resolver"], Severity.OK), C_GREEN), f"{r['ms']:g} ms"
            else:  # red from the first silent poll, like the summary (the item is only info until fail_after)
                fg, text = C_RED, "DOWN"
            if stale:
                fg, text = C_GREY, "STALE" if not r["answered"] else text
            meter_row(canvas, y, r["resolver"], 0.0 if r["ms"] is None else r["ms"] / top, text, fg, name_w, 8)
        if len(shown) < len(rows) and len(shown) < canvas.h:
            canvas.text_ellipsis(0, len(shown), f"+{len(rows) - len(shown)} more", canvas.w, C_DIM)


DnsPlugin.widgets = {"summary": SummaryWidget, "probes": ProbesWidget, "times": TimesWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
TimesWidget.size_hints = SizeHints((28, 2), (50, 4), (100, 8), "both")
ProbesWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
