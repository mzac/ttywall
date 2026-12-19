"""nut plugin: UPS state from Network UPS Tools ``upsd`` (docs/plugins/nut.md).

Read-only: after an optional ``USERNAME``/``PASSWORD`` login only ``LIST UPS`` and ``LIST VAR <ups>`` are sent
(and ``LOGOUT``). It never sends ``INSTCMD``, ``SET``, ``FSD`` or any other command.
"""

from __future__ import annotations

import asyncio
import re
import shlex
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, Tile,
                                     draw_table, draw_tiles, fmt_age, notice)

SEVERITY_DEFAULTS = {"on_battery": "crit", "low_battery": "crit", "replace_battery": "warn", "load": "warn",
                     "stale": "warn", "bypass": "warn", "overload": "warn", "alarm": "warn"}
NAME_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,64}$")
MAX_LINES = 2000
STALE_CODES = {"DATA-STALE": "the UPS driver delivers no data (stale)",
               "DRIVER-NOT-CONNECTED": "upsd has no connection to the UPS driver"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
FLAGS = {"OL": "online", "OB": "on battery", "LB": "low battery", "RB": "replace battery", "CHRG": "charging",
         "DISCHRG": "discharging", "BYPASS": "bypass", "OVER": "overload", "TRIM": "trim", "BOOST": "boost",
         "ALARM": "alarm", "OFF": "off", "CAL": "calibrating", "FSD": "shutdown", "HB": "high battery"}


class NutError(ConnectionError):
    def __init__(self, msg: str, code: str = "") -> None:
        super().__init__(msg)
        self.code = code  # the upsd error code (``DATA-STALE`` ...) when upsd answered ERR


class _Conn:
    """One upsd session: send a line, read the answer. Lines are untrusted and capped."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, timeout: float) -> None:
        self.r, self.w, self.timeout = reader, writer, timeout
        self.sent: list[str] = []

    async def line(self) -> str:
        try:
            raw = await asyncio.wait_for(self.r.readline(), self.timeout)
        except ValueError:
            raise NutError("upsd sent a line that is too long") from None
        if not raw:
            raise NutError("upsd closed the connection")
        return raw.decode("utf-8", "replace").strip()

    async def command(self, cmd: str) -> None:
        self.sent.append(cmd.split(" ", 1)[0] if cmd.startswith("PASSWORD") else cmd)
        self.w.write(cmd.encode() + b"\n")
        await asyncio.wait_for(self.w.drain(), self.timeout)

    @staticmethod
    def _err(line: str) -> NutError:
        code = line[4:].split(" ", 1)[0]
        if code in ("ACCESS-DENIED", "USERNAME-REQUIRED", "PASSWORD-REQUIRED", "INVALID-PASSWORD",
                    "INVALID-USERNAME"):
            return AuthError(f"upsd refused access ({code}); check the user name and password, and that this "
                             "host is allowed in upsd.conf / upsd.users")  # type: ignore[return-value]
        return NutError(f"upsd answered ERR {code[:40]}", code)

    async def ok(self, cmd: str) -> None:
        await self.command(cmd)
        line = await self.line()
        if line.startswith("ERR"):
            raise self._err(line)
        if not line.startswith("OK"):
            raise NutError("unexpected answer from upsd")

    async def list(self, what: str) -> list[list[str]]:
        """``LIST <what>`` -> the data lines as token lists."""
        await self.command(f"LIST {what}")
        first = await self.line()
        if first.startswith("ERR"):
            raise self._err(first)
        if first != f"BEGIN LIST {what}":
            raise NutError("unexpected answer from upsd")
        rows: list[list[str]] = []
        for _ in range(MAX_LINES):
            line = await self.line()
            if line == f"END LIST {what}":
                return rows
            try:
                rows.append(shlex.split(line))
            except ValueError:
                raise NutError("malformed line from upsd") from None
        raise NutError("upsd list is too long")


def _f(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


class NutPlugin(Plugin):
    api = 1
    name = "nut"
    title = "UPS (NUT)"
    category = "servers"
    summary = "UPS status, battery and load from a NUT server."
    keywords = ('ups', 'battery', 'power', 'mains')
    default_interval = 10.0
    secrets = {"password": "Password of the NUT user (optional; most set-ups allow reading without a login)"}
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["host"],
        "properties": {
            "host": {"type": "string", "minLength": 1, "maxLength": 253, "title": "NUT server",
                     "description": "Host name or address of upsd, e.g. nut.example.net", "x-ttywall": {"order": 1}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 3493, "title": "Port",
                     "x-ttywall": {"order": 2}},
            "ups": {"type": "array", "items": {"type": "string", "pattern": NAME_RE.pattern}, "maxItems": 20,
                    "title": "UPS names", "description": "Only these UPSs (as in ups.conf); empty: every UPS upsd offers",
                    "x-ttywall": {"order": 3}},
            "username": {"type": "string", "maxLength": 64, "title": "User name",
                         "description": "Only when upsd needs a login to read; leave empty otherwise",
                         "x-ttywall": {"order": 4}},
            "load_warn": {"type": "integer", "minimum": 1, "maximum": 200, "default": 80, "title": "Load warning",
                          "description": "Warn when ups.load is above this", "x-ttywall": {"order": 5, "unit": "%"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 6, "advanced": True}},
        },
    }

    async def _session(self, ctx: Context) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
        host, port = str(ctx.config["host"]), int(ctx.config.get("port") or 3493)
        timeout = float(ctx.config.get("timeout") or 10)
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port, limit=65536), timeout)
        except asyncio.TimeoutError:
            raise NutError(f"timeout connecting to upsd at {host}:{port}") from None
        except OSError as e:
            raise NutError(f"cannot connect to upsd at {host}:{port} ({type(e).__name__})") from None
        conn = _Conn(reader, writer, timeout)
        try:
            user = str(ctx.config.get("username") or "")
            if user:
                pw = ctx.secret("password", required=True) or ""
                if any(c in x for x in (user, pw) for c in "\r\n\0 "):
                    raise ValueError("the NUT user name and password cannot contain spaces or line breaks")
                await conn.ok(f"USERNAME {user}")
                await conn.ok(f"PASSWORD {pw}")
            descr = {r[1]: (r[2] if len(r) > 2 else "") for r in await conn.list("UPS") if len(r) >= 2 and r[0] == "UPS" and NAME_RE.match(r[1])}
            want = [str(u) for u in ctx.config.get("ups") or []]
            names = [n for n in descr if not want or n in want]
            missing = [u for u in want if u not in descr]
            if missing:
                raise ValueError(f"upsd has no UPS named {missing[0][:40]!r} (it offers: {', '.join(sorted(descr)[:5])})")
            vars_: dict[str, dict[str, str]] = {}
            for n in names:
                try:
                    rows = await conn.list(f"VAR {n}")
                except AuthError:
                    raise
                except NutError as e:
                    if e.code in STALE_CODES:  # this UPS only: the others still report
                        vars_[n] = {"_stale": STALE_CODES[e.code]}
                        continue
                    raise
                vars_[n] = {r[2]: (r[3] if len(r) > 3 else "") for r in rows if len(r) >= 3 and r[0] == "VAR" and r[1] == n}
            try:
                await conn.command("LOGOUT")
                await conn.line()
            except (OSError, asyncio.TimeoutError, NutError):
                pass
            return descr, vars_
        except asyncio.TimeoutError:
            raise NutError(f"timeout talking to upsd at {host}:{port}") from None
        finally:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), 2)
            except (OSError, asyncio.TimeoutError):
                pass

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        descr, vars_ = await self._session(ctx)
        if not vars_:
            raise ValueError("upsd offers no UPS")
        load_warn = float(ctx.config.get("load_warn", 80))
        items: list[Item] = []
        listing: list[dict[str, Any]] = []
        for name in sorted(vars_):
            v = vars_[name]
            lb = {"kind": "nut", "ups": name}
            if v.get("_stale"):
                items.append(Item(f"{name}/data", f"{name}: data", Severity.parse(sev["stale"]),
                                  v["_stale"], labels=lb))
                listing.append({"name": name, "status": "STALE", "stale": True})
                continue
            status = v.get("ups.status", "")
            flags = status.split()
            if not flags:
                raise ValueError("ups.status missing from upsd")
            charge, load = _f(v.get("battery.charge")), _f(v.get("ups.load"))
            runtime = _f(v.get("battery.runtime"))
            items.append(Item(f"{name}/data", f"{name}: data", Severity.OK, "fresh", labels=lb))
            if "OB" in flags:
                extra = f", {charge:g}% left" if charge is not None else ""
                if runtime is not None:
                    extra += f", {fmt_age(runtime)} runtime"
                items.append(Item(f"{name}/power", f"{name}: power", Severity.parse(sev["on_battery"]),
                                  "on battery" + extra, labels=lb))
            else:
                items.append(Item(f"{name}/power", f"{name}: power", Severity.OK, "mains power", labels=lb))
            if "LB" in flags:
                items.append(Item(f"{name}/battery", f"{name}: battery", Severity.parse(sev["low_battery"]),
                                  "low battery" + (f" ({charge:g}%)" if charge is not None else ""), labels=lb))
            elif "RB" in flags:
                items.append(Item(f"{name}/battery", f"{name}: battery", Severity.parse(sev["replace_battery"]),
                                  "replace battery", labels=lb))
            else:
                items.append(Item(f"{name}/battery", f"{name}: battery", Severity.OK,
                                  f"{charge:g}%" if charge is not None else "ok", labels=lb))
            if load is not None:
                over = load > load_warn
                items.append(Item(f"{name}/load", f"{name}: load", Severity.parse(sev["load"]) if over else Severity.OK,
                                  f"{load:g}%" + (f" (above {load_warn:g}%)" if over else ""), labels=lb))
            for flag, key in (("BYPASS", "bypass"), ("OVER", "overload"), ("ALARM", "alarm")):
                if flag in flags:
                    items.append(Item(f"{name}/{key}", f"{name}: {key}", Severity.parse(sev[key]), FLAGS[flag],
                                      labels=lb))
            listing.append({"name": name, "status": " ".join(flags), "charge": charge, "load": load,
                            "runtime": runtime, "model": (v.get("device.model") or v.get("ups.model") or "")[:30],
                            "desc": descr.get(name, "")[:40]})
        facts: dict[str, Any] = {"kind": "nut", "count": len(listing), "ups": listing,
                                 "on_battery": sum(1 for u in listing if "OB" in str(u["status"]).split())}
        facts["strip"] = _strip(listing)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        descr, vars_ = await self._session(ctx)
        return f"connected; {len(vars_)} UPS: {', '.join(sorted(vars_)[:5])}"


def _strip(listing: list[dict[str, Any]]) -> str:
    """Short text for the core strip widget: the lowest charge and its runtime (``100% 1h``), ``on battery`` first."""
    if not listing:
        return ""
    if any("OB" in str(u.get("status", "")).split() for u in listing):
        pre = "on battery "
    else:
        pre = ""
    cs = [u for u in listing if u.get("charge") is not None]
    if not cs:
        return pre.strip()
    u = min(cs, key=lambda x: x.get("charge"))
    rt = u.get("runtime")
    run = ""
    if isinstance(rt, (int, float)) and rt > 0:
        run = f" {rt / 3600:.0f}h" if rt >= 3600 else f" {rt / 60:.0f}m"
    return f"{pre}{u["charge"]:g}%{run}"


def _word(u: Mapping[str, Any]) -> tuple[str, int]:
    if u.get("stale"):
        return "STALE", C_YELLOW
    flags = str(u.get("status", "")).split()
    if "OB" in flags:
        return "ON BATTERY", C_RED
    if "LB" in flags:
        return "LOW BATT", C_RED
    if "RB" in flags:
        return "REPLACE", C_YELLOW
    if "OL" in flags:
        return "ONLINE", C_GREEN
    return (flags[0] if flags else "?"), C_YELLOW


class UpsWidget:
    """One row per UPS: state, charge, runtime, load. Renders from 40x8."""

    COLUMNS = (Column("UPS", 5, 9, max_width=24), Column("STATE", 6, 10), Column("CHARGE", 6, 6, "r"),
               Column("RUNTIME", 7, 4, "r"), Column("LOAD", 5, 5, "r"))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        ups = view.facts.get("ups")
        if not isinstance(ups, list):
            notice(canvas, view, "no data")
            return
        old = C_GREY if view.status.state.value != "fresh" else C_WHITE
        rows = []
        for u in ups:
            word, fg = _word(u)
            ch, ld, rt = u.get("charge"), u.get("load"), u.get("runtime")
            rows.append((Cell(u["name"], C_WHITE), Cell(word, fg, True),
                         Cell(f"{ch:g}%" if ch is not None else "-", C_RED if ch is not None and ch < 30 else old),
                         Cell(fmt_age(rt) if rt is not None else "-", old),
                         Cell(f"{ld:g}%" if ld is not None else "-", old)))
        draw_table(canvas, self.COLUMNS, rows)


class SummaryWidget:
    """KPI blocks for the first (or only) UPS: state, charge, runtime, load."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.ups = str((options or {}).get("ups") or "")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        ups = view.facts.get("ups")
        if not isinstance(ups, list) or not ups:
            notice(canvas, view, "no data")
            return
        rank = {C_RED: 0, C_YELLOW: 1}  # without an option, the UPS in the worst state
        u = next((x for x in ups if x["name"] == self.ups), None) or min(ups, key=lambda x: rank.get(_word(x)[1], 2))
        word, fg = _word(u)
        ch, ld, rt = u.get("charge"), u.get("load"), u.get("runtime")
        tiles = [Tile(u["name"], word, fg, u.get("model") or u.get("desc") or "")]
        if ch is not None:
            tiles.append(Tile("battery", f"{ch:g}%", C_RED if ch < 30 else C_GREEN, "charge"))
        if rt is not None:
            tiles.append(Tile("runtime", fmt_age(rt), C_WHITE, "on battery"))
        if ld is not None:
            tiles.append(Tile("load", f"{ld:g}%", C_WHITE, "of capacity"))
        if view.status.state.value != "fresh":
            tiles[0] = Tile("state", view.status.state.value.upper(), C_YELLOW, "last known data")
        draw_tiles(canvas, tiles, 14 if canvas.w < 60 else 18)


NutPlugin.widgets = {"summary": SummaryWidget, "ups": UpsWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
UpsWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
