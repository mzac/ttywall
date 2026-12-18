"""Keyboard on a display (docs/architecture.md 17.8, docs/wire.md section 4): the closed set of key names and the
table that maps (key, context) to an action, with the mode each action needs. No I/O: unit-testable alone.

The client turns bytes into key *names* from this set and sends only the names the server asked for; everything
a name means is decided here.
"""

from __future__ import annotations

from dataclasses import dataclass

OFF, NAVIGATE, OPERATE = "off", "navigate", "operate"
MODES = (OFF, NAVIGATE, OPERATE)
_RANK = {OFF: 0, NAVIGATE: 1, OPERATE: 2}

SPECIAL = ("left", "right", "up", "down", "pgup", "pgdn", "home", "end", "tab", "btab", "enter", "esc", "space",
           "f1", "f5", "sleft", "sright", "sup", "sdown")  # sleft..sdown: Shift+arrow (a radar picture pans with them)
CHARS = tuple("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ?+-=<>")
NAMES: frozenset[str] = frozenset(SPECIAL + CHARS)  # the closed set (wire.md 4.2)
MAX_SEND = 64  # most names in one ``C {"keys"}`` frame
MAX_KEY_BYTES = 64  # a K payload is at most this long


# ---- contexts -------------------------------------------------------------------------------------------------

PAGE, HELP, PROBLEM, BOX, CHOOSER, CONFIRM = "page", "help", "problem", "box", "chooser", "confirm"
GFX = "gfx"  # the page is a graphics radar picture, in radar control (Enter): select, pan, follow; see GFX_OUT
GFX_OUT = "gfx_out"  # a radar picture outside radar control: the arrows change the page as on every page
SCROLL_KEYS = {"up": "scroll_up", "down": "scroll_down", "pgup": "scroll_pgup", "pgdn": "scroll_pgdn",
               "home": "scroll_home", "end": "scroll_end"}
_CLOSE = {"esc": "close", "q": "close"}
_HELP = {"?": "help", "f1": "help"}
_REPAINT = {"r": "repaint", "f5": "repaint"}

_DIGITS = {c: f"page_{(int(c) or 10)}" for c in "0123456789"}

_TABLE: dict[str, dict[str, str]] = {
    PAGE: {
        "left": "page_prev", "p": "page_prev", "right": "page_next", "n": "page_next", "<": "page_prev",
        ">": "page_next", **_DIGITS,
        "d": "chooser", "tab": "focus_next", "btab": "focus_prev",
        "up": "sel_up", "down": "sel_down", "pgup": "sel_pgup", "pgdn": "sel_pgdn", "home": "sel_home",
        "end": "sel_end", "enter": "details", "space": "pause", **_REPAINT, **_HELP, **_CLOSE,
        "a": "ack", "A": "ack_all", "m": "mute", "b": "screen_off",
    },
    # tried before PAGE on a graphics radar page IN radar control (Enter takes it, Esc steps back); digits 1-9 stay
    # page jumps, 0 recentres. Up/Down select a flight, Left/Right and Shift+arrows pan; PgUp/PgDn pan up/down too
    # (the Linux console has no distinct Shift+arrows)
    GFX: {"+": "zoom_in", "=": "zoom_in", "-": "zoom_out", "0": "gfx_centre", "s": "sweep",
          "left": "pan_left", "right": "pan_right", "sleft": "pan_left", "sright": "pan_right",
          "sup": "pan_up", "sdown": "pan_down", "pgup": "pan_up", "pgdn": "pan_down",
          "up": "gfx_sel_up", "down": "gfx_sel_down", "enter": "gfx_follow", "esc": "gfx_clear"},
    # a radar picture outside radar control: only keys that clash with nothing, and Enter to take control
    GFX_OUT: {"+": "zoom_in", "=": "zoom_in", "-": "zoom_out", "0": "gfx_centre", "s": "sweep", "enter": "gfx_control"},
    HELP: {**_CLOSE, **_HELP, **SCROLL_KEYS, **_REPAINT},
    PROBLEM: {**_CLOSE, **SCROLL_KEYS, "left": "step_prev", "right": "step_next", "a": "ack", **_REPAINT,
              "?": "help", "f1": "help"},
    BOX: {**_CLOSE, **SCROLL_KEYS, **_REPAINT, "?": "help", "f1": "help"},
    CHOOSER: {**_CLOSE, "up": "choose_up", "down": "choose_down", "enter": "choose", **_REPAINT},
    CONFIRM: {"enter": "yes"},  # any other key is "no" (handled by the caller)
}

