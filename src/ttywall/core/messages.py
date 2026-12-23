"""The message board (issue #130, docs/messages.md): short notes shown on the wall.

A message has text (printable characters only, length-capped), an optional title, a severity role (``info`` |
``warn`` | ``crit``), an expiry, a target (every display, one display, or every display showing one dashboard) and an
optional flash flag. The board keeps them in memory and in the runtime state (``Store`` saves and loads it), so they
survive a restart. Nothing here draws: ``render/layout.py`` draws the banner and the ``messages`` widget,
``transport/viewers.py`` decides which messages a display gets.

Posting is the controller's business (web, API, MQTT all go through ``MessageBoard.post``); this module only checks
and stores. Every refusal is a ``MessageRefused`` with an API error code and an HTTP status.
"""
from __future__ import annotations

import re
import secrets
import time
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Callable, Mapping

SEVERITIES = ("info", "warn", "crit")
MAX_TEXT = 300            # characters of the text
MAX_TITLE = 40            # characters of the title
DEFAULT_TTL = 3600.0      # seconds a message stays when nothing is said (one hour)
MAX_TTL = 30 * 86400.0    # the longest a message may stay (30 days): a note is not a configuration
MAX_ACTIVE = 100          # messages on the board at once
RATE_COUNT = 20           # posts per origin ...
RATE_WINDOW = 60.0        # ... per this many seconds
FLASH_FOR = 300.0         # a flashing message stops flashing after this long (it stays shown)
_TARGET = re.compile(r"^(display|dashboard):(.+)$")


