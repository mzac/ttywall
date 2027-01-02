"""A fake feed server: RSS 2.0, Atom and JSON Feed documents with invented headlines, ETags, and switches for
failures. ``docs`` maps a path to ``(content type, body)``."""

from __future__ import annotations

import hashlib
import json
from email.utils import formatdate
from typing import Any
from xml.sax.saxutils import escape

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

NOW = 1_800_000_000.0


def rss(items: list[tuple], ttl: int | None = None) -> str:
    """``items``: (title, minutes ago or None, description, link)."""
    out = ['<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>Example</title>']
    if ttl is not None:
        out.append(f"<ttl>{ttl}</ttl>")
    for n, (title, age, text, link) in enumerate(items):
        date = "" if age is None else f"<pubDate>{formatdate(NOW - age * 60, usegmt=True)}</pubDate>"
        out.append(f"<item><title>{escape(title)}</title><link>{escape(link)}</link><guid>{escape(link)}#{n}</guid>"
                   f"<description>{escape(text)}</description>{date}</item>")
    return "".join(out) + "</channel></rss>"


def atom(items: list[tuple]) -> str:
    from datetime import datetime, timezone

    out = ['<feed xmlns="http://www.w3.org/2005/Atom" xmlns:media="http://search.yahoo.com/mrss/">']
    for n, (title, age, text, link) in enumerate(items):
        date = datetime.fromtimestamp(NOW - age * 60, timezone.utc).isoformat()
        out.append(f"<entry><id>urn:example:{n}</id><media:title>A picture</media:title><title>{escape(title)}</title>"
                   f'<link rel="self" href="https://example.com/self"/><link href="{escape(link)}"/>'
                   f'<summary type="html">{escape(text)}</summary><published>{date}</published></entry>')
    return "".join(out) + "</feed>"


def json_feed(items: list[tuple]) -> str:
    from datetime import datetime, timezone

    return json.dumps({"version": "https://jsonfeed.org/version/1.1", "title": "Example", "items": [
        {"id": str(n), "title": title, "url": link, "content_html": f"<p>{text}</p>",
         "date_published": datetime.fromtimestamp(NOW - age * 60, timezone.utc).isoformat()}
        for n, (title, age, text, link) in enumerate(items)]})


WORLD = [("Night trains return to the coast line", 12,
          "<p>The first <b>sleeper</b> leaves on Friday.</p><script>alert(1)</script>",
          "https://example.com/night-trains?utm_source=rss&id=7"),
         ("Fishing villages agree on a winter harbour", 65, "", "https://example.com/harbour")]
CITY = [("Library stays open until midnight", 26, "Reading rooms and café.", "https://example.net/library"),
        ("Night trains return to the coast line", 30, "Another desk, the same story.",
         "https://example.net/night-trains")]
SCIENCE = [("Deep-sea camera films a squid", 190, "Four minutes around the lamp.", "https://example.org/squid")]


class FakeFeeds(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.docs: dict[str, tuple[str, str]] = {
            "/world.xml": ("application/rss+xml", rss(WORLD)),
            "/city.atom": ("application/atom+xml", atom(CITY)),
            "/science.json": ("application/feed+json", json_feed(SCIENCE)),
        }
        self.status: dict[str, int] = {}
        self.headers: dict[str, dict[str, str]] = {}
        self.seen_headers: list[dict[str, str]] = []

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        self.seen_headers.append(dict(request.headers))
        if path in self.status:
            return web.Response(status=self.status[path], headers=self.headers.get(path, {}))
        if path not in self.docs:
            return web.Response(status=404)
        ctype, body = self.docs[path]
        etag = '"' + hashlib.sha256(body.encode()).hexdigest()[:16] + '"'
        if request.headers.get("If-None-Match") == etag:
            return web.Response(status=304)
        return web.Response(body=body.encode(), content_type=ctype,
                            headers={"ETag": etag, **self.headers.get(path, {})})

    def row(self, path: str, **extra: Any) -> dict[str, Any]:
        return {"url": self.url + path, **extra}
