"""bgp plugin: your prefixes on the internet, from RIPEstat (docs/plugins/bgp.md).

Read-only: only ``GET <url>/data/<call>/data.json`` of the public RIPEstat Data API (no key, no login) with the
``sourceapp`` parameter RIPEstat asks every client to send. Per configured prefix: ``routing-status`` (how many
route collectors see it, which origin ASes announce it, more-specifics) and ``rpki-validation`` (RPKI state of the
expected origin); per configured AS: ``announced-prefixes``. At most three requests at once, never polled faster than
every five minutes.

Facts: ``prefixes`` (one ``{name, prefix, origin, origins, visibility, peers, total, rpki, state, detail}`` per
prefix, worst first; ``state`` is ``ok | warn | crit | unknown``), ``asns`` (``{asn, announced, unlisted}``),
``total``, ``ok``, ``problems``.
"""

from __future__ import annotations

import asyncio
import ipaddress
import json
import re
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, draw_table,
                                     notice, read_capped)

SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"not_visible": "crit", "low_visibility": "warn", "origin_mismatch": "crit",
                     "rpki_invalid": "crit", "rpki_unknown": "info", "more_specific": "warn", "unlisted": "warn"}
SEVERITY_TITLES = {"not_visible": "Seen by no route collector", "low_visibility": "Visibility below the minimum",
                   "origin_mismatch": "Announced by an AS that is not the expected origin (possible hijack)",
                   "rpki_invalid": "RPKI invalid (wrong origin or too long)",
                   "rpki_unknown": "No ROA covers it (RPKI not found)",
                   "more_specific": "A more-specific of the prefix that is not in the list",
                   "unlisted": "An AS announces a prefix that is not in the list"}
MAX_PREFIXES = 30
MAX_ASNS = 10
MAX_MORE_SPECIFICS = 5
MAX_BODY = 8 * 1024 * 1024
MIN_INTERVAL = 300.0
CONCURRENCY = 3  # RIPEstat allows a few parallel requests per address
SOURCEAPP_RE = re.compile(r"^[A-Za-z0-9._-]{1,40}$")
ASN_RE = re.compile(r"^(?:AS)?(\d{1,10})$", re.I)
ORIGINS_RE = re.compile(r"^(?:AS)?\d+(?:,(?:AS)?\d+)*$", re.I)
STATE_ORDER = {"crit": 0, "unknown": 1, "warn": 2, "ok": 3}
STATE_FG = {"crit": C_RED, "unknown": C_GREY, "warn": C_YELLOW, "ok": C_GREEN}
STATE_WORD = {"crit": "CRIT", "unknown": "UNKNOWN", "warn": "WARN", "ok": "OK"}
RPKI_WORD = {"valid": "valid", "unknown": "no ROA", "not_found": "no ROA", "invalid_asn": "invalid",
             "invalid_length": "invalid"}


def parse_asn(text: Any) -> int:
    m = ASN_RE.match(str(text).strip())
    if not m or not 0 < int(m.group(1)) < 2 ** 32:
        raise ValueError("expected an AS number such as AS64496")
    return int(m.group(1))


