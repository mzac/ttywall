"""statuspage plugin: the status pages of the SaaS you depend on (docs/plugins/statuspage.md).

Reads the public summary of every page listed (Atlassian Statuspage ``GET <page>/api/v2/summary.json``; instatus,
Better Stack and status.io through ``_statusformats``), with ETag revalidation, at most once a minute. Read-only, no
credentials: these pages are public. When a page address has no Atlassian summary, the others are looked for once
and the one that answered is kept.

A page address ending in ``.rss``, ``.atom`` or ``.xml`` (or an answer that is an RSS/Atom feed) is read as a feed: every
entry younger than ``feed_days`` whose latest update is not resolved becomes a warn item. Documents with a DOCTYPE or
entity declaration are refused (no entity expansion, no external entities).

Facts: ``pages`` (one ``{name, state, text, incident, since, problems, components}`` per page, worst first; ``state``
is ``ok | maintenance | degraded | outage | unreachable``, ``since`` epoch seconds or null), ``upcoming``, ``next_name``, ``next_at`` (announced maintenance in the look-ahead window), ``total``, ``ok``,
``problems``.
"""

from __future__ import annotations

import asyncio
import fnmatch
import html
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime
from xml.parsers import expat
from typing import Any, Mapping
from urllib.parse import urlsplit

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._statusformats import CONVERTERS, detect
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     Tile, draw_table, draw_tiles, fmt_age, notice, parse_iso, read_capped)

SEV_CHOICES = ["ok", "info", "warn", "crit"]
SEVERITY_DEFAULTS = {"degraded": "warn", "partial": "warn", "major": "crit", "maintenance": "info"}
COMPONENT_STATE = {"operational": "ok", "degraded_performance": "degraded", "partial_outage": "partial",
                   "major_outage": "major", "under_maintenance": "maintenance"}
COMPONENT_WORD = {"degraded": "degraded", "partial": "partial outage", "major": "major outage",
                  "maintenance": "maintenance"}
IMPACT_SEVERITY = {"none": "info", "maintenance": "info", "minor": "warn", "major": "crit", "critical": "crit"}
# page state from the worst severity among its problems
ORDER = {"unreachable": 0, "outage": 1, "degraded": 2, "maintenance": 3, "ok": 4}
FG = {"unreachable": C_GREY, "outage": C_RED, "degraded": C_YELLOW, "maintenance": C_CYAN, "ok": C_GREEN}
WORD = {"unreachable": "UNREACH", "outage": "OUTAGE", "degraded": "DEGRADED", "maintenance": "MAINT", "ok": "OK"}
MAX_PAGES = 30
MAX_COMPONENTS = 200
MAX_UPCOMING = 5
MAX_BODY = 4 * 1024 * 1024
MIN_INTERVAL = 60.0
MAX_FEED_ENTRIES = 50
FEED_SUFFIXES = (".rss", ".atom", ".xml")
FEED_DONE = ("resolved", "completed", "postmortem", "post-mortem", "cancelled", "canceled")
FEED_OPEN = ("investigating", "identified", "monitoring", "in progress", "update", "scheduled", "verifying")
_TAG = re.compile(r"<[^>]*>")
_STATUS = re.compile(r"\b(" + "|".join(re.escape(w) for w in FEED_DONE + FEED_OPEN) + r")\b")
ATLASSIAN_PATH = "/api/v2/summary.json"
STATUSIO_PATH = "/1.0/status/"


class _NotHere(Exception):
    """This address answered, but with nothing this plugin reads: another address of the page may."""

    def __init__(self, error: Exception) -> None:
        super().__init__(str(error))
        self.error = error


def alternatives(url: str) -> list[str]:
    """Where else to look when ``<page>/api/v2/summary.json`` is not there: instatus, Better Stack, and the address as
    written (a feed such as ``<page>/feed``) when it has a path."""
    if not url.endswith(ATLASSIAN_PATH):
        return []
    root = url[:-len(ATLASSIAN_PATH)]
    out = [root + "/summary.json", root + "/index.json"]
    if urlsplit(root).path.strip("/"):
        out.append(root)
    return out


