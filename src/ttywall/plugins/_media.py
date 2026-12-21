"""Shared parts of the media server sources (``jellyfin``, ``plex``): the session model, schema bits, the widget.

A session is one client that is playing or paused right now. Sessions are items with severity ``ok`` (nothing to
act on); the only problem a media source raises itself is "too many transcodes" (option ``transcode_warn``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ttywall.plugin_api import (Canvas, Item, Severity, SizeHints, SourceView, TermProfile)

MAX_SESSIONS = 50
GREY, GREEN, YELLOW, WHITE, CYAN = 7, 2, 3, 15, 6


@dataclass(frozen=True)
class Session:
    sid: str
    user: str
    title: str
    device: str
    paused: bool
    transcoding: bool
    client: str = ""  # the app (e.g. "Jellyfin Web"): shown instead of the device name when user names are hidden


def common_properties(example_url: str) -> dict[str, Any]:
    return {
        "url": {"type": "string", "format": "uri", "title": "Server URL",
                "description": f"Base URL including any base path, e.g. {example_url}",
                "x-ttywall": {"order": 1}},
        "show_users": {"type": "boolean", "default": True, "title": "Show user names",
                       "description": "Off: no user names, and the app instead of the device name (device names often carry one)",
                       "x-ttywall": {"order": 2, "advanced": True}},
        "show_titles": {"type": "boolean", "default": True, "title": "Show titles",
                        "description": "Off: sessions are listed without what is playing",
                        "x-ttywall": {"order": 3, "advanced": True}},
        "transcode_warn": {"type": "integer", "minimum": 1, "title": "Warn at transcodes",
                           "description": "Warn when at least this many streams are transcoded at once (empty: never)",
                           "x-ttywall": {"order": 4, "advanced": True}},
    }


def clean(value: Any, limit: int = 60) -> str:
    return " ".join(str(value if value is not None else "").split())[:limit]


def build(sessions: list[Session], config: Mapping[str, Any], app: str) -> tuple[tuple[Item, ...], dict[str, Any]]:
    show_users, show_titles = config.get("show_users", True), config.get("show_titles", True)
    sessions = sessions[:MAX_SESSIONS]
    items = []
    for s in sessions:
        parts = []
        if show_users and s.user:
            parts.append(s.user)
        if show_titles and s.title:
            parts.append(s.title)
        # device names often carry a person's name ("user-a's phone"): with show_users off only the app is shown
        device = (s.device or s.client) if show_users else s.client
        items.append(Item(key=f"session/{s.sid}", title=device or "client", severity=Severity.OK,
                          detail=" - ".join(parts),
                          labels={"kind": "session", "app": app, "state": "paused" if s.paused else "playing",
                                  "transcode": "yes" if s.transcoding else "no"}))
    transcodes = sum(1 for s in sessions if s.transcoding)
    warn = config.get("transcode_warn")
    if warn and transcodes >= int(warn):
        items.append(Item(key="load/transcodes", title="Transcoding", severity=Severity.WARN,
                          detail=f"{transcodes} streams transcoded", labels={"kind": "load", "app": app}))
    facts = {"streams": len(sessions), "playing": sum(1 for s in sessions if not s.paused),
             "transcodes": transcodes,
             "users": len({s.user for s in sessions if s.user}),
             "strip": f"{len(sessions)} streams" if sessions else "idle"}
    return tuple(items), facts


class SessionsWidget:
    """One row per session: state, client, user and title. Option: ``max`` (rows)."""

    size_hints = SizeHints((32, 6), (70, 12))
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "title": "Most rows shown"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.max = int((options or {}).get("max") or 0) or None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if canvas.w <= 0 or canvas.h <= 0:
            return
        if "streams" not in view.facts:
            canvas.text(0, 0, "no data", GREY)
            return
        rows = [i for i in view.items if i.labels.get("kind") == "session"][: self.max]
        if not rows:
            canvas.text_ellipsis(0, 0, "idle, nothing is playing", canvas.w, GREEN)
            return
        tw = max(0, min(16, max(len(i.title) for i in rows), canvas.w - 8))
        more = len(rows) - canvas.h
        if more > 0:  # the last line says how many did not fit
            rows = rows[: canvas.h - 1]
            canvas.text_ellipsis(0, canvas.h - 1, f"+{more + 1} more", canvas.w, GREY)
        for y, it in enumerate(rows):
            paused = it.labels.get("state") == "paused"
            word = "PAUSE" if paused else ("TRANS" if it.labels.get("transcode") == "yes" else "PLAY")
            canvas.text(0, y, word.ljust(5), YELLOW if paused else (CYAN if word == "TRANS" else GREEN))
            canvas.text_ellipsis(6, y, it.title, tw, WHITE)
            x = 6 + tw + 2
            if it.detail and canvas.w - x > 6:
                canvas.text_ellipsis(x, y, it.detail, canvas.w - x, GREY)
