"""Keyboard on a display (docs/architecture.md 17.8, docs/wire.md section 4): the closed set of key names and the
table that maps (key, context) to an action, with the mode each action needs. No I/O: unit-testable alone.

The client turns bytes into key *names* from this set and sends only the names the server asked for; everything
a name means is decided here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

OFF, NAVIGATE, OPERATE = "off", "navigate", "operate"
MODES = (OFF, NAVIGATE, OPERATE)
_RANK = {OFF: 0, NAVIGATE: 1, OPERATE: 2}

SPECIAL = ("left", "right", "up", "down", "pgup", "pgdn", "home", "end", "tab", "btab", "enter", "esc", "space",
           "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8", "f9", "f10", "f11", "f12",
           "sleft", "sright", "sup", "sdown")  # f2-f4, f6-f12 are for custom keys (#155); sleft..sdown: Shift+arrow (a radar picture pans with them)
CHARS = tuple("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ?+-=<>")
NAMES: frozenset[str] = frozenset(SPECIAL + CHARS)  # the closed set (wire.md 4.2)
VIEWER_PREFIX = "viewer:"  # registry id of an SSH pty viewer (#266): never a paired display's id
MAX_SEND = 64  # most names in one ``C {"keys"}`` frame
MAX_KEY_BYTES = 64  # a K payload is at most this long


# ---- contexts -------------------------------------------------------------------------------------------------

PAGE, HELP, PROBLEM, BOX, CHOOSER, CONFIRM = "page", "help", "problem", "box", "chooser", "confirm"
BOARD = "board"  # the opened box of a board (#812): Up/Down pick a field or row, + - change it, u undoes
DUE = "due"  # the opened box of due dates (#993): Up/Down pick a row, d = done, u undoes
GFX = "gfx"  # the page is a graphics radar picture, in radar control (Enter): select, pan, follow; see GFX_OUT
GOTO = "goto"  # the go-to page list (#232): Up/Down/PgUp/PgDn/Home/End move, Enter jumps, digits jump by number, Esc closes
CAM = "cam"  # a camera page: Up/Down pick a tile, Enter shows it full screen, Esc goes back; see resolve()
PHOTO = "photo"  # a photo page (graphics scene): Up/Down the photo before/after, Enter details, -/+ whole/filled
WX = "wx"  # a weather page (graphics scene): - and + step the span of the graphs (6, 12, 24, 48 h; #623)
GFX_LIST = "gfx_list"  # radar control with the focus on the flight list (Tab): Up/Down select, PgUp/PgDn page
GFX_OUT = "gfx_out"  # a radar picture outside radar control: the arrows change the page as on every page
SCROLL_KEYS = {"up": "scroll_up", "down": "scroll_down", "pgup": "scroll_pgup", "pgdn": "scroll_pgdn",
               "home": "scroll_home", "end": "scroll_end"}
_CLOSE = {"esc": "close", "q": "close"}
_HELP = {"?": "help", "f1": "help"}
_REPAINT = {"f5": "repaint"}  # "r" is free for custom keys (#155)

_DIGITS = {c: f"page_{c}" for c in "123456789"}  # 1-9; "0" recentres a radar picture

_TABLE: dict[str, dict[str, str]] = {
    PAGE: {
        "left": "page_prev", "p": "page_prev", "right": "page_next", "n": "page_next", "<": "page_prev",
        ">": "page_next", **_DIGITS,
        "d": "chooser", "tab": "focus_next", "btab": "focus_prev",
        "up": "sel_up", "down": "sel_down", "pgup": "sel_pgup", "pgdn": "sel_pgdn", "home": "sel_home",
        "end": "sel_end", "enter": "details", "space": "pause", **_REPAINT, **_HELP, **_CLOSE,
        "a": "ack", "A": "ack_all", "m": "mute", "b": "screen_off", "x": "msg_dismiss", "G": "goto",
    },
    # tried before PAGE on a graphics radar page IN radar control (Enter takes it, Esc steps back); digits 1-9 stay
    # page jumps, 0 recentres. Tab / Shift+Tab switch the focus between the map and the flight list (#185). Map
    # focus (the start): all four arrows pan, as do Shift+arrows and PgUp/PgDn; Enter follows the selected flight
    GFX: {"+": "zoom_in", "=": "zoom_in", "-": "zoom_out", "0": "gfx_centre", "s": "sweep",
          "left": "pan_left", "right": "pan_right", "up": "pan_up", "down": "pan_down",
          "sleft": "pan_left", "sright": "pan_right", "sup": "pan_up", "sdown": "pan_down",
          "pgup": "pan_up", "pgdn": "pan_down", "tab": "gfx_focus", "btab": "gfx_focus",
          "enter": "gfx_follow", "esc": "gfx_clear"},
    # list focus: Up/Down select a flight, PgUp/PgDn page through the list, Enter follows; Left/Right still pan
    GFX_LIST: {"+": "zoom_in", "=": "zoom_in", "-": "zoom_out", "0": "gfx_centre", "s": "sweep",
               "left": "pan_left", "right": "pan_right", "sleft": "pan_left", "sright": "pan_right",
               "sup": "pan_up", "sdown": "pan_down", "up": "gfx_sel_up", "down": "gfx_sel_down",
               "pgup": "gfx_sel_pgup", "pgdn": "gfx_sel_pgdn", "tab": "gfx_focus", "btab": "gfx_focus",
               "enter": "gfx_follow", "esc": "gfx_clear"},
    # a radar picture outside radar control: only keys that clash with nothing, and Enter to take control
    GFX_OUT: {"+": "zoom_in", "=": "zoom_in", "-": "zoom_out", "0": "gfx_centre", "s": "sweep", "enter": "gfx_control",
              "esc": "gfx_centre"},  # Esc: back to the page's view (the zoom and pan are remembered, #339)
    CAM: {"up": "cam_up", "down": "cam_down", "enter": "cam_enter", "esc": "cam_back"},
    WX: {"-": "wx_shorter", "+": "wx_longer", "=": "wx_longer"},
    # tried before PAGE on a photo page; Space stays "pause" (it holds the photo too). Esc: back to the automatic show
    PHOTO: {"up": "photo_prev", "down": "photo_next", "enter": "photo_details", "-": "photo_fit", "+": "photo_fill",
            "=": "photo_fill", "esc": "photo_back"},
    HELP: {**_CLOSE, **_HELP, **SCROLL_KEYS, **_REPAINT},
    PROBLEM: {**_CLOSE, **SCROLL_KEYS, "left": "step_prev", "right": "step_next", "a": "ack", **_REPAINT,
              "?": "help", "f1": "help"},
    # a timer box (#105): the actions of the timer shown first in the box; elsewhere these keys do nothing
    BOX: {**_CLOSE, **SCROLL_KEYS, **_REPAINT, "?": "help", "f1": "help",
          "s": "timer_start", "p": "timer_pause", "c": "timer_cancel", "+": "timer_add"},
    BOARD: {**_CLOSE, **_REPAINT, "?": "help", "f1": "help", "up": "board_up", "down": "board_down",
            "+": "board_inc", "=": "board_inc", "-": "board_dec", "u": "board_undo"},
    DUE: {**_CLOSE, **_REPAINT, "?": "help", "f1": "help", "up": "board_up", "down": "board_down",
          "d": "board_inc", "u": "board_undo"},
    CHOOSER: {**_CLOSE, "up": "choose_up", "down": "choose_down", "enter": "choose", **_REPAINT},
    GOTO: {**_CLOSE, "up": "goto_up", "down": "goto_down", "pgup": "goto_pgup", "pgdn": "goto_pgdn",
           "home": "goto_home", "end": "goto_end", "enter": "goto_go", "?": "help", "f1": "help", **_REPAINT,
           **{c: f"goto_digit_{c}" for c in "0123456789"}},
    CONFIRM: {"enter": "yes"},  # any other key is "no" (handled by the caller)
}

# a game page (#604): the keys it takes. Only while a game runs or is paused do the arrows and WASD steer (so the page
# keys still work on the "press Space" screen); Space/Enter start, restart or pause, p pauses, Esc stops, and on the
# start screen leaves. The client is asked for these names only while a game page is on screen (``Keyboard._names``).
GAME_KEYS = frozenset({"up", "down", "left", "right", "w", "a", "s", "d", "space", "enter", "p", "esc"})
_GAME_STEER = {"up": "game_up", "w": "game_up", "down": "game_down", "s": "game_down",
               "left": "game_left", "a": "game_left", "right": "game_right", "d": "game_right"}


_PADDLE_STEER = {"w": "game_p1_up", "s": "game_p1_down", "up": "game_p2_up", "down": "game_p2_down",
                 # no use in paddle ball, but kept in the game: a stray Left/Right must not change the page mid-rally
                 "left": "game_none", "right": "game_none", "a": "game_none", "d": "game_none"}


# a scoreboard page in operate mode (#813): these win over the page keys of the same name (arrows and ``n`` still change
# the page). The client is asked for them only while a scoreboard is on screen.
SCORE_KEYS = {"1": "score_home_1", "2": "score_home_2", "3": "score_home_3", "8": "score_away_1",
              "9": "score_away_2", "0": "score_away_3", "4": "score_home_minus", "7": "score_away_minus",
              "space": "score_clock", "f": "score_foul_home", "g": "score_foul_away", "t": "score_timeout_home",
              "y": "score_timeout_away", "s": "score_serve", "p": "score_period", "u": "score_undo",
              "r": "score_reset"}


def score_key_caps(r: Any) -> list[tuple[str, str]]:
    """(keys, what they do) for the rules of a scoreboard (``core.scoreboard.Rules``): the page's operator strip."""
    if len(r.points) > 1:
        out = [("1 2 3", "home +1 +2 +3"), ("8 9 0", "away")]
    else:
        out = [("1", "home +1"), ("0", "away +1")]
    if r.clock != "none":
        out.append(("Space", "clock"))
    if r.serving:
        out.append(("S", "serve"))
    if r.fouls:
        out.append(("F G", "foul"))
    if r.timeouts:
        out.append(("T Y", "timeout"))
    return out + [("P", f"next {r.period.lower()}"), ("U", "undo")]


