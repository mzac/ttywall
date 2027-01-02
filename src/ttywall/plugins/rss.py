"""rss plugin: headlines of RSS 2.0, Atom and JSON Feed addresses (docs/plugins/rss.md).

Read-only: ``GET`` of each feed, at most once every five minutes, with ``ETag``/``Last-Modified``, ``Cache-Control``,
the feed's own ``ttl`` and ``Retry-After`` respected (``PoliteFetch``). A feed address with a token in it is the secret
``url<n>``: never logged or put into a message, item or fact. Title, a short summary, the source name and the link are
kept, in memory and in the facts; nothing else of an article, no pictures. Headlines are never a problem: only the
words of ``watch`` (none by default) raise an item.

A feed that cannot be read keeps its last stories (they age out) and is marked; the others are shown as usual. The
source fails only when no feed can be read (``auth_failed`` when every server refused the address).

Facts: ``feeds`` (``{name, colour, ok, error, marks}``; ``marks`` are the times of the stories of the last 12 hours),
``stories`` (newest first: ``{key, feed, title, summary, link, at}``, ``feed`` an index into ``feeds``), ``total``,
``read``, ``tz``, ``time_format``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from typing import Any, Callable, Mapping
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit
from xml.parsers import expat

import aiohttp

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
from ttywall.plugins._common import PoliteError, PoliteFetch, private_url
from ttywall.plugins._feed import NoDTD, local, plain, stamp, text_of, xml_tree
from ttywall.plugins._news_boxes import FeatureWidget, HeadlinesWidget, TickerWidget
from ttywall.render import newsmodel as M

MAX_FEEDS = 8
MAX_BYTES = 2_000_000
MAX_ENTRIES = 100           # per document
MAX_STORIES = 60            # in the facts
MAX_MARKS = 100
MAX_TITLE, MAX_SUMMARY, MAX_LINK = 200, 280, 400
MIN_INTERVAL = 300.0
MAX_TTL = 86400.0
ACCEPT = "application/rss+xml, application/atom+xml, application/feed+json, application/xml;q=0.9, */*;q=0.5"
SECRET_PARAM = re.compile(r"token|secret|passw|api_?key|^(key|auth|pass|sig|signature|session|session_?id|sid)$", re.I)
TRACKING = re.compile(r"^(utm_.*|fbclid|gclid|mc_cid|mc_eid|at_medium|at_campaign)$", re.I)


class NotFeed(ValueError):
    pass


def cut(text: str, n: int) -> str:
    """At most ``n`` characters, cut at a word with an ellipsis."""
    if len(text) <= n:
        return text
    head = text[:n - 1]
    space = head.rfind(" ")
    return (head[:space] if space > n // 2 else head).rstrip(" ,;:.-") + "…"


def check_url(url: str) -> str:
    """An http(s) address with a host (never quoting it in the error)."""
    u = url.strip()
    if u.lower().startswith("feed://"):
        u = "http://" + u[7:]
    try:
        p = urlsplit(u)
        ok = p.scheme in ("http", "https") and bool(p.hostname) and not any(c.isspace() for c in u)
    except ValueError:
        ok = False
    if not ok:
        raise ValueError("a feed address must be an http(s):// URL")
    return u


def looks_private(url: str) -> bool:
    p = urlsplit(url)
    return "@" in p.netloc or any(SECRET_PARAM.search(k) for k, _ in parse_qsl(p.query, keep_blank_values=True))


def _fragments(address: str) -> list[str]:
    """The parts of a secret address that must not reach the screen in a story's link."""
    p = urlsplit(address)
    out = [v for _, v in parse_qsl(p.query)] + p.path.split("/")
    out += [s.rsplit(".", 1)[0] for s in p.path.split("/")]          # "<token>.xml"
    if "@" in p.netloc:
        out += p.netloc.rpartition("@")[0].split(":")
    return [unquote(x) for x in out if len(x) >= 12 and any(c.isdigit() for c in x)]


