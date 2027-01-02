"""wordwall plugin (#828): one word of your own vocabulary list at a time, large, with what it means
(docs/plugins/wordwall.md).

Nothing is fetched. The list is a board (``core/boards.py``, #812) of the source: pasted or uploaded as CSV on the
Boards page with a preview, kept in the runtime state. Which cards were shown is ttywall's own state (card keys only).
It raises no problems."""
from __future__ import annotations

import asyncio
import time as _time
from datetime import date, datetime, timedelta
from typing import Any, Callable, Mapping

import ttywall.core.boards as B
from ttywall.plugin_api import Canvas, Context, Plugin, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import C_GREY, C_WHITE, notice, zone
from ttywall.plugins._wordwall_fonts import picture_page
from ttywall.render import wordwallmodel as M

KIND = "wordwall"
BOARD_ID = "words"
CHANGE_DEFAULT, CHANGE_MIN, CHANGE_MAX = 300, 10, 86400
C_MEANING = 14


def board_def(source: str, tz: str, title: str = "") -> B.BoardDef:
    """The board of a ``wordwall`` source: the word list."""
    fields = (B.FieldDef("cards", "Word list", "list", columns=M.COLUMNS, verbatim=True),)
    return B.BoardDef(source, BOARD_ID, B.clean(title, 60) or "Word wall", KIND, fields, tz=tz)


