"""Shared part of the chat feed plugins (``slack``, ``mattermost``, ``matrix``, ``discord``, ``irc``; issue #136): the options, the privacy
rules, the message model, items/facts and the ``feed`` and ``channels`` widgets.

Read-only: a subclass only fetches (HTTP ``GET``) and returns messages; nothing is ever posted. Message text is
untrusted (printable characters only, cut); it lives in memory only and reaches no metric, MQTT topic or log.

Live updates (``live_events``): the service's push connection is only a wake-up call. It names the channel that
changed; the messages themselves are fetched with the same ``GET`` requests as when polling, so privacy and parsing
are the same, and when the connection is down the source simply polls every ``interval``.
"""

from __future__ import annotations

import asyncio
import json
import re
import textwrap
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator, Mapping

import aiohttp

from ttywall.plugin_api import (AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot,
                                SourceView, TermProfile)
from ttywall.plugins._common import (C_DIM, C_GREY, C_WHITE, SEV_FG, Cell, draw_table, fmt_age, notice,
                                     parse_options)
from ttywall.plugins._tickets import clean, parse_duration

MAX_CHANNELS = 10
TEXT_MAX = 400
AUTHOR_MAX = 24
CHANNEL_ID = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
SHOW = ("text", "counts")
NAMES = ("full", "initials", "hidden")
SEV_CHOICES = ["info", "warn", "crit"]
LINE_OPTIONS: dict[str, Any] = {"title": str, "show": SHOW}


@dataclass(frozen=True)
class ChannelLine:
    id: str
    title: str = ""
    show: str = ""  # "" = the instance's setting; a channel may be stricter, never looser


@dataclass(frozen=True)
class Msg:
    id: str
    ts: float
    author: str  # already under the names setting
    text: str    # cleaned
    hay: str = ""  # lower case, what the mention words are matched against (memory only); "" = text


def parse_channels(lines: Any, id_pattern: re.Pattern[str] = CHANNEL_ID) -> list[ChannelLine]:
    """``ID | title=general show=counts`` per line (the options part is optional)."""
    out: list[ChannelLine] = []
    for n, line in enumerate(lines or [], 1):
        where = f"channels line {n}"
        cid, _, opts = str(line).partition("|")
        cid = cid.strip()
        if not id_pattern.fullmatch(cid):
            raise ValueError(f"{where}: expected a channel id (see the plugin's documentation), then optional options")
        if any(c.id == cid for c in out):
            raise ValueError(f"{where}: channel listed twice")
        o = parse_options(opts, LINE_OPTIONS, where)
        out.append(ChannelLine(cid, clean(o.get("title") or "", 30), o.get("show") or ""))
    if len(out) > MAX_CHANNELS:
        raise ValueError(f"channels: at most {MAX_CHANNELS} per source")
    return out


def person(name: str, mode: str) -> str:
    """A person's name under the privacy mode (``hidden``: none)."""
    name = clean(name, AUTHOR_MAX)
    if mode == "hidden" or not name:
        return ""
    if mode == "initials":
        return "".join(w[0].upper() + "." for w in re.split(r"[\W_]+", name)[:3] if w)
    return name


def attachment_text(atts: Any) -> str:
    """The first attachment's text for a message with no text of its own (alert bots post only attachments):
    ``fallback``, else ``title`` and ``text``."""
    if not isinstance(atts, list):
        return ""
    for a in atts[:5]:
        if isinstance(a, dict):
            t = a.get("fallback") or " ".join(str(a.get(k) or "") for k in ("pretext", "title", "text")).strip()
            if t:
                return str(t)
    return ""


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:24] or "channel"


def live_schema(order: int, default: bool, description: str) -> dict[str, Any]:
    return {"type": "boolean", "default": default, "title": "Live updates", "description": description,
            "x-ttywall": {"order": order}}


