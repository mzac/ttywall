"""What the ``rss`` source says, read from its facts: the stories and feeds that the widgets, the pixel box, the news
page (``render/gfx/news.py``) and the keyboard share. Pure Python, no I/O."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

# feed colour -> (picture colour, console colour). Never amber or red: those mean a state (docs/design/style-guide.md)
COLOURS: dict[str, tuple[tuple[int, int, int], int]] = {
    "blue": ((82, 156, 255), 12),
    "teal": ((72, 206, 190), 6),
    "violet": ((176, 148, 255), 5),
    "pink": ((232, 132, 190), 13),
    "lime": ((168, 204, 96), 10),
    "sky": ((96, 196, 255), 14),
    "indigo": ((128, 138, 232), 4),
    "white": ((214, 220, 234), 15),
}
ORDER = tuple(COLOURS)
WINDOW = 12 * 3600          # the lane chart
ROTATE = 8                  # the lead goes round the newest stories


@dataclass(frozen=True)
class Story:
    key: str
    feed: str
    colour: str
    title: str
    summary: str
    link: str
    at: float


@dataclass(frozen=True)
class Feed:
    name: str
    colour: str
    ok: bool
    marks: tuple[float, ...]        # when its stories of the last hours came


@dataclass(frozen=True)
class News:
    stories: tuple[Story, ...]      # newest first
    feeds: tuple[Feed, ...]
    state: str = ""                 # "" = fresh, else "old data" | "failed" | "sign-in refused"
    read: float | None = None       # when the feeds were last read
    tz: str = "UTC"
    hour_format: str = "24h"


STATES = {"stale": "stale", "failed": "failed", "auth_failed": "sign-in refused"}


def colour_of(name: str) -> tuple[int, int, int]:
    return COLOURS.get(name, COLOURS["white"])[0]


def console(name: str) -> int:
    return COLOURS.get(name, COLOURS["white"])[1]


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def news(view: Any) -> News | None:
    """None: no such source, no data yet, or not an ``rss`` source."""
    if view is None or not isinstance(view.facts.get("feeds"), (list, tuple)):
        return None
    f = view.facts
    feeds = tuple(
        Feed(str(d.get("name") or "?"), str(d.get("colour") or "white"), bool(d.get("ok")),
             tuple(t for t in (_num(m) for m in d.get("marks") or ()) if t is not None))
        for d in f["feeds"] if isinstance(d, Mapping))
    stories = []
    for d in f.get("stories") or ():
        if not isinstance(d, Mapping):
            continue
        i, at = d.get("feed"), _num(d.get("at"))
        if not isinstance(i, int) or not 0 <= i < len(feeds) or at is None or not d.get("title"):
            continue
        stories.append(Story(str(d.get("key")), feeds[i].name, feeds[i].colour, str(d["title"]),
                             str(d.get("summary") or ""), str(d.get("link") or ""), at))
    return News(tuple(stories), feeds, STATES.get(view.status.state.value, ""), _num(f.get("read")),
                str(f.get("tz") or view.tz or "UTC"), "12h" if f.get("time_format") == "12h" else "24h")


def age(at: float, now: float) -> str:
    """``now``, ``12 min``, ``1 h 5``, ``3 h``, ``2 d``."""
    m = max(0, int(now - at) // 60)
    if m < 1:
        return "now"
    if m < 60:
        return f"{m} min"
    if m < 48 * 60:
        h, rest = divmod(m, 60)
        return f"{h} h {rest}" if rest else f"{h} h"
    return f"{m // 1440} d"


def ago(at: float, now: float) -> str:
    a = age(at, now)
    return "just now" if a == "now" else f"{a} ago"


def turn(n: int, now: float, seconds: float) -> int:
    """Which of ``n`` stories the automatic lead shows at ``now``."""
    n = min(n, ROTATE)
    return int(now // max(1.0, seconds)) % n if n else 0


def index_of(m: News, key: str | None) -> int | None:
    return next((i for i, s in enumerate(m.stories) if s.key == key), None) if key else None


def window(m: News, now: float) -> tuple[int, float | None]:
    """(stories of the last 12 hours, when the newest came)."""
    marks = [t for f in m.feeds for t in f.marks if now - WINDOW <= t]
    newest = max(marks, default=None)
    return len(marks), newest