class WordWallPlugin(Plugin):
    api = 1
    name = "wordwall"
    title = "Word wall (vocabulary cards)"
    category = "time"
    summary = "One word of your own list at a time, large, with its reading, meaning and an example."
    keywords = ("vocabulary", "language", "flashcards", "words", "school", "classroom", "learn")
    page_scenes = ("wordwall",)
    default_interval = 30.0
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "language": {"type": "string", "maxLength": 30, "title": "Language",
                         "description": "Shown on the card, such as Greek", "x-ttywall": {"order": 1}},
            "change_seconds": {"type": "integer", "minimum": CHANGE_MIN, "maximum": CHANGE_MAX,
                               "default": CHANGE_DEFAULT, "title": "Seconds per card", "x-ttywall": {"order": 2}},
            "order": {"enum": list(M.ORDERS), "default": "spaced", "title": "Order",
                      "description": "spaced: today's new words and yesterday's come round more often; sequence: the "
                                     "list from top to bottom; random: a new shuffle every day",
                      "x-ttywall": {"order": 3}},
            "new_per_day": {"type": "integer", "minimum": 1, "maximum": 30, "default": 6, "title": "New words a day",
                            "description": "For the spaced order", "x-ttywall": {"order": 4}},
            "meaning_after": {"type": "integer", "minimum": 0, "maximum": 3600, "default": 0,
                              "title": "Seconds before the meaning appears",
                              "description": "So that the room can guess first; 0: at once", "x-ttywall": {"order": 5}},
            "show_reading": {"type": "boolean", "default": True, "title": "Show the reading",
                             "x-ttywall": {"order": 6}},
            "show_meaning": {"type": "boolean", "default": True, "title": "Show the meaning",
                             "x-ttywall": {"order": 7}},
            "show_example": {"type": "boolean", "default": True, "title": "Show the example sentence",
                             "x-ttywall": {"order": 8}},
            "show_translation": {"type": "boolean", "default": True, "title": "Show the translation of the sentence",
                                 "x-ttywall": {"order": 9}},
            "credit": {"type": "string", "maxLength": 100, "title": "Credit",
                       "description": "Who to name for the list or its sentences, such as Sentences: Tatoeba, CC BY "
                                      "2.0 FR; shown with the cards", "x-ttywall": {"order": 10}},
            "timezone": {"type": "string", "format": "timezone", "default": "UTC", "title": "Time zone",
                         "description": "When a new day starts", "x-ttywall": {"order": 11}},
        },
    }

    def __init__(self, now: Callable[[], float] = _time.time) -> None:
        self._now = now

    def snapshot(self, eng: B.BoardEngine, d: B.BoardDef, config: Mapping[str, Any], now: float) -> Snapshot:
        """The card on now; brings the memory of what was shown up to today."""
        tz = zone(d.tz)
        today = datetime.fromtimestamp(now, tz).date()
        cards = M.cards_of(eng.value(d, d.field_def("cards")))
        facts: dict[str, Any] = {"tz": d.tz, "total": len(cards), "language": B.letters(config.get("language") or "", 30),
                                 "card": None}
        credit = B.clean(config.get("credit") or "", 100)
        if credit:
            facts.update(credit=credit, credit_required=True)
        if not cards:
            return Snapshot(items=(), facts=facts)
        order = str(config.get("order") or "spaced")
        change = max(CHANGE_MIN, int(config.get("change_seconds") or CHANGE_DEFAULT))
        memory = eng.memory(d)
        if order == "spaced":
            new = M.roll(memory, cards, today, int(config.get("new_per_day") or 6))
            if new != memory:
                eng.remember(d, new)
            memory = new
        midnight = _midnight(today, tz)
        end = _midnight(today + timedelta(days=1), tz)
        slot = max(0, int((now - midnight) // change))
        keys = M.sequence(cards, order, memory, today, M.slots_per_day(change))
        by_key = {c.key: c for c in cards}
        key = keys[slot % len(keys)]
        card = by_key[key]
        since = midnight + slot * change
        after = int(config.get("meaning_after") or 0)
        shown = {k: bool(config.get(f"show_{k}", True)) for k in ("reading", "meaning", "example", "translation")}
        public = card.public()
        if not shown["reading"]:
            public["sound"] = ""
        head, recent = M.recent(by_key, order, keys, slot, memory, today)
        revealed = now >= since + after
        facts.update(
            card={**public, "index": next(i for i, c in enumerate(cards, 1) if c.key == key),
                  "tag": M.tag_of(key, memory, today) if order == "spaced" else ""},
            show=shown, since=since, until=min(since + change, end), revealed=revealed,
            reveal_at=since + after, recent_title=head,
            recent=[{"word": by_key[k].word, "reading": M.split_reading(by_key[k].reading)[0],
                     # the card that is on may be among them: its meaning waits there too
                     "meaning": by_key[k].meaning if revealed or k != key else "· · ·"} for k in recent])
        if order == "spaced":
            facts.update(new_today=len(memory["new"]), back_count=len(memory["back"]))
        return Snapshot(items=(), facts=facts)

    async def run(self, ctx: Context) -> None:
        eng = B.engine()
        d = board_def(ctx.id, zone(str(ctx.config.get("timezone") or "UTC")).key)
        eng.configure(ctx.id, [d])
        wake = asyncio.Event()
        eng.add_waker(wake.set)
        try:
            while True:
                wake.clear()
                now = self._now()
                snap = self.snapshot(eng, d, ctx.config, now)
                ctx.publish(snap)
                f = snap.facts
                ahead = [t - now for t in (f.get("until"), f.get("reveal_at")) if t and t > now]
                try:
                    await asyncio.wait_for(wake.wait(), max(0.05, min([ctx.interval, *(a + 0.01 for a in ahead)])))
                except asyncio.TimeoutError:
                    pass
        finally:
            eng.remove_waker(wake.set)
            eng.forget_source(ctx.id)

    async def test(self, ctx: Context) -> str:
        eng = B.engine()
        d = board_def(ctx.id, "UTC")
        cards = M.cards_of(eng.value(d, d.field_def("cards")))
        if not cards:
            return "no words yet: paste or upload the list on the Boards page"
        bad = sum(1 for c in cards if not M.console_shows(c.word, "linux"))
        said = f"{len(cards)} card(s) in the list"
        if bad:
            said += f"; {bad} of the words show in their reading on a Linux console"
        return said + await asyncio.to_thread(picture_page, [c.word for c in cards])


def _midnight(d: date, tz: Any) -> float:
    return datetime.combine(d, datetime.min.time(), tzinfo=tz).timestamp()


# ---- widgets --------------------------------------------------------------------------------------------------------

class CardWidget:
    """The word, large, with its reading, meaning and example."""

    size_hints = SizeHints((40, 8), (80, 20), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f, w = view.facts, canvas.w
        card = f.get("card")
        if not card:
            if "total" not in f:
                notice(canvas, view, "waiting for data")
                return
            canvas.text_ellipsis(0, 0, "no words yet", w, C_WHITE, bold=True)
            canvas.text_ellipsis(0, 1, "paste the list on the Boards page", w, C_GREY)
            return
        show = f.get("show") or {}
        old = view.status.state.value if view.status.state.value != "fresh" else ""
        head = "  ·  ".join(t for t in (f.get("language"), card["note"]) if t)
        place = f"card {card['index']}/{f['total']}" + (f"  ·  {M.TAGS[card['tag']]}" if card["tag"] else "")
        if old:
            place = f"~ {old}: old data"
        canvas.text_ellipsis(0, 0, head, max(0, w - len(place) - 1), C_GREY, bold=True)
        canvas.text_ellipsis(max(0, w - len(place)), 0, place, len(place), C_GREY)

        revealed = bool(f.get("revealed"))
        word, reading, marked = card["word"], card["reading"] if show.get("reading") else "", ""
        if not M.console_shows(word, caps.name):     # the reading stands in, and says so
            marked = "shown in its reading: the console font cannot show the word"
            word, reading = card["reading"] if M.in_cells(card["reading"]) else "(no reading to show)", ""
        elif reading and not M.console_shows(reading, caps.name):
            reading = ""
        below: list[tuple[str, int, bool]] = []
        if marked:
            below.append((marked, C_GREY, False))
        if reading:
            sound = card["sound"] if M.console_shows(card["sound"], caps.name) else ""
            below.append((f"{reading}  {sound}".strip(), C_WHITE, False))
        if show.get("meaning"):
            below.append((card["meaning"] if revealed else "· · ·", C_MEANING, True))
        tail: list[tuple[str, int, bool]] = []
        if show.get("example") and card["example"] and M.console_shows(card["example"], caps.name):
            tail.append((card["example"], C_WHITE, False))
        if show.get("translation") and card["translation"] and revealed:
            tail.append((card["translation"], C_GREY, False))
        if f.get("credit"):
            tail.append((str(f["credit"]), C_GREY, False))
        tail = tail[:max(0, canvas.h - 2 - len(below))]
        top = canvas.h - len(tail)
        for i, (s, fg, bold) in enumerate(tail):
            canvas.text_ellipsis(max(0, (w - len(s)) // 2), top + i, s, w, fg, bold=bold)

        room = top - 1 - len(below)                  # rows left for the word
        tall = _block_letters(canvas, word, 1, room)
        if not tall:
            y = 1 + max(0, (room - 1) // 2)
            canvas.text_ellipsis(max(0, (w - len(word)) // 2), y, word, w, C_WHITE, bold=True)
            tall = y + 1
        for i, (s, fg, bold) in enumerate(below):
            if tall + i < top:
                canvas.text_ellipsis(max(0, (w - len(s)) // 2), tall + i, s, w, fg, bold=bold)


def _block_letters(canvas: Canvas, word: str, y: int, room: int) -> int:
    """``word`` in block letters where it is plain Latin and fits; the row below them, or 0."""
    text = word.upper()
    font = M.block_letters()
    if not word.isascii() or any(ch not in font for ch in text):
        return 0
    wide = len(text) * 4 - 1                          # in letter pixels
    scale = min(7, canvas.w // (wide * 2) if wide else 0, (room - 1) // 5)
    if scale < 1:
        return 0
    sx, block = scale * 2, canvas.glyphs.shades[-1]
    x0, y0 = (canvas.w - wide * sx) // 2, y + (room - 5 * scale) // 2
    for i, ch in enumerate(text):
        bits = font[ch]
        for r in range(5):
            for c in range(3):
                if bits[r * 3 + c] == "1":
                    canvas.fill(x0 + (i * 4 + c) * sx, y0 + r * scale, sx, scale, block, C_WHITE)
    return y0 + 5 * scale + 1


WordWallPlugin.widgets = {"card": CardWidget}