def score_hints(r: Any) -> list[Hint]:
    """The footer keys on a scoreboard page."""
    out = [(k, t, i + 1) for i, (k, t) in enumerate(score_key_caps(r))]
    return out + [("4 7", "-1", 12), ("R", "reset", 11), ("< >", "page", 10), ("?", "help", 0)]


def score_help(r: Any) -> list[tuple[str, str]]:
    return ([("Scoreboard", "")] + score_key_caps(r)
            + [("4  7", "home / away one point less"), ("R R", "reset the match (press twice)")])


# a counter page in operate mode (#818): digits type an order number, then one of the others acts on it. As on a
# scoreboard, these win over the page keys of the same name (arrows and ``n`` still change the page).
COUNTER_KEYS = {**{str(d): "counter_digit" for d in range(10)}, "enter": "counter_call", "o": "counter_order",
                "c": "counter_collect", "u": "counter_undo", "r": "counter_reset"}


def counter_hints() -> list[Hint]:
    """The footer keys on a counter page."""
    return [("0-9", "number", 1), ("Enter", "ready", 2), ("O", "new order", 3), ("C", "collected", 4),
            ("U", "undo", 5), ("R R", "reset", 11), ("< >", "page", 10), ("?", "help", 0)]


def counter_help() -> list[tuple[str, str]]:
    return [("Counter", ""), ("0-9", "type an order number"), ("Enter", "ready (no number: waiting longest)"),
            ("O", "new order (no number: the next one)"), ("C", "collected (no number: ready longest)"),
            ("Esc", "forget the typed number"), ("U", "undo"), ("R R", "take all numbers off (press twice)")]


