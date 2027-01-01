"""The word wall (#828): the cards of a list, which of them are on today, the one on now, and what a font can show.
Pure Python, no I/O: used by the source, its widget and the page."""
from __future__ import annotations

import hashlib
import math
import unicodedata
from dataclasses import dataclass
from datetime import date
from typing import Any, Mapping, Sequence

from ttywall.render.cells import PLACEHOLDER, cell_char
from ttywall.render.fontpreview import load_psf

COLUMNS = ("Word", "Reading", "Meaning", "Example", "Translation", "Note")
ORDERS = ("spaced", "sequence", "random")
CONSOLE_FONT = "Uni2-Terminus16"        # the installer's default character set; every size of it holds the same
RECENT = 6                              # cards in the panel beside the sentence
TAGS = {"new": "new today", "back": "back from yesterday", "last": "back from last time", "again": "seen before", "": ""}


@dataclass(frozen=True)
class Card:
    word: str
    reading: str = ""
    meaning: str = ""
    example: str = ""
    translation: str = ""
    note: str = ""

    @property
    def key(self) -> str:
        return hashlib.sha256(f"{self.word}\0{self.meaning}".encode()).hexdigest()[:12]

    def public(self) -> dict[str, str]:
        reading, sound = split_reading(self.reading)
        return {"word": self.word, "reading": reading, "sound": sound, "meaning": self.meaning,
                "example": self.example, "translation": self.translation, "note": self.note}


def split_reading(s: str) -> tuple[str, str]:
    """``thálassa /ˈθalasa/`` -> the reading and the sound written between slashes."""
    head, _, tail = s.partition("/")
    if tail.endswith("/") and len(tail) > 1:
        return head.strip(), f"/{tail}"
    return s, ""


def cards_of(rows: Sequence[Sequence[str]]) -> list[Card]:
    """The rows of the list as cards, in its order; a row without a word and a card that is there twice are left out."""
    out: dict[str, Card] = {}
    for r in rows:
        cells = [unicodedata.normalize("NFC", str(c)).strip() for c in list(r)[:len(COLUMNS)]]
        cells += [""] * (len(COLUMNS) - len(cells))
        if cells[0]:
            c = Card(*cells)
            out.setdefault(c.key, c)
    return list(out.values())


# ---- today's set ----------------------------------------------------------------------------------------------------

def _day(v: Any) -> str:
    return v if isinstance(v, str) else ""


def _keys(v: Any, present: set[str]) -> list[str]:
    return list(dict.fromkeys(k for k in v if isinstance(k, str) and k in present)) if isinstance(v, list) else []


def roll(memory: Mapping[str, Any], cards: Sequence[Card], today: date, new_per_day: int) -> dict[str, Any]:
    """What the wall remembers, brought up to ``today``: ``new`` (introduced today), ``back`` (the ones that were new
    the last day the wall ran, ``last``) and ``seen`` (every card introduced, the longest ago first). Only card keys;
    nothing about a person. A list that has been gone through starts again with the cards not shown the longest."""
    present = {c.key for c in cards}
    seen = _keys(memory.get("seen"), present)
    day, last = _day(memory.get("day")), _day(memory.get("last"))
    new, back = _keys(memory.get("new"), present), _keys(memory.get("back"), present)
    fresh_day = day != today.isoformat()
    if fresh_day:
        back, new, last = new, [], day if new else last
    want = max(1, int(new_per_day))
    unseen = [c.key for c in cards if c.key not in seen and c.key not in back]
    new += unseen[:max(0, want - len(new))]
    if fresh_day and len(new) < want:                # all introduced: round again
        new += [k for k in seen if k not in back and k not in new][:want - len(new)]
        seen = [k for k in seen if k not in new]
    seen += [k for k in new if k not in seen]
    return {"day": today.isoformat(), "last": last, "new": new, "back": back, "seen": seen}


