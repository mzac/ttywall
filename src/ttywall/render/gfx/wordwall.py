"""The word wall page (#828): ``graphics: {scene: wordwall, source}``. One word across the screen in the largest type
that fits, its reading and meaning below, at the bottom a sentence with the word marked and the cards that come round
again. A word the bundled fonts cannot show (or one that needs shaping) stands there in its reading. It reads the
source's facts. Letters the bundled fonts lack come from the user's own font files (``userfonts``, #984), run by run.
Pillow only."""
from __future__ import annotations

import math
import unicodedata
from datetime import datetime
from functools import lru_cache
from typing import Any, Hashable
from zoneinfo import ZoneInfo

from ttywall.render import wordwallmodel as M
from ttywall.render.gfx import pagekit as P
from ttywall.render.gfx import userfonts as U
from ttywall.render.gfx import wxcanvas as wx

ACCENT = wx.HUMID                               # the identity teal, not a state
CHIP = wx.mix(wx.CARD, wx.CARD_EDGE, 0.5)
WORD_MAX, WORD_MIN = 380, 44
WORD_WIDE = 1700                                # reference units the word may take
INK_TOP, INK_FOOT, BASE = 178, 528, 468         # the band of the word and its usual baseline


@lru_cache(maxsize=4096)
def _has(ch: str) -> bool:
    """Is there a glyph for ``ch`` in the bundled DejaVu Sans (both weights hold the same letters we accept)?"""
    font = wx._ft("DejaVuSans-Bold.ttf", 32)

    def ink(s: str) -> tuple:
        mask = font.getmask(s)
        return mask.size, bytes(mask)

    return ch.isspace() or ink(ch) != ink("\uffff")


def shows(text: str) -> bool:
    """Can a page draw ``text`` as it is written? No box for a missing letter, no unordered right-to-left script."""
    text = unicodedata.normalize("NFC", text)
    return not M.needs_layout(text) and all(_has(ch) or U.font_for(ch) is not None for ch in text)


class FontC(wx.C):
    """The canvas of the page: a string with letters DejaVu lacks is drawn run by run, DejaVu first and the user's
    font for the rest. A string DejaVu can draw goes the ordinary way."""

    def _runs(self, s: str, size: float, bold: bool) -> list[tuple[str, Any]] | None:
        """``(text, font)`` runs, or None where DejaVu draws the whole string."""
        if all(ch.isascii() or _has(ch) for ch in s):
            return None
        px = max(1, round(size * self.K))
        runs: list[list[Any]] = []
        for ch in s:
            own = None if _has(ch) else U.font_for(ch, bold)
            if runs and runs[-1][1] is own:
                runs[-1][0] += ch
            else:
                runs.append([ch, own])
        if all(own is None for _, own in runs):
            return None
        return [(t, self.F(size, bold) if own is None else U.face(own, px)) for t, own in runs]

    def tw(self, s, size, bold=False):
        runs = self._runs(s, size, bold)
        if runs is None:
            return super().tw(s, size, bold)
        return sum(font.getlength(t) for t, font in runs) / self.K

    def text(self, x, y, s, size, fill, anchor="ls", bold=False):
        runs = self._runs(s, size, bold)
        if runs is None:
            return super().text(x, y, s, size, fill, anchor=anchor, bold=bold)
        wide = sum(font.getlength(t) for t, font in runs)
        px, py = self.pt(x, y)
        px -= {"l": 0, "m": wide / 2, "r": wide}[anchor[0]]
        if anchor[1] == "m":
            up, down = self.F(size, bold).getmetrics()
            py += (up - down) / 2
        for t, font in runs:
            self.d.text((px, py), t, font=font, fill=fill, anchor="ls")
            px += font.getlength(t)
        return wide / self.K

    def bbox(self, s: str, size: float, bold: bool = False) -> tuple[float, float]:
        """The top and the foot of the ink of ``s``, from the baseline, in pixels of the canvas."""
        runs = self._runs(s, size, bold) or [(s, self.F(size, bold))]
        boxes = [font.getbbox(t, anchor="ls") for t, font in runs]
        return min(b[1] for b in boxes), max(b[3] for b in boxes)