def clean_link(link: str, private: str = "") -> str:
    """The article's address for the QR code: http(s) only, no credentials, no tracking or token parameters; empty
    when it is too long or repeats a part of the feed's secret address."""
    link = link.strip()
    try:
        p = urlsplit(link)
        if p.scheme not in ("http", "https") or not p.hostname or "@" in p.netloc or not link.isprintable() \
                or " " in link:
            return ""
        pairs = parse_qsl(p.query, keep_blank_values=True)
        kept = [(k, v) for k, v in pairs if not TRACKING.match(k) and not SECRET_PARAM.search(k)]
        if len(kept) != len(pairs):
            link = p._replace(query=urlencode(kept)).geturl()
    except ValueError:
        return ""
    if len(link) > MAX_LINK or (private and any(f in unquote(link) for f in _fragments(private))):
        return ""
    return link


def _entry(ident: str, title: str, summary: str, link: str, when: float | None) -> dict[str, Any]:
    title = cut(title, MAX_TITLE)
    summary = cut(summary, MAX_SUMMARY)
    if summary.rstrip("…. ").casefold() == title.rstrip("…. ").casefold():
        summary = ""
    return {"id": ident or link or title, "title": title, "summary": summary, "link": link, "at": when}


def _json_feed(doc: Any) -> tuple[list[dict[str, Any]], float]:
    if not isinstance(doc, dict) or not str(doc.get("version", "")).startswith("https://jsonfeed.org/") \
            or not isinstance(doc.get("items"), list):
        raise NotFeed("neither an RSS or Atom document nor a JSON Feed")

    def s(v: Any) -> str:
        return v if isinstance(v, str) else ""

    out = []
    for e in doc["items"][:MAX_ENTRIES]:
        if not isinstance(e, dict):
            continue
        summary = plain(s(e.get("summary")) or s(e.get("content_text")) or s(e.get("content_html")))
        title = plain(s(e.get("title"))) or cut(summary, 100)
        if not title:
            continue
        when = stamp(s(e.get("date_published")).strip()) or stamp(s(e.get("date_modified")).strip())
        out.append(_entry(s(e.get("id"))[:300], title, summary, s(e.get("url")), when))
    return out, 0.0


def parse(raw: bytes) -> tuple[list[dict[str, Any]], float]:
    """``(entries, ttl in seconds)`` of a feed document; an entry is ``{id, title, summary, link, at}``."""
    head = raw.lstrip(b"\xef\xbb\xbf \t\r\n")
    if head[:15].lower().startswith((b"<!doctype html", b"<html")):
        raise NotFeed("the address answered a web page, not a feed (use the address of the feed itself)")
    if head[:1] == b"{":
        try:
            return _json_feed(json.loads(raw))
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            raise NotFeed("the answer is not a valid JSON Feed") from None
    try:
        root = xml_tree(raw, "the feed")
    except NoDTD as err:
        raise NotFeed(str(err)) from None
    except (expat.ExpatError, ValueError, IndexError, LookupError):
        raise NotFeed("the answer is not a valid feed") from None
    if local(root.tag) not in ("rss", "feed", "rdf"):
        raise NotFeed("not an RSS or Atom feed")
    ttl = 0.0
    for el in root.iter():
        if local(el.tag) == "ttl":
            text = (el.text or "").strip()
            ttl = min(MAX_TTL, int(text[:6]) * 60.0) if text.isdecimal() else 0.0
            break
    out = []
    for e in (x for x in root.iter() if local(x.tag) in ("item", "entry")):
        f: dict[str, Any] = {}
        link = ""
        for c in e:
            ns = c.tag.rpartition("}")[0].lower()
            if "search.yahoo.com/mrss" in ns or "itunes" in ns:     # their title and description are of a picture
                continue
            name = local(c.tag)
            if name == "link" and not link:
                if c.get("href") and c.get("rel", "alternate") == "alternate":
                    link = c.get("href", "")
                elif not c.get("href"):
                    link = (c.text or "").strip()
            f.setdefault(name, c)
        if not link and "guid" in f and f["guid"].get("isPermaLink", "true") != "false":
            guid = (f["guid"].text or "").strip()
            link = guid if guid.startswith(("http://", "https://")) else ""
        summary = next((t for t in (text_of(f.get(k)) for k in ("description", "summary", "content", "encoded")) if t),
                       "")
        title = text_of(f.get("title")) or cut(summary, 100)
        if not title:
            continue
        when = next((t for t in (stamp(text_of(f.get(k))) for k in ("pubdate", "published", "date", "updated"))
                     if t is not None), None)
        ident = text_of(f.get("guid")) or text_of(f.get("id"))
        out.append(_entry(ident[:300], title, summary, link, when))
        if len(out) >= MAX_ENTRIES:
            break
    return out, ttl