# a school day page in operate mode (#822): today's plan. The client is asked for them only while such a page is on screen.
SCHOOL_KEYS = {"v": "school_plan", "u": "school_undo"}


def school_hints() -> list[Hint]:
    """The footer keys on a school day page."""
    return [("V", "today's plan", 1), ("U", "undo", 2), ("< >", "page", 10), ("?", "help", 0)]


def school_help() -> list[tuple[str, str]]:
    return [("School day", ""), ("V", "another plan for today, until midnight"), ("U", "undo")]


# the news page as a picture (#903), navigate or operate: these win over the keys of a text page with the same name
NEWS_KEYS = ("up", "down", "enter", "esc")


def news_hints(opened: bool) -> list[Hint]:
    """The footer keys of the news page, before those of any source page."""
    out = [("Up Down", "story", 1)]
    return out + ([("Esc", "back", 2)] if opened else [("Enter", "open", 2)])


def news_help() -> list[tuple[str, str]]:
    return [("News", ""), ("Up Down", "the previous / next story"),
            ("Enter", "open the story: summary and a QR code of its link"), ("Esc", "close it; again: back to the front page")]


# a household page in operate mode (#825): turns and guests. Asked of the client only while such a page is on screen.
HOUSEHOLD_KEYS = {**{str(d): "home_digit" for d in range(1, 10)}, "w": "home_swap", "v": "home_privacy",
                  "u": "home_undo"}


def household_hints() -> list[Hint]:
    """The footer keys on a household page."""
    return [("1-9", "turn done", 1), ("W", "swap", 2), ("V", "hide names", 3), ("U", "undo", 4), ("< >", "page", 10),
            ("?", "help", 0)]


def household_help() -> list[tuple[str, str]]:
    return [("Household", ""), ("1-9", "that turn is done (again: not done)"),
            ("W, 1-9", "that turn changes places with the next one"), ("V", "hide every name, and back"),
            ("U", "undo done or swap")]


def game_action(key: str, state: str, game: str = "snake") -> str | None:
    """The action of ``key`` on a game page whose game is ``state`` (ready | running | paused | over), or None: the
    key then does what it does on any page."""
    if state in ("running", "paused"):
        if game == "paddle":
            if key in _PADDLE_STEER:
                return _PADDLE_STEER[key]
        elif key in _GAME_STEER:
            return _GAME_STEER[key]
        return {"space": "game_start", "enter": "game_start", "p": "game_pause", "esc": "game_stop"}.get(key)
    if key in ("space", "enter"):
        return "game_start"
    if key == "esc":
        return "game_stop" if state == "over" else "game_leave"
    return None


def game_hints(state: str, game: str = "snake", players: int = 1) -> list[Hint]:
    """Footer keys on a game page (#604): the game's keys, not the rotation pause."""
    if state in ("running", "paused"):
        steer = ("W/S  Up/Down", "paddles", 1) if game == "paddle" and players == 2 else \
            ("W/S or Up/Down", "paddle", 1) if game == "paddle" else ("arrows/WASD", "steer", 1)
        return [steer, ("Space", "resume" if state == "paused" else "pause", 2),
                ("Esc", "stop", 3), ("?", "help", 0)]
    return [("Space", "play", 1), ("< >", "page", 3), ("Esc", "stop" if state == "over" else "back", 4), ("?", "help", 0)]


# where a custom key can act (no overlay open), and the keys every overlay shares: both stay reserved
_CUSTOM_CONTEXTS = frozenset({PAGE, GFX, GFX_LIST, GFX_OUT, CAM})
_ALWAYS = frozenset({**_CLOSE, **_HELP, **_REPAINT})

# the least mode an action needs; actions not listed need ``navigate``
_NEEDS = {"ack": OPERATE, "ack_all": OPERATE, "mute": OPERATE, "yes": OPERATE, "timer_start": OPERATE,
          "timer_pause": OPERATE, "timer_cancel": OPERATE, "timer_add": OPERATE,
          "board_inc": OPERATE, "board_dec": OPERATE, "board_undo": OPERATE,
          **{a: OPERATE for a in (*SCORE_KEYS.values(), *COUNTER_KEYS.values())}}  # b (screen off): navigate, any key wakes


# default F-key actions (#282). They are not in _TABLE: a custom key on the same F-key wins (display > dashboard
# > these), so the F-keys stay bindable. F12 identifies the display; on a camera page F2-F4, F6-F11 pick camera 1-9
# (a second press of the picked camera's key shows it full screen, as Enter does); on a radar picture the same keys
# follow flight 1-9 of the list on screen (again, or Esc, releases it; #443). Screen and rotation have no default
# F-key: ``b`` and Space already do that, and a custom key can put them on an F-key.
FKEY_IDENTIFY = "f12"
FKEY_CAMERAS = FKEY_TARGETS = ("f2", "f3", "f4", "f6", "f7", "f8", "f9", "f10", "f11")
# N (Shift+n; n is the next page) switches the red night look of this display (#799). It is a default like the F-keys,
# so a custom key already bound to N keeps working
NIGHT_KEY = "N"
FKEY_DEFAULTS = frozenset((FKEY_IDENTIFY, NIGHT_KEY, *FKEY_TARGETS))


def fkey_action(key: str, *, cam: str | None = None, radar: bool = False) -> str | None:
    """The default action of an F-key where no custom key binds it: ``identify`` (F12), ``cam_pick_N`` (N = 1-9,
    only on a camera page, ``cam`` is its state) or ``radar_pick_N`` (only on a ``radar`` picture)."""
    if key == FKEY_IDENTIFY:
        return "identify"
    if key == NIGHT_KEY:
        return "night"
    if cam and cam != "override" and key in FKEY_CAMERAS:
        return f"cam_pick_{FKEY_CAMERAS.index(key) + 1}"
    if radar and key in FKEY_TARGETS:
        return f"radar_pick_{FKEY_TARGETS.index(key) + 1}"
    return None