def socket_url(url: Any, base: str, host_suffix: str = "") -> str:
    """A push URL the service handed out: ``wss`` only (``ws`` when the configured API URL itself is plain HTTP, such
    as a local proxy), and on ``host_suffix`` when one is given."""
    u = str(url or "")
    m = re.fullmatch(r"(wss?)://([^/?#\s@]+)([/?]\S*)?", u)
    if not m or (m.group(1) == "ws" and not base.startswith("http://")):
        raise ConnectionError("the service gave no usable push address")
    if host_suffix and not m.group(2).split(":")[0].endswith(host_suffix):
        raise ConnectionError("the service gave a push address on another host")
    return u


async def socket_json(ws: Any) -> AsyncIterator[dict[str, Any]]:
    """The JSON objects a websocket delivers, until it closes."""
    async for m in ws:
        if m.type != aiohttp.WSMsgType.TEXT:
            break
        try:
            d = json.loads(m.data)
        except ValueError:
            continue
        if isinstance(d, dict):
            yield d


def common_schema(first_order: int = 2, id_regex: str = r"[A-Za-z0-9_-]{1,40}",
                  id_name: str = "channel id") -> dict[str, Any]:
    """``id_regex``: what a service's channel id looks like (no anchors); ``id_name``: what the form calls it."""
    o = first_order
    return {
        "channels": {"type": "array", "minItems": 1, "maxItems": MAX_CHANNELS,
                     "items": {"type": "string", "pattern": rf"^\s*{id_regex}\s*(\|.*)?$"},
                     "title": "Channels",
                     "description": "Only these are read (nothing else, no direct messages). One per line: "
                                    f"{id_name}, optionally | title=name show=text/counts (counts: no message text is kept)",
                     "x-ttywall": {"order": o}},
        "show": {"enum": list(SHOW), "default": "text", "title": "What to show",
                 "description": "text: messages on the wall (anyone in the room can read them); counts: only "
                                "numbers per channel, message text is dropped at once",
                 "x-ttywall": {"order": o + 1}},
        "names": {"enum": list(NAMES), "default": "full", "title": "People's names",
                  "description": "How authors appear: full, initials or not at all", "x-ttywall": {"order": o + 2}},
        "limit": {"type": "integer", "minimum": 1, "maximum": 15, "default": 10, "title": "Messages per channel",
                  "description": "The newest messages kept per channel (memory only)",
                  "x-ttywall": {"order": o + 3}},
        "max_age": {"type": "string", "pattern": r"^\s*\d+(\.\d+)?\s*[smhd]?\s*$", "default": "6h",
                    "title": "Forget messages older than", "description": "e.g. 30m, 6h, 1d",
                    "x-ttywall": {"order": o + 4}},
        "mentions": {"type": "array", "items": {"type": "string", "minLength": 1, "maxLength": 60}, "maxItems": 20,
                     "title": "Words that raise a problem",
                     "description": "A message containing one of these (case-insensitive), such as @here or a name, "
                                    "becomes a problem item so it can flash the wall; empty: never",
                     "x-ttywall": {"order": o + 5}},
        "mention_severity": {"enum": SEV_CHOICES, "default": "info", "title": "Severity of a match",
                             "x-ttywall": {"order": o + 6, "advanced": True}},
        "mention_for": {"type": "string", "pattern": r"^\s*\d+(\.\d+)?\s*[smhd]?\s*$", "default": "1h",
                        "title": "A match counts for",
                        "description": "A matching message older than this is an ordinary message again",
                        "x-ttywall": {"order": o + 7, "advanced": True}},
    }


