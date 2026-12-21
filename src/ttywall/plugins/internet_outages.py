"""internet_outages plugin: is it us or the internet? (docs/plugins/internet_outages.md).

Read-only: ``GET`` of the IODA outage events (Georgia Tech, public) and, with a token, the Cloudflare Radar outage
annotations. One row per region you name (country codes and AS numbers); a region with an ongoing outage is a
problem. Nothing about your own location is sent: only the codes you configured.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from urllib.parse import urlencode

from ttywall.plugin_api import (AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot,
                                SourceView, TermProfile)
from ttywall.plugins._common import (C_DIM, C_GREY, C_WHITE, SEV_FG, Cell, KpiTile, ProblemsWidget, draw_table,
                                     draw_tile_grid, fmt_age, notice, read_capped)

SEVERITY_DEFAULTS = {"outage": "warn", "ended": "ok"}
SEVERITY_TITLES = {"outage": "Outage under way in a region", "ended": "Outage ended within the look-back"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
PROVIDERS = ["ioda", "cloudflare"]
MAX_BYTES = 4_000_000
CF_LIMIT, CF_PAGES = 100, 5  # Radar outage annotations: a few dozen a week, at most 500 read per poll
GRACE = 900.0  # an IODA event whose end is within this of now still counts as under way
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
COUNTRY_RE = re.compile(r"^[A-Za-z]{2}$")


def clean(v: Any, n: int) -> str:
    """Untrusted text: printable ASCII, single spaces, at most ``n`` characters."""
    if not isinstance(v, str):
        return ""
    return " ".join("".join(c if 32 <= ord(c) < 127 else " " for c in v).split())[:n]


def _epoch(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str) and v:
        try:
            d = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()
    return None


class Region:
    """A configured country or AS number."""

    def __init__(self, kind: str, code: str) -> None:
        self.kind, self.code = kind, code
        self.key = f"{kind}/{code}"
        self.title = code if kind == "country" else f"AS{code}"

    def matches(self, locations: Any, asns: Any) -> bool:
        if self.kind == "country":
            return isinstance(locations, list) and self.code in {str(x).upper() for x in locations}
        return isinstance(asns, list) and any(str(x) == self.code for x in asns)


class InternetOutagesPlugin(Plugin):
    api = 1
    name = "internet_outages"
    title = "Internet outages (IODA, Cloudflare Radar)"
    category = "network"
    summary = "Regional internet outages for the countries and AS numbers you name: is it us or the internet?"
    keywords = ("outage", "isp", "bgp", "ioda", "radar", "cloudflare", "asn", "country")
    default_interval = 600.0
    secrets = {"api_token": "Cloudflare API token with Account > Radar > Read (only for provider cloudflare)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "countries": {"type": "array", "items": {"type": "string", "pattern": "^[A-Za-z]{2}$"}, "maxItems": 20,
                          "title": "Countries", "description": "ISO 3166 two-letter codes, e.g. DE, US",
                          "x-ttywall": {"order": 1}},
            "asns": {"type": "array", "items": {"type": "string", "pattern": "^(AS|as)?[0-9]{1,10}$"},
                     "maxItems": 20, "title": "AS numbers",
                     "description": "Autonomous systems, for example your ISP's (AS64500 or 64500)",
                     "x-ttywall": {"order": 2}},
            "providers": {"type": "array", "items": {"type": "string", "pattern": "^(ioda|cloudflare)$"}, "minItems": 1, "uniqueItems": True,
                          "default": ["ioda"], "title": "Data sources",
                          "description": "ioda and/or cloudflare, one per line. ioda needs no account; cloudflare needs the api_token secret",
                          "x-ttywall": {"order": 3}},
            "lookback_hours": {"type": "integer", "minimum": 1, "maximum": 168, "default": 24,
                               "title": "Look back", "description": "How far back outages are asked for",
                               "x-ttywall": {"order": 4, "unit": "hours"}},
            "ioda_min_score": {"type": "number", "minimum": 0, "default": 0, "title": "IODA minimum score",
                               "description": "Ignore IODA events scoring below this (0 = all)",
                               "x-ttywall": {"order": 5, "advanced": True}},
            "ioda_url": {"type": "string", "format": "uri", "default": "https://api.ioda.inetintel.cc.gatech.edu",
                         "title": "IODA URL", "x-ttywall": {"order": 6, "advanced": True}},
            "cloudflare_url": {"type": "string", "format": "uri", "default": "https://api.cloudflare.com",
                               "title": "Cloudflare URL", "x-ttywall": {"order": 7, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": SEVERITY_TITLES[k]}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 8, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    @staticmethod
    def _regions(ctx: Context) -> list[Region]:
        out = [Region("country", str(c).upper()) for c in ctx.config.get("countries") or []]
        out += [Region("asn", str(int(str(a).lstrip("ASas")))) for a in ctx.config.get("asns") or []]
        for r in out:
            if r.kind == "country" and not COUNTRY_RE.match(r.code):
                raise ValueError(f"bad country code {r.code!r}")
        if not out:
            raise ValueError("name at least one country or AS number")
        return out

    async def _get(self, ctx: Context, url: str, headers: Mapping[str, str], what: str) -> Any:
        async with ctx.http().get(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT,
                                                **headers}) as r:
            if r.status in (401, 403):
                raise AuthError(f"{what} rejected the credentials (HTTP {r.status})")
            if r.status != 200:
                raise ConnectionError(f"{what} answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BYTES, f"the {what} answer")
        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError(f"{what} answered non-JSON") from None

    async def _ioda(self, ctx: Context, region: Region, now: float, hours: int) -> list[dict[str, Any]]:
        base = str(ctx.config.get("ioda_url") or "https://api.ioda.inetintel.cc.gatech.edu").rstrip("/")
        q = urlencode([("entityType", region.kind == "country" and "country" or "asn"), ("entityCode", region.code),
                       ("from", str(int(now - hours * 3600))), ("until", str(int(now)))])
        body = await self._get(ctx, f"{base}/v2/outages/events?{q}", {}, "IODA")
        rows = body.get("data") if isinstance(body, dict) else None
        if isinstance(rows, dict):
            rows = rows.get("events")
        if not isinstance(rows, list):
            raise ValueError("unexpected answer from IODA")
        floor = float(ctx.config.get("ioda_min_score") or 0)
        out = []
        for e in rows:
            if not isinstance(e, dict):
                continue
            start, dur = _epoch(e.get("start")), _epoch(e.get("duration"))
            score = e.get("overall_score", e.get("score"))
            if start is None or dur is None or dur < 0:
                continue
            if isinstance(score, (int, float)) and not isinstance(score, bool) and score < floor:
                continue
            out.append({"provider": "ioda", "start": start, "end": None if start + dur >= now - GRACE else start + dur})
        return out

    async def _cloudflare(self, ctx: Context, regions: list[Region], now: float,
                          hours: int) -> dict[str, list[dict[str, Any]]]:
        token = ctx.secret("api_token", required=True) or ""
        base = str(ctx.config.get("cloudflare_url") or "https://api.cloudflare.com").rstrip("/")
        found: dict[str, list[dict[str, Any]]] = {r.key: [] for r in regions}
        start = datetime.fromtimestamp(now - hours * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        end = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        # One listing of every outage annotation in the window, matched here: the request names no country or AS
        # number (nothing about what you watch is sent), and Radar's filters take one value each.
        for page in range(CF_PAGES):
            q = urlencode([("dateStart", start), ("dateEnd", end), ("limit", str(CF_LIMIT)),
                           ("offset", str(page * CF_LIMIT))])
            body = await self._get(ctx, f"{base}/client/v4/radar/annotations/outages?{q}",
                                   {"Authorization": f"Bearer {token}"}, "Cloudflare Radar")
            res = body.get("result") if isinstance(body, dict) else None
            ann = res.get("annotations") if isinstance(res, dict) else None
            if not isinstance(body, dict) or body.get("success") is not True or not isinstance(ann, list):
                raise ValueError("unexpected answer from Cloudflare Radar")
            for a in ann:
                if not isinstance(a, dict):
                    continue
                s = _epoch(a.get("startDate"))
                if s is None:
                    continue
                e = _epoch(a.get("endDate"))
                ev = {"provider": "cloudflare", "start": s, "end": e}
                outage = a.get("outage") if isinstance(a.get("outage"), dict) else {}
                if outage.get("outageCause"):
                    ev["cause"] = clean(str(outage["outageCause"]).replace("_", " ").lower(), 40)
                for r in regions:
                    if r.matches(a.get("locations"), a.get("asns")):
                        found[r.key].append(ev)
            if len(ann) < CF_LIMIT:
                break
        return found

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        regions = self._regions(ctx)
        providers = [str(p) for p in ctx.config.get("providers") or ["ioda"]]
        if "cloudflare" in providers:
            ctx.secret("api_token", required=True)  # a missing token is a configuration error, not a provider outage
        hours = int(ctx.config.get("lookback_hours") or 24)
        now = self._now()
        events: dict[str, list[dict[str, Any]]] = {r.key: [] for r in regions}
        failed: dict[str, Exception] = {}
        if "ioda" in providers:
            try:
                for r in regions:
                    events[r.key] += await self._ioda(ctx, r, now, hours)
            except AuthError:
                raise
            except Exception as e:
                failed["ioda"] = e
        if "cloudflare" in providers:
            try:
                for k, v in (await self._cloudflare(ctx, regions, now, hours)).items():
                    events[k] += v
            except AuthError:
                raise
            except Exception as e:
                failed["cloudflare"] = e
        if len(failed) == len(providers):
            raise next(iter(failed.values()))
        items: list[Item] = []
        under_way = 0
        for r in regions:
            evs = events[r.key]
            ongoing = [e for e in evs if e["end"] is None]
            labels = {"kind": "region", "region": r.title, "scope": r.kind,
                      "providers": ",".join(sorted({e["provider"] for e in evs}))}
            if ongoing:
                under_way += 1
                since = min(e["start"] for e in ongoing)
                causes = sorted({e["cause"] for e in ongoing if e.get("cause")})
                labels.update(state="outage", since_ts=str(int(since)), sources=",".join(sorted({e["provider"] for e in ongoing})))
                detail = f"outage since {fmt_age(now - since)} ago ({labels['sources']})" + (f": {causes[0]}" if causes else "")
                items.append(Item(r.key, r.title, Severity.parse(sev["outage"]), detail, labels=labels))
            elif evs:
                last = max(e["end"] for e in evs)
                labels.update(state="ended", ended_ts=str(int(last)))
                items.append(Item(r.key, r.title, Severity.parse(sev["ended"]),
                                  f"outage ended {fmt_age(now - last)} ago", labels=labels))
            elif failed:
                labels["state"] = "unknown"
                items.append(Item(r.key, r.title, Severity.UNKNOWN,
                                  f"{', '.join(sorted(failed))} unavailable", labels=labels))
            else:
                labels["state"] = "ok"
                items.append(Item(r.key, r.title, Severity.OK, f"no outage in {hours} h", labels=labels))
        return Snapshot(items=tuple(items), facts={"regions": len(regions), "outages": under_way,
                                                   "provider_errors": len(failed)})

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        return f"connected; {snap.facts['regions']} regions checked, {snap.facts['outages']} with an outage"


# ---- widgets ---------------------------------------------------------------------------------------------------

COLUMNS = (
    Column("REGION", 6, 9),
    Column("STATE", 6, 8),
    Column("SINCE", 5, 6, "r"),
    Column("SOURCE", 6, 3),
)
WORD = {"outage": "OUTAGE", "ended": "ended", "ok": "ok", "unknown": "unknown"}


class ListWidget:
    """Region, state, how long and by whom, outages first. Options: ``max`` (rows)."""

    size_hints = SizeHints((32, 4), (50, 10), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if not view.items:
            notice(canvas, view, "no data")
            return
        rows = []
        for it in sorted(view.items, key=lambda i: (-int(i.severity), i.title)):
            ts = it.labels.get("since_ts") or it.labels.get("ended_ts")
            age = fmt_age(view.now - float(ts)) if ts else "-"
            fg = SEV_FG.get(it.severity, C_GREY)
            state = it.labels.get("state", "")
            rows.append((Cell(it.title, C_WHITE), Cell(WORD.get(state, state), fg, it.severity >= Severity.WARN),
                         Cell(age, C_GREY), Cell(it.labels.get("sources") or it.labels.get("providers") or "-", C_DIM)))
        draw_table(canvas, COLUMNS, rows[: self.max] if self.max else rows)


class TileWidget:
    """One small status tile per region."""

    size_hints = SizeHints((22, 3), (44, 6), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if not view.items:
            notice(canvas, view, "no data")
            return
        tiles = [KpiTile(it.title, "OUTAGE" if it.labels.get("state") == "outage" else
                         "?" if it.severity is Severity.UNKNOWN else "ok",
                         SEV_FG.get(it.severity, C_GREY))
                 for it in sorted(view.items, key=lambda i: (-int(i.severity), i.title))]
        draw_tile_grid(canvas, tiles)


InternetOutagesPlugin.widgets = {"list": ListWidget, "tile": TileWidget, "problems": ProblemsWidget}
