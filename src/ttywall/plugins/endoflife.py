"""endoflife plugin: end-of-life dates of what you run (docs/plugins/endoflife.md).

Read-only: only ``GET <url>/api/<product>.json`` of endoflife.date (public, no login), one request per product, in
turn, with a pause between them and an in-memory cache, so a daily poll costs a handful of small requests.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import date, datetime, timezone
from typing import Any, Callable, Mapping

from ttywall.plugin_api import Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREY, C_WHITE, SEV_FG, Cell, ProblemsWidget, draw_table, notice,
                                     read_capped)

SEVERITY_DEFAULTS = {"eol": "crit", "eol_soon": "warn", "support_ended": "info"}
SEVERITY_TITLES = {"eol": "Past end of life", "eol_soon": "End of life within warn_days",
                   "support_ended": "Regular support ended (security fixes go on)"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
MAX_PRODUCTS = 50
CACHE_SECONDS = 12 * 3600.0  # a product's release table is fetched at most twice a day
PAUSE = 0.25  # seconds between two requests to the service
MAX_BYTES = 2_000_000
PRODUCT_RE = re.compile(r"^[a-z0-9][a-z0-9._+-]{0,63}$")
CYCLE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,31}$")
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"


class ConfigProblem(Exception):
    """The configuration names something endoflife.date does not have: a loud failure, not a grey row."""


def parse_entry(text: str) -> tuple[str, str | None]:
    """``product`` or ``product:cycle`` -> (product, cycle or None = the newest cycle)."""
    product, _, cycle = str(text).strip().partition(":")
    product, cycle = product.strip().lower(), cycle.strip()
    if not PRODUCT_RE.match(product) or (cycle and not CYCLE_RE.match(cycle)):
        raise ValueError(f"bad entry {text!r}: expected 'product' or 'product:cycle', e.g. debian:12")
    return product, cycle or None


def _day(v: Any) -> date | bool | None:
    """An endoflife.date date field: a date string, ``true`` (already over), ``false`` (never) or absent."""
    if isinstance(v, bool):
        return v
    if v is None:
        return None
    if isinstance(v, str):
        return datetime.strptime(v[:10], "%Y-%m-%d").date()
    raise ValueError("date expected")


class EndOfLifePlugin(Plugin):
    api = 1
    name = "endoflife"
    title = "End of life (endoflife.date)"
    category = "servers"
    summary = "End-of-life and support dates of the software you run, from endoflife.date."
    keywords = ("eol", "support", "lifecycle", "version", "upgrade")
    default_interval = 86400.0
    secrets: dict[str, str] = {}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["products"],
        "properties": {
            "products": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": MAX_PRODUCTS,
                         "title": "Products",
                         "description": "One per line: 'product:cycle' (debian:12, postgresql:16, kubernetes:1.33) or "
                                        "just 'product' for its newest cycle. Names as in endoflife.date/<product>",
                         "x-ttywall": {"order": 1}},
            "warn_days": {"type": "integer", "minimum": 1, "maximum": 3650, "default": 90, "title": "Warn before EOL",
                          "description": "A cycle whose end of life is closer than this is a problem",
                          "x-ttywall": {"order": 2, "unit": "days"}},
            "url": {"type": "string", "format": "uri", "default": "https://endoflife.date", "title": "Service URL",
                    "description": "Base URL; change it only for a mirror or a test server",
                    "x-ttywall": {"order": 3, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": SEVERITY_TITLES[k]}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 4, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time, pause: float = PAUSE) -> None:
        self._now = now
        self._pause = pause
        self._cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}  # "<url>/api/<product>.json" -> (fetched at, cycles)

    async def _cycles(self, ctx: Context, product: str) -> tuple[list[dict[str, Any]], bool]:
        """The release table of a product and whether it came from an expired cache after a failed fetch."""
        now = self._now()
        url = self._url(ctx, product)
        hit = self._cache.get(url)
        if hit and now - hit[0] < CACHE_SECONDS:
            return hit[1], False
        try:
            async with ctx.http().get(url,
                                      headers={"Accept": "application/json", "User-Agent": USER_AGENT}) as r:
                if r.status == 404:
                    raise ConfigProblem(f"endoflife.date does not know the product {product!r}")
                if r.status != 200:
                    raise ConnectionError(f"endoflife.date answered HTTP {r.status} for {product}")
                raw = await read_capped(r, MAX_BYTES, "the release table")
            body = json.loads(raw)
            if not isinstance(body, list) or not body or not all(isinstance(c, dict) for c in body):
                raise ValueError(f"unexpected answer from endoflife.date for {product}")
        except ConfigProblem:
            raise
        except Exception as e:
            if hit:
                return hit[1], True
            if isinstance(e, ValueError):
                raise ValueError(f"unexpected answer from endoflife.date for {product}") from None
            raise
        self._cache[url] = (now, body)
        return body, False

    @staticmethod
    def _url(ctx: Context, product: str) -> str:
        base = str(ctx.config.get("url") or "https://endoflife.date").rstrip("/")
        return f"{base}/api/{product}.json"

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        warn_days = int(ctx.config.get("warn_days") or 90)
        entries = [parse_entry(e) for e in ctx.config.get("products") or []]
        today = datetime.fromtimestamp(self._now(), timezone.utc).date()
        wanted = {self._url(ctx, p) for p, _ in entries}
        for url in [u for u in self._cache if u not in wanted]:  # removed products or a changed url
            del self._cache[url]
        items: list[Item] = []
        errors: list[Exception] = []
        stale = 0
        for n, (product, cycle) in enumerate(entries):
            if n and self._pause:
                await asyncio.sleep(self._pause)
            label = f"{product} {cycle}" if cycle else product
            try:
                table, was_stale = await self._cycles(ctx, product)
                stale += was_stale
                items.append(self._item(product, cycle, table, sev, warn_days, today))
            except ConfigProblem as e:
                raise ValueError(str(e)) from None
            except (KeyError, TypeError, AttributeError, ValueError) as e:
                errors.append(ValueError(f"unexpected answer from endoflife.date for {product} ({type(e).__name__})"))
                items.append(Item(f"{product}/{cycle or 'latest'}", label, Severity.UNKNOWN, "could not be read",
                                  labels={"kind": "product", "product": product, "cycle": cycle or ""}))
            except Exception as e:
                errors.append(e)
                items.append(Item(f"{product}/{cycle or 'latest'}", label, Severity.UNKNOWN, "could not be fetched",
                                  labels={"kind": "product", "product": product, "cycle": cycle or ""}))
        if errors and len(errors) == len(entries):
            raise errors[0]
        known = [i for i in items if i.labels.get("days")]
        facts: dict[str, Any] = {"products": len(items), "stale": stale}
        if known:
            soon = min(known, key=lambda i: int(i.labels["days"]))
            facts.update(next_eol_days=int(soon.labels["days"]), next_eol=soon.title)
        return Snapshot(items=tuple(items), facts=facts)

    def _item(self, product: str, cycle: str | None, table: list[dict[str, Any]], sev: Mapping[str, str],
              warn_days: int, today: date) -> Item:
        if cycle is None:
            row = table[0]  # newest first
        else:
            row = next((c for c in table if str(c.get("cycle")) == cycle), None)
            if row is None:
                known = ", ".join(str(c.get("cycle"))[:16] for c in table[:8])
                raise ConfigProblem(f"{product} has no cycle {cycle!r} (known: {known})")
        shown = str(row["cycle"])
        eol, support = _day(row.get("eol")), _day(row.get("support"))
        labels = {"kind": "product", "product": product, "cycle": shown}
        key, title = f"{product}/{shown}", f"{product} {shown}"
        if eol is True or (isinstance(eol, date) and (eol - today).days <= 0):
            when = f"on {eol.isoformat()}" if isinstance(eol, date) else "(no date)"
            labels.update(eol=eol.isoformat() if isinstance(eol, date) else "",
                          days="0" if eol is True else str((eol - today).days))
            return Item(key, title, Severity.parse(sev["eol"]), f"end of life {when}", since=None, labels=labels)
        if isinstance(eol, date):
            days = (eol - today).days
            labels.update(eol=eol.isoformat(), days=str(days))
            if days <= warn_days:
                return Item(key, title, Severity.parse(sev["eol_soon"]), f"end of life in {days} days ({eol.isoformat()})",
                            labels=labels)
        ended = support is True or (isinstance(support, date) and support <= today)
        if ended:
            return Item(key, title, Severity.parse(sev["support_ended"]),
                        "regular support ended" + (f" {support.isoformat()}" if isinstance(support, date) else "")
                        + (f"; security fixes until {eol.isoformat()}" if isinstance(eol, date) else ""), labels=labels)
        detail = f"end of life {eol.isoformat()}" if isinstance(eol, date) else "no end of life announced"
        return Item(key, title, Severity.OK, detail, labels=labels)

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        bad = sum(1 for i in snap.items if i.severity >= Severity.WARN)
        return f"connected; {snap.facts['products']} products checked, {bad} need attention"


# ---- widgets ---------------------------------------------------------------------------------------------------

COLUMNS = (
    Column("PRODUCT", 7, 9),
    Column("CYCLE", 5, 8),
    Column("EOL", 10, 6),
    Column("LEFT", 5, 10, "r"),
    Column("STATE", 5, 3),
)
WORD = {Severity.OK: "ok", Severity.INFO: "supp. end", Severity.WARN: "soon", Severity.CRIT: "EOL",
        Severity.UNKNOWN: "unknown"}


OVER = -(10**6)  # sort key of a cycle the service marks as over without a date: first


def _left(days: int) -> str:
    if days == 0:
        return "today"
    sign, n = ("-" if days < 0 else ""), abs(days)  # negative: past the end of life
    return f"{sign}{n}d" if n < 1000 else f"{sign}{n // 365}y"


class ListWidget:
    """Product, cycle, end-of-life date and days left, soonest first. Options: ``max`` (rows)."""

    size_hints = SizeHints((32, 5), (60, 12), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if not view.items:
            notice(canvas, view, "no data")
            return
        today = datetime.fromtimestamp(view.now, timezone.utc).date()

        def days(i: Item) -> int | None:
            eol = i.labels.get("eol")
            try:
                return (date.fromisoformat(eol) - today).days if eol else (OVER if i.labels.get("days") else None)
            except ValueError:
                return None

        rows = []
        for it in sorted(view.items, key=lambda i: (days(i) is None, days(i) or 0, i.title)):
            d = days(it)
            fg = SEV_FG.get(it.severity, C_GREY)
            left = "-" if d is None else "over" if d == OVER else _left(d)
            rows.append((Cell(it.labels.get("product") or it.title, C_WHITE), Cell(it.labels.get("cycle") or "-", C_WHITE),
                         Cell(it.labels.get("eol") or "-", C_GREY), Cell(left, fg, it.severity >= Severity.WARN),
                         Cell(WORD.get(it.severity, ""), fg)))
        draw_table(canvas, COLUMNS, rows[: self.max] if self.max else rows)


EndOfLifePlugin.widgets = {"list": ListWidget, "problems": ProblemsWidget}