def parse_prefixes(entries: Any) -> list[dict[str, Any]]:
    """``["192.0.2.0/24 AS64496 Office", {prefix, origin, name}]`` -> ``[{name, prefix, net, origins}]``.
    Errors name the entry number, never the value."""
    raw: list[tuple[str, str, str]] = []
    for x in entries or []:
        if isinstance(x, Mapping):
            raw.append((str(x.get("prefix") or "").strip(), str(x.get("origin") or "").strip(),
                        str(x.get("name") or "").strip()))
            continue
        toks = str(x).split()
        if not toks:
            continue
        origin = ""
        if len(toks) > 1 and ORIGINS_RE.match(toks[1]):
            origin = toks.pop(1)
        raw.append((toks[0], origin, " ".join(toks[1:])))
    raw = [r for r in raw if r[0]]
    if not raw:
        raise ValueError("option prefixes needs at least one entry")
    if len(raw) > MAX_PREFIXES:
        raise ValueError(f"at most {MAX_PREFIXES} prefixes")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for n, (pfx, origin, name) in enumerate(raw, 1):
        try:
            net = ipaddress.ip_network(pfx, strict=True)
        except ValueError:
            raise ValueError(f"option prefixes, entry {n}: expected a prefix such as 192.0.2.0/24") from None
        if origin and not ORIGINS_RE.match(origin):
            raise ValueError(f"option prefixes, entry {n}: origin must be AS numbers such as AS64496,AS64497")
        key = str(net)
        if key in seen:
            raise ValueError(f"option prefixes, entry {n}: listed twice")
        seen.add(key)
        origins = tuple(sorted({parse_asn(o) for o in origin.split(",")})) if origin else ()
        out.append({"name": name[:60] or key, "prefix": key, "net": net, "origins": origins})
    return out


def parse_asns(entries: Any) -> list[int]:
    out: list[int] = []
    for n, x in enumerate(entries or [], 1):
        try:
            asn = parse_asn(x)
        except ValueError:
            raise ValueError(f"option asns, entry {n}: expected an AS number such as AS64496") from None
        if asn not in out:
            out.append(asn)
    if len(out) > MAX_ASNS:
        raise ValueError(f"at most {MAX_ASNS} asns")
    return out


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