def needs(action: str) -> str:
    return OPERATE if action in _NEEDS else NAVIGATE


def allowed(mode: str, action: str) -> bool:
    return _RANK.get(mode, 0) >= _RANK[needs(action)] and _RANK.get(mode, 0) > 0


def resolve(key: str, context: str, *, graphics: bool = False, control: bool = False,
            cam: str | None = None, banner: bool = False, focus: str = "map", weather: bool = False, selected: bool = False, photo: str | None = None) -> str | None:
    """The action a key has in a context, or None. The mode is checked separately (``allowed``). ``graphics``: the
    page is a radar picture, whose own keys win over the page's: zoom, sweep and recentre always, select / pan /
    follow only in radar ``control`` (Enter), so the arrows change the page until then. ``focus`` ("map" | "list"): in
    control, where the arrows act (Tab switches): all four pan on the map, Up/Down select in the list. ``cam``: the
    page is a camera picture in state "grid" | "sel" (a tile is highlighted) | "full" (one camera fills the picture) |
    "override" (a camera command is showing one camera): Up/Down/Enter pick and open a camera, Esc steps back (only when there is
    something to step back from; an override ends with Esc alone). ``banner``: a message banner is shown, so Esc
    dismisses it first (``x`` always does; docs/messages.md). ``weather``: the page is the weather scene, ``-`` / ``+``
    step the span of its graphs. ``photo``: the page is a photo page, "auto" (the automatic show) or "manual" (this
    display has a view of its own, so Esc returns to the show). ``selected``: a flight is selected or followed on the radar; outside radar control
    Esc then releases it (and leaves the remembered view alone)."""
    if banner and context == PAGE and key == "esc":
        return "msg_dismiss"
    if photo and context == PAGE and key in _TABLE[PHOTO] and (key != "esc" or photo == "manual"):
        return _TABLE[PHOTO][key]
    if weather and context == PAGE and key in _TABLE[WX]:
        return _TABLE[WX][key]
    if cam and context == PAGE and key in _TABLE[CAM]:
        if cam == "override":
            if key == "esc":
                return "cam_back"
        elif key != "esc" or cam != "grid":
            return _TABLE[CAM][key]
    if graphics and context == PAGE:
        if selected and not control and key == "esc":
            return "gfx_release"
        own = (_TABLE[GFX_LIST] if focus == "list" else _TABLE[GFX]) if control else _TABLE[GFX_OUT]
        if key in own:
            return own[key]
    return _TABLE.get(context, {}).get(key)


def keys_for(mode: str, *, chooser: bool = False, custom: Sequence[str] = ()) -> list[str]:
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
    # at most MAX_SEND names: custom keys first, then the key table, the default F-keys last (#282)
    keep = list(dict.fromkeys((*(k for k in custom if k in NAMES), *sorted(out), *sorted(FKEY_DEFAULTS))))[:MAX_SEND]
    return sorted(keep, key=lambda k: (k not in SPECIAL, k))


# ---- custom keys (#155) ---------------------------------------------------------------------------------------

ACTION_LABELS = {
    "page_prev": "previous page", "page_next": "next page", "chooser": "dashboard chooser", "focus_next": "next box",
    "focus_prev": "previous box", "sel_up": "select up", "sel_down": "select down", "sel_pgup": "select page up",
    "sel_pgdn": "select page down", "sel_home": "first row", "sel_end": "last row", "details": "details",
    "pause": "pause rotation", "repaint": "repaint", "help": "help", "close": "close", "ack": "acknowledge",
    "ack_all": "acknowledge all", "mute": "mute", "screen_off": "screen off", "zoom_in": "radar zoom in",
    "zoom_out": "radar zoom out", "gfx_centre": "radar centre", "sweep": "radar sweep", "pan_left": "radar pan",
    "pan_right": "radar pan", "pan_up": "radar pan", "pan_down": "radar pan", "gfx_sel_up": "radar select",
    "gfx_sel_down": "radar select", "gfx_follow": "radar follow", "gfx_clear": "radar back",
    "gfx_control": "radar control", "gfx_focus": "radar focus", "gfx_sel_pgup": "radar select",
    "gfx_sel_pgdn": "radar select", "gfx_release": "radar release", "cam_up": "camera up", "cam_down": "camera down", "cam_enter": "camera full screen",
    "cam_back": "camera back", "wx_shorter": "weather span shorter", "wx_longer": "weather span longer", "scroll_up": "scroll", "scroll_down": "scroll", "scroll_pgup": "scroll",
    "scroll_pgdn": "scroll", "scroll_home": "scroll", "scroll_end": "scroll", "step_prev": "previous problem",
    "step_next": "next problem", "choose_up": "choose", "choose_down": "choose", "choose": "choose", "yes": "yes",
    "goto": "page list (go to)", "goto_up": "page list", "goto_down": "page list",
    "goto_pgup": "page list", "goto_pgdn": "page list", "goto_home": "page list", "goto_end": "page list",
    "goto_go": "page list", **{f"goto_digit_{c}": "page list" for c in "0123456789"},
    "photo_prev": "previous photo", "photo_next": "next photo", "photo_details": "photo details", "photo_fit": "whole photo",
    "photo_fill": "fill the screen", "photo_back": "automatic show",
    "msg_dismiss": "dismiss message", "night": "night look", "identify": "identify", **{f"cam_pick_{i}": "pick camera" for i in range(1, 10)}, **{f"radar_pick_{i}": "radar follow" for i in range(1, 10)}, "timer_start": "start timer", "timer_pause": "pause / resume timer",
    "timer_cancel": "cancel timer", "timer_add": "add a minute to a timer",
    "board_up": "previous field", "board_down": "next field", "board_inc": "board: more / next",
    "board_dec": "board: less / previous / remove", "board_undo": "board: undo",
    **{a: "game" for a in ("game_up", "game_down", "game_left", "game_right", "game_p1_up", "game_p1_down", "game_p2_up", "game_p2_down", "game_none", "game_start", "game_pause", "game_stop", "game_leave")},
}
BINDABLE = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0") | frozenset(
    f"f{i}" for i in (2, 3, 4, 6, 7, 8, 9, 10, 11, 12))