def playlist(memory: Mapping[str, Any], today: date) -> list[str]:
    """The ``spaced`` order of a day: today's new cards and yesterday's twice in each round, a few older ones once."""
    new, back = list(memory.get("new") or []), list(memory.get("back") or [])
    focus = [k for i in range(max(len(new), len(back))) for k in (*new[i:i + 1], *back[i:i + 1])]
    older = [k for k in memory.get("seen") or [] if k not in focus]
    if not focus:
        return older
    n = min(len(older), max(1, len(focus) // 2))
    start = today.toordinal() * n
    picks = [older[(start + i) % len(older)] for i in range(n)]
    return [*focus, *picks, *focus]


def sequence(cards: Sequence[Card], order: str, memory: Mapping[str, Any], today: date, per_day: int) -> list[str]:
    """The keys in the order they come; for ``sequence`` turned so that today goes on where yesterday stopped."""
    keys = [c.key for c in cards]
    if order == "random":
        return sorted(keys, key=lambda k: hashlib.sha256(f"{today.isoformat()}|{k}".encode()).digest())
    if order == "sequence":
        at = today.toordinal() * per_day % len(keys) if keys else 0
        return keys[at:] + keys[:at]
    return playlist(memory, today)


def slots_per_day(change_seconds: float) -> int:
    return max(1, math.ceil(86400 / change_seconds))


def _ran_yesterday(memory: Mapping[str, Any], today: date) -> bool:
    return memory.get("last") == date.fromordinal(today.toordinal() - 1).isoformat()


def tag_of(key: str, memory: Mapping[str, Any], today: date) -> str:
    if key in (memory.get("new") or []):
        return "new"
    if key in (memory.get("back") or []):
        return "back" if _ran_yesterday(memory, today) else "last"
    return "again"


def recent(cards: Mapping[str, Card], order: str, keys: Sequence[str], slot: int, memory: Mapping[str, Any],
           today: date) -> tuple[str, list[str]]:
    """The heading and the cards of the panel beside the sentence."""
    if order == "spaced":
        back = list(memory.get("back") or [])
        if back:
            head = "Back from yesterday" if _ran_yesterday(memory, today) else "Back from last time"
            return head, _turn(back, slot)
        return "New today", _turn(list(memory.get("new") or []), slot)
    n = len(keys)
    before = [keys[(slot - i) % n] for i in range(1, min(slot, n - 1, RECENT) + 1)] if n else []
    return "Before this", [k for k in before if k in cards]


def _turn(keys: list[str], slot: int) -> list[str]:
    if len(keys) <= RECENT:
        return keys
    at = slot // RECENT * RECENT % len(keys)
    return (keys[at:] + keys[:at])[:RECENT]


def block_letters() -> Mapping[str, str]:
    """The 3x5 letters of the identify screen: 15 bits a character, capitals and digits."""
    from ttywall.render.layout import _FONT     # the layout is not needed for the rest of this model

    return _FONT


# ---- what a font can show --------------------------------------------------------------------------------------------

def needs_layout(text: str) -> bool:
    """Right-to-left scripts: nothing here orders or joins their letters."""
    return any(unicodedata.bidirectional(ch) in ("R", "AL", "AN") for ch in text)


def in_cells(text: str) -> bool:
    """Is ``text`` something to read on a text display, maybe with an accent lost? Not empty, wide or right-to-left."""
    return bool(text) and not needs_layout(text) and not any(cell_char(ch) == PLACEHOLDER != ch for ch in text)


def console_shows(text: str, profile: str) -> bool:
    """Can a text display of this profile show ``text``? The Linux console has the glyphs of one font of 512; other
    terminals have full Unicode, but a cell holds no wide character."""
    text = unicodedata.normalize("NFC", text)
    if needs_layout(text) or any(cell_char(ch) != ch for ch in text):
        return False
    if profile.startswith("linux"):
        font = load_psf(CONSOLE_FONT)
        return font is None or all(ord(ch) < 128 or ord(ch) in font.cmap for ch in text)
    return True
