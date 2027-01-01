"""What the ``nowplaying`` facts say, for the text widgets and the full-screen page (#824). Pure Python."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ttywall.core.state import SourceState
from ttywall.render.onthisdaymodel import local_now

IDLE_TEXT = "Nothing is playing"
WORDS = {"playing": "Playing", "paused": "Paused", "stopped": "Stopped", "idle": "Nothing playing",
         "off": "Player off", "unavailable": "Player not available"}


@dataclass(frozen=True)
class Track:
    title: str
    artist: str
    length: float | None = None
    at: float | None = None          # history: when it began


@dataclass(frozen=True)
class Span:
    a: float
    b: float | None                  # None: still running
    artist: str
    title: str
    paused: bool = False


@dataclass(frozen=True)
class Model:
    reason: str = ""                 # why there are no current values; "" when the source is fresh
    state: str = ""
    player: str = ""
    mode: str = "mpd"
    title: str = ""
    artist: str = ""
    album: str = ""
    year: str = ""
    duration: float | None = None
    started: float | None = None     # playing: the time at which the song was at 0:00
    position: float | None = None    # else: where it stands
    queue: tuple[Track, ...] = ()
    history: tuple[Track, ...] = ()
    spans: tuple[Span, ...] = ()
    idle_text: str = IDLE_TEXT
    seen: float = 0.0                # a stale source: when it was last read

    @property
    def on(self) -> bool:
        """A song is on the player now (playing or paused) and the source is current."""
        return not self.reason and self.state in ("playing", "paused") and bool(self.title)

    @property
    def word(self) -> str:
        return WORDS.get(self.state, "No data")

    @property
    def no_queue(self) -> str:
        """Why there is no queue. MPD's is read only while a song is on, so a stopped player may well have one."""
        if self.mode == "homeassistant":
            return "Not reported by Home Assistant"
        return "Nothing queued" if self.on else "Shown while a song is on"

    def elapsed(self, now: float) -> float | None:
        v = now - self.started if self.state == "playing" and self.started is not None else self.position
        if v is None:
            return None
        return max(0.0, v if self.duration is None else min(v, self.duration))


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e11 else None


def _str(v: Any) -> str:
    return v if isinstance(v, str) else ""


def _rows(v: Any) -> list[dict]:
    return [r for r in v if isinstance(r, dict)] if isinstance(v, (list, tuple)) else []


def model(view: Any) -> Model:
    if view is None:
        return Model(reason="source not found")
    f = view.facts
    state = view.status.state
    reason = ""
    if state is SourceState.AUTH_FAILED:
        reason = "the player refused the password"
    elif state is not SourceState.FRESH:
        reason = "the player cannot be read" if f else "waiting for the player"
    elif "state" not in f:
        reason = "not a now playing source" if f else "waiting for the player"
    duration = _num(f.get("duration"))
    return Model(
        reason=reason, state=_str(f.get("state")), player=_str(f.get("player")), mode=_str(f.get("mode")) or "mpd",
        title=_str(f.get("title")), artist=_str(f.get("artist")), album=_str(f.get("album")), year=_str(f.get("year")),
        duration=duration if duration and duration > 0 else None, started=_num(f.get("started")),
        position=_num(f.get("position")),
        queue=tuple(Track(_str(r.get("title")), _str(r.get("artist")), _num(r.get("length")))
                    for r in _rows(f.get("queue"))),
        history=tuple(Track(_str(r.get("title")), _str(r.get("artist")), at=_num(r.get("at")))
                      for r in _rows(f.get("history")) if _num(r.get("at")) is not None),
        spans=tuple(Span(_num(r.get("a")), _num(r.get("b")), _str(r.get("artist")), _str(r.get("title")),
                         bool(r.get("paused"))) for r in _rows(f.get("spans")) if _num(r.get("a")) is not None),
        idle_text=_str(f.get("idle_text")) or IDLE_TEXT,
        seen=view.status.last_ok or 0.0)


def mmss(s: float | None) -> str:
    if s is None:
        return "–"
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def clock(t: float, tz: str, hour_format: str) -> str:
    d = local_now(tz, t)
    if hour_format == "12h":
        return f"{d.hour % 12 or 12}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'}"
    return f"{d:%H:%M}"