MAX_BINDINGS = 32
BIND_KINDS = ("page", "dashboard", "screen", "rotate", "identify")
_TOGGLE = ("toggle", "on", "off")


def builtin_label(key: str) -> str | None:
    """What a key does built in where custom keys act (a page, a radar or camera picture, and the keys that work in
    every overlay), or None when it is free. Keys that only act inside an open overlay (e.g. ``c`` cancels a timer in
    an opened timer box) do not block a custom key: custom keys never act while an overlay is open."""
    for ctx, table in _TABLE.items():
        if ctx not in _CUSTOM_CONTEXTS:
            table = {k: v for k, v in table.items() if k in _ALWAYS}
        if key in table:
            a = table[key]
            if a.startswith("page_") and a not in ("page_prev", "page_next"):
                return f"page {int(a[5:])}"
            return ACTION_LABELS.get(a, a)
    return None


def key_error(key: str) -> str | None:
    """Why ``key`` cannot be bound, or None."""
    lab = builtin_label(key)
    if lab is not None:
        return f"{key} is built in ({lab})"
    if key not in BINDABLE:
        return f"{key!r} cannot be bound (letters, F2-F4 and F6-F12)"
    return None


def key_rules() -> dict[str, Any]:
    """What the web forms check inline: built-in keys with what they do, and the names that can be bound."""
    reserved = {k: lab for table in _TABLE.values() for k in table if (lab := builtin_label(k))}
    return {"reserved": reserved, "bindable": sorted(BINDABLE, key=lambda k: (len(k), k)), "max": MAX_BINDINGS}


@dataclass(frozen=True)
class KeyBinding:
    kind: str  # one of BIND_KINDS
    arg: str = ""  # page / dashboard name; toggle|on|off for screen and rotate; "" for identify

    @property
    def label(self) -> str:
        if self.kind in ("page", "dashboard"):
            return self.arg
        if self.kind == "identify":
            return "identify"
        return f"{self.kind} {self.arg}"

    def to_doc(self) -> Any:
        return self.arg if self.kind == "page" else {self.kind: True if self.kind == "identify" else self.arg}


def parse_binding(key: str, raw: Any) -> KeyBinding:
    """One ``keys:`` entry: a page name, or ``{page|dashboard: name}``, ``{screen|rotate: toggle|on|off}``,
    ``{identify: true}``. Raises ValueError with the reason."""
    if isinstance(raw, str):
        raw = {"page": raw}
    if not isinstance(raw, Mapping) or len(raw) != 1:
        raise ValueError(f"{key}: give a page name or one of page, dashboard, screen, rotate, identify")
    (kind, val), = raw.items()
    if kind not in BIND_KINDS:
        raise ValueError(f"{key}: unknown action {kind!r} (page, dashboard, screen, rotate, identify)")
    if kind == "identify":
        if val is not True:
            raise ValueError(f"{key}: identify is true")
        return KeyBinding("identify")
    if not isinstance(val, str) or not val:
        raise ValueError(f"{key}: {kind} needs a {'name' if kind in ('page', 'dashboard') else 'value'}")
    if kind in ("screen", "rotate") and val not in _TOGGLE:
        raise ValueError(f"{key}: {kind} is toggle, on or off")
    return KeyBinding(kind, val)


def parse_bindings(where: str, raw: Any) -> dict[str, KeyBinding]:
    """The whole ``keys:`` mapping, validated (names, reserved keys, shapes). Raises ValueError ``where.key: why``."""
    if raw in (None, {}):
        return {}
    if not isinstance(raw, Mapping):
        raise ValueError(f"{where}: keys is a mapping of key to action")
    if len(raw) > MAX_BINDINGS:
        raise ValueError(f"{where}: at most {MAX_BINDINGS} custom keys")
    out: dict[str, KeyBinding] = {}
    for key, val in raw.items():
        key = norm_key(str(key))
        if key in out:
            raise ValueError(f"{where}.{key}: bound twice")
        err = key_error(key)
        if err:
            raise ValueError(f"{where}.{err}")
        try:
            out[key] = parse_binding(key, val)
        except ValueError as e:
            raise ValueError(f"{where}.{e}") from None
    return out


GOTO_DEFAULT = "G"


def parse_goto_key(where: str, raw: Any, bindings: Mapping[str, Any] | None = None) -> str | None:
    """The ``goto_key`` setting (#273): another key that opens the go-to page list (``G`` always does too). A letter
    or F2-F4 / F6-F12 that nothing built in uses and that is not one of the same object's custom keys. None = unset."""
    if raw in (None, ""):
        return None
    if not isinstance(raw, str):
        raise ValueError(f"{where}.goto_key: give one key name")
    key = norm_key(raw)
    if key == GOTO_DEFAULT:
        return None
    err = key_error(key)
    if err:
        raise ValueError(f"{where}.goto_key: {err}")
    if bindings and key in bindings:
        raise ValueError(f"{where}.goto_key: {key} is also a custom key")
    return key


def goto_text(goto_key: str | None) -> str:
    """The go-to key as the help and hints write it: ``G``, or ``g  G`` when another key was chosen."""
    return GOTO_DEFAULT if not goto_key or goto_key == GOTO_DEFAULT else f"{key_text(goto_key)}  {GOTO_DEFAULT}"


def norm_key(key: str) -> str:
    """``F6`` and ``f6`` name the same function key; a single letter keeps its case (``f`` is not ``F``)."""
    return key.lower() if len(key) > 1 and key[:1] in "fF" and key[1:].isdigit() else key


def key_text(key: str) -> str:
    """How a key is written on the screen: function keys as ``F6``, letters as they are."""
    return key.upper() if len(key) > 1 and key[0] == "f" else key