def parse_pages(lines: Any) -> list[tuple[str, str]]:
    """``["Name | https://status.example.com", "https://status.example.net"]`` -> ``[(name, summary url)]``.
    Errors name the line number, never the value."""
    out: list[tuple[str, str]] = []
    names: set[str] = set()
    entries: list[str] = []
    for x in lines or []:
        if isinstance(x, Mapping):  # {name, url}: what the web form saves
            nm, u = str(x.get("name") or "").strip(), str(x.get("url") or "").strip()
            text = f"{nm} | {u}" if nm and u else u
        else:
            text = str(x).strip()
        if text:
            entries.append(text)
    if not entries:
        raise ValueError("option pages needs at least one entry")
    if len(entries) > MAX_PAGES:
        raise ValueError(f"at most {MAX_PAGES} pages")
    for n, text in enumerate(entries, 1):
        name, bar, url = text.rpartition("|")
        name, url = name.strip(), url.strip()
        if not bar:
            name = ""
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(f"option pages, entry {n}: expected 'Name | https://status.example.com'")
        if not name:
            name = parts.hostname
        name = name[:60]
        if name in names:
            raise ValueError(f"option pages, entry {n}: names must be unique")
        names.add(name)
        path = parts.path.rstrip("/")
        if path.lower().endswith(FEED_SUFFIXES):
            out.append((name, parts._replace(query="", fragment="").geturl()))
            continue
        if not path.endswith(".json") and STATUSIO_PATH not in path:
            path += ATLASSIAN_PATH
        out.append((name, parts._replace(path=path, query="", fragment="").geturl()))
    return out


def _since(*texts: Any) -> float | None:
    for t in texts:
        dt = parse_iso(t)
        if dt is not None:
            return dt.timestamp()
    return None


def _local(tag: str) -> str:
    return tag.rpartition("}")[2].lower()


def _text(el: ET.Element | None) -> str:
    if el is None:
        return ""
    return " ".join(html.unescape(_TAG.sub(" ", "".join(el.itertext()))).split())


def _stamp(text: str) -> float | None:
    if not text:
        return None
    dt = parse_iso(text) if text[:1].isdigit() else None
    if dt is None:
        try:
            dt = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp() if dt else None


def feed_resolved(text: str, title: str = "") -> bool:
    """Whether the latest update of an entry says it is over. Feeds list the newest update first, so the first status
    word of the text wins; the title decides only when the text has none (a title such as "Monitoring service slow"
    must not hide a "Resolved" update). No known word anywhere counts as unresolved (a warn beats a missed incident)."""
    for part in (text, title):
        m = _STATUS.search(part.lower())
        if m:
            return m.group(1) in FEED_DONE
    return False


class _NoDTD(ValueError):
    pass


def _xml_tree(raw: bytes) -> ET.Element:
    """Parse with expat directly so that any DOCTYPE, entity or notation declaration stops the parse whatever the
    document's encoding (a byte search for ``<!DOCTYPE`` misses UTF-16); only the five predefined entities remain."""
    def refuse(*_a: Any) -> None:
        raise _NoDTD("the status feed carries a DOCTYPE or entity declaration; refused")

    tb = ET.TreeBuilder()
    p = expat.ParserCreate(namespace_separator="}")
    p.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    p.StartDoctypeDeclHandler = refuse
    p.EntityDeclHandler = refuse
    p.UnparsedEntityDeclHandler = refuse
    p.NotationDeclHandler = refuse
    p.ExternalEntityRefHandler = refuse
    p.StartElementHandler = lambda tag, attrs: tb.start(tag, attrs)
    p.EndElementHandler = lambda tag: tb.end(tag)
    p.CharacterDataHandler = tb.data
    p.Parse(raw, True)
    return tb.close()


def parse_feed(raw: bytes) -> dict[str, Any]:
    """RSS 2.0, RSS 1.0 (RDF) or Atom -> ``{"_feed": [{id, title, body, at}]}``. Refuses DOCTYPE/entities."""
    if raw.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")):
        raise ValueError("the status page answered an HTML page, not JSON or an RSS/Atom feed")
    try:
        root = _xml_tree(raw)
    except _NoDTD as err:
        raise ValueError(str(err)) from None
    except (expat.ExpatError, ValueError, IndexError):
        raise ValueError("the status page answered neither JSON nor a valid feed") from None
    if _local(root.tag) not in ("rss", "feed", "rdf"):
        raise ValueError("not an Atlassian Statuspage summary or an RSS/Atom feed")
    entries = [e for e in root.iter() if _local(e.tag) in ("item", "entry")][:MAX_FEED_ENTRIES]
    out = []
    for e in entries:
        f: dict[str, ET.Element] = {}
        for c in e:
            f.setdefault(_local(c.tag), c)
        title = _text(f.get("title"))[:120] or "incident"
        body = " ".join(_text(f[k]) for k in ("content", "summary", "description", "encoded") if k in f)
        stamps = (_stamp(_text(f[k])) for k in ("updated", "pubdate", "published", "date") if k in f)
        when = next((t for t in stamps if t is not None), None)
        ident = _text(f.get("id")) or _text(f.get("guid")) or title
        out.append({"id": ident[:80], "title": title, "body": body[:4000], "at": when})
    return {"_feed": out}