class ChatPlugin(Plugin):
    """Subclasses set the metadata and implement ``channel_info`` and ``history`` (GET requests only)."""

    api = 1
    category = "chat"
    default_interval = 60.0
    channel_id = CHANNEL_ID  # what a configured channel id must look like
    live_backoff = (5.0, 300.0)  # first and longest pause before the push connection is opened again
    live_gap = 3.0  # events are collected this long before the changed channels are fetched

    def __init__(self) -> None:
        self.now = time.time
        self._last: dict[str, list[Msg]] = {}  # per channel, the last answer (memory only)
        self._turn = 0
        self._opened: float | None = None  # when the push connection was last opened (kept over a restart of ``run``)

    # ---- what a service adapter provides ---------------------------------------------------------------------

    async def channel_title(self, ctx: Context, cid: str) -> str:
        """The channel's name; raises ``ValueError`` for a direct message or group."""
        raise NotImplementedError

    async def history(self, ctx: Context, cid: str, limit: int, oldest: float, names: str) -> list[Msg]:
        raise NotImplementedError

    def live_enabled(self, ctx: Context) -> bool:
        return False

    def live_events(self, ctx: Context) -> AsyncIterator[str | None]:
        """An async generator over one push connection: the id of each channel that changed, ``None`` once the
        connection is up (anything may have changed before). It returns or raises when the connection is gone."""
        raise NotImplementedError

    # ---- running ----------------------------------------------------------------------------------------------

    async def run(self, ctx: Context) -> None:
        if not self.live_enabled(ctx):
            await super().run(ctx)
            return
        wake = asyncio.Event()
        changed: set[str | None] = set()

        def note(cid: str | None) -> None:
            if cid is None or cid in {c.id for c in parse_channels(ctx.config.get("channels"), self.channel_id)}:
                changed.add(cid)
                wake.set()

        loop = asyncio.get_running_loop()
        listener = asyncio.create_task(self._listen(ctx, note))
        try:
            due = loop.time()
            while True:
                if loop.time() < due:
                    try:
                        await asyncio.wait_for(wake.wait(), due - loop.time())
                        await asyncio.sleep(self.live_gap)
                    except TimeoutError:
                        pass
                only = None if None in changed or loop.time() >= due else {c for c in changed if c is not None}
                if loop.time() >= due:
                    due = loop.time() + ctx.interval
                changed.clear()
                wake.clear()
                try:
                    ctx.publish(await self.poll(ctx, only))
                except ConnectionError:
                    if only is None:
                        raise  # a full poll failed: the source is down
        finally:
            listener.cancel()
            await asyncio.gather(listener, return_exceptions=True)

    async def _listen(self, ctx: Context, note: Any) -> None:
        """Keep the push connection open. Never fails the source: without it the source polls."""
        first, longest = self.live_backoff
        pause = first
        loop = asyncio.get_running_loop()
        while True:
            if self._opened is not None:  # a source that keeps failing must not open connections in a row
                await asyncio.sleep(max(0.0, self._opened + first - loop.time()))
            started = self._opened = loop.time()
            try:
                async for cid in self.live_events(ctx):
                    note(cid)
            except AuthError:
                ctx.logger.warning("live updates refused (check the credentials and permissions); polling only")
                return
            except Exception as e:  # noqa: BLE001 the class name only: the text may hold a URL with a ticket
                ctx.logger.warning("live updates interrupted (%s); polling meanwhile", type(e).__name__)
            if loop.time() - started >= 60:
                pause = first
            await asyncio.sleep(pause)
            pause = min(pause * 2, longest)

    # ---- configuration ----------------------------------------------------------------------------------------

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        try:
            parse_channels(options.get("channels"), cls.channel_id)
        except ValueError as e:
            return ["channels"], str(e)
        for f in ("max_age", "mention_for"):
            v = str(options.get(f) or "").strip()
            if v:
                try:
                    parse_duration(v, f)
                except ValueError as e:
                    return [f], str(e)
        return None

    # ---- the poll -----------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context, only: set[str] | None = None) -> Snapshot:
        """``only``: the channels to fetch again (live updates); the others keep their last answer."""
        cfg = ctx.config
        lines = parse_channels(cfg.get("channels"), self.channel_id)
        if not lines:
            raise ValueError("no channels configured")
        mode = cfg.get("show") or "text"
        names = cfg.get("names") or "full"
        limit = int(cfg.get("limit") or 10)
        max_age = parse_duration(cfg.get("max_age") or "6h")
        mention_for = parse_duration(cfg.get("mention_for") or "1h")
        words = [str(w).lower() for w in (cfg.get("mentions") or []) if str(w).strip()]
        sev = Severity.parse(cfg.get("mention_severity") or "info")
        now = self.now()
        items: list[Item] = []
        facts: dict[str, Any] = {}
        total = mention_total = 0
        used: set[str] = set()
        # every channel is checked to be a channel (never a direct message), even when a title is given
        titles = {line.id: await self.channel_title(ctx, line.id) for line in lines}
        shows = {line.id: "counts" if "counts" in (mode, line.show) else "text" for line in lines}
        # the history requests start at another channel on every poll, so a service that rate-limits the method
        # (Slack outside the Marketplace) still refreshes every channel in turn; a rate-limited channel keeps its
        # last answer, and only when no channel answers does the poll fail
        start = self._turn % len(lines)
        self._turn += 1
        fetched: dict[str, list[Msg]] = {}
        error: ConnectionError | None = None
        for line in lines[start:] + lines[:start]:
            if only is not None and line.id not in only and line.id in self._last:
                continue
            try:
                # counts mode: authors are never looked up (the text is dropped below anyway)
                fetched[line.id] = await self.history(ctx, line.id, limit, now - max_age,
                                                      "hidden" if shows[line.id] == "counts" else names)
            except ConnectionError as e:
                error = error or e
        if error is not None and not fetched:
            raise error
        for line in lines:
            if line.id in fetched:  # counts mode: the kept copy holds no text, only the matched word
                self._last[line.id] = fetched[line.id] if shows[line.id] == "text" else [
                    Msg(m.id, m.ts, "", next((w for w in words if w in _hay(m)), ""))
                    for m in fetched[line.id]]
        for k in set(self._last) - set(titles):
            del self._last[k]
        for line in lines:
            title = line.title or titles[line.id]
            show = shows[line.id]
            msgs = fetched[line.id] if line.id in fetched else self._last.get(line.id, [])
            msgs = sorted((m for m in msgs if now - max_age <= m.ts <= now + 300), key=lambda m: m.ts)[-limit:]
            name = base = slug(title)
            n = 1
            while name in used:
                n += 1
                name = f"{base}_{n}"
            used.add(name)
            hits = 0
            for m in msgs:
                hit = bool(words) and any(w in _hay(m) for w in words) and now - m.ts <= mention_for
                hits += hit
                if show == "counts" and not hit:
                    continue  # the text is dropped here: counts mode keeps nothing but the numbers
                label = {"kind": "message", "channel": title, "ts": f"{m.ts:.0f}",
                         "author": "" if show == "counts" else m.author}
                if hit:
                    label["mention"] = "1"
                items.append(Item(
                    key=f"msg/{line.id}/{m.id}",
                    title=(f"mention in #{title}" if show == "counts" else f"#{title} {m.author}".strip())[:80],
                    severity=sev if hit else Severity.OK,
                    detail="" if show == "counts" else m.text, labels=label))
            last = max((m.ts for m in msgs), default=0.0)
            items.append(Item(key=f"channel/{line.id}", title=f"#{title}", severity=Severity.OK,
                              labels={"kind": "channel", "channel": title, "count": str(len(msgs)),
                                      "mentions": str(hits), "last": f"{last:.0f}" if last else ""}))
            facts[f"{name}_messages"] = len(msgs)
            facts[f"{name}_mentions"] = hits
            total += len(msgs)
            mention_total += hits
        facts["messages"] = total
        facts["mentions"] = mention_total
        facts["strip"] = f"{total} msg" if not mention_total else f"{mention_total} @"
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        n = sum(1 for i in snap.items if i.labels.get("kind") == "channel")
        return f"connected; {n} channel(s), {snap.facts['messages']} recent message(s)"