def _key_order(key: str) -> tuple:
    return (len(key) > 1, int(key[1:]) if len(key) > 1 and key[1:].isdigit() else 0, key)


def custom_hints(bindings: Mapping[str, KeyBinding]) -> list[Hint]:
    """Hint-bar items of the bound keys, after the built-in ones (rank 20+: dropped first)."""
    keys = sorted(bindings, key=_key_order)
    return [(key_text(k), bindings[k].label, 20 + i) for i, k in enumerate(keys)]


def with_custom(hints: Sequence[Hint], custom: Sequence[Hint]) -> list[Hint]:
    """Custom hints before the last item (``? help``), which stays last."""
    if not custom:
        return list(hints)
    hints = list(hints)
    return hints[:-1] + list(custom) + hints[-1:] if hints and hints[-1][0] == "?" else hints + list(custom)


def custom_help(bindings: Mapping[str, KeyBinding]) -> list[tuple[str, str]]:
    return [(key_text(k), f"go to {b.arg}" if b.kind == "page" else
            f"switch to dashboard {b.arg}" if b.kind == "dashboard" else b.label)
            for k, b in sorted(bindings.items(), key=lambda kb: _key_order(kb[0]))]


# ---- the hint bar ---------------------------------------------------------------------------------------------
# (key text, label, rank): a higher rank is dropped first on a narrow screen; ``? help`` (0) goes last.

Hint = tuple[str, str, int]


# actions that open a text layer or act on a text selection: nothing to show on a graphics page (17.8). ``ack``
# needs a selected row and ``ack_all`` a confirm overlay, neither of which a picture has.
TEXT_ONLY = frozenset({"details", "chooser", "focus_next", "focus_prev", "sel_up", "sel_down", "sel_pgup",
                       "sel_pgdn", "sel_home", "sel_end", "ack", "ack_all"})
_TEXT_ONLY_HINTS = frozenset({"^v", "</>", "Tab", "Enter", "d", "?", "a", "1-9"})
GFX_ACTIONS = frozenset({"gfx_control", "zoom_in", "zoom_out", "gfx_centre", "sweep", "pan_left", "pan_right", "pan_up", "pan_down",
                         "gfx_sel_up", "gfx_sel_down", "gfx_sel_pgup", "gfx_sel_pgdn", "gfx_focus", "gfx_follow",
                         "gfx_clear", "gfx_release"})


def picture_hints(mode: str, cam: str = "grid", *, pages: int = 0, goto_key: str | None = None) -> list[Hint]:
    """Keys on a picture that is not a radar (a camera page): pick a camera, full screen, back, page change, pause,
    help; mute in operate. ``cam`` is the camera state (see ``resolve``): an override shows one camera only."""
    out: list[Hint] = [("Esc", "back", 1), ("< >", "page", 3), ("Space", "pause", 4)]
    if cam != "override":
        out = [("^v", "camera", 1), ("F2-F11", "camera n", 9), ("Enter", "shrink" if cam == "full" else "full screen", 2), ("Esc", "back", 5),
               ("< >", "page", 3), ("Space", "pause", 4)]
    if cam == "grid":
        out.append(("1-9", "page", 7))
    if pages > 9:  # the digits reach only nine pages (#232)
        out.append((key_text(goto_key or GOTO_DEFAULT), "pages", 8))
    if _RANK.get(mode, 0) >= _RANK[OPERATE]:
        out.append(("m", "mute", 6))
    return out + [("?", "help", 0)]


def clock_hints(mode: str, *, pages: int = 0, goto_key: str | None = None, span: int | None = None) -> list[Hint]:
    """Keys on the studio clock: page change, pause, help; mute in operate (there is nothing to pick on a clock).
    ``span``: the weather page's graphs show this many hours (``-`` / ``+`` change it)."""
    out: list[Hint] = [("< >", "page", 3), ("Space", "pause", 4), ("1-9", "page", 7)]
    if span is not None:
        out.insert(0, ("- +", f"span {span} h", 1))
    if pages > 9:
        out.append((key_text(goto_key or GOTO_DEFAULT), "pages", 8))
    if _RANK.get(mode, 0) >= _RANK[OPERATE]:
        out.append(("m", "mute", 6))
    return out + [("?", "help", 0)]