class StatuspagePlugin(Plugin):
    api = 1
    name = "statuspage"
    title = "Status pages"
    category = "cloud"
    summary = "Status of the SaaS services you depend on, from their public status pages."
    keywords = ("saas", "statuspage", "outage", "incident", "atlassian", "instatus", "betterstack", "status.io")
    default_interval = 120.0
    config_schema = {
        "type": "object", "additionalProperties": False, "required": ["pages"],
        "properties": {
            "pages": {"type": "array", "minItems": 1,
                      "items": {"anyOf": [
                          {"type": "string", "maxLength": 300},
                          {"type": "object", "additionalProperties": False, "required": ["url"],
                           "properties": {"name": {"type": "string", "maxLength": 60, "title": "Name",
                                                   "description": "default: the host"},
                                          "url": {"type": "string", "maxLength": 300, "title": "URL",
                                                  "description": "https://status.example.com"}}}]},
                      "maxItems": MAX_PAGES, "title": "Status pages",
                      "description": "A name and the address of a status page (Atlassian Statuspage, instatus, Better "
                                     "Stack), of status.io's API (https://api.status.io/1.0/status/<id>) or of an "
                                     "RSS/Atom status feed; the name is optional (default: the host). In a file, "
                                     "'Name | https://status.example.com' also works",
                      "x-ttywall": {"order": 1, "string_fields": ["name", "url"]}},
            "components": {"type": "array", "items": {"type": "string", "maxLength": 80}, "maxItems": 50,
                           "title": "Components",
                           "description": "Only components with these names (patterns with * allowed, any page); "
                                          "empty: all",
                           "x-ttywall": {"order": 2}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each component state means here",
                         "properties": {
                             "degraded": {"enum": SEV_CHOICES, "default": "warn", "title": "degraded performance"},
                             "partial": {"enum": SEV_CHOICES, "default": "warn", "title": "partial outage"},
                             "major": {"enum": SEV_CHOICES, "default": "crit", "title": "major outage"},
                             "maintenance": {"enum": SEV_CHOICES, "default": "info",
                                             "title": "maintenance in progress"}},
                         "x-ttywall": {"order": 3, "advanced": True}},
            "feed_days": {"type": "number", "minimum": 0.1, "maximum": 90, "default": 3,
                          "title": "Feed entries (days)",
                          "description": "RSS/Atom pages: entries older than this many days are ignored",
                          "x-ttywall": {"order": 5, "advanced": True}},
            "upcoming_hours": {"type": "number", "minimum": 0, "maximum": 720, "default": 24,
                               "title": "Upcoming maintenance (hours)",
                               "description": "Show scheduled maintenance that starts within this many hours as "
                                              "info items; 0 = off",
                               "x-ttywall": {"order": 4}},
        },
    }

    def __init__(self) -> None:
        self._cache: dict[str, tuple[str, Mapping[str, Any]]] = {}  # url -> (ETag, parsed answer)
        self._found: dict[str, str] = {}  # page url -> the other address that answered for it

    async def _summary(self, ctx: Context, url: str) -> Mapping[str, Any]:
        found = self._found.get(url)
        try:
            return await self._fetch(ctx, found or url)
        except _NotHere as first:
            if found:
                del self._found[url]  # it moved: look again at the next poll
                raise first.error from None
            for other in alternatives(url):
                try:
                    body = await self._fetch(ctx, other)
                except (_NotHere, AuthError, ConnectionError):  # one guess that fails must not hide the next
                    continue
                self._found[url] = other
                return body
            raise first.error from None

    async def _fetch(self, ctx: Context, url: str) -> Mapping[str, Any]:
        headers = {"Accept": "application/json, application/atom+xml, application/rss+xml;q=0.9"}
        cached = self._cache.get(url)
        if cached:
            headers["If-None-Match"] = cached[0]
        async with ctx.http().get(url, headers=headers) as r:
            if r.status == 304 and cached:
                return cached[1]
            if r.status in (401, 403):
                raise AuthError(f"the status page asks for a login (HTTP {r.status}); only public pages are supported")
            if r.status != 200:
                error = ConnectionError(f"the status page answered HTTP {r.status}")
                if r.status in (404, 410):
                    raise _NotHere(error)
                raise error
            raw = await read_capped(r, MAX_BODY, "the status page answer")
            etag = r.headers.get("ETag", "")
        try:
            body = self._decode(raw)
        except ValueError as err:
            raise _NotHere(err) from None
        if etag:
            self._cache[url] = (etag, body)
        else:
            self._cache.pop(url, None)
        return body

    @staticmethod
    def _decode(raw: bytes) -> Mapping[str, Any]:
        try:
            body = json.loads(raw)
        except ValueError:
            if raw.lstrip(b"\xef\xbb\xbf \t\r\n")[:1] != b"<":
                raise ValueError("the status page answered non-JSON") from None
            return parse_feed(raw)
        if detect(body) is None:
            raise ValueError("not an Atlassian Statuspage summary, nor another status format this plugin reads")
        return body

    @staticmethod
    def _feed_page(page: str, body: Mapping[str, Any], patterns: list[str], days: float,
                   now: float) -> tuple[list[Item], dict[str, Any]]:
        items: list[Item] = []
        seen: set[str] = set()
        for e in body["_feed"]:
            if e["at"] is not None and now - e["at"] > days * 86400:
                continue
            if feed_resolved(e["body"], e["title"]):
                continue
            if patterns and not any(fnmatch.fnmatchcase(e["title"].lower(), p) for p in patterns):
                continue
            key = f"{page}/{e['id']}"[:150]
            if key in seen:
                continue
            seen.add(key)
            items.append(Item(key, f"{page}/{e['title']}"[:150], Severity.WARN, e["title"][:120], since=e["at"],
                              labels={"kind": "statuspage", "state": "incident"}))
        sinces = [i.since for i in items if i.since]
        row = {"name": page, "state": "degraded" if items else "ok", "components": 0, "problems": len(items),
               "text": "", "incident": items[0].detail[:60] if items else "",
               "since": min(sinces) if sinces else None, "upcoming": 0, "next_name": "", "next_at": None}
        return items, row

    def _page(self, page: str, body: Mapping[str, Any], sev: Mapping[str, str], patterns: list[str],
              look_ahead: float = 0.0, now: float = 0.0, feed_days: float = 3.0) -> tuple[list[Item], dict[str, Any]]:
        if "_feed" in body:
            return self._feed_page(page, body, patterns, feed_days, now)
        convert = CONVERTERS.get(detect(body) or "")
        if convert:
            body = convert(body, now)
        by_title = bool(body.get("_by_title"))

        def wanted(title: Any) -> bool:
            return not patterns or any(fnmatch.fnmatchcase(str(title or "").lower(), p) for p in patterns)
        incidents = [i for i in body.get("incidents") or [] if isinstance(i, dict)]
        by_comp: dict[str, Mapping[str, Any]] = {}
        for inc in incidents:
            for c in inc.get("components") or []:
                if isinstance(c, dict) and isinstance(c.get("id"), str):
                    by_comp.setdefault(c["id"], inc)
        items: list[Item] = []
        seen: dict[str, int] = {}
        problems: list[tuple[Severity, str, float | None]] = []

        def add(key: str, level: Severity, detail: str, state: str, since: float | None) -> None:
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > 1:
                key = f"{key} #{seen[key]}"
            items.append(Item(key, key, level, detail[:120], since=since, labels={"kind": "statuspage", "state": state}))
            if level is not Severity.OK:
                problems.append((level, detail, since))

        comps = [c for c in body["components"] if isinstance(c, dict) and not c.get("group")]
        total = 0
        for c in comps:
            name = str(c.get("name") or "?")[:60]
            if patterns and not any(fnmatch.fnmatchcase(name.lower(), p) for p in patterns):
                continue
            if total >= MAX_COMPONENTS:
                break
            total += 1
            state = COMPONENT_STATE.get(c.get("status"))
            if state is None:
                # a status this plugin does not know (the vendor's format changed): say so, keep the rest
                add(f"{page}/{name}", Severity.UNKNOWN, "unknown status", "unknown", None)
                continue
            if state == "ok":
                add(f"{page}/{name}", Severity.OK, "", state, None)
                continue
            inc = by_comp.get(str(c.get("id")))
            detail = str(inc.get("name") or "") if inc else ""
            since = _since(inc.get("started_at") if inc else None, inc.get("created_at") if inc else None,
                           c.get("updated_at"))
            add(f"{page}/{name}", Severity.parse(sev[state]), detail or COMPONENT_WORD[state], state, since)
        if not patterns or by_title:
            # incidents that name no component, and maintenance in progress that names none
            for inc in incidents:
                if not inc.get("components") and wanted(inc.get("name")):
                    state = inc.get("_state")
                    level = Severity.parse(sev[state] if state in sev else
                                           IMPACT_SEVERITY.get(str(inc.get("impact")), "warn"))
                    name = str(inc.get("name") or "incident")
                    # converted formats list several of these: the title keeps their keys apart and stable
                    add(f"{page}/{name[:60]}" if convert else f"{page}/incident", level, name, "incident",
                        _since(inc.get("started_at"), inc.get("created_at")))
            for m in body.get("scheduled_maintenances") or []:
                if isinstance(m, dict) and m.get("status") == "in_progress" and not m.get("components") \
                        and wanted(m.get("name")):
                    add(f"{page}/maintenance", Severity.parse(sev["maintenance"]),
                        str(m.get("name") or "maintenance"), "maintenance", _since(m.get("scheduled_for")))
        upcoming: list[tuple[float, str, str]] = []
        if look_ahead > 0:
            for m in body.get("scheduled_maintenances") or []:
                if not isinstance(m, dict) or m.get("status") != "scheduled":
                    continue
                start = _since(m.get("scheduled_for"))
                if start is None or not now <= start <= now + look_ahead:
                    continue
                names = [str(c.get("name") or "") for c in m.get("components") or [] if isinstance(c, dict)]
                if by_title:
                    names = [str(m.get("name") or "")]
                if patterns and not any(fnmatch.fnmatchcase(n.lower(), p) for n in names for p in patterns):
                    continue
                mname = str(m.get("name") or "maintenance")[:60]
                upcoming.append((start, mname, str(m.get("id") or mname)[:60]))
            upcoming.sort()
            seen: set[str] = set()
            for start, mname, mid in upcoming[:MAX_UPCOMING]:
                # info only: an announced window is not a problem, the page state stays as it is. The key is the
                # maintenance id (two windows may share a name); ``since`` stays the store's (the start is ahead)
                key = f"{page}/upcoming/{mid}"
                if key in seen:
                    continue
                seen.add(key)
                items.append(Item(key, f"{page}/upcoming: {mname}", Severity.INFO,
                                  f"maintenance starts in {fmt_age(start - now)}"[:120],
                                  labels={"kind": "statuspage", "state": "scheduled"}))
        worst = max((p[0] for p in problems), default=Severity.OK)
        state = ("outage" if worst >= Severity.CRIT else "degraded" if worst >= Severity.WARN
                 else "maintenance" if problems else "ok")
        top = max(problems, key=lambda p: (p[0], -(p[2] or 0)), default=None)
        sinces = [p[2] for p in problems if p[2] is not None]
        row = {"name": page, "state": state, "components": total, "problems": len(problems),
               "text": str((body.get("status") or {}).get("description") or "")[:60] if isinstance(
                   body.get("status"), dict) else "",
               "incident": top[1][:60] if top else "", "since": min(sinces) if sinces else None,
               "upcoming": len(upcoming), "next_name": upcoming[0][1] if upcoming else "",
               "next_at": upcoming[0][0] if upcoming else None}
        return items, row

    async def poll(self, ctx: Context) -> Snapshot:
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        patterns = [str(p).lower() for p in ctx.config.get("components") or []]
        pages = parse_pages(ctx.config.get("pages"))
        look_ahead = float(ctx.config.get("upcoming_hours", 24) or 0) * 3600.0
        now = time.time()
        results = await asyncio.gather(*(self._summary(ctx, url) for _n, url in pages), return_exceptions=True)
        items: list[Item] = []
        rows: list[dict[str, Any]] = []
        failed: list[BaseException] = []
        for (name, _url), res in zip(pages, results):
            if isinstance(res, asyncio.CancelledError):
                raise res
            if not isinstance(res, BaseException):
                try:
                    its, row = self._page(name, res, sev, patterns, look_ahead, now,
                                         float(ctx.config.get("feed_days") or 3))
                except (KeyError, TypeError, AttributeError, ValueError) as err:
                    # one page with a malformed answer is that page's problem, not the whole source's
                    res = ValueError(f"unexpected answer ({type(err).__name__})")
                else:
                    items += its
                    rows.append(row)
                    continue
            if not isinstance(res, Exception):
                raise res
            failed.append(res)
            msg = str(res) if isinstance(res, (ConnectionError, ValueError)) else type(res).__name__
            items.append(Item(name, name, Severity.UNKNOWN, f"not readable: {msg}"[:120],
                              labels={"kind": "statuspage", "state": "unreachable"}))
            rows.append({"name": name, "state": "unreachable", "components": 0, "problems": 0, "text": "",
                         "incident": msg[:60], "since": None, "upcoming": 0, "next_name": "", "next_at": None})
        if len(failed) == len(pages):
            raise failed[0]  # nothing readable: the source itself fails (stale, back-off)
        rows.sort(key=lambda r: (ORDER[r["state"]], r["name"].lower()))
        facts = {"kind": "statuspage", "total": len(rows), "ok": sum(r["state"] == "ok" for r in rows),
                 "problems": sum(r["state"] != "ok" for r in rows), "pages": rows}
        return Snapshot(items=tuple(items), facts=facts)

    async def collect(self, ctx: Context) -> Any:
        while True:
            yield await self.poll(ctx)
            await asyncio.sleep(max(MIN_INTERVAL, ctx.interval))  # polite: never faster than once a minute

    async def test(self, ctx: Context) -> str:
        pages = parse_pages(ctx.config.get("pages"))
        results = await asyncio.gather(*(self._summary(ctx, url) for _n, url in pages), return_exceptions=True)
        for res in results:
            if isinstance(res, BaseException):
                raise res
        return f"connected; {len(pages)} page{'s' if len(pages) != 1 else ''}"