def _breaks_anywhere(ch: str) -> bool:
    """Chinese and Japanese are written without spaces: a line may end before any of their letters."""
    return "\u3040" <= ch <= "\u30ff" or "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" \
        or "\U00020000" <= ch <= "\U0003ffff"


# small kana, the long vowel mark and repeat marks: never first on a line
_NOT_FIRST = frozenset("ぁぃぅぇぉっゃゅょゎゕゖァィゥェォッャュョヮヵヶーゝゞヽヾ々")


def _may_break(before: str, ch: str) -> bool:
    """May a line end between ``before`` and ``ch``? Closing marks stay with what they close, opening ones too."""
    if not (_breaks_anywhere(ch) or _breaks_anywhere(before)
            or unicodedata.category(before)[0] == "P" and ord(before) > 0x2FFF
            or unicodedata.category(ch)[0] == "P" and ord(ch) > 0x2FFF):
        return False
    if ch in _NOT_FIRST or unicodedata.category(before) in ("Ps", "Pi"):
        return False
    return unicodedata.category(ch)[0] != "P" or unicodedata.category(ch) in ("Ps", "Pi")


def _pieces(s: str, keep: str = "") -> list[tuple[str, str]]:
    """``(the space before, piece)``: words, and single Chinese or Japanese letters with the marks that belong to them.
    ``keep``: a text that is not broken (the word that is marked in its sentence)."""
    out: list[tuple[str, str]] = []
    for word in s.split():
        gap, cur = " " if out else "", ""
        at = word.find(keep) if keep else -1
        for i, ch in enumerate(word):
            if cur and _may_break(cur[-1], ch) and not (at >= 0 and at < i < at + len(keep)):
                out.append((gap, cur))
                gap, cur = "", ""
            cur += ch
        out.append((gap, cur))
    return out


def _wrap(c: wx.C, s: str, size: float, room: float, bold: bool = False, keep: str = "") -> list[str]:
    lines, cur = [], ""
    for gap, piece in _pieces(s, keep):
        t = f"{cur}{gap}{piece}" if cur else piece
        if cur and c.tw(t, size, bold) > room:
            lines.append(cur)
            cur = piece
        else:
            cur = t
    return [*lines, cur] if cur else lines


def _fit(c: wx.C, s: str, size: float, least: float, room: float, bold: bool = False) -> float:
    """The size, at most ``size``, at which ``s`` fits ``room``; letters have whole pixels, so it is measured again."""
    size = max(least, min(size, c.fit(s, size, room, bold)))
    while size > least and c.tw(s, size, bold) > room:
        size = max(least, size * 0.98)
    return size


def _lines(c: wx.C, s: str, sizes: tuple[float, float], least: float, room: float, bold: bool = False,
           keep: str = "") -> tuple[list[str], float]:
    """``s`` in one line if it fits at ``sizes[1]`` or more (at most ``sizes[0]``), else in two lines; cut only when
    two lines at ``least`` are too small."""
    big, small = sizes
    one = _fit(c, s, big, small * 0.9, room, bold)
    if one >= small and c.tw(s, one, bold) <= room:
        return [s], one
    size = small
    while size > least and len(_wrap(c, s, size, room, bold, keep)) > 2:
        size -= 2
    got = _wrap(c, s, size, room, bold, keep)
    if len(got) > 2:
        got = [got[0], " ".join(s.split())[len(got[0]):].strip()]
    return [P.fit(c, line, size, room, bold) for line in got], size


