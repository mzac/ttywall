"""A board of kind ``counter`` (#818): order numbers behind a counter (preparing, ready), today's specials and the
opening hours. The rules only; the values are a board's (``core/boards.py``). Numbers only, never names: the two
number lists take nothing but digits. Pure Python."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping

KIND = "counter"
LISTS = ("preparing", "ready")
ACTIONS = ("order", "call", "collect")   # a new order, a number is ready, a number was collected
MAX_ORDERS = 30                          # of each list
MAX_NUMBER = 9999
JUST_READY_S = 120.0                     # how long the newest ready number is "just ready"
FLASH_S = 2.0                            # the panel is inverted this long when a number arrives
# what a reset keeps: a new day starts with no numbers, the shop's own words stay
KEPT_ON_RESET = ("specials", "status", "hours", "hours_note", "hours_note2")
_HOURS = re.compile(r"^\D*\d{1,2}([:.h]\d{2})?\s*([ap]\.?m\.?)?\s*(-|–|to|bis|à)\s*(\d{1,2}([:.h]\d{2})?(\s*[ap]\.?m\.?)?)\s*$",
                    re.IGNORECASE)


@dataclass(frozen=True)
class Options:
    """The options of a counter's ``boards`` entry."""

    keep: float = 0.0        # ``ready_keep_minutes`` as seconds: a ready number leaves by itself (0: it stays)
    bell: bool = False       # ring the display bell when a number becomes ready
    prefix: str = ""         # ``number_prefix``: up to two letters shown before every number ("A47")


def options(raw: Mapping[str, Any]) -> Options:
    """Raises ``ValueError``."""
    keep = raw.get("ready_keep_minutes") or 0
    if isinstance(keep, bool) or not isinstance(keep, (int, float)) or not 0 <= keep <= 1440:
        raise ValueError("ready_keep_minutes")
    prefix = str(raw.get("number_prefix") or "")
    if len(prefix) > 2 or (prefix and not prefix.isalpha()):
        raise ValueError("number_prefix")
    return Options(keep * 60.0, bool(raw.get("bell")), prefix)


def field_specs() -> list[dict[str, Any]]:
    """The fields every counter has, as entries of the ``fields`` option."""
    return [
        {"id": "preparing", "label": "Preparing", "type": "list", "columns": "Number"},
        {"id": "ready", "label": "Ready", "type": "list", "columns": "Number"},
        {"id": "specials", "label": "Specials", "type": "list", "columns": "Name, Note, Price"},
        {"id": "status", "label": "Shop", "type": "choice", "choices": "open, closed"},
        {"id": "hours", "label": "Open today", "type": "text", "max_length": 24},
        {"id": "hours_note", "label": "Hours, second line", "type": "text", "max_length": 40},
        {"id": "hours_note2", "label": "Hours, closed days", "type": "text", "max_length": 40},
    ]


def number(v: Any) -> str | None:
    """An order number as the list holds it ("47"), or None for anything that is not one."""
    if isinstance(v, bool):
        return None
    if isinstance(v, float):
        v = int(v) if v.is_integer() else None
    text = str(v).strip() if v is not None else ""
    if not (text.isascii() and text.isdigit()) or len(text) > 8:
        return None
    n = int(text)
    return str(n) if 1 <= n <= MAX_NUMBER else None


def numbers(rows: Any) -> list[str]:
    return [str(r[0]) for r in rows or [] if r]


def next_number(last: Any, on_board: list[str]) -> str:
    """The number after the last one given out, skipping those still on the board; 1 after ``MAX_NUMBER``."""
    n = int(number(last) or 0)
    if not n:
        n = max((int(x) for x in on_board), default=0)
    taken = set(on_board)
    for _ in range(MAX_NUMBER):
        n = n % MAX_NUMBER + 1
        if str(n) not in taken:
            break
    return str(n)


def closing_time(hours: str) -> str:
    """The closing time of "7:00 – 18:00" as typed, or "" when the text is not one range."""
    m = _HOURS.match(hours or "")
    return m.group(4).strip() if m else ""


def page_target(config: Any, page: str | None) -> tuple[str, str] | None:
    """``(source, board id or "")`` when ``page`` shows a counter (the full-screen scene, or a ``numbers`` box of a
    board source), else None."""
    raw = config.pages.get(page) if page else None
    if not isinstance(raw, Mapping):
        return None
    g = raw.get("graphics")
    if isinstance(g, Mapping) and g.get("scene") == KIND:
        return str(g.get("source", "")).strip(), str(g.get("board") or "").strip()
    boards = {p.id for p in config.plugins if p.type == "board"}
    for b in raw.get("boxes") or []:
        widget = str(b.get("widget", "")) if isinstance(b, Mapping) else ""
        source, _, name = widget.rpartition(".")
        if name == "numbers" and source in boards:
            return source, str((b.get("options") or {}).get("board") or "")
    return None
