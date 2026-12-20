"""domains plugin: registration expiry of your domain names over RDAP (docs/plugins/domains.md).

Read-only: ``GET`` of the IANA RDAP bootstrap file (cached) and then ``GET <registry RDAP>/domain/<name>`` for each
configured domain. No WHOIS, no credentials. Registries rate-limit: one request at a time per registry server,
with a pause between two, and the answers are cached (a poll once a day is the default).
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import time
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Callable, Mapping
from urllib.parse import quote, urlsplit

import aiohttp

from ttywall.plugin_api import Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget, draw_table,
                                     notice, read_capped)

def _agent() -> str:
    try:
        from importlib.metadata import version
        return f"ttywall/{version('ttywall')}"
    except Exception:  # noqa: BLE001 not installed as a package
        return "ttywall"


USER_AGENT = _agent()   # generic: registries ask clients to identify themselves, no contact details
BOOTSTRAP_URL = "https://data.iana.org/rdap/dns.json"
MAX_DOMAINS = 100
MAX_BODY = 2 * 1024 * 1024
BOOTSTRAP_TTL = 86400.0   # the IANA file changes rarely: ask once a day at most
CACHE_MAX_AGE = 3 * 86400.0  # a failed lookup shows the last good answer (its date stays true) for this long
REGISTRY_PAUSE = 1.0      # seconds between two requests to the same registry server
DOMAIN_RE = re.compile(r"^(?=.{1,253}$)([a-z0-9_]([a-z0-9_-]{0,61}[a-z0-9_])?\.)+[a-z0-9-]{2,63}$")
HOLDS = {"clienthold", "serverhold"}
# The domain expired and is in the registry's deletion pipeline: it can still be restored, or it is about to go.
LIFECYCLE = {"redemptionperiod": "in redemption period", "pendingdelete": "pending delete",
             "pendingrestore": "pending restore"}
JITTER_SHARE, JITTER_MAX = 0.1, 3600.0  # the next poll starts up to 10 % of the interval (at most 1 h) later
NET_ERRORS = (ConnectionError, ValueError, OSError, asyncio.TimeoutError, aiohttp.ClientError)


class DomainLookupError(Exception):
    """One domain could not be looked up (the others are still shown)."""


def _clean(text: Any, limit: int = 60) -> str:
    """Text from a registry is untrusted: printable ASCII/Latin only, bounded."""
    s = "".join(c for c in str(text) if c.isprintable())
    return s.strip()[:limit]


def _when(text: Any) -> float | None:
    if not isinstance(text, str):
        return None
    try:
        d = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def _error_text(body: Any) -> str:
    """The reason in an RDAP error object (RFC 9083 section 6: ``description`` is a list of lines)."""
    if not isinstance(body, dict):
        return ""
    desc = body.get("description")
    if isinstance(desc, list):
        desc = " ".join(str(x) for x in desc)
    return _clean(desc or body.get("title") or "", 90)


def _retry_after(value: Any) -> str:
    """``Retry-After`` is seconds or an HTTP date (RFC 9110 10.2.3); shown as sent, bounded."""
    v = _clean(value, 40)
    return f"{v} s" if v.isdigit() else v


def _registrar(body: Mapping[str, Any]) -> str:
    for ent in body.get("entities") or []:
        if not isinstance(ent, dict) or "registrar" not in (ent.get("roles") or []):
            continue
        card = ent.get("vcardArray")
        if isinstance(card, list) and len(card) > 1 and isinstance(card[1], list):
            for prop in card[1]:
                if isinstance(prop, list) and len(prop) >= 4 and prop[0] == "fn" and prop[3]:
                    return _clean(prop[3])
        for pid in ent.get("publicIds") or []:
            if isinstance(pid, dict) and pid.get("identifier"):
                return _clean(pid["identifier"])
        if ent.get("handle"):
            return _clean(ent["handle"])
    return ""


def parse_record(body: Any) -> dict[str, Any]:
    """The facts we use of an RDAP domain object: expiry, registrar, status words, nameservers."""
    if not isinstance(body, dict) or body.get("objectClassName") not in (None, "domain"):
        raise ValueError("unexpected RDAP answer")
    expires = None
    for ev in body.get("events") or []:
        if isinstance(ev, dict) and str(ev.get("eventAction", "")).strip().lower() == "expiration":
            when = _when(ev.get("eventDate"))
            if when is not None:  # an unreadable date does not hide a good one
                expires = when
    status = sorted({re.sub(r"[^a-z]", "", str(s).lower()) for s in body.get("status") or [] if isinstance(s, str)})
    ns = sorted({_clean(n.get("ldhName"), 80).lower().rstrip(".") for n in body.get("nameservers") or []
                 if isinstance(n, dict) and n.get("ldhName")})
    return {"expires": expires, "registrar": _registrar(body), "status": status, "ns": ns}


class DomainsPlugin(Plugin):
    api = 1
    name = "domains"
    title = "Domain registration"
    category = "dns"
    summary = "Registration expiry of your domain names, read over RDAP."
    keywords = ("domain", "rdap", "whois", "registrar", "expiry", "renewal")
    default_interval = 86400.0
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["domains"],
        "properties": {
            "domains": {"type": "array", "items": {"type": "string", "maxLength": 253}, "minItems": 1,
                        "maxItems": MAX_DOMAINS, "title": "Domains",
                        "description": "Registered domain names to watch, e.g. example.com (not sub-domains)",
                        "x-ttywall": {"order": 1}},
            "warn_days": {"type": "integer", "minimum": 1, "maximum": 3650, "default": 30, "title": "Warn within",
                          "description": "Expiry within this many days is a warning", "x-ttywall": {"order": 2, "unit": "days"}},
            "crit_days": {"type": "integer", "minimum": 0, "maximum": 3650, "default": 7, "title": "Critical within",
                          "description": "Expiry within this many days (or already expired) is critical",
                          "x-ttywall": {"order": 3, "unit": "days"}},
            "warn_on_hold": {"type": "boolean", "default": True, "title": "Warn on hold status",
                             "description": "clientHold or serverHold at the registry (the domain does not resolve), or redemptionPeriod, pendingDelete, pendingRestore (expired, about to be deleted)",
                             "x-ttywall": {"order": 4}},
            "warn_on_ns_change": {"type": "boolean", "default": True, "title": "Warn when nameservers change",
                                  "description": "Compared with the previous lookup since ttywall started",
                                  "x-ttywall": {"order": 5}},
            "ns_change_days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 7, "title": "Keep the change visible",
                               "description": "How long a nameserver change stays a warning",
                               "x-ttywall": {"order": 6, "unit": "days", "advanced": True}},
            "bootstrap_url": {"type": "string", "format": "uri", "default": BOOTSTRAP_URL, "title": "RDAP bootstrap file",
                              "description": "IANA's list of the RDAP server of each top-level domain",
                              "x-ttywall": {"order": 7, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._boot: dict[str, list[str]] = {}
        self._boot_at = 0.0
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}   # domain -> (fetched at, record)
        self._loaded = False
        self._saved: Any = None
        self._ns: dict[str, tuple[list[str], float | None]] = {}    # domain -> (nameservers, changed at)
        self._last_hit: dict[str, float] = {}                       # registry host -> time of its last request
        self._locks: dict[str, asyncio.Lock] = {}
        self.pause = REGISTRY_PAUSE

    # ---- RDAP ----------------------------------------------------------------------------------------------

    async def _get_json(self, ctx: Context, url: str, what: str, not_found_detail: bool = False) -> Any:
        headers = {"Accept": "application/rdap+json, application/json", "User-Agent": USER_AGENT}
        async with ctx.http().get(url, headers=headers) as r:
            if r.status == 404:
                if not_found_detail:  # the registry may say why (usage restrictions, reserved name)
                    try:
                        why = _error_text(json.loads(await read_capped(r, MAX_BODY, what)))
                    except NET_ERRORS:  # no or a broken error body: the plain message
                        why = ""
                    raise DomainLookupError("not found at the registry" + (f": {why}" if why else ""))
                return None
            if r.status == 429:
                after = _retry_after(r.headers.get("Retry-After", ""))
                raise ConnectionError(f"{what} rate limited the request (HTTP 429" + (f", retry after {after}" if after else "") + ")")
            if r.status in (401, 403):
                raise ConnectionError(f"{what} refused the request (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"{what} answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BODY, what)
        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError(f"{what} answered non-JSON") from None

    async def _bootstrap(self, ctx: Context) -> dict[str, list[str]]:
        if self._boot and self._now() - self._boot_at < BOOTSTRAP_TTL:
            return self._boot
        try:
            table = await self._fetch_bootstrap(ctx)
        except NET_ERRORS:
            if self._boot:  # an older copy still names the right servers: keep using it, ask again next poll
                return self._boot
            raise
        self._boot, self._boot_at = table, self._now()
        return table

    async def _fetch_bootstrap(self, ctx: Context) -> dict[str, list[str]]:
        body = await self._get_json(ctx, str(ctx.config.get("bootstrap_url") or BOOTSTRAP_URL), "the RDAP bootstrap file")
        services = body.get("services") if isinstance(body, dict) else None
        if not isinstance(services, list):
            raise ValueError("unexpected RDAP bootstrap file")
        table: dict[str, list[str]] = {}
        for svc in services:
            if not (isinstance(svc, list) and len(svc) == 2 and isinstance(svc[0], list) and isinstance(svc[1], list)):
                continue
            urls = [u for u in svc[1] if isinstance(u, str) and urlsplit(u).scheme in ("http", "https")]
            urls.sort(key=lambda u: not u.startswith("https:"))  # https first
            for tld in svc[0]:
                if isinstance(tld, str) and urls:
                    table[tld.lower()] = urls
        if not table:
            raise ValueError("the RDAP bootstrap file lists no servers")
        return table

    def _server(self, table: Mapping[str, list[str]], domain: str) -> str | None:
        labels = domain.split(".")
        for i in range(1, len(labels)):  # longest suffix first (a registry may serve co.uk-style suffixes)
            urls = table.get(".".join(labels[i:]))
            if urls:
                return urls[0]
        return None

    async def _lookup(self, ctx: Context, table: Mapping[str, list[str]], domain: str) -> dict[str, Any] | None:
        base = self._server(table, domain)
        if base is None:
            return None
        host = urlsplit(base).netloc
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:  # one request at a time per registry, with a pause between two
            wait = self._last_hit.get(host, 0.0) + self.pause - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait + random.uniform(0, self.pause / 4))
            try:
                body = await self._get_json(ctx, f"{base.rstrip('/')}/domain/{quote(domain, safe='')}", f"the RDAP server for {domain}",
                                            not_found_detail=True)
            finally:
                self._last_hit[host] = time.monotonic()
        if body is None:
            raise DomainLookupError("not found at the registry")
        return parse_record(body)

    # ---- polling -------------------------------------------------------------------------------------------

    @staticmethod
    def _names(ctx: Context) -> list[str]:
        names: list[str] = []
        for raw in ctx.config["domains"]:
            d = str(raw).strip().lower().rstrip(".")
            if not DOMAIN_RE.match(d):
                raise ValueError(f"not a domain name: {_clean(raw, 40)!r}")
            if d not in names:
                names.append(d)
        return names

    async def collect(self, ctx: Context) -> AsyncIterator[Snapshot]:
        """The default poll loop with jitter, so several ttywall servers do not ask the registries at the same moment."""
        while True:
            yield await self.poll(ctx)
            await asyncio.sleep(self.next_wait(ctx.interval))

    @staticmethod
    def next_wait(interval: float) -> float:
        return interval + random.uniform(0, min(interval * JITTER_SHARE, JITTER_MAX))

    async def poll(self, ctx: Context) -> Snapshot:
        names = self._names(ctx)
        if not self._loaded:
            self._loaded = True
            self._ns = self._read_baseline(ctx)
        table = await self._bootstrap(ctx)
        now = self._now()
        cfg = ctx.config
        warn_d, crit_d = int(cfg.get("warn_days", 30)), int(cfg.get("crit_days", 7))
        items: list[Item] = []
        rows: list[list[Any]] = []
        hard_fails: list[str] = []
        for d in names:
            note = ""
            rec: dict[str, Any] | None = None
            try:
                rec = await self._lookup(ctx, table, d)
                if rec is None:
                    items.append(Item(f"domain/{d}", d, Severity.UNKNOWN, "no RDAP server for this top-level domain",
                                      labels={"kind": "domain"}))
                    rows.append([d, "", None, None, "unknown"])
                    continue
                self._cache[d] = (now, rec)
            except DomainLookupError as e:
                items.append(Item(f"domain/{d}", d, Severity.CRIT, str(e), labels={"kind": "domain"}))
                rows.append([d, "", None, None, "crit"])
                continue
            except NET_ERRORS as e:
                cached = self._cache.get(d)
                if cached and now - cached[0] < CACHE_MAX_AGE:
                    rec, note = cached[1], " (lookup failed, earlier answer)"
                else:
                    hard_fails.append(_clean(e, 80))
                    items.append(Item(f"domain/{d}", d, Severity.UNKNOWN, _clean(f"lookup failed: {e}", 110),
                                      labels={"kind": "domain"}))
                    rows.append([d, "", None, None, "unknown"])
                    continue
            item, row = self._judge(d, rec, now, warn_d, crit_d, cfg, note)
            items.append(item)
            rows.append(row)
        if hard_fails and len(hard_fails) == len(names):  # nothing could be read: stale, not "all fine"
            raise ConnectionError("no domain could be looked up: " + hard_fails[0])
        self._save_baseline(ctx, names)
        rows.sort(key=lambda r: (r[3] is None, r[3] if r[3] is not None else 0, r[0]))
        return Snapshot(items=tuple(items), facts={"domains": rows, "total": len(names), "warn_days": warn_d, "crit_days": crit_d})

    @staticmethod
    def _read_baseline(ctx: Context) -> dict[str, tuple[list[str], float | None]]:
        """The nameserver sets and change times saved by an earlier run (a damaged value is ignored)."""
        out: dict[str, tuple[list[str], float | None]] = {}
        raw = ctx.load_state()
        ns = raw.get("ns") if isinstance(raw, dict) else None
        if not isinstance(ns, dict):
            return out
        for d, v in ns.items():
            try:
                names, at = v["ns"], v["changed"]
                if isinstance(names, list) and all(isinstance(n, str) for n in names) \
                        and (at is None or isinstance(at, (int, float))):
                    out[str(d)] = (list(names), None if at is None else float(at))
            except (KeyError, TypeError):
                continue
        return out

    def _save_baseline(self, ctx: Context, names: list[str]) -> None:
        """Keep the baseline of the watched domains (others are dropped) when it differs from what is saved."""
        doc = {"ns": {d: {"ns": self._ns[d][0], "changed": self._ns[d][1]} for d in names if d in self._ns}}
        if doc != self._saved:
            self._saved = doc
            ctx.save_state(doc)

    def _judge(self, d: str, rec: Mapping[str, Any], now: float, warn_d: int, crit_d: int, cfg: Mapping[str, Any],
               note: str) -> tuple[Item, list[Any]]:
        sev, parts = Severity.OK, []
        days = None
        exp = rec["expires"]
        if exp is None:
            sev = Severity.UNKNOWN
            parts.append("the registry publishes no expiry date")
        else:
            days = int((exp - now) // 86400)
            when = datetime.fromtimestamp(exp, timezone.utc).strftime("%Y-%m-%d")
            if exp <= now:
                sev, parts = Severity.CRIT, [f"expired {when}"]
            else:
                sev = Severity.CRIT if days <= crit_d else Severity.WARN if days <= warn_d else Severity.OK
                parts.append(f"expires {when} ({days}d)")
        if cfg.get("warn_on_hold", True) and HOLDS & set(rec["status"]):
            sev = max(sev, Severity.WARN)
            parts.append("on hold")
        if cfg.get("warn_on_hold", True):
            for word, text in LIFECYCLE.items():
                if word in rec["status"]:
                    sev = max(sev, Severity.WARN)
                    parts.append(text)
        ns_changed = False
        old = self._ns.get(d)
        if old is None:
            self._ns[d] = (rec["ns"], None)
        elif old[0] != rec["ns"]:
            self._ns[d] = (rec["ns"], now)
        changed_at = self._ns[d][1]
        if cfg.get("warn_on_ns_change", True) and changed_at is not None \
                and now - changed_at < float(cfg.get("ns_change_days", 7)) * 86400:
            ns_changed = True
            sev = max(sev, Severity.WARN)
            parts.append("nameservers changed")
        detail = ", ".join(parts) + note
        item = Item(f"domain/{d}", d, sev, detail, labels={"kind": "domain", "registrar": rec["registrar"]})
        state = {Severity.OK: "ok", Severity.WARN: "warn", Severity.CRIT: "crit"}.get(sev, "unknown")
        return item, [d, rec["registrar"], exp, days, state, "hold" if (HOLDS | set(LIFECYCLE)) & set(rec["status"]) else "", ns_changed]

    async def test(self, ctx: Context) -> str:
        names = self._names(ctx)
        table = await self._bootstrap(ctx)
        return f"connected; {len(table)} top-level domains in the RDAP bootstrap file, {len(names)} to watch"


# ---- widgets ---------------------------------------------------------------------------------------------------

COLUMNS = (Column("DOMAIN", 8, 10), Column("REGISTRAR", 8, 3), Column("EXPIRES", 10, 5), Column("LEFT", 5, 9, "r"))
_FG = {"ok": C_GREEN, "warn": C_YELLOW, "crit": C_RED}


class DomainListWidget:
    """Table of the domains, soonest expiry first. Options: ``max`` (rows), ``only_problems``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.only_problems = str(o.get("only_problems", "")).lower() in ("1", "true", "yes", "on")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = view.facts.get("domains")
        if not rows:
            notice(canvas, view, "no data")
            return
        if self.only_problems:
            rows = [r for r in rows if r[4] != "ok"]
            if not rows:
                notice(canvas, view, "all domains fine")
                return
        if self.max:
            rows = rows[: self.max]
        out = []
        for r in rows:
            d, registrar, exp, days, state = r[:5]
            fg = _FG.get(state, C_GREY)
            when = "-" if exp is None else datetime.fromtimestamp(exp, timezone.utc).strftime("%Y-%m-%d")
            left = "-" if days is None else ("expired" if days < 0 else f"{days}d")
            if len(r) > 5 and r[5]:
                left = "HOLD"
            out.append((Cell(d, C_WHITE), Cell(registrar, C_DIM), Cell(when, C_GREY), Cell(left, fg, state != "ok")))
        draw_table(canvas, COLUMNS, out)


DomainsPlugin.widgets = {"list": DomainListWidget, "problems": ProblemsWidget}
DomainListWidget.size_hints = SizeHints((32, 6), (60, 12), None, "both")