class BgpPlugin(Plugin):
    api = 1
    name = "bgp"
    title = "BGP (RIPEstat)"
    category = "network"
    summary = "Your prefixes on the internet: visibility, origin AS and RPKI, from RIPEstat."
    keywords = ("bgp", "asn", "prefix", "ripe", "ripestat", "rpki", "roa", "hijack", "routing")
    default_interval = 900.0
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["prefixes"],
        "properties": {
            "prefixes": {"type": "array", "minItems": 1, "maxItems": MAX_PREFIXES, "title": "Prefixes",
                         "items": {"anyOf": [
                             {"type": "string", "maxLength": 200},
                             {"type": "object", "additionalProperties": False, "required": ["prefix"],
                              "properties": {
                                  "prefix": {"type": "string", "maxLength": 50, "title": "Prefix",
                                             "description": "192.0.2.0/24 or 2001:db8::/32"},
                                  "origin": {"type": "string", "maxLength": 100, "title": "Origin AS",
                                             "description": "AS64496 (several: AS64496,AS64497); empty: any"},
                                  "name": {"type": "string", "maxLength": 60, "title": "Name"}}}]},
                         "description": "The prefixes you announce, with the AS that should originate them. In a file "
                                        "'192.0.2.0/24 AS64496 Name' also works",
                         "x-ttywall": {"order": 1, "string_fields": ["prefix", "origin", "name"]}},
            "asns": {"type": "array", "items": {"type": "string", "maxLength": 20}, "maxItems": MAX_ASNS,
                     "title": "AS numbers",
                     "description": "Also list what these ASes announce; a prefix that is not in the list (and no "
                                    "more-specific of one) is reported",
                     "x-ttywall": {"order": 2}},
            "min_visibility": {"type": "number", "minimum": 1, "maximum": 100, "default": 80,
                               "title": "Minimum visibility", "description": "Below this share of route collectors "
                               "seeing the prefix it is a problem", "x-ttywall": {"order": 3, "unit": "%"}},
            "url": {"type": "string", "format": "uri", "default": "https://stat.ripe.net", "title": "Service URL",
                    "description": "Base URL; change it only for a mirror or a test server",
                    "x-ttywall": {"order": 5, "advanced": True}},
            "sourceapp": {"type": "string", "maxLength": 40, "default": "ttywall", "title": "sourceapp",
                          "description": "Name RIPEstat sees as the client (letters, digits . _ -); no personal data",
                          "x-ttywall": {"order": 6, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": SEVERITY_TITLES[k]}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 4, "advanced": True}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        for key, fn in (("prefixes", parse_prefixes), ("asns", parse_asns)):
            try:
                fn(options.get(key))
            except ValueError:
                return [key], "bad-entry"
        app = options.get("sourceapp")
        if app is not None and not SOURCEAPP_RE.match(str(app)):
            return ["sourceapp"], "bad-name"
        return None

    # ---- the API ----------------------------------------------------------------------------------------------

    @staticmethod
    async def _get(ctx: Context, call: str, **params: str) -> Mapping[str, Any]:
        base = str(ctx.config.get("url") or "https://stat.ripe.net").rstrip("/")
        app = str(ctx.config.get("sourceapp") or "ttywall")
        if not SOURCEAPP_RE.match(app):
            raise ValueError("sourceapp: letters, digits, '.', '_' and '-' only")
        async with ctx.http().get(f"{base}/data/{call}/data.json", params={**params, "sourceapp": app},
                                  headers={"Accept": "application/json"}) as r:
            if r.status in (401, 403):
                raise AuthError(f"RIPEstat refused the request (HTTP {r.status})")
            if r.status == 429:
                raise ConnectionError("RIPEstat rate limit (HTTP 429); raise the interval")
            if r.status == 400:
                raise ValueError("RIPEstat does not accept the resource (HTTP 400)")
            if r.status != 200:
                raise ConnectionError(f"RIPEstat answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, "the RIPEstat answer")
        try:
            body = json.loads(raw)
        except ValueError:
            raise ValueError("RIPEstat answered non-JSON") from None
        if not isinstance(body, dict) or not isinstance(body.get("data"), dict):
            raise ValueError("not a RIPEstat Data API answer")
        if body.get("status") not in (None, "ok"):
            raise ValueError("RIPEstat reported an error")
        return body["data"]

    async def _prefix(self, ctx: Context, entry: dict[str, Any], sev: Mapping[str, str], min_vis: float,
                      listed: set[str], sem: asyncio.Semaphore) -> tuple[list[Item], dict[str, Any]]:
        pfx: str = entry["prefix"]
        net = entry["net"]
        async with sem:
            routing = await self._get(ctx, "routing-status", resource=pfx)
        vis = routing.get("visibility")
        fam = vis.get("v4" if net.version == 4 else "v6") if isinstance(vis, dict) else None
        if not isinstance(fam, dict):
            raise ValueError("routing-status without visibility")
        seeing, total = _int(fam.get("ris_peers_seeing")), _int(fam.get("total_ris_peers"))
        if seeing is None or total is None:
            raise ValueError("routing-status with malformed visibility")
        origins: list[int] = []
        for o in routing.get("origins") or []:
            asn = _int(o.get("origin")) if isinstance(o, dict) else None
            if asn is not None and asn not in origins:
                origins.append(asn)
        origins.sort()
        pct = round(100.0 * seeing / total) if total else None
        expected = entry["origins"]

        found: list[tuple[Severity, str]] = []

        def flag(key: str, text: str) -> None:
            found.append((Severity.parse(sev[key]), text))

        if seeing == 0:
            flag("not_visible", "not visible")
        elif pct is not None and pct < min_vis:
            flag("low_visibility", f"visibility {pct}%")
        if expected and origins:
            bad = [a for a in origins if a not in expected]
            if bad:
                flag("origin_mismatch", "origin " + ",".join(f"AS{a}" for a in bad) + " (expected "
                     + ",".join(f"AS{a}" for a in expected) + ")")
        rpki = ""
        probe = next((a for a in expected if a in origins), None) or (expected[0] if expected else None) \
            or (origins[0] if origins else None)
        if probe is not None and (origins or expected):
            async with sem:
                data = await self._get(ctx, "rpki-validation", resource=str(probe), prefix=pfx)
            status = str(data.get("status") or "").lower()
            if not status:
                raise ValueError("rpki-validation without a status")
            rpki = status
            if status.startswith("invalid"):
                flag("rpki_invalid", f"RPKI {status.replace('_', ' ')} for AS{probe}")
            elif status in ("unknown", "not_found", "not-found", "notfound"):
                flag("rpki_unknown", f"no ROA for AS{probe}")
        items: list[Item] = []
        extra = 0
        for ms in routing.get("more_specifics") or []:
            sub = str(ms.get("prefix") or "") if isinstance(ms, dict) else ""
            try:
                subnet = ipaddress.ip_network(sub, strict=True)
            except ValueError:
                continue
            if str(subnet) in listed or subnet.version != net.version or not subnet.subnet_of(net):
                continue
            extra += 1
            if extra > MAX_MORE_SPECIFICS:
                break
            origin = _int(ms.get("origin"))
            text = f"more-specific {subnet}" + (f" from AS{origin}" if origin is not None else "")
            level = Severity.parse(sev["more_specific"])
            items.append(Item(f"{pfx}/more-specific/{subnet}", f"{entry['name']} more-specific {subnet}", level,
                              text, labels={"kind": "bgp", "state": "more_specific"}))
        level = max((f[0] for f in found), default=Severity.OK)
        detail = "; ".join(f[1] for f in found if f[0] > Severity.OK) or (
            f"visible {pct}%" if pct is not None else "")
        items.insert(0, Item(pfx, entry["name"], level, detail[:120], labels={"kind": "bgp", "state": "prefix"}))
        state = "crit" if level >= Severity.CRIT else "warn" if level >= Severity.WARN else "ok"
        row = {"name": entry["name"], "prefix": pfx, "origin": origins[0] if origins else None,
               "origins": origins, "expected": list(expected), "visibility": pct, "peers": seeing, "total": total,
               "rpki": rpki, "state": state, "detail": detail[:60], "more_specifics": min(extra, MAX_MORE_SPECIFICS)}
        return items, row

    async def _asn(self, ctx: Context, asn: int, nets: list[Any], sev: Mapping[str, str],
                   sem: asyncio.Semaphore) -> tuple[list[Item], dict[str, Any]]:
        async with sem:
            data = await self._get(ctx, "announced-prefixes", resource=f"AS{asn}")
        if not isinstance(data.get("prefixes"), list):
            raise ValueError("announced-prefixes without a list")
        items: list[Item] = []
        announced = 0
        # the call looks back two weeks: a prefix whose last timeline ends before the query's end is withdrawn
        until = str(data.get("query_endtime") or "")
        for p in data["prefixes"]:
            try:
                net = ipaddress.ip_network(str(p.get("prefix") if isinstance(p, dict) else ""), strict=True)
            except ValueError:
                continue
            ends = [str(t.get("endtime") or "") for t in p.get("timelines") or [] if isinstance(t, dict)]
            if until and ends and max(ends) < until:
                continue
            announced += 1
            if any(net.version == n.version and net.subnet_of(n) for n in nets):
                continue
            if len(items) < MAX_MORE_SPECIFICS * 4:
                items.append(Item(f"AS{asn}/{net}", f"AS{asn} announces {net}", Severity.parse(sev["unlisted"]),
                                  "not in the prefix list", labels={"kind": "bgp", "state": "unlisted"}))
        return items, {"asn": asn, "announced": announced, "unlisted": len(items)}

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        entries = parse_prefixes(ctx.config.get("prefixes"))
        asns = parse_asns(ctx.config.get("asns"))
        min_vis = float(ctx.config.get("min_visibility") or 80)
        listed = {e["prefix"] for e in entries}
        nets = [e["net"] for e in entries]
        sem = asyncio.Semaphore(CONCURRENCY)
        jobs = [self._prefix(ctx, e, sev, min_vis, listed, sem) for e in entries]
        jobs += [self._asn(ctx, a, nets, sev, sem) for a in asns]
        results = await asyncio.gather(*jobs, return_exceptions=True)
        items: list[Item] = []
        rows: list[dict[str, Any]] = []
        asn_rows: list[dict[str, Any]] = []
        failed: list[Exception] = []
        for n, res in enumerate(results):
            if isinstance(res, asyncio.CancelledError):
                raise res
            if isinstance(res, BaseException) and not isinstance(res, Exception):
                raise res
            if isinstance(res, Exception):
                failed.append(res)
                msg = str(res) if isinstance(res, (ConnectionError, ValueError, AuthError)) else type(res).__name__
                if n < len(entries):
                    e = entries[n]
                    items.append(Item(e["prefix"], e["name"], Severity.UNKNOWN, f"not readable: {msg}"[:120],
                                      labels={"kind": "bgp", "state": "unreachable"}))
                    rows.append({"name": e["name"], "prefix": e["prefix"], "origin": None, "origins": [],
                                 "expected": list(e["origins"]), "visibility": None, "peers": 0, "total": 0,
                                 "rpki": "", "state": "unknown", "detail": msg[:60], "more_specifics": 0})
                else:
                    a = asns[n - len(entries)]
                    items.append(Item(f"AS{a}", f"AS{a}", Severity.UNKNOWN, f"not readable: {msg}"[:120],
                                      labels={"kind": "bgp", "state": "unreachable"}))
                continue
            its, row = res
            items += its
            (rows if "prefix" in row else asn_rows).append(row)
        if len(failed) == len(jobs):
            raise failed[0]  # nothing readable: the source itself fails (stale, back-off)
        rows.sort(key=lambda r: (STATE_ORDER[r["state"]], r["prefix"]))
        facts = {"kind": "bgp", "total": len(rows), "ok": sum(r["state"] == "ok" for r in rows),
                 "problems": sum(r["state"] != "ok" for r in rows), "prefixes": rows, "asns": asn_rows}
        return Snapshot(items=tuple(items), facts=facts)

    async def collect(self, ctx: Context) -> Any:
        while True:
            yield await self.poll(ctx)
            await asyncio.sleep(max(MIN_INTERVAL, ctx.interval))  # polite: never faster than every five minutes

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        n = snap.facts["total"]
        return f"connected; {n} prefix{'es' if n != 1 else ''}"


class PrefixesWidget:
    """Table of the prefixes, worst first: status, name, prefix, origin AS, visibility, RPKI. Options ``max``, ``only_problems``."""

    COLUMNS = (Column("STATUS", 6, 10), Column("NAME", 6, 4, max_width=20), Column("PREFIX", 12, 9, max_width=43),
               Column("ORIGIN", 7, 8, max_width=11), Column("VIS", 3, 7, "r", max_width=4),
               Column("RPKI", 5, 6, max_width=7), Column("NOTE", 10, 3))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.only_problems = bool(o.get("only_problems"))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows_in = view.facts.get("prefixes")
        if not isinstance(rows_in, list):
            notice(canvas, view, "no data")
            return
        if self.only_problems:
            rows_in = [p for p in rows_in if p["state"] != "ok"]
        if not rows_in:
            notice(canvas, view, "all prefixes fine" if view.facts.get("total") else "no prefixes")
            return
        if self.max:
            rows_in = rows_in[: self.max]
        rows = []
        for p in rows_in:
            origin = ",".join(f"AS{a}" for a in p.get("origins") or [])
            vis = "" if p.get("visibility") is None else f"{p['visibility']}%"
            rows.append((Cell(STATE_WORD.get(p["state"], "?"), STATE_FG.get(p["state"], C_GREY), True),
                         Cell(p["name"] if p["name"] != p["prefix"] else "", C_WHITE), Cell(p["prefix"], C_WHITE), Cell(origin, C_GREY), Cell(vis, C_GREY),
                         Cell(RPKI_WORD.get(p.get("rpki") or "", p.get("rpki") or ""), C_GREY),
                         Cell(p["detail"] if p["state"] != "ok" else "", C_GREY)))
        draw_table(canvas, self.COLUMNS, rows)


BgpPlugin.widgets = {"prefixes": PrefixesWidget, "problems": ProblemsWidget}
PrefixesWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