def _matcher(words: Any) -> Callable[[str], bool]:
    """Whole words or phrases, any case."""
    parts = [re.escape(w.strip().casefold()) for w in words or [] if isinstance(w, str) and w.strip()]
    if not parts:
        return lambda text: False
    rx = re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)")
    return lambda text: bool(rx.search(text.casefold()))


def _same(title: str, link: str) -> tuple[str, str]:
    """What makes two stories of different feeds one: the title in letters and digits, and the link without scheme."""
    t = "".join(c for c in title.casefold() if c.isalnum())
    p = urlsplit(link)
    return t, (p.netloc.lower().removeprefix("www.") + p.path.rstrip("/") + "?" + p.query) if link else ""


class _Feed:
    """What is kept of one feed between polls; memory only."""

    def __init__(self, mark: str, fetch: PoliteFetch) -> None:
        self.mark, self.fetch = mark, fetch
        self.entries: list[dict[str, Any]] | None = None
        self.next_at = 0.0          # the feed's ttl
        self.seen: dict[str, float] = {}        # entry id -> first seen, for entries without a date or with one in the future


class RssPlugin(Plugin):
    api = 1
    name = "rss"
    title = "News feeds (RSS, Atom)"
    category = "media"
    summary = "Headlines from RSS, Atom and JSON feeds: boxes and a full-screen news page."
    keywords = ("rss", "atom", "news", "headlines", "feed", "jsonfeed", "blog", "ticker")
    page_scenes = ("news",)
    default_interval = 1200.0
    secrets = {f"url{n}": f"Address of feed {n} (the {n}. entry of `feeds`) when it holds a token or password; "
                          "leave its `url` empty then" for n in range(1, MAX_FEEDS + 1)}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "feeds": {"type": "array", "maxItems": MAX_FEEDS, "title": "Feeds",
                      "description": "One row each. A public address goes in `url`; one with a token in it is the "
                                     "write-only secret of its row (`url1` for the 1st row, `url2` for the 2nd ...)",
                      "items": {"type": "object", "additionalProperties": False, "properties": {
                          "name": {"type": "string", "maxLength": 24, "title": "Short name",
                                   "description": "Shown with every story (default: the host)"},
                          "url": {"type": "string", "maxLength": 500, "title": "Feed address",
                                  "description": "https://example.com/feed.xml"},
                          "colour": {"enum": ["auto", *M.ORDER], "default": "auto", "title": "Colour"}}},
                      "x-ttywall": {"order": 1, "row_secret": {"prefix": "url", "first": 1}}},
            "include": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 30,
                        "title": "Only with these words",
                        "description": "Only stories with one of these words or phrases in title or summary (all when "
                                       "empty)", "x-ttywall": {"order": 2}},
            "exclude": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 30,
                        "title": "Not with these words", "x-ttywall": {"order": 3}},
            "max_age_hours": {"type": "integer", "minimum": 1, "maximum": 336, "default": 48, "title": "Oldest story",
                              "x-ttywall": {"order": 4, "unit": "h"}},
            "per_feed": {"type": "integer", "minimum": 1, "maximum": 50, "default": 12, "title": "Most per feed",
                         "x-ttywall": {"order": 5}},
            "watch": {"type": "array", "items": {"type": "string", "maxLength": 40}, "maxItems": 20,
                      "title": "Watched words",
                      "description": "A story with one of these raises an item (none: headlines are never a problem)",
                      "x-ttywall": {"order": 6, "advanced": True}},
            "watch_severity": {"enum": ["info", "warn"], "default": "info", "title": "Watched words raise",
                               "x-ttywall": {"order": 7, "advanced": True}},
            "watch_hours": {"type": "integer", "minimum": 1, "maximum": 72, "default": 6,
                            "title": "Watched story stays", "x-ttywall": {"order": 8, "advanced": True, "unit": "h"}},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone",
                         "description": "Times on the news page (default: the server's)",
                         "x-ttywall": {"order": 9, "advanced": True}},
            "time_format": {"enum": ["inherit", "24h", "12h"], "default": "inherit", "title": "Time format",
                            "x-ttywall": {"order": 10, "advanced": True}},
        },
    }
    widgets = {"headlines": HeadlinesWidget, "feature": FeatureWidget, "ticker": TickerWidget}

    def __init__(self, now: Callable[[], float] = time.time, clock: Callable[[], float] = time.monotonic) -> None:
        self._now, self._clock = now, clock
        self._feeds: dict[tuple[str, int], _Feed] = {}

    @staticmethod
    def check_config(options: Mapping[str, Any], *, interval: float | None = None) -> Any:
        if interval is not None and interval < MIN_INTERVAL:
            raise ValueError("feeds are read at most once every 5 minutes: use 5m or more (20m is the default)")
        for i, row in enumerate(options.get("feeds") or []):
            url = str(row.get("url") or "").strip() if isinstance(row, Mapping) else ""
            if not url:
                continue
            try:
                private = looks_private(check_url(url))
            except ValueError:
                return ["feeds", i, "url"], "not-an-http-url"
            if private:
                return ["feeds", i, "url"], "credentials-in-url: put this address in the row's secret"
        return None

    async def _get(self, ctx: Context, feed: _Feed, url: str, now: float) -> None:
        """Fetch and parse ``url`` into ``feed`` (nothing is sent while the feed's ``ttl`` runs)."""
        if feed.entries is not None and now < feed.next_at:
            return
        try:
            with private_url("the feed"):
                raw = await feed.fetch.get(ctx.http(), url, headers={"Accept": ACCEPT}, what="the feed server")
        except PoliteError:
            raise
        except asyncio.TimeoutError:
            raise TimeoutError("the feed server did not answer in time") from None
        except (aiohttp.ClientError, OSError) as e:     # their text can carry the address
            raise ConnectionError(f"the feed server could not be reached ({type(e).__name__})") from None
        entries, ttl = await asyncio.get_running_loop().run_in_executor(None, parse, raw)
        feed.entries, feed.next_at = entries, now + ttl

    def _specs(self, ctx: Context) -> list[tuple[str, str, str, bool]]:
        """(name, colour, address or "", the address is secret) of every feed."""
        out = []
        names: set[str] = set()
        rows = [r for r in ctx.config.get("feeds") or [] if isinstance(r, Mapping)][:MAX_FEEDS]
        for n, row in enumerate(rows, start=1):
            url = str(row.get("url") or "").strip()
            secret = not url
            if secret:
                url = (ctx.secret(f"url{n}") or "").strip()
            try:
                url = check_url(url) if url else ""
            except ValueError:
                url = ""
            host = "" if secret or not url else (urlsplit(url).hostname or "").removeprefix("www.")
            name = cut(plain(str(row.get("name") or "")), 24) or cut(host, 24) or f"Feed {n}"
            if name.casefold() in names:
                name = f"{cut(name, 21)} {n}"
            names.add(name.casefold())
            colour = str(row.get("colour") or "auto")
            out.append((name, colour if colour in M.COLOURS else M.ORDER[(n - 1) % len(M.ORDER)], url, secret))
        return out

    async def _read(self, ctx: Context, n: int, url: str, now: float, strict: bool) -> _Feed:
        mark = hashlib.sha256(url.encode()).hexdigest()
        feed = None if strict else self._feeds.get((ctx.id, n))
        if feed is None or feed.mark != mark:      # another address: never show the old one's stories
            feed = _Feed(mark, PoliteFetch(per_hour=15, max_bytes=MAX_BYTES, entries=1, clock=self._clock))
            if not strict:
                self._feeds[(ctx.id, n)] = feed
        if not url:
            raise ValueError("no address: give its url, or the secret of its row")
        await self._get(ctx, feed, url, now)
        return feed

    async def poll(self, ctx: Context) -> Snapshot:
        return await self._poll(ctx, strict=False)

    async def _poll(self, ctx: Context, *, strict: bool) -> Snapshot:
        """``strict`` (Test): any feed that cannot be read fails, naming its position; no memory is used or kept."""
        cfg = ctx.config
        now = self._now()
        specs = self._specs(ctx)
        for key in [k for k in self._feeds if k[0] == ctx.id and k[1] > len(specs)]:
            del self._feeds[key]
        results = await asyncio.gather(*(self._read(ctx, n, s[2], now, strict) for n, s in enumerate(specs, 1)),
                                       return_exceptions=True)
        errors: list[str] = []
        refused = 0             # answered 401 or 403
        read_any = False
        for n, res in enumerate(results, start=1):
            if isinstance(res, BaseException) and not isinstance(res, Exception):
                raise res
            if isinstance(res, Exception):
                known = isinstance(res, (ConnectionError, TimeoutError, ValueError))
                text = str(res) if known else type(res).__name__
                denied = isinstance(res, PoliteError) and res.status in (401, 403)
                refused += denied
                if strict:
                    raise (AuthError if denied else ValueError if isinstance(res, ValueError) else ConnectionError)(
                        f"feed {n}: {text}")
                errors.append(text)
            else:
                errors.append("")
                read_any = True
        if specs and not read_any:
            if refused == len(specs):
                raise AuthError(f"every feed server refused the address ({errors[0]})")
            raise ConnectionError(f"no feed could be read (feed 1: {errors[0]})")

        include, exclude = _matcher(cfg.get("include")), _matcher(cfg.get("exclude"))
        only = any(str(w).strip() for w in cfg.get("include") or [])
        watch = _matcher(cfg.get("watch"))
        oldest = now - int(cfg.get("max_age_hours") or 48) * 3600
        per_feed = int(cfg.get("per_feed") or 12)
        titles: set[str] = set()
        links: set[str] = set()
        stories: list[dict[str, Any]] = []
        feeds: list[dict[str, Any]] = []
        for i, (name, colour, url, secret) in enumerate(specs):
            feed = self._feeds.get((ctx.id, i + 1)) if not strict else results[i]
            entries = (feed.entries or []) if isinstance(feed, _Feed) else []
            seen: dict[str, float] = {}
            mine: list[dict[str, Any]] = []
            own: set[tuple[str, str]] = set()       # within one feed only the same title and link is a repeat
            for e in entries:
                at = e["at"]
                if at is None or at > now or e["id"] in feed.seen:
                    first = seen[e["id"]] = feed.seen.get(e["id"], now)
                    at = first if at is None else min(at, first)
                if at < oldest:
                    continue
                text = f"{e['title']} {e['summary']}"
                if (only and not include(text)) or exclude(text):
                    continue
                link = clean_link(e["link"], url if secret else "")
                title_key, link_key = _same(e["title"], link)
                if (title_key and title_key in titles) or (link_key and link_key in links) \
                        or (title_key, link_key) in own:
                    continue
                own.add((title_key, link_key))
                key = hashlib.sha256(f"{i}|{e['id']}|{e['title']}".encode("utf-8", "replace")).hexdigest()[:12]
                mine.append({"key": key, "feed": i, "title": e["title"], "summary": e["summary"], "link": link,
                             "at": at})
            if isinstance(feed, _Feed):
                feed.seen = seen
            mine.sort(key=lambda s: -s["at"])
            feeds.append({"name": name, "colour": colour, "ok": not errors[i], "error": cut(errors[i], 120),
                          "marks": [s["at"] for s in mine if now - s["at"] <= M.WINDOW][:MAX_MARKS]})
            for s in mine[:per_feed]:       # only what is shown hides the copy of a later feed
                title_key, link_key = _same(s["title"], s["link"])
                titles.add(title_key)
                links.add(link_key)
                stories.append(s)
        stories.sort(key=lambda s: -s["at"])
        stories = stories[:MAX_STORIES]

        items = []
        severity = Severity.WARN if cfg.get("watch_severity") == "warn" else Severity.INFO
        stays = int(cfg.get("watch_hours") or 6) * 3600
        for s in stories:
            if now - s["at"] <= stays and watch(f"{s['title']} {s['summary']}"):
                items.append(Item(f"watch/{s['key']}", s["title"][:120], severity, feeds[s["feed"]]["name"],
                                  since=s["at"], labels={"kind": "headline"}))
        facts: dict[str, Any] = {"feeds": feeds, "stories": stories, "total": len(stories), "read": now,
                                 "tz": str(cfg.get("timezone") or ""),
                                 "time_format": str(cfg.get("time_format") or "inherit")}
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        if not ctx.config.get("feeds"):
            return "no feeds yet: add one"
        snap = await self._poll(ctx, strict=True)
        return f"connected; {len(snap.facts['feeds'])} feed(s), {snap.facts['total']} story(ies)"