class MessageRefused(Exception):
    """A message that cannot be posted or deleted; ``code`` is the API error code, ``status`` its HTTP status."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def clean(s: Any, limit: int) -> str:
    """Printable text on one line: control characters and line breaks become spaces, runs of spaces collapse, the
    result is cut at ``limit`` characters (with ``~`` at the cut). Text is untrusted: only what the grid may show."""
    from ttywall.render.cells import sanitize

    t = " ".join(sanitize(str(s)).split())
    return t if len(t) <= limit else t[: max(0, limit - 1)] + "~"


@dataclass(frozen=True)
class Message:
    id: str
    text: str
    title: str
    severity: str
    created: float
    expires: float
    target: str = "all"          # "all" | "display:<id>" | "dashboard:<id>"
    flash: bool = False
    bell: bool = False           # #256: ring the display's console bell once when it arrives (displays with a bell setting)
    by: str = ""                 # who posted (web user, token, "MQTT")
    origin: str = ""             # "web" | "api" | "mqtt" | "mcp"

    def kind(self) -> tuple[str, str]:
        m = _TARGET.match(self.target)
        return (m.group(1), m.group(2)) if m else ("all", "")

    def matches(self, display: str, dashboard: str | None) -> bool:
        kind, name = self.kind()
        return kind == "all" or (kind == "display" and name == display) or (kind == "dashboard" and name == dashboard)

    def flashing(self, now: float) -> bool:
        return self.flash and now - self.created < FLASH_FOR

    def public(self) -> dict[str, Any]:
        """The API document. Posted text and title only: nothing else about the poster than its label."""
        kind, name = self.kind()
        return {"id": self.id, "text": self.text, "title": self.title, "severity": self.severity,
                "created": self.created, "expires": self.expires, "flash": self.flash, "bell": self.bell,
                "target": {"kind": kind, **({"name": name} if name else {})}, "by": self.by, "origin": self.origin}

    def to_doc(self) -> dict[str, Any]:
        return {"id": self.id, "text": self.text, "title": self.title, "severity": self.severity,
                "created": self.created, "expires": self.expires, "target": self.target, "flash": self.flash, "bell": self.bell,
                "by": self.by, "origin": self.origin}

    @classmethod
    def from_doc(cls, d: Mapping[str, Any]) -> "Message":
        sev = d.get("severity")
        return cls(id=clean(d["id"], 16), text=clean(d["text"], MAX_TEXT), title=clean(d.get("title", ""), MAX_TITLE),
                   severity=sev if sev in SEVERITIES else "info", created=float(d["created"]),
                   expires=float(d["expires"]), target=clean(d.get("target", "all"), 120) or "all",
                   flash=bool(d.get("flash", False)), bell=bool(d.get("bell", False)), by=clean(d.get("by", ""), 80), origin=clean(d.get("origin", ""), 16))


def parse_target(raw: Any) -> str:
    """``"all"``, ``"display:<id>"``, ``"dashboard:<id>"``, or a mapping ``{"display": id}`` / ``{"dashboard": id}`` /
    ``{"kind": ..., "name": ...}``; the canonical string. Raises ``MessageRefused``."""
    if raw is None or raw == "" or raw == "all":
        return "all"
    if isinstance(raw, Mapping):
        if raw.get("kind") == "all" and len(raw) == 1:
            return "all"
        if "kind" in raw:
            raw = {raw.get("kind"): raw.get("name")}
        if len(raw) == 1:
            (k, v), = raw.items()
            if k in ("display", "dashboard") and isinstance(v, str) and v.strip():
                return f"{k}:{v.strip()[:100]}"
    elif isinstance(raw, str):
        m = _TARGET.match(raw.strip())
        if m and m.group(2).strip():
            return f"{m.group(1)}:{m.group(2).strip()[:100]}"
    raise MessageRefused("invalid", 'target: "all", {"display": "<id>"} or {"dashboard": "<id>"}')


def check_target(config: Any, target: str) -> None:
    """The display or dashboard a target names must exist (a typo must not be a message nobody sees)."""
    m = _TARGET.match(target)
    if m is None:
        return
    kind, name = m.groups()
    known = config.displays if kind == "display" else config.dashboards
    if name not in known:
        raise MessageRefused("invalid", f"target: unknown {kind} {name!r}")


def _until(value: Any, tz: str, now: float) -> float:
    if isinstance(value, bool):
        raise MessageRefused("invalid", "until: a time")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            raise MessageRefused("invalid", "until: an ISO 8601 time such as 2030-01-01T22:00:00") from None
        if dt.tzinfo is None:
            from zoneinfo import ZoneInfo

            try:
                dt = dt.replace(tzinfo=ZoneInfo(tz))
            except Exception:  # noqa: BLE001
                from datetime import timezone

                dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    raise MessageRefused("invalid", "until: a time")


@dataclass
class MessageBoard:
    """The messages, newest last in memory (every listing is newest first). ``on_change`` runs after every change
    (the store saves and wakes the render loop)."""

    clock: Callable[[], float] = time.time
    timezone: str = "UTC"
    on_change: Callable[[], None] | None = None
    _items: dict[str, Message] = field(default_factory=dict)
    _posts: dict[str, deque] = field(default_factory=dict)

    # ---- reading ---------------------------------------------------------------------------------------------------
    def active(self, now: float | None = None) -> list[Message]:
        """The messages not yet expired, newest first."""
        now = self.clock() if now is None else now
        live = [m for m in reversed(list(self._items.values())) if m.expires > now]   # later posts first on a tie
        return sorted(live, key=lambda m: m.created, reverse=True)

    def get(self, mid: str) -> Message | None:
        m = self._items.get(mid)
        return m if m is not None and m.expires > self.clock() else None

    def next_expiry(self) -> float | None:
        return min((m.expires for m in self._items.values()), default=None)

    def prune(self) -> bool:
        """Drop the expired ones; True when something went."""
        now = self.clock()
        gone = [k for k, m in self._items.items() if m.expires <= now]
        for k in gone:
            del self._items[k]
        if gone and self.on_change:
            self.on_change()
        return bool(gone)

    # ---- changing --------------------------------------------------------------------------------------------------
    def _rate(self, origin: str, now: float) -> None:
        q = self._posts.setdefault(origin, deque())
        while q and now - q[0] > RATE_WINDOW:
            q.popleft()
        if len(q) >= RATE_COUNT:
            raise MessageRefused("rate_limited", f"at most {RATE_COUNT} messages a minute from one origin; try again "
                                                 f"in {int(RATE_WINDOW - (now - q[0])) + 1} s", 429)
        q.append(now)
        if len(self._posts) > 200:  # a flood of different origins must not grow the table without limit
            for k in [k for k, d in self._posts.items() if not d or now - d[-1] > RATE_WINDOW]:
                self._posts.pop(k, None)

    def post(self, text: Any, *, title: Any = "", severity: Any = "info", ttl: Any = None, until: Any = None,
             target: Any = None, flash: Any = None, bell: Any = None, by: str = "", origin: str = "api", config: Any = None) -> Message:
        """Check and store one message. ``flash``: None = by severity (``crit`` flashes), else the flag."""
        now = self.clock()
        if not isinstance(text, str) or not clean(text, MAX_TEXT):
            raise MessageRefused("invalid", "text: some text to show")
        sev = "info" if severity is None else severity
        if sev not in SEVERITIES:
            raise MessageRefused("invalid", "severity: info, warn or crit")
        if title is not None and not isinstance(title, str):
            raise MessageRefused("invalid", "title: text")
        if flash is not None and not isinstance(flash, bool):
            raise MessageRefused("invalid", "flash: true or false")
        if bell is not None and not isinstance(bell, bool):
            raise MessageRefused("invalid", "bell: true or false")
        if ttl is not None and until is not None:
            raise MessageRefused("invalid", "give ttl or until, not both")
        if until is not None:
            expires = _until(until, self.timezone, now)
        elif ttl is None:
            expires = now + DEFAULT_TTL
        elif isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or ttl != ttl or ttl <= 0:
            raise MessageRefused("invalid", f"ttl: seconds, more than 0 and at most {int(MAX_TTL)}")
        else:
            expires = now + float(ttl)
        if not now < expires <= now + MAX_TTL:
            raise MessageRefused("invalid", f"the message must end in the future and within {int(MAX_TTL // 86400)} days")
        tgt = parse_target(target)
        if config is not None:
            check_target(config, tgt)
        self.prune()
        if len(self._items) >= MAX_ACTIVE:
            raise MessageRefused("board_full", f"{MAX_ACTIVE} messages are shown already: delete some first", 409)
        self._rate(f"{origin}:{by}", now)
        mid = secrets.token_hex(4)
        while mid in self._items:
            mid = secrets.token_hex(4)
        m = Message(id=mid, text=clean(text, MAX_TEXT), title=clean(title or "", MAX_TITLE), severity=sev, created=now,
                    expires=expires, target=tgt, flash=(sev == "crit") if flash is None else flash,
                    bell=bool(bell),
                    by=clean(by, 80), origin=origin)
        self._items[mid] = m
        if self.on_change:
            self.on_change()
        return m

    def delete(self, mid: str) -> Message | None:
        m = self._items.pop(mid, None)
        if m is not None and self.on_change:
            self.on_change()
        return m

    def clear(self, target: str | None = None) -> int:
        """Delete every message (or every one with exactly this canonical target); the count."""
        gone = [k for k, m in self._items.items() if target is None or m.target == target]
        for k in gone:
            del self._items[k]
        if gone and self.on_change:
            self.on_change()
        return len(gone)

    def retarget(self, old: str, new: str) -> None:
        """Messages addressed to ``old`` (``dashboard:<id>``) now go to ``new`` (a renamed dashboard)."""
        hit = [k for k, m in self._items.items() if m.target == old]
        for k in hit:
            self._items[k] = replace(self._items[k], target=new)
        if hit and self.on_change:
            self.on_change()

    # ---- persistence -----------------------------------------------------------------------------------------------
    def to_doc(self) -> list[dict[str, Any]]:
        return [m.to_doc() for m in sorted(self._items.values(), key=lambda m: m.created) if m.expires > self.clock()]

    def load(self, docs: Any) -> None:
        """Replace the board with ``docs`` (the saved list). A broken entry is skipped, never fatal."""
        self._items = {}
        now = self.clock()
        for d in docs if isinstance(docs, list) else ():
            try:
                m = Message.from_doc(d)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
            if m.expires > now and m.text:
                self._items[m.id] = m


def banner_for(messages: list[Message], now: float, *, flash_ok: bool) -> tuple:
    """The banner of a display, as the hashable tuple ``HeaderInfo.banner`` carries: ``(severity, title, text, flash,
    more)`` of the message to show (the most severe, then the newest), ``more`` = how many others wait; ``()`` when
    there is none. ``flash_ok``: the display and the flash policy allow flashing now."""
    if not messages:
        return ()
    rank = {"crit": 2, "warn": 1, "info": 0}
    top = max(messages, key=lambda m: (rank[m.severity], m.created))
    return (top.severity, top.title, top.text, bool(flash_ok and top.flashing(now)), len(messages) - 1, top.id)