def _hay(m: Msg) -> str:
    return m.hay or m.text.lower()


# ---- widgets ------------------------------------------------------------------------------------------------------

def _messages(view: SourceView, channel: str) -> list[Item]:
    its = [i for i in view.items if i.labels.get("kind") == "message"
           and (not channel or i.labels.get("channel") == channel)]
    return sorted(its, key=lambda i: (float(i.labels.get("ts") or 0), i.key))


class FeedWidget:
    """Newest message at the bottom, wrapped; a matching message is highlighted. Options: ``channel`` (only this
    channel's title), ``max`` (messages). Nothing is shown for channels in ``counts`` mode."""

    size_hints = SizeHints((30, 4), (80, 16), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.channel = str(o.get("channel") or "").lstrip("#")
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        its = [i for i in _messages(view, self.channel) if i.detail or i.labels.get("mention")]
        if self.max:
            its = its[-self.max:]
        if not its:
            notice(canvas, view, "no messages")
            return
        multi = len({i.labels.get("channel") for i in its}) > 1 and not self.channel
        # on a narrow box the author and channel are cut and wrapped lines start further left, so the text keeps
        # at least half the width
        who_w = min(AUTHOR_MAX, max(6, canvas.w // 4))
        chan_w = min(12, max(4, canvas.w // 6))
        rows: list[list[tuple[str, int, bool]]] = []
        for i in its:
            lb = i.labels
            hit = bool(lb.get("mention"))
            age = fmt_age(view.now - float(lb.get("ts") or view.now)).rjust(4)
            who = (lb.get("author") or "")[:who_w]
            head = age + " "
            if multi:
                head += "#" + (lb.get("channel") or "")[:chan_w] + " "
            if who:
                head += who + ": "
            text = i.detail or i.title
            indent = min(len(head), max(5, canvas.w // 3))
            first = max(8, canvas.w - len(head))
            parts = textwrap.wrap(text, first, break_long_words=True) or [""]
            if len(parts) > 1:
                parts = parts[:1] + (textwrap.wrap(" ".join(parts[1:]), max(8, canvas.w - indent),
                                                   break_long_words=True) or [""])
            fg = SEV_FG.get(i.severity, C_WHITE) if hit else C_WHITE
            rows.append([(head, C_DIM, False), (parts[0], fg, hit)])
            for p in parts[1:]:
                rows.append([(" " * indent, C_DIM, False), (p, fg, hit)])
        for y, row in enumerate(rows[-canvas.h:]):
            x = 0
            for s, fg, bold in row:
                canvas.text(x, y, s, fg, bold=bold, max_w=max(0, canvas.w - x))
                x += len(s)


CHANNEL_COLUMNS = (
    Column("CHANNEL", 8, 10, "l", 30),
    Column("MSGS", 4, 8, "r"),
    Column("@", 1, 6, "r"),
    Column("LAST", 4, 6, "r"),
)


class ChannelsWidget:
    """Recent message count and matches per channel (read state of the account is never touched)."""

    size_hints = SizeHints((24, 3), (50, 10), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.max = int((options or {}).get("max") or 0) or None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        its = sorted((i for i in view.items if i.labels.get("kind") == "channel"), key=lambda i: i.title)
        if self.max:
            its = its[: self.max]
        if not its:
            notice(canvas, view, "no channels")
            return
        rows = []
        for i in its:
            lb = i.labels
            hits = int(lb.get("mentions") or 0)
            last = float(lb["last"]) if lb.get("last") else None
            rows.append((Cell(i.title, C_WHITE), Cell(lb.get("count") or "0", C_GREY),
                         Cell(str(hits) if hits else "", SEV_FG[Severity.WARN], True),
                         Cell(fmt_age(view.now - last) if last else "-", C_DIM)))
        draw_table(canvas, CHANNEL_COLUMNS, rows)


WIDGETS = {"feed": FeedWidget, "channels": ChannelsWidget}