# the least mode an action needs; actions not listed need ``navigate``
_NEEDS = {"ack": OPERATE, "ack_all": OPERATE, "mute": OPERATE, "screen_off": OPERATE, "yes": OPERATE}


def needs(action: str) -> str:
    return OPERATE if action in _NEEDS else NAVIGATE


def allowed(mode: str, action: str) -> bool:
    return _RANK.get(mode, 0) >= _RANK[needs(action)] and _RANK.get(mode, 0) > 0


def resolve(key: str, context: str, *, graphics: bool = False, control: bool = False) -> str | None:
    """The action a key has in a context, or None. The mode is checked separately (``allowed``). ``graphics``: the
    page is a radar picture, whose own keys win over the page's: zoom, sweep and recentre always, select / pan /
    follow only in radar ``control`` (Enter), so the arrows change the page until then."""
    if graphics and context == PAGE:
        own = _TABLE[GFX] if control else _TABLE[GFX_OUT]
        if key in own:
            return own[key]
    return _TABLE.get(context, {}).get(key)


def keys_for(mode: str, *, chooser: bool = False) -> list[str]:
    """The key names the server asks the client to send in ``mode``: every name that has an action the mode
    allows in some context. Nothing in ``navigate`` binds ``a``, ``A``, ``m`` or ``b``, so those never leave the
    device (minimal disclosure, 17.8)."""
    if mode not in (NAVIGATE, OPERATE):
        return []
    out: set[str] = set()
    for ctx, table in _TABLE.items():
        for key, action in table.items():
            if allowed(mode, action) and (chooser or action not in ("chooser", "choose", "choose_up", "choose_down")):
                out.add(key)
    return sorted(out, key=lambda k: (k not in SPECIAL, k))[:MAX_SEND]


# ---- the hint bar ---------------------------------------------------------------------------------------------
# (key text, label, rank): a higher rank is dropped first on a narrow screen; ``? help`` (0) goes last.

Hint = tuple[str, str, int]


# actions that open a text layer or act on a text selection: nothing to show on a graphics page (17.8). ``ack``
# needs a selected row and ``ack_all`` a confirm overlay, neither of which a picture has.
TEXT_ONLY = frozenset({"details", "chooser", "focus_next", "focus_prev", "sel_up", "sel_down", "sel_pgup",
                       "sel_pgdn", "sel_home", "sel_end", "ack", "ack_all"})
_TEXT_ONLY_HINTS = frozenset({"^v", "</>", "Tab", "Enter", "d", "?", "a", "1-9"})
GFX_ACTIONS = frozenset({"gfx_control", "zoom_in", "zoom_out", "gfx_centre", "sweep", "pan_left", "pan_right", "pan_up", "pan_down",
                         "gfx_sel_up", "gfx_sel_down", "gfx_follow", "gfx_clear"})


def picture_hints(mode: str) -> list[Hint]:
    """Keys on a picture that is not a radar (a camera page): page change, pause, help; mute in operate."""
    out: list[Hint] = [("< >", "page", 1), ("1-9", "page", 3), ("Space", "pause", 2)]
    if _RANK.get(mode, 0) >= _RANK[OPERATE]:
        out.append(("m", "mute", 4))
    return out + [("?", "help", 0)]