def hints_for(context: str, mode: str, *, chooser: bool = False, can_step: bool = False, pages: int = 0,
              graphics: bool = False, flight: bool = False, control: bool = False,
              focus: str = "map", reset: bool = False, goto_key: str | None = None) -> list[Hint]:
    """Only keys that work in this mode and context, in display order. ``graphics``: the page is a picture, so the
    keys that need a text layer (select, box, details, dashboard, help, ack) are left out. ``flight``: a flight is
    selected on the radar (Enter follows it, Esc clears). ``reset``: the radar shows a remembered zoom/pan (Esc resets it
    outside radar control). ``control``: radar control is on; ``focus``: "map" | "list"
    in control (#185)."""
    if graphics and not control:
        out = [("Enter", "radar control", 1), ("</>", "page", 2), ("+/-", "zoom", 3), ("F2-F11", "follow n", 9)]
        if flight:
            out.append(("Esc", "release", 2))
        elif reset:
            out.append(("Esc", "reset view", 2))
        if pages > 9:
            out.append((key_text(goto_key or GOTO_DEFAULT), "pages", 7))
        return out + [("Space", "pause", 4), ("?", "help", 0)]
    if graphics:
        # ranks: a higher rank is dropped first on a narrow picture
        if focus == "list":
            out = [("Tab", "map", 1), ("^v", "select", 1)]
            if flight:
                out.append(("Enter", "follow", 1))
            out += [("Esc", "clear" if flight else "back", 1), ("+/-", "zoom", 3), ("0", "reset", 5), ("s", "sweep", 6),
                    ("< >", "page", 2)]
        else:
            out = [("Tab", "list", 1), ("<^v>", "pan", 1), ("+/-", "zoom", 2), ("0", "reset", 3)]
            if flight:
                out.append(("Enter", "follow", 2))
            out += [("Esc", "clear" if flight else "back", 1), ("s", "sweep", 6), ("< >", "page", 2)]
        if _RANK.get(mode, 0) >= _RANK[OPERATE]:
            out.append(("m", "mute", 7))
        return out + [("F2-F11", "follow n", 9), ("Space", "pause", 6), ("?", "help", 0)]
    op = _RANK.get(mode, 0) >= _RANK[OPERATE]
    if context == PAGE:
        out: list[Hint] = [("</>", "page", 1), ("^v", "select", 2), ("Tab", "box", 6), ("Enter", "details", 3)]
        if op:
            out += [("a", "ack", 4), ("m", "mute", 5)]
        out += [("Space", "pause", 7), ("1-9", "page", 8)]
        if chooser:
            out.append(("d", "dashboard", 9))
        if pages > 9:  # the digits reach only nine pages (#232)
            out.append((key_text(goto_key or GOTO_DEFAULT), "pages", 7))
        out.append(("?", "help", 0))
        return out
    if context == GOTO:
        return [("Enter", "go", 1), ("^v", "choose", 2), ("0-9", "number", 3), ("Esc", "close", 0)]
    if context == CONFIRM:
        return [("Enter", "yes", 0), ("other", "no", 1)]
    if context == CHOOSER:
        return [("Enter", "show", 1), ("^v", "choose", 2), ("Esc", "close", 0)]
    if context == BOARD:
        out = [("Esc", "close", 0), ("^v", "field", 1)]
        return out + ([("+/-", "change", 2), ("u", "undo", 3)] if op else [])
    if context == DUE:
        out = [("Esc", "close", 0), ("^v", "row", 1)]
        return out + ([("d", "done", 2), ("u", "undo", 3)] if op else [])
    out = [("Esc", "close", 0), ("^v", "scroll", 1)]
    if context == PROBLEM:
        out.append(("</>", "step", 2))
        if op:
            out.append(("a", "ack", 3))
    return out


_WAKE_ROW = ("b", "screen off (any key turns it back on)")


def photo_hints(mode: str, *, manual: bool = False, pages: int = 0, goto_key: str | None = None) -> list[Hint]:
    """Keys on a photo page. ``manual``: this display left the automatic show (Esc returns)."""
    out: list[Hint] = [("^v", "photo", 1), ("Enter", "details", 3), ("- +", "whole/fill", 5), ("Space", "pause", 2),
                       ("< >", "page", 4)]
    if manual:
        out.insert(0, ("Esc", "auto", 1))
    if pages > 9:
        out.append((key_text(goto_key or GOTO_DEFAULT), "pages", 8))
    if _RANK.get(mode, 0) >= _RANK[OPERATE]:
        out.append(("m", "mute", 6))
    return out + [("?", "help", 0)]


def gfx_key_help(mode: str, custom: Sequence[tuple[str, str]] = (), *, radar: bool = True,
                 clock: bool = False, goto_key: str | None = None, weather: bool = False,
                 photos: bool = False) -> list[tuple[str, str]]:
    """(keys, what it does) for the help drawn in a picture: a radar, or (``radar=False``) a camera page, or the clock."""
    g = goto_text(goto_key)
    if clock:
        rows = [("-  +  =", "graphs: shorter / longer span (6, 12, 24, 48 h)")] if weather else []
        if photos:
            rows = [("Up Down", "the photo before / the next one (this display only)"),
                    ("Enter", "details on / off: which photo of how many"),
                    ("-  +  =", "show the photo whole / fill the screen"),
                    ("Esc", "back to the automatic show (Space holds the photo)")]
        rows += [("Left Right  < >  p n", "previous / next page"), ("1-9", "jump to page 1-9"), (g, "list of all pages (type a number to jump)"),
                ("Space", "pause / resume rotation"), _WAKE_ROW, ("F5", "repaint this display"), ("F12  N", "identify (flash its name) · night look"),
                ("x", "dismiss the message banner"), ("?  F1  Esc", "this help / close")]
        if _RANK.get(mode, 0) >= _RANK[OPERATE]:
            rows.append(("m", "mute / unmute"))
        if custom:
            rows += [("Custom keys", "")] + list(custom)
        return rows
    if not radar:
        rows = [("Up Down", "camera pages: pick a camera (a frame shows the pick); in full screen the previous / next"),
                ("F2-F4 F6-F11", "camera pages: pick camera 1-9 (again: full screen); a custom key on the same F-key wins"),
                ("Enter", "camera pages: show the picked camera full screen, again to go back"),
                ("Esc", "camera pages: back to the grid (also ends a camera shown by a command)"),
                ("Left Right  < >  p n", "previous / next page"), ("1-9", "jump to page 1-9"), (g, "list of all pages (type a number to jump)"),
                ("Space", "pause / resume rotation"), _WAKE_ROW, ("F5", "repaint this display"), ("F12  N", "identify (flash its name) · night look"),
                ("x", "dismiss the message banner"), ("?  F1  Esc", "this help / close")]
        if _RANK.get(mode, 0) >= _RANK[OPERATE]:
            rows.append(("m", "mute / unmute"))
        if custom:
            rows += [("Custom keys", "")] + list(custom)
        return rows
    rows = [("Enter", "take radar control (the arrows then act on the radar; Left Right change the page until then)"),
            ("+  -  =", "zoom in / out (= is +), also outside control; zoom, pan and sweep are remembered per page until reset"),
            ("Tab  Shift+Tab", "in control: switch between the map and the flight list (a frame shows which)"),
            ("Arrows", "map focus: pan the view by a quarter of the range (also Shift+arrows, PgUp PgDn)"),
            ("Up Down", "list focus: select a flight; PgUp PgDn page through the list"),
            ("Enter", "in control: follow the selected flight (close range, kept centred)"),
            ("Esc", "step back: clear the follow, then the selection, then leave radar control"),
            ("0", "reset: centre on the receiver, the page's range and sweep (also Esc outside control)"),
            ("s", "sweep on / off (this display only)"),
            ("F2-F4 F6-F11", "follow flight 1-9 of the list; again or Esc: release"),
            ("<  >  p  n", "previous / next page"), ("1-9", "jump to page 1-9"), (g, "list of all pages (type a number to jump)"), ("Space", "pause / resume rotation"),
            _WAKE_ROW, ("F5", "repaint this display"), ("F12  N", "identify (flash its name) · night look"), ("x", "dismiss the message banner"),
            ("?  F1  Esc", "this help / close")]
    if _RANK.get(mode, 0) >= _RANK[OPERATE]:
        rows.append(("m", "mute / unmute"))
    if custom:
        rows += [("Custom keys", "")] + list(custom)
    return rows