class WordWallScene(P.PartsScene):
    canvas_class = FontC

    def __init__(self, w: int, h: int, *, source: str = "", title: str = "", tz: str = "UTC",
                 hour_format: str = "24h", **kw: Any) -> None:
        super().__init__(w, h, **kw)
        self.source, self.title = str(source), str(title) or "Word wall"
        self.tz, self.hour_format = tz, hour_format

    def model(self, view: Any, t: float) -> Hashable:
        f = {} if view is None else view.facts
        state = "" if view is None or view.status.state.value == "fresh" else view.status.state.value
        reason = "no source" if view is None else "" if "total" in f else state or "waiting for data"
        card = f.get("card") or None
        left = used = 0
        if card:
            since, until = float(f.get("since") or t), float(f.get("until") or t)
            used = int(100 * min(1.0, max(0.0, (t - since) / max(1.0, until - since))))
            left = math.ceil(max(0.0, until - t) / 60)
        freeze = (reason, state, int(f.get("total") or 0), str(f.get("language") or ""),
                  None if card is None else tuple(sorted(card.items())),
                  tuple(sorted((f.get("show") or {}).items())), bool(f.get("revealed")),
                  str(f.get("recent_title") or ""),
                  tuple((r["word"], r["reading"], r["meaning"]) for r in f.get("recent") or ()),
                  f.get("new_today"), f.get("back_count"))
        # the user's font files: never waits; a change is read in the background and drawn with a later picture
        return freeze, left, used, int(t // 60) * 60, self.alert, U.refresh().generation

    # ---- parts
    def parts(self, model: Any) -> list:
        data, left, used, minute, alert, fonts = model
        (reason, state, total, language, items, show, revealed, recent_title, recent, new_today, back) = data
        card, shown = dict(items or ()), dict(show)
        language = language if shows(language) else ""
        head = (reason, state, total, language, card.get("index"), new_today, back, left, minute, alert, recent_title,
                fonts)
        out = [("head", (0, 0, 1920, 116), head,
                lambda c: self._head(c, reason, state, total, language, card, new_today, back, left, minute, recent_title)),
               ("foot", (0, 1048, 1920, 32), fonts, self._foot)]
        if not card:
            out.append(("empty", (32, 124, 1856, 916), (reason, total), lambda c: self._empty(c, reason)))
            return out
        level = "unknown" if state else "ok"
        word_key = (items, show, revealed, level, language, total, fonts)
        out.append(("card", (32, 124, 1856, 652), word_key,
                    lambda c: self._card(c, card, shown, revealed, level, language, total)))
        out.append(("bar", (56, 748, 1808, 14), used, lambda c: self._bar(c, used)))
        sentence = shown.get("example") and card["example"] and shows(card["example"])
        if sentence:
            out.append(("sentence", (32, 792, 1040, 248), (items, show, revealed, fonts),
                        lambda c: self._sentence(c, card, shown, revealed)))
        x, w = (1088, 800) if sentence else (32, 1856)
        out.append(("recent", (x, 792, w, 248), (x, recent_title, recent, fonts),
                    lambda c: self._recent(c, x, w, recent_title, recent, shown)))
        return out

    def _head(self, c: wx.C, reason: str, state: str, total: int, language: str, card: dict, new_today: int | None,
              back: int | None, left: int, now: float, recent_title: str) -> None:
        try:
            when = datetime.fromtimestamp(now, ZoneInfo(self.tz))
        except (KeyError, ValueError):
            when = datetime.fromtimestamp(now, ZoneInfo("UTC"))
        old = reason or state
        strip = []
        if card:
            strip.append(f"CARD {card['index']}/{total}")
            if new_today is not None:
                strip.append(f"NEW TODAY {new_today}")
            if back:
                strip.append(f"{recent_title.upper()} {back}")
            if not state:
                strip.append(f"NEXT CARD IN {max(1, left)} MIN")
        crit = self.alert[0] if self.alerts else 0
        alarms = [("crit", f"{crit} critical alert{'s' if crit != 1 else ''}")] if crit else []
        if old:
            alarms.append(("unknown", old))
        info = f"your own list, {total} card{'s' if total != 1 else ''}" if total else ""
        P.header(c, self.title, P.clock_label(when, self.hour_format), f"{when:%A}",
                 f"{when.day} {when:%B} {when.year}", live=not old, live_word=old.capitalize() or language or "Live",
                 info=info, strip="    ".join(strip), alarms=alarms, quiet="")

    def _foot(self, c: wx.C) -> None:
        fonts = "bundled DejaVu fonts: Latin, Greek, Cyrillic, Armenian, Georgian"
        if U.refresh().files:
            fonts = "bundled DejaVu fonts and your own font file"
        P.footer(c, f"Words from your own list  ·  nothing is fetched  ·  {fonts}")

    def _empty(self, c: wx.C, reason: str) -> None:
        P.card(c, 32, 124, 1856, 916, "Word wall", level="unknown" if reason else "ok")
        if reason:
            P.sev_glyph(c, 960, 500, 60, "unknown")
            c.text(960, 600, P.fit(c, reason.capitalize(), 40, 1600, True), 40, wx.TXT, anchor="ms", bold=True)
        else:
            c.text(960, 560, "No words yet", 72, wx.TXT, anchor="ms", bold=True)
            c.text(960, 640, "Paste or upload your list on the Boards page.", 40, wx.SOFT, anchor="ms")

    # ---- the card
    def _card(self, c: FontC, card: dict, show: dict, revealed: bool, level: str, language: str, total: int) -> None:
        word, reading, sound = card["word"], card["reading"] if show.get("reading") else "", card["sound"]
        written = shows(word)
        label = "  ·  ".join(t for t in (language, card["note"] if shows(card["note"]) else "") if t)
        note = f"card {card['index']} of {total}" + (f"  ·  {M.TAGS[card['tag']]}" if card["tag"] else "")
        P.card(c, 32, 124, 1856, 652, P.fit(c, label, 15, 1200, True), note, level=level)
        if not written:
            c.text(56, 190, "shown in its reading: the fonts here cannot show the word", 20, wx.LABEL)
            word, reading = card["reading"], ""
            if not word or not shows(word):
                word = "(no reading in the list)"
        reading = reading if shows(reading) else ""
        sound = sound if reading and shows(sound) else ""
        size, foot = 0.0, INK_FOOT
        if reading:
            size = _fit(c, f"{reading}  {sound}", 60, 28, 1700)
            if not all(_has(ch) for ch in reading):     # kana and the like stand higher than small Latin letters
                foot = min(foot, 574 + c.bbox(reading, size)[0] / c.K - 16)
        self._word(c, word, top=INK_TOP if written else 214, foot=foot, ink=wx.SOFT if level != "ok" else wx.TXT)
        if reading:
            first, second = P.fit(c, reading, size, 1700), size * 2 / 3
            wide = c.tw(first, size) + (40 + c.tw(sound, second) if sound else 0)
            x = 960 - wide / 2
            used = c.text(x, 574, first, size, wx.SOFT)
            if sound:
                c.text(x + used + 40, 574, sound, second, wx.LABEL)
        if not show.get("meaning"):
            return
        c.rect(860, 610, 200, 3, wx.mix(ACCENT, wx.CARD, 0.4), r=1)
        if not revealed:
            c.text(960, 712, "·  ·  ·", 80, wx.LABEL, anchor="ms", bold=True)
            return
        meaning = card["meaning"] if shows(card["meaning"]) else ""
        lines, size = _lines(c, meaning, (104, 56), 32, 1740, True)
        y = 718 if len(lines) == 1 else 672
        for i, line in enumerate(lines):
            c.text(960, y + i * size * 1.1, line, size, ACCENT, anchor="ms", bold=True)

    def _word(self, c: FontC, word: str, top: float, foot: float, ink: tuple) -> None:
        """As large as the width and the band allow; a long phrase goes on two lines before it gets small."""
        lines = [word]
        size = _fit(c, word, WORD_MAX, WORD_MIN, WORD_WIDE, True)
        if size < 170 and len(_pieces(word)) > 1:
            two, got = _lines(c, word, (170, 170), WORD_MIN, WORD_WIDE, True)
            if len(two) == 2:
                lines, size = two, min(got, 150.0)
        lines = [P.fit(c, s, size, WORD_WIDE, True) for s in lines]
        lead = size * 1.12
        while True:                                   # accents and tails stay inside the band
            over = c.bbox(lines[0], size, True)[0] / c.K
            under = (len(lines) - 1) * lead + c.bbox(lines[-1], size, True)[1] / c.K
            if under - over <= foot - top or size <= WORD_MIN:
                break
            size *= 0.96
            lead = size * 1.12
        base = BASE - (len(lines) - 1) * lead
        base = max(top - over, min(base, foot - under))
        for i, s in enumerate(lines):
            c.text(960, base + i * lead, s, size, ink, anchor="ms", bold=True)

    def _bar(self, c: wx.C, used: int) -> None:
        c.rect(56, 748, 1808, 14, wx.CARD)              # the card under this part
        c.rect(56, 752, 1808, 6, wx.TRACK, r=3)
        if used:
            c.rect(56, 752, 1808 * used / 100, 6, wx.mix(ACCENT, wx.CARD, 0.35), r=3)

    # ---- the sentence and the cards beside it
    def _sentence(self, c: wx.C, card: dict, show: dict, revealed: bool) -> None:
        P.card(c, 32, 792, 1040, 248, "In a sentence")
        example, word = card["example"], card["word"]
        translation = card["translation"] if show.get("translation") and revealed and shows(card["translation"]) else ""
        lines, size = _lines(c, example, (58, 44), 26, 984, keep=word if c.tw(word, 44) < 492 else "")
        marked = False
        ys = (912,) if len(lines) == 1 else (876, 876 + size * 1.25)
        for line, y in zip(lines, ys):
            at = -1 if marked else line.casefold().find(word.casefold())
            if at < 0 or len(line.casefold()) != len(line):
                c.text(60, y, line, size, wx.TXT)
                continue
            before, hit, after = line[:at], line[at:at + len(word)], line[at + len(word):]
            bold = c.tw(before, size) + c.tw(hit, size, True) + c.tw(after, size) <= 990
            x = 60 + (c.text(60, y, before, size, wx.TXT) if before else 0)
            used = c.text(x, y, hit, size, wx.TXT, bold=bold)
            c.rect(x, y + size * 0.24, used, 4, ACCENT, r=2)
            if after:
                c.text(x + used, y, after, size, wx.TXT)
            marked = True
        if not translation:
            return
        if len(lines) == 1:
            lines_t, size_t = _lines(c, translation, (36, 30), 22, 984)
            y = 986 if len(lines_t) == 1 else 972
        else:                               # one line under a sentence of two
            size_t, y = _fit(c, translation, 30, 20, 984), 996
            lines_t = [P.fit(c, translation, size_t, 984)]
        for i, line in enumerate(lines_t):
            c.text(60, y + i * size_t * 1.2, line, size_t, wx.SOFT)

    def _recent(self, c: wx.C, x: float, w: float, head: str, recent: tuple, show: dict) -> None:
        P.card(c, x, 792, w, 248, head or "Earlier",
               "these come round more often" if head.startswith("Back") else None)
        if not recent:
            c.text(x + 24, 900, "Nothing yet", 28, wx.LABEL)
            return
        across = 3 if w < 1000 else 6
        cw = (w - 48 - 16 * (across - 1)) / across
        for i, (word, reading, meaning) in enumerate(recent[:6]):
            cx, cy = x + 24 + (i % across) * (cw + 16), 848 + (i // across) * 92
            c.rect(cx, cy, cw, 78, CHIP, r=10, outline=wx.CARD_EDGE)
            if not shows(word):
                word = reading if reading and shows(reading) else "–"
            size = _fit(c, word, 32, 20, cw - 36, True)
            c.text(cx + 18, cy + 40, P.fit(c, word, size, cw - 36, True), size, wx.TXT, bold=True)
            if show.get("meaning") and shows(meaning):
                c.text(cx + 18, cy + 66, P.fit(c, meaning, 20, cw - 36), 20, wx.LABEL)