def hints_for(context: str, mode: str, *, chooser: bool = False, can_step: bool = False,
              graphics: bool = False, flight: bool = False, control: bool = False) -> list[Hint]:
    """Only keys that work in this mode and context, in display order. ``graphics``: the page is a picture, so the
    keys that need a text layer (select, box, details, dashboard, help, ack) are left out. ``flight``: a flight is
    selected on the radar (Enter follows it, Esc clears). ``control``: radar control is on."""
    if graphics and not control:
        return [("Enter", "radar control", 1), ("</>", "page", 2), ("+/-", "zoom", 3), ("Space", "pause", 4),
                ("?", "help", 0)]
    if graphics:
        # ranks: a higher rank is dropped first on a narrow picture
        if flight:
            out = [("^v", "select", 1), ("Enter", "follow", 1), ("Esc", "clear", 1), ("+/-", "zoom", 3),
                   ("</>", "pan", 4), ("0", "centre", 5), ("s", "sweep", 6), ("< >", "page", 2)]
        else:
            out = [("^v", "select", 2), ("+/-", "zoom", 2), ("</>", "pan", 3), ("0", "centre", 4), ("s", "sweep", 5),
                   ("Esc", "back", 1), ("< >", "page", 2)]
        if _RANK.get(mode, 0) >= _RANK[OPERATE]:
            out.append(("m", "mute", 7))
        return out + [("Space", "pause", 6), ("?", "help", 0)]
    op = _RANK.get(mode, 0) >= _RANK[OPERATE]
    if context == PAGE:
        out: list[Hint] = [("</>", "page", 1), ("^v", "select", 2), ("Tab", "box", 6), ("Enter", "details", 3)]
        if op:
            out += [("a", "ack", 4), ("m", "mute", 5)]
        out += [("Space", "pause", 7), ("1-9", "page", 8)]
        if chooser:
            out.append(("d", "dashboard", 9))
        out.append(("?", "help", 0))
        return out
    if context == CONFIRM:
        return [("Enter", "yes", 0), ("other", "no", 1)]
    if context == CHOOSER:
        return [("Enter", "show", 1), ("^v", "choose", 2), ("Esc", "close", 0)]
    out = [("Esc", "close", 0), ("^v", "scroll", 1)]
    if context == PROBLEM:
        out.append(("</>", "step", 2))
        if op:
            out.append(("a", "ack", 3))
    return out


def gfx_key_help(mode: str) -> list[tuple[str, str]]:
    """(keys, what it does) for the help drawn in a radar picture."""
    rows = [("Enter", "take radar control (the arrows then act on the radar; Left Right change the page until then)"),
            ("+  -  =", "zoom in / out (= is +), also outside control"),
            ("Up Down", "select a flight in the list (radar control)"),
            ("Enter", "in control: follow the selected flight (close range, kept centred)"),
            ("Esc", "step back: clear the follow, then the selection, then leave radar control"),
            ("Left Right", "in control: pan the view by a quarter of the range"),
            ("Shift+arrows", "pan (PgUp PgDn pan up / down on the Linux console)"),
            ("0", "centre on the receiver, default range"), ("s", "sweep on / off (this display only)"),
            ("<  >  p  n", "previous / next page"), ("1-9", "jump to page 1-9"), ("Space", "pause / resume rotation"),
            ("r  F5", "repaint this display"), ("?  Esc", "this help / close")]
    if _RANK.get(mode, 0) >= _RANK[OPERATE]:
        rows.append(("m  b", "mute / screen off"))
    return rows


def key_help(mode: str, *, chooser: bool = False) -> list[tuple[str, str]]:
    """(keys, what it does) for the help overlay: only what this display's mode allows."""
    op = _RANK.get(mode, 0) >= _RANK[OPERATE]
    rows = [
        ("Left Right  p n", "previous / next page"),
        ("1-9 0", "jump to page 1-10"),
    ]
    if chooser:
        rows.append(("d", "choose a dashboard"))
    rows += [
        ("Tab  Shift-Tab", "focus next / previous box"),
        ("Up Down  PgUp PgDn", "select row, scroll"),
        ("Home End", "first / last row"),
        ("Enter", "details of the row or box"),
        ("Space", "pause / resume rotation"),
        ("r  F5", "repaint this display"),
        ("?  F1", "this help"),
        ("Esc  q", "close, clear selection, clear focus"),
    ]
    if op:
        rows += [("a", "acknowledge the selected problem"), ("A", "acknowledge all (asks first)"),
                 ("m", "mute / unmute"), ("b", "screen off")]
    return rows


@dataclass(frozen=True)
class Ctx:
    """Where a key press lands: the innermost thing open (an overlay first, else the page)."""

    overlay: str | None = None

    @property
    def name(self) -> str:
        return self.overlay or PAGE