def key_help(mode: str, *, chooser: bool = False, custom: Sequence[tuple[str, str]] = (),
             goto_key: str | None = None) -> list[tuple[str, str]]:
    """(keys, what it does) for the help overlay: only what this display's mode allows."""
    op = _RANK.get(mode, 0) >= _RANK[OPERATE]
    rows = [
        ("Left Right  < >  p n", "previous / next page"),
        ("1-9", "jump to page 1-9"),
        (goto_text(goto_key), "list of all pages: Up Down, Enter, or type the number (also 10 and up)"),
    ]
    if chooser:
        rows.append(("d", "choose a dashboard"))
    rows += [
        ("Tab  Shift-Tab", "focus next / previous box"),
        ("Up Down  PgUp PgDn", "select row, scroll"),
        ("Home End", "first / last row"),
        ("Enter", "details of the row or box"),
        ("Space", "pause / resume rotation"),
        _WAKE_ROW,
        ("F5", "repaint this display"), ("F12  N", "identify (flash its name) · night look"),
        ("?  F1", "this help"),
        ("Esc  q", "close, clear selection, clear focus"),
        ("x", "dismiss the message banner (Esc does too while one is shown; changing the page also does)"),
    ]
    if op:
        rows += [("a", "acknowledge the selected problem"), ("A", "acknowledge all (asks first)"),
                 ("m", "mute / unmute")]
    if custom:
        rows += [("Custom keys", "")] + list(custom)
    return rows


@dataclass(frozen=True)
class Ctx:
    """Where a key press lands: the innermost thing open (an overlay first, else the page)."""

    overlay: str | None = None

    @property
    def name(self) -> str:
        return self.overlay or PAGE


# ---- key parser for the SSH pty viewer (#266) -----------------------------------------------------------------------
# The same fixed table and rules as ``KeyParser`` of client/ttywall-tty (a test keeps them equal): the display client is
# a single stdlib-only file and cannot import this module.
KEY_SEQUENCES = {
    "[A": "up", "[B": "down", "[C": "right", "[D": "left", "OA": "up", "OB": "down", "OC": "right", "OD": "left",
    "[H": "home", "[F": "end", "OH": "home", "OF": "end", "[1~": "home", "[4~": "end", "[7~": "home", "[8~": "end",
    "[5~": "pgup", "[6~": "pgdn", "[Z": "btab",
    "[1;2A": "sup", "[1;2B": "sdown", "[1;2C": "sright", "[1;2D": "sleft",
    "[a": "sup", "[b": "sdown", "[c": "sright", "[d": "sleft",
    "[[A": "f1", "OP": "f1", "[11~": "f1", "[[E": "f5", "[15~": "f5",
    "[[B": "f2", "OQ": "f2", "[12~": "f2", "[[C": "f3", "OR": "f3", "[13~": "f3", "[[D": "f4", "OS": "f4", "[14~": "f4",
    "[17~": "f6", "[18~": "f7", "[19~": "f8", "[20~": "f9", "[21~": "f10", "[23~": "f11", "[24~": "f12",
}
KEY_SEQ_MAX = 16


class KeyParser:
    """Bytes in, key names out (the names of ``NAMES``). Control bytes, bytes above 0x7E, unknown sequences and
    Alt-chords are dropped, an unknown escape sequence is swallowed up to its final byte. ``timeout`` turns a lone ESC
    into ``esc`` and drops an unfinished sequence."""

    def __init__(self) -> None:
        self._seq: bytearray | None = None

    @property
    def pending(self) -> bool:
        return self._seq is not None

    def feed(self, data: bytes) -> list[str]:
        out: list[str] = []
        for b in data:
            if self._seq is not None and b == 0x1B:
                self._seq = bytearray()
                continue
            if self._seq is not None:
                self._seq.append(b)
                r = self._step()
                if r is not None:
                    self._seq = None
                    if r:
                        out.append(r)
                continue
            if b == 0x1B:
                self._seq = bytearray()
            elif b in (0x0D, 0x0A):
                out.append("enter")
            elif b == 0x09:
                out.append("tab")
            elif b == 0x20:
                out.append("space")
            elif 0x21 <= b <= 0x7E and chr(b) in NAMES:
                out.append(chr(b))
        return out

    def _step(self) -> str | None:
        q = bytes(self._seq or b"")
        t = q.decode("latin-1")
        if t in KEY_SEQUENCES:
            return KEY_SEQUENCES[t]
        c = q[0]
        if c == 0x1B:
            self._seq = bytearray()
            return None
        if c == 0x5B:
            if len(q) >= 2 and q[1] == 0x5B:
                return "" if len(q) >= 3 else None
            last = q[-1]
            if len(q) > 1 and 0x40 <= last <= 0x7E:
                return ""
            if len(q) > KEY_SEQ_MAX or (len(q) > 1 and not 0x20 <= last <= 0x3F):
                return ""
            return None
        if c == 0x4F:
            return "" if len(q) >= 2 else None
        return ""

    def timeout(self) -> list[str]:
        if self._seq is None:
            return []
        lone = not self._seq
        self._seq = None
        return ["esc"] if lone else []