class ListWidget:
    """Table of the pages, worst first: service, status, the incident, since when. Option ``only_problems``."""

    COLUMNS = (Column("STATUS", 6, 10), Column("SERVICE", 8, 9, max_width=30), Column("INCIDENT", 10, 3),
               Column("SINCE", 4, 5, max_width=6))

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.only_problems = bool(o.get("only_problems"))

    @staticmethod
    def _next(p: Mapping[str, Any], now: float) -> str:
        if not p.get("next_at"):
            return ""
        return f"maint in {fmt_age(max(0.0, p['next_at'] - now))}: {p.get('next_name', '')}"

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        pages = view.facts.get("pages")
        if not isinstance(pages, list):
            notice(canvas, view, "no data")
            return
        if self.only_problems:
            pages = [p for p in pages if p["state"] != "ok"]
        if not pages:
            notice(canvas, view, "all operational" if view.facts.get("total") else "no pages")
            return
        if self.max:
            pages = pages[: self.max]
        rows = []
        for p in pages:
            since = fmt_age(view.now - p["since"]) if p.get("since") else ""
            rows.append((Cell(WORD.get(p["state"], p["state"].upper()), FG.get(p["state"], C_GREY), True),
                         Cell(p["name"], C_WHITE),
                         Cell(p.get("incident") or self._next(p, view.now) or p.get("text") or "", C_GREY),
                         Cell(since, C_DIM)))
        draw_table(canvas, self.COLUMNS, rows)


class TilesWidget:
    """One block per page: its name, a status word, the incident or the component count."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        pages = view.facts.get("pages")
        if not isinstance(pages, list):
            notice(canvas, view, "no data")
            return
        tiles = [Tile(p["name"], WORD.get(p["state"], "?"), FG.get(p["state"], C_GREY),
                      p.get("incident") or (f"{p['components']} components" if p.get("components") else ""))
                 for p in pages]
        if not tiles:
            notice(canvas, view, "no pages")
            return
        draw_tiles(canvas, tiles, 20 if canvas.w < 60 else 24)


StatuspagePlugin.widgets = {"list": ListWidget, "tiles": TilesWidget, "problems": ProblemsWidget}
ListWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
TilesWidget.size_hints = SizeHints((28, 6), (60, 9), (120, 20), "both")
