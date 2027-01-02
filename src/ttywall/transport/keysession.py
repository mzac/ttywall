"""Per-display keyboard state and dispatch (docs/architecture.md 17.8).

``KeyState`` is the view state of one attached display (focus, selection, scroll, open overlay, hint and message
timers, hold and pause deadlines, wake bookkeeping, the rate bucket). It lives in memory only: never persisted,
gone on disconnect. ``Keyboard`` turns key names into actions (``core.keyboard``), runs them through the
controller with origin ``keyboard`` and draws the layer over the page the registry rendered. All clocks are the
registry's (injectable), so the timers are testable.
"""

from __future__ import annotations

import dataclasses
import logging
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

from ttywall.config import KeyboardConfig
from ttywall.core import dashboards as dash
from ttywall.core import games
from ttywall.core import keyboard as K
from ttywall.core.games.maze import Maze
from ttywall.core.games.paddle import Paddle
from ttywall.core.games.snake import OVER, PAUSED, READY, RUNNING, Snake
from ttywall.core.problemgroups import GROUP_PREFIX, ProblemGroup, find_group, group_problems
from ttywall.core.severity import Severity
from ttywall.core.state import Problem
from ttywall.render import overlays as O
from ttywall.render.cells import BoxMark, Grid
from ttywall.render.gamewidget import GAMES_OFF, field_size

if TYPE_CHECKING:  # pragma: no cover
    from ttywall.transport.viewers import Viewer, ViewerRegistry

log = logging.getLogger(__name__)

RATE = 30.0  # keys a second the server accepts, burst 60 (wire.md 4.3)
BURST = 60.0
MESSAGE_SECONDS = 3.0
COUNTER_SECONDS = 15.0  # a typed order number is forgotten after this (#818)
PAUSE_MAX = 3600.0  # a forgotten pause ends by itself
REPAINT_GAP = 2.0
GOTO_TYPE_GAP = 0.8  # go-to list: seconds a typed digit waits for a second one (#232)
DUE_REPEAT = 1.0  # seconds: a "d" this soon after the last one is the key repeating (#993)
WAKE_RESULTS = ("accepted", "ignored", "rate_limited")


@dataclass
class Overlay:
    kind: str
    scroll: int = 0
    problem_key: str = ""
    problem: Problem | None = None  # the last version seen, kept when it resolves while open
    resolved_at: float | None = None
    box: int = -1
    index: int = 0  # chooser
    choices: tuple[str, ...] = ()
    count: int = 0  # confirmation
    ack_keys: tuple[str, ...] = ()  # confirmation of a group: the problems to acknowledge (empty: all unacked)
    what: str = ""  # confirmation of a group: its label
    group: ProblemGroup | None = None  # details of a grouped row: the last version seen
    typed: str = ""  # go-to list: the digits typed so far
    typed_at: float = 0.0  # ... and when the last one came


GFX_VIEW_IDLE = 120.0  # a zoomed, panned or sweep-toggled radar view is gone after this long without a key
PAN_LIMIT_KM = 1500.0
ZOOM_KM = (10.0, 25.0, 50.0, 100.0, 150.0, 200.0, 300.0, 400.0)  # steps of the radar zoom in km ...
ZOOM_NM = (5.0, 10.0, 25.0, 50.0, 80.0, 100.0, 150.0, 200.0, 250.0)  # ... and in nautical miles (aviation units)
NM_KM = 1.852
FOLLOW_KM = 25.0  # a follow zooms to this range (10 NM in aviation units), or keeps the current one if closer
LOST_NOTE_S = 4.0
VIEW_SAVE_EVERY = 1.0  # seconds between database writes of the radar view while keys keep changing it (#365)


def zoom_step(cur_km: float, direction: int, units: str = "metric") -> float:
    """The next range step (km) in or out (+1 = in) from ``cur_km``: the nearest step that is really smaller (in) or
    larger (out); at the end of the table the end stays."""
    unit = NM_KM if units == "aviation" else 1.0
    steps = [v * unit for v in (ZOOM_NM if units == "aviation" else ZOOM_KM)]
    if direction > 0:
        lower = [v for v in steps if v < cur_km * 0.99]
        return lower[-1] if lower else steps[0]
    higher = [v for v in steps if v > cur_km * 1.01]
    return higher[0] if higher else steps[-1]


@dataclass
class GfxView:
    """View state of a radar picture on one display. Range, pan and sweep (``view()``) are remembered per display and
    page in the runtime state until reset (#339); the selection, follow and radar control are live interaction: gone on
    page change and after GFX_VIEW_IDLE."""

    range_km: float | None = None  # None = the page's range
    de: float = 0.0  # centre of the view, km east / north of the receiver
    dn: float = 0.0
    sweep: bool | None = None  # None = the page's option
    at: float = 0.0  # time of the last key that changed it
    sel: str = ""  # the selected flight's hex (survives a re-sorted list)
    sel_cs: str = ""  # its callsign as last seen, for the "lost" note
    control: bool = False  # radar control (Enter): the arrows select and pan; off, they change the page
    focus: str = "map"  # in radar control: "map" (all arrows pan) or "list" (Up/Down select); Tab switches (#185)
    follow: bool = False  # the view's centre is the selected flight (the scene moves it)
    pre: tuple[float | None, float, float] | None = None  # (range, de, dn) before the follow, back on Esc
    pick: int = 0  # the F-key number that started this follow (#443), 0 = Enter did: pressed again it releases

    def view(self) -> tuple[float | None, float, float, bool | None]:
        return (self.range_km, self.de, self.dn, self.sweep)

    def view_default(self) -> bool:
        return self.range_km is None and not self.de and not self.dn and self.sweep is None

    def live_default(self) -> bool:
        return not self.sel and not self.follow and not self.control

    def is_default(self) -> bool:
        return self.view_default() and self.live_default()


@dataclass
class CamView:
    """View state of a camera page on one display: the highlighted tile and whether it fills the picture. Never saved,
    gone on page change and after the keyboard's idle time."""

    sel: int | None = None  # index of the camera in the page's list
    full: bool = False
    at: float = 0.0

    def is_default(self) -> bool:
        return self.sel is None and not self.full


@dataclass
class WxView:
    """View state of a weather page on one display: the span of the graphs in hours (#623). Never saved, gone on page
    change and after the keyboard's idle time."""

    hours: int | None = None  # None: the page's own
    at: float = 0.0

    def is_default(self) -> bool:
        return self.hours is None


@dataclass
class NewsView:
    """View state of a news page on one display (#903): the story picked with Up/Down and whether it is open. Never
    saved, gone on page change and after the keyboard's idle time."""

    sel: str | None = None  # the story's key; None: the lead changes by itself
    open: bool = False
    at: float = 0.0


@dataclass
class PhotoView:
    """What one display did to a photo page (#905): the details label, whole or filled, a view of its own of the
    slideshow (``browse``) and whether that is paused. Never saved, gone on page change and after the idle time."""

    details: bool = False
    fit: str = ""  # "fit" | "fill" instead of the page's layout
    browse: bool = False
    paused: bool = False  # the view holds its picture while the rotation is paused
    at: float = 0.0

    def is_default(self) -> bool:
        return not (self.details or self.fit or self.browse)


GAME_IDLE = 120.0  # a game ends after this long without a key (#604)


@dataclass
class GameSession:
    """The game of one display on a game page (#604): gone on page change, resize and after ``GAME_IDLE`` without a key."""

    page: str
    size: tuple[int, int]
    engine: Any
    last_key: float = 0.0
    next_tick: float = 0.0
    why: str = ""  # "problem" | "message" | "screen": the server paused it
    crits: frozenset = frozenset()  # the unacknowledged crit problems the player has seen: only a new one pauses


@dataclass
class KeyState:
    cfg: KeyboardConfig
    sent: frozenset[str] = frozenset()  # the names the client was asked for
    last_key: float | None = None
    last_key_wall: float | None = None  # wall-clock time of the last key, for the Displays page
    focus: int | None = None  # BoxMark.index
    sel: dict[int, str] = field(default_factory=dict)  # box -> item key
    sel_idx: dict[int, int] = field(default_factory=dict)  # box -> where it was, to follow a vanished item
    scroll: dict[int, int] = field(default_factory=dict)
    overlay: Overlay | None = None
    message: str = ""
    message_until: float = 0.0
    hold_until: float = 0.0
    paused_until: float = 0.0
    wake: tuple[str, float] | None = None  # (by, at) of the screen-on command this keyboard gave
    wake_deadline: float = 0.0
    tokens: float = BURST
    token_at: float = 0.0
    last_repaint: float = -1e9
    page_seen: str = ""
    dashboard_seen: str = ""
    active_seen: bool = False
    counts: dict[str, int] = field(default_factory=lambda: {r: 0 for r in WAKE_RESULTS})
    gfx: GfxView = field(default_factory=GfxView)
    cam: CamView = field(default_factory=CamView)
    wx: WxView = field(default_factory=WxView)
    news: NewsView = field(default_factory=NewsView)
    photo: PhotoView = field(default_factory=PhotoView)
    game: GameSession | None = None
    home_swap_until: float = 0.0  # a household: "w" was pressed, a number follows (#825)
    due_done_at: float = -1e9  # due dates: the last "d" (a key that repeats must not mark one date after another, #993)
    score_reset_until: float = 0.0  # a scoreboard: the second "r" resets (#813)
    counter_typed: str = ""  # a counter: the order number typed so far (#818) ...
    counter_until: float = 0.0  # ... forgotten after this
    counter_reset_until: float = 0.0
    view_saved: float = -1e9  # when the radar view was last written to the database
    view_unsaved: bool = False

    def active(self, now: float) -> bool:
        return self.last_key is not None and now - self.last_key < self.cfg.idle

    def paused(self, now: float) -> bool:
        return now < self.paused_until

    def held(self, now: float) -> bool:
        return self.paused(now) or now < self.hold_until

    def has_view(self) -> bool:
        return bool(self.overlay or self.focus is not None or self.sel or any(self.scroll.values()))

    def clear_view(self) -> None:
        self.overlay, self.focus = None, None
        self.sel.clear()
        self.sel_idx.clear()
        self.scroll.clear()


class Keyboard:
    """Key dispatch and the layer drawn over a page. One per registry."""

    def __init__(self, reg: "ViewerRegistry") -> None:
        self.reg = reg
        m = reg.metrics
        self._m_keys = m.counter("ttywall_display_keys_total", "Key presses received from displays",
                                 ["display", "result"])

    # ---- configuration ---------------------------------------------------------------------------------------

    def config_for(self, display_id: str) -> KeyboardConfig:
        display_id = self.reg.lead_of(display_id)  # a wall has one keyboard setting: the lead's (#134)
        if display_id.startswith(K.VIEWER_PREFIX):  # an SSH pty viewer: the mode is that of its viewer key (#266)
            mode = self.reg.viewer_modes().get(display_id[len(K.VIEWER_PREFIX):], K.OFF)
            return KeyboardConfig(mode=mode if mode in K.MODES else K.OFF)
        d = self.reg.config.displays.get(display_id)
        return d.keyboard if d is not None else KeyboardConfig()

    def reachable(self, v: "Viewer", cfg: KeyboardConfig | None = None) -> tuple[str, ...]:
        """Dashboards the chooser offers: the one in force, then those the administrator listed."""
        cfg = cfg or self.config_for(v.display_id)
        cur = self.reg.dashboard_for(v.display_id)
        names = ([cur.id] if cur else []) + [n for n in cfg.dashboards if n in self.reg.config.dashboards]
        return tuple(dict.fromkeys(names))

    def bindings(self, v: "Viewer", cfg: KeyboardConfig | None = None) -> dict[str, K.KeyBinding]:
        """The custom keys of this display now (#155): those of the dashboard in force, the display's own win per key."""
        cfg = cfg or self.config_for(v.display_id)
        d = self.reg.dashboard_for(v.display_id)
        out = {**(d.keys if d else {}), **cfg.keys}
        out.pop(self.goto_key(v, cfg), None)  # the go-to key was chosen last: it is not also a custom key
        return out

    def goto_key(self, v: "Viewer", cfg: KeyboardConfig | None = None) -> str | None:
        """The extra key for the go-to list (#273): the display's own, else the dashboard's; ``G`` always works. The
        display wins per key: a custom key of the display on the dashboard's go-to key keeps that key."""
        cfg = cfg or self.config_for(v.display_id)
        if cfg.goto_key:
            return cfg.goto_key
        d = self.reg.dashboard_for(v.display_id)
        g = d.goto_key if d else None
        return None if g in cfg.keys else g

    def _names(self, v: "Viewer", cfg: KeyboardConfig) -> list[str]:
        names = K.keys_for(cfg.mode, chooser=len(self.reachable(v, cfg)) > 1, custom=(*self.bindings(v, cfg), *((g,) if (g := self.goto_key(v, cfg)) else ())))
        if cfg.mode == K.OPERATE and self.score_target(v) is not None:  # a scoreboard page (#813)
            keep = list(dict.fromkeys((*K.SCORE_KEYS, *names)))[:K.MAX_SEND]
            names = sorted(keep, key=lambda k: (k not in K.SPECIAL, k))
        if cfg.mode == K.OPERATE and self.school_target(v) is not None:  # a school day page (#822)
            keep = list(dict.fromkeys((*K.SCHOOL_KEYS, *names)))[:K.MAX_SEND]
            names = sorted(keep, key=lambda k: (k not in K.SPECIAL, k))
        if cfg.mode == K.OPERATE and self.household_target(v) is not None:  # a household page (#825)
            keep = list(dict.fromkeys((*K.HOUSEHOLD_KEYS, *names)))[:K.MAX_SEND]
            names = sorted(keep, key=lambda k: (k not in K.SPECIAL, k))
        if cfg.mode == K.OPERATE and self.counter_target(v) is not None:  # a counter page (#818)
            keep = list(dict.fromkeys((*K.COUNTER_KEYS, *names)))[:K.MAX_SEND]
            names = sorted(keep, key=lambda k: (k not in K.SPECIAL, k))
        if cfg.mode in (K.NAVIGATE, K.OPERATE) and self.game_opts(v) is not None:  # a game page needs WASD and friends (#604)
            keep = list(dict.fromkeys((*sorted(K.GAME_KEYS), *names)))[:K.MAX_SEND]  # the game's keys come first
            names = sorted(keep, key=lambda k: (k not in K.SPECIAL, k))
        return names

    def attach(self, v: "Viewer") -> None:
        """At attach and when the setting changed: (re)create the state and ask the client for the keys."""
        cfg = self.config_for(v.display_id)
        if "keys" not in v.caps or cfg.mode == K.OFF:
            v.keys = None
            if "keys" in v.caps and v.send_control and v.sent_keys:
                v.sent_keys = ()
                v.sent_any = False
                self.reg._safe_control(v, {"keys": {"send": []}})
            return
        names = self._names(v, cfg)
        old = v.keys
        peers = self.reg._wall_peers(v)
        if old is not None and any(m.keys is old and not any(m is p for p in peers) for m in self.reg.viewers() if m is not v):
            old = None  # the wall it shared this state with is gone: two displays never move each other's selection
        ks = next((m.keys for m in peers  # the members of a wall share one view state (#134)
                   if m is not v and m.keys is not None and m.keys.cfg == cfg), None)
        if ks is not None:
            ks.sent = frozenset(names)
        else:
            ks = KeyState(cfg=cfg, sent=frozenset(names), tokens=BURST, token_at=self.reg.clock())
            if old is not None and old.cfg.mode == cfg.mode:
                ks.__dict__.update({k: val for k, val in old.__dict__.items() if k not in ("cfg", "sent")})
        v.keys = ks
        if tuple(names) != v.sent_keys:
            v.sent_keys = tuple(names)
            if v.send_control:  # a pty viewer has no control channel: it parses every key itself
                v.sent_any = False  # a frame without "any" switches it off: sync_any sends it again
                self.reg._safe_control(v, {"keys": {"send": names}})

    def sync_any(self, v: "Viewer") -> None:
        """While a screensaver shows, ask the client for every key press (``K "any"``, wire 4.3a), whatever the keyboard
        setting; stop asking when it ends. Only to a client with ``keys`` and a control channel (an older one never
        sends it: its saver ends on the keys of the display's key set only). The frame repeats ``send`` because
        an older client reads that field and would otherwise clear its key set."""
        want = v.saver is not None and "keys" in v.caps and bool(v.send_control)
        if want == v.sent_any:
            return
        v.sent_any = want
        self.reg._safe_control(v, {"keys": {"send": list(v.sent_keys), "any": want}})

    def detach(self, v: "Viewer") -> None:
        v.keys = None

    # ---- a key arrives ---------------------------------------------------------------------------------------

    def origin(self, v: "Viewer") -> str:
        return f"keyboard at {v.label or v.display_id}"

    def actor(self, v: "Viewer") -> str:
        return f"display {v.label or v.display_id} keyboard"

    def _audit(self, v: "Viewer", action: str, target: str | None = None) -> None:
        if self.reg.audit is not None:
            try:
                self.reg.audit(self.actor(v), action, target)
            except Exception:  # noqa: BLE001 - never let the audit log break a key press
                log.exception("audit failed")

    def on_key(self, v: "Viewer", name: str) -> str:
        """Handle one key name from the client; returns ``accepted``, ``ignored`` or ``rate_limited``."""
        if name == "any":  # wire 4.3a: a key press of no name, sent only while a saver shows
            if v.saver is None or "keys" not in v.caps:
                return self._count(v, "ignored")
            self._count(v, "accepted")
            self.reg.end_saver(v)  # with interrupt_on lacking "key" the saver stays: nothing to redraw
            if v.saver is None:
                self.reg._wake.set()
            return "accepted"
        ks = v.keys
        if ks is None or ks.cfg.mode == K.OFF or name not in ks.sent or name not in K.NAMES:
            return self._count(v, "ignored")
        dark = not v.screen_on
        v = self.reg.keyboard_host(v)  # a key on any member of a wall acts on the whole wall (#134)
        now = self.reg.clock()
        ks.tokens = min(BURST, ks.tokens + (now - ks.token_at) * RATE)
        ks.token_at = now
        if ks.tokens < 1.0:
            return self._count(v, "rate_limited")
        ks.tokens -= 1.0
        self._count(v, "accepted")
        was_active = ks.active(now)
        ks.last_key = now
        ks.last_key_wall = time.time()
        if dark or not v.screen_on:
            self._wake(v, ks, now)
            self._poke(v, was_active)
            return "accepted"
        if ks.wake is not None and ks.cfg.wake_for > 0:
            ks.wake_deadline = now + ks.cfg.wake_for
        if ks.cfg.hold > 0 and not ks.paused(now):
            ks.hold_until = now + ks.cfg.hold
        if self.reg.end_saver(v):  # a screensaver (#89): any key ends it and is not passed on
            self._poke(v, was_active)
            return "accepted"
        self._sync_view(v, ks)
        self.dispatch(v, ks, name, now)
        self._poke(v, was_active)
        return "accepted"

    def _count(self, v: "Viewer", result: str) -> str:
        self._m_keys.inc(display=v.display_id, result=result)
        if v.keys is not None:
            v.keys.counts[result] = v.keys.counts.get(result, 0) + 1
        return result

    def _poke(self, v: "Viewer", was_active: bool) -> None:
        """A keyboard became active (MQTT "Keyboard active") or the picture changed: wake the render loop."""
        if not was_active:
            self.reg.store.notify()
        self.reg._wake.set()

    def _displays(self, v: "Viewer") -> list[str]:
        """What a keyboard command acts on: the display, or every member of its wall."""
        wall = self.reg.wall_for(v.display_id)
        return wall.members() if wall is not None else [v.display_id]

    def _screen(self, v: "Viewer", on: bool, by: str, at: float | None = None) -> None:
        for d in self._displays(v):
            self.reg.command_by_keyboard(lambda c, d=d: c.set_screen(d, on, by=by, **({} if at is None else {"at": at})))

    def _wake(self, v: "Viewer", ks: KeyState, now: float) -> None:
        if not ks.cfg.wake:
            return
        by = self.origin(v)
        ks.wake = (by, now)
        ks.wake_deadline = now + ks.cfg.wake_for if ks.cfg.wake_for > 0 else 0.0
        self._screen(v, True, by, now)
        self._audit(v, "screen_on", v.display_id)

    # ---- timers ----------------------------------------------------------------------------------------------

    def tick(self, v: "Viewer", now: float) -> None:
        ks = v.keys
        if ks is None:
            return
        if ks.sent != frozenset(self._names(v, ks.cfg)):  # the dashboard changed: other custom keys (#155)
            for m in self.reg._wall_peers(v):
                self.attach(m)
            ks = v.keys
            if ks is None:
                return
        self._sync_view(v, ks)
        self.gfx_view(v, now)
        self.cam_view(v, now)
        self._goto_tick(v, ks, now)
        if ks.last_key is not None and now - ks.last_key >= ks.cfg.idle and (ks.has_view() or ks.message):
            ks.clear_view()
            ks.message = ""
        if ks.message and now >= ks.message_until:
            ks.message = ""
        if ks.paused_until and now >= ks.paused_until:
            ks.paused_until = 0.0
        if ks.wake is not None and ks.wake_deadline and now >= ks.wake_deadline:
            by, at = ks.wake
            ks.wake, ks.wake_deadline = None, 0.0
            prov = self.reg.store.display_prov(v.display_id).get("screen")
            if prov and prov.get("by") == by and prov.get("at") == at and v.screen_on:
                # nobody said anything about the screen since the keyboard woke it: end the wake (17.8)
                self._screen(v, False, by)
                self._audit(v, "screen_off", v.display_id)
        active = ks.active(now)
        if active != ks.active_seen:
            ks.active_seen = active
            self.reg.store.notify()

    def _sync_view(self, v: "Viewer", ks: KeyState) -> None:
        """View state is gone whenever the display's page or dashboard changes, for any reason."""
        d = self.reg.dashboard_for(v.display_id)
        did = d.id if d else ""
        if ks.page_seen != v.page or ks.dashboard_seen != did:
            if ks.view_unsaved:  # a view changed just before the page did: write it now, not at the next radar render
                self.reg.store.flush_radar_views()
                ks.view_saved, ks.view_unsaved = self.reg.clock(), False
            if ks.page_seen or ks.dashboard_seen:
                ks.clear_view()
                ks.gfx = GfxView()
                ks.cam = CamView()
                ks.wx = WxView()
                ks.news = NewsView()
                ks.photo = PhotoView()
                ks.game = None
            ks.page_seen, ks.dashboard_seen = v.page, did
            self._restore_view(v, ks)

    def _restore_view(self, v: "Viewer", ks: KeyState) -> None:
        """Take the remembered radar view of this display and page (#339)."""
        saved = self.reg.store.radar_view(v.display_id, v.page) if v.page else None
        if saved is not None:
            ks.gfx.range_km, ks.gfx.de, ks.gfx.dn, ks.gfx.sweep = saved

    def _remember_view(self, v: "Viewer", ks: KeyState) -> None:
        """Save the view after a key that may have changed it. A follow's own zoom is not saved (the view from before
        stays remembered); a view equal to the page's default is forgotten."""
        if ks.gfx.follow or not v.page:
            return
        g = ks.gfx
        now = self.reg.clock()
        quick = now - ks.view_saved < VIEW_SAVE_EVERY  # a held pan key: memory now, the database about once a second
        self.reg.store.set_radar_view(v.display_id, v.page, None if g.view_default() else g.view(), save=not quick)
        if quick:
            ks.view_unsaved = True
        else:
            ks.view_saved, ks.view_unsaved = now, False

    def keyboard_active(self, v: "Viewer | None") -> bool:
        return bool(v is not None and v.keys is not None and v.keys.active(self.reg.clock()))

    # ---- dispatch --------------------------------------------------------------------------------------------

    def _say(self, ks: KeyState, text: str, now: float) -> None:
        ks.message, ks.message_until = text, now + MESSAGE_SECONDS

    def _marks(self, v: "Viewer") -> list[BoxMark]:
        return list(v.marks or [])

    def _focusable(self, v: "Viewer") -> list[BoxMark]:
        """Every box on the page, in reading order: Tab reaches clocks and summaries too (Enter shows the box's
        details); arrows select rows only in boxes that list items."""
        return sorted(self._marks(v), key=lambda m: (m.y, m.x, m.index))

    def _mark(self, v: "Viewer", index: int | None) -> BoxMark | None:
        return next((m for m in self._marks(v) if m.index == index), None) if index is not None else None

    @staticmethod
    def picture(v: "Viewer") -> str | None:
        """What the display shows as pixels: "radar" (a radar picture with its own keys), "cameras" (a camera
        page: a picture without radar keys), "clock" (the studio clock, the weather scene and the source pages: page keys only) or None (a text page; a text page with pixel boxes is a text page)."""
        if getattr(v, "gfx_pump", None) is None:
            return None
        key = getattr(v, "gfx_key", None)
        kind = key[0] if isinstance(key, tuple) and key else None
        if kind == "layer":
            return None
        return "cameras" if kind == "cameras" else "clock" if kind in ("studioclock", "weather", "page") else "radar"

    @staticmethod
    def is_weather(v: "Viewer") -> bool:
        """The display shows the weather scene as pixels."""
        key = getattr(v, "gfx_key", None)
        return getattr(v, "gfx_pump", None) is not None and isinstance(key, tuple) and bool(key) and key[0] == "weather"

    @staticmethod
    def is_photos(v: "Viewer") -> bool:
        """The display shows a photo page as pixels."""
        key = getattr(v, "gfx_key", None)
        return (getattr(v, "gfx_pump", None) is not None and isinstance(key, tuple)
                and key[:2] == ("page", "photos"))

    # -- photo pages (#905): this display's own view
    def photo_view(self, v: "Viewer", now: float) -> PhotoView:
        ks = v.keys
        if ks is None:
            return PhotoView()
        pv = ks.photo
        if not pv.is_default() and now - pv.at >= ks.cfg.idle and not (pv.paused and ks.paused(now)):
            ks.photo = PhotoView()
        return ks.photo

    def _photo_touch(self, v, ks, now) -> PhotoView:
        self.photo_view(v, now)
        ks.photo.at = now
        return ks.photo

    def _photo_browse(self, v, ks, now) -> bool:
        """Give this display its own view of the slideshow; says why when it cannot."""
        pv = self._photo_touch(v, ks, now)
        args = self.reg.photo_args(v)
        why = "none" if args is None else self.reg.photos.browse(self.reg.lead_of(v.display_id), *args)
        if why:
            self._say(ks, "no photo yet" if why == "none" else "too many slideshows", now)
            return False
        pv.browse = True
        return True

    def _photo_step(self, v, ks, now, d: int) -> None:
        if self._photo_browse(v, ks, now) and not self.reg.photos.step(self.reg.lead_of(v.display_id), d):
            self._say(ks, "no earlier photo", now)

    def _do_photo_prev(self, v, ks, now, a) -> None:
        self._photo_step(v, ks, now, -1)

    def _do_photo_next(self, v, ks, now, a) -> None:
        self._photo_step(v, ks, now, 1)

    def _do_photo_details(self, v, ks, now, a) -> None:
        pv = self._photo_touch(v, ks, now)
        pv.details = not pv.details

    def _photo_fit(self, v, ks, now, fit: str) -> None:
        args = self.reg.photo_args(v)
        if args is not None and args[4]:
            self._say(ks, "not with several photos", now)
            return
        self._photo_touch(v, ks, now).fit = fit

    def _do_photo_fit(self, v, ks, now, a) -> None:
        self._photo_fit(v, ks, now, "fit")

    def _do_photo_fill(self, v, ks, now, a) -> None:
        self._photo_fit(v, ks, now, "fill")

    def _do_photo_back(self, v, ks, now, a) -> None:
        if ks.photo.paused and ks.paused(now):
            self._do_pause(v, ks, now, "pause")
        ks.photo = PhotoView()
        if self.reg.photos is not None:
            self.reg.photos.end_view(self.reg.lead_of(v.display_id))
        self._say(ks, "automatic show", now)

    def dispatch(self, v: "Viewer", ks: KeyState, name: str, now: float) -> None:
        mode = ks.cfg.mode
        pic = self.picture(v)
        gfx = pic is not None
        radar = pic == "radar"
        self._sync_view(v, ks)
        ctl = radar and self.gfx_view(v, now).control
        cam = self.cam_state(v, now) if pic == "cameras" else None
        if ctl:
            ks.gfx.at = now  # any key in radar control keeps it (GFX_VIEW_IDLE counts from the last key)
        if ks.overlay is not None and gfx and ks.overlay.kind not in (K.HELP, K.GOTO):
            ks.overlay = None  # a picture draws only the help: never act on an overlay the viewer cannot see
        ov = ks.overlay
        ctx = ov.kind if ov else K.PAGE
        if ctx == K.BOX and self._board_box(v, ov.box) is not None:
            ctx = K.DUE if self._is_due(v, ov.box) else K.BOARD  # the same overlay, other keys
        if ctx == K.PAGE and not gfx and (gst := self.game_state(v)) is not None:
            act = K.game_action(name, gst, self.game_opts(v)["name"])
            if act is not None and not (name == "esc" and v.msg_banner):  # Esc first puts a message banner away
                self._do_game(v, ks, now, act)
                return
        if ctx == K.PAGE and mode in (K.NAVIGATE, K.OPERATE) and name in K.NEWS_KEYS \
                and (nw := self.news_target(v)) is not None and self._do_news(v, ks, now, nw, name):
            return
        if ctx == K.PAGE and mode == K.OPERATE and name in K.SCORE_KEYS and (sb := self.score_target(v)) is not None:
            self._do_score(v, ks, now, sb, name)
            return
        if ctx == K.PAGE and mode == K.OPERATE and name in K.SCHOOL_KEYS and (sd := self.school_target(v)) is not None:
            self._do_school(v, ks, now, sd, name)
            return
        if ctx == K.PAGE and mode == K.OPERATE and name in K.HOUSEHOLD_KEYS \
                and (hh := self.household_target(v)) is not None:
            self._do_household(v, ks, now, hh, name)
            return
        if ctx == K.PAGE and mode == K.OPERATE and (ct := self.counter_target(v)) is not None:
            if name in K.COUNTER_KEYS:
                self._do_counter(v, ks, now, ct, name)
                return
            if name == "esc" and ks.counter_typed and now < ks.counter_until and not v.msg_banner:
                ks.counter_typed = ""
                self._say(ks, "number forgotten", now)
                return
        if ctx == K.PAGE:
            b = self.bindings(v, ks.cfg).get(name)
            if b is not None:
                self._do_custom(v, ks, now, name, b)
                return
        if ctx == K.PAGE and name in K.FKEY_DEFAULTS and (fa := K.fkey_action(name, cam=cam, radar=radar)):
            self._do_fkey(v, ks, now, name, fa)  # a custom key on this F-key was handled above
            return
        if ctx == K.PAGE and name == self.goto_key(v, ks.cfg):
            action = "goto"
        elif ctx == K.CONFIRM:
            action = K.resolve(name, ctx) or "no"
        else:
            action = K.resolve(name, ctx, graphics=radar, control=ctl, cam=cam, banner=bool(v.msg_banner),
                               focus=ks.gfx.focus if ctl else "map", weather=self.is_weather(v),
                               selected=radar and bool(ks.gfx.sel),
                               photo=None if not self.is_photos(v) else
                               "auto" if self.photo_view(v, now).is_default() else "manual")
        if action is None or not K.allowed(mode, action) and action not in ("no",):
            return
        if not radar and action in K.GFX_ACTIONS:
            return
        if ctx == K.PAGE and action in K.TEXT_ONLY and gfx:
            self._say(ks, "text pages only", now)  # a picture has no selection, boxes or details layer
            return
        if action.startswith("goto_digit_"):
            self._goto_digit(v, ks, now, action[-1])
            return
        getattr(self, "_do_" + (action if not action.startswith("page_") or action in ("page_prev", "page_next")
                                else "page_n"))(v, ks, now, action)
        if radar and action in K.GFX_ACTIONS:
            self._remember_view(v, ks)

    # -- custom keys (#155)
    def _do_custom(self, v, ks, now, key: str, b: K.KeyBinding) -> None:
        """A bound key: the same controller calls as MQTT and the web, origin keyboard (latest command wins)."""
        did, by = v.display_id, self.origin(v)
        if b.kind == "page":
            if b.arg not in self.reg.pages_for(did):
                self._say(ks, f"no page {b.arg} here", now)
            elif b.arg not in self._fit_pages(v):
                self._say(ks, f"{b.arg} is too big for this screen", now)
            elif b.arg != v.page:
                self._go(v, b.arg)
        elif b.kind == "dashboard":
            if b.arg not in self.reg.config.dashboards:
                self._say(ks, f"no dashboard {b.arg}", now)
                return
            cur = self.reg.dashboard_for(did)
            if cur is None or cur.id != b.arg:
                for d in self._displays(v):
                    self.reg.command_by_keyboard(lambda c, d=d: c.set_dashboard(d, b.arg, by=by))
                self._say(ks, f"dashboard {b.arg}", now)
        elif b.kind == "screen":
            on = (not v.screen_on) if b.arg == "toggle" else b.arg == "on"
            if on != v.screen_on:
                if not on:
                    ks.wake = None
                self._screen(v, on, by)
        elif b.kind == "rotate" and self.reg._fixed_wall(did):
            self._say(ks, "the wall shows a fixed page", now)
        elif b.kind == "rotate":
            on = (not v.rotating) if b.arg == "toggle" else b.arg == "on"
            self.reg.command_by_keyboard(lambda c: c.rotate(did, on, by=by))
            self._say(ks, "rotation on" if on else "rotation off", now)
        elif b.kind == "identify":
            for d in self._displays(v):
                self.reg.command_by_keyboard(lambda c, d=d: c.identify(d))
        self._audit(v, f"key {key}", f"{b.kind} {b.arg}".strip())

    def _do_fkey(self, v, ks, now, key: str, action: str) -> None:
        """Default F-key actions (#282): F12 identify, F2-F11 pick a camera on a camera page or follow a flight on
        a radar picture (#443). Not for goto_key."""
        if key == self.goto_key(v, ks.cfg):
            action = "goto"
        if action == "goto":
            self._do_goto(v, ks, now, action)
        elif action == "night":  # #799: the look of the display one stands at
            did, by = v.display_id, self.origin(v)
            want = "off" if self.reg.look_for(did).red else "red"
            for d in self._displays(v):
                self.reg.command_by_keyboard(lambda c, d=d: c.set_night(d, want, by=by))
            self._audit(v, f"key {key}", f"night {want}")
            self._say(ks, "night look on" if want == "red" else "night look off", now)
        elif action == "identify":
            did = v.display_id
            for d in self._displays(v):
                self.reg.command_by_keyboard(lambda c, d=d: c.identify(d))
            self._audit(v, f"key {key}", "identify")
        elif action.startswith("radar_pick_"):
            self._radar_pick(v, ks, now, int(action.rsplit("_", 1)[1]))
        else:
            n = int(action.rsplit("_", 1)[1])
            cnt = int(getattr(v, "cam_count", 0) or 0)
            if n > cnt:
                self._say(ks, f"no camera {n} here", now)
                return
            c = self._cam_touch(v, ks, now)
            tiles = int(getattr(v, "cam_tiles", cnt) or cnt)
            if n > tiles:  # not in the grid: only full screen shows it
                c.sel, c.full = n - 1, True
            elif c.sel == n - 1:
                c.full = not c.full
            else:
                c.sel = n - 1

    # -- page
    def _fit_pages(self, v: "Viewer") -> list[str]:
        cols, rows = self.reg.view_size(v)
        return [n for n in self.reg.pages_for(v.display_id) if dash.page_fits(self.reg.config, n, cols, rows)]

    def _do_msg_dismiss(self, v, ks, now, a) -> None:
        """``x`` (or Esc while a banner is shown): the banner message on screen is dismissed on this display only."""
        if v.msg_banner:
            self.reg.dismiss_message(v, v.msg_banner[5])
            self._audit(v, "key x", "dismiss message")

    def _go(self, v: "Viewer", page: str) -> None:
        if self.reg._fixed_wall(v.display_id):  # the key changes nothing and must not clear the wall's banner
            if v.keys is not None:
                self._say(v.keys, "the wall shows a fixed page", self.reg.clock())
            return
        self.reg.dismiss_messages(v)   # a banner is a local note: going to another page puts it away
        self.reg.command_by_keyboard(lambda c: c.set_page(v.display_id, page, by=self.origin(v)))

    def _do_page_prev(self, v, ks, now, action) -> None:
        self._step_page(v, ks, now, -1)

    def _do_page_next(self, v, ks, now, action) -> None:
        self._step_page(v, ks, now, 1)

    def _step_page(self, v, ks, now, d: int) -> None:
        pages = self._fit_pages(v)
        if not pages:
            return
        i = pages.index(v.page) if v.page in pages else (-1 if d > 0 else 0)
        target = pages[(i + d) % len(pages)]
        if target != v.page:
            self._go(v, target)

    def _do_page_n(self, v, ks, now, action) -> None:
        n = int(action.split("_")[1])
        pages = self.reg.pages_for(v.display_id)
        if n <= len(pages):
            if pages[n - 1] != v.page:
                self._go(v, pages[n - 1])
        else:
            self._say(ks, f"no page {n}", now)

    # -- camera pages: pick a tile, full screen
    def cam_view(self, v: "Viewer", now: float) -> CamView:
        """The camera view of ``v`` (a default one when there is none or it timed out)."""
        ks = v.keys
        if ks is None:
            return CamView()
        if not ks.cam.is_default() and now - ks.cam.at >= ks.cfg.idle:
            ks.cam = CamView()
        n = int(getattr(v, "cam_count", 0) or 0)
        if ks.cam.sel is not None and ks.cam.sel >= n:  # the page lost cameras (a config change)
            ks.cam = CamView()
        return ks.cam

    def cam_state(self, v: "Viewer", now: float) -> str:
        """"override" | "full" | "sel" | "grid" (see ``keyboard.resolve``)."""
        if getattr(v, "cam_override", None) is not None:
            return "override"
        c = self.cam_view(v, now)
        return "full" if c.full else "sel" if c.sel is not None else "grid"

    def _cam_touch(self, v, ks, now) -> CamView:
        self.cam_view(v, now)
        ks.cam.at = now
        return ks.cam

    def _cam_move(self, v, ks, now, d: int) -> None:
        n = int(getattr(v, "cam_count", 0) or 0)
        tiles = int(getattr(v, "cam_tiles", n) or n)
        if n <= 0:
            return
        c = self._cam_touch(v, ks, now)
        if c.sel is None:
            c.sel = 0  # the first press highlights the first tile, whichever key it was
        elif c.full:
            c.sel = (c.sel + d) % n
        else:
            c.sel = max(0, min(min(n, tiles) - 1, c.sel + d))

    def _do_cam_up(self, v, ks, now, a) -> None:
        self._cam_move(v, ks, now, -1)

    def _do_cam_down(self, v, ks, now, a) -> None:
        self._cam_move(v, ks, now, 1)

    def _do_cam_enter(self, v, ks, now, a) -> None:
        c = self._cam_touch(v, ks, now)
        if c.sel is None:
            self._say(ks, "Up/Down picks a camera", now)
        else:
            c.full = not c.full

    def _do_cam_back(self, v, ks, now, a) -> None:
        if getattr(v, "cam_override", None) is not None:
            self.reg.command_by_keyboard(lambda c: c.clear_camera(v.display_id, by=self.origin(v)))
            self._audit(v, "camera_clear", v.display_id)
            return
        c = self._cam_touch(v, ks, now)
        if c.full:
            c.full = False
        else:
            ks.cam = CamView()

    def cam_scene_view(self, v: "Viewer", now: float) -> tuple[int | None, bool]:
        """(highlighted camera, full screen) for the scene."""
        if v.keys is None:
            return None, False
        c = self.cam_view(v, now)
        return c.sel, c.full

    # -- weather pages: the span of the graphs (#623)
    def wx_span(self, v: "Viewer", now: float) -> int | None:
        """The span in hours this display chose on the weather page (None: the page's own, also after the idle time)."""
        ks = v.keys
        if ks is None:
            return None
        if ks.wx.hours is not None and now - ks.wx.at >= ks.cfg.idle:
            ks.wx = WxView()
        return ks.wx.hours

    def _wx_step(self, v, ks, now, d: int) -> None:
        from ttywall.core import weatheropts

        spans = weatheropts.SPANS
        cur = self.wx_span(v, now)
        if cur is None:
            cur = self.wx_page_span(v)
        i = spans.index(cur) if cur in spans else spans.index(weatheropts.DEFAULT_SPAN)
        j = max(0, min(len(spans) - 1, i + d))
        if j == i:
            self._say(ks, f"span {spans[i]} h is the {'shortest' if d < 0 else 'longest'}", now)
        else:
            ks.wx = WxView(spans[j], now)

    def wx_page_span(self, v: "Viewer") -> int:
        """The span the page's ``graphics.hours`` sets."""
        from ttywall.core import weatheropts

        g = self.reg.config.pages.get(v.page) if v.page else None
        g = g.get("graphics") if isinstance(g, dict) else None
        h = g.get("hours", weatheropts.DEFAULT_SPAN) if isinstance(g, dict) else weatheropts.DEFAULT_SPAN
        return h if h in weatheropts.SPANS else weatheropts.DEFAULT_SPAN

    def wx_shown(self, v: "Viewer", now: float) -> int:
        return self.wx_span(v, now) or self.wx_page_span(v)

    def _do_wx_shorter(self, v, ks, now, a) -> None:
        self._wx_step(v, ks, now, -1)

    def _do_wx_longer(self, v, ks, now, a) -> None:
        self._wx_step(v, ks, now, 1)

    # -- the news page (#903)
    def news_target(self, v: "Viewer") -> dict[str, Any] | None:
        """The ``graphics`` of the news page shown as a picture, else None (its text version has boxes of its own)."""
        if self.picture(v) != "clock":
            return None
        g = dash.page_graphics(self.reg.config, v.page)
        return g if g is not None and g.get("scene") == "news" else None

    def news_view(self, v: "Viewer", now: float) -> tuple[str | None, bool]:
        """(picked story, opened) for the scene."""
        ks = v.keys
        if ks is None:
            return None, False
        if ks.news.sel is not None and now - ks.news.at >= ks.cfg.idle:
            ks.news = NewsView()
        return ks.news.sel, ks.news.open

    def _do_news(self, v, ks, now, g: dict[str, Any], name: str) -> bool:
        """Up/Down walk through the stories, Enter opens one, Esc steps back. False: the key is not the news page's."""
        from ttywall.render import newsmodel as M

        sel, opened = self.news_view(v, now)
        if name == "esc":
            if v.msg_banner or sel is None:  # Esc first puts a message banner away
                return False
            ks.news = NewsView(sel, False, now) if opened else NewsView()
            return True
        source = str(g.get("source") or "").strip()
        m = M.news(self.reg.store.view(source)) if source in self.reg.store.source_ids() else None
        if m is None or not m.stories:
            self._say(ks, "no stories", now)
            return True
        i = M.index_of(m, sel)
        if i is None:  # from the story the page shows by itself
            i = M.turn(len(m.stories), self.reg.store.clock(), g.get("turn", 20))
        if name == "up":
            i = (i - 1) % len(m.stories)
        elif name == "down":
            i = (i + 1) % len(m.stories)
        ks.news = NewsView(m.stories[i].key, opened or name == "enter", now)
        return True

    # -- scoreboards (#813)
    def score_target(self, v: "Viewer") -> Any:
        """The ``BoardDef`` of the scoreboard on the page on screen, else None."""
        from ttywall.core import boards as B
        from ttywall.core import scoreboard as S

        hit = S.page_target(self.reg.config, v.page)
        return None if hit is None else B.engine().scoreboard(hit[0], hit[1])

    def _do_score(self, v, ks, now, d, name: str) -> None:
        from ttywall.core import boards as B
        from ttywall.core import scoreboard as S

        r, values = d.score, B.engine().values(d)
        act = K.SCORE_KEYS[name][len("score_"):]
        side, _, what = act.partition("_")
        action, fid, value = "", None, None
        if act == "reset":
            if now >= ks.score_reset_until:
                ks.score_reset_until = now + MESSAGE_SECONDS + 2
                self._say(ks, "press r again to reset the score", now)
                return
            action = "reset"
        ks.score_reset_until = 0.0
        if side in S.SIDES and what in ("1", "2", "3", "minus"):
            if len(r.points) == 1:  # one-point sports: 1 and 4 at home, 8 or 0 and 7 away
                if what in ("2", "3") and not (side == "away" and what == "3"):
                    return
                value = 1
            else:
                value = 1 if what == "minus" else int(what)
            action, fid = "dec" if what == "minus" else "inc", f"{side}_score"
        elif act == "clock":
            if r.clock == "none":
                self._say(ks, "this sport has no clock", now)
                return
            action, value = "clock", "toggle"
        elif act.startswith("foul_"):
            if not r.fouls:
                return
            action, fid = "inc", f"{act[5:]}_fouls"
        elif act.startswith("timeout_"):
            if not r.timeouts:
                return
            who = act[8:]
            if S.num(values, f"{who}_timeouts") >= r.timeouts:
                self._say(ks, f"{S.name_of(values, who)}: no timeouts left", now)
                return
            action, fid = "inc", f"{who}_timeouts"
        elif act == "serve":
            if not r.serving:
                return
            action, fid, value = "set", "serving", "away" if values.get("serving") == "home" else "home"
        elif act == "period":
            action = "next_period"
        elif act == "undo":
            action = "undo"
        if not action:
            return
        out: dict = {}
        try:
            self.reg.command_by_keyboard(lambda c: out.update(c.board_command(
                d.key, action, fid, value, by=self.origin(v), origin="keyboard", audit=False)))
        except B.BoardError as e:
            self._say(ks, e.message, now)
            return
        if not out.get("changed"):
            return
        self._audit(v, "board_" + action, self.reg.controller.board_audit_text(out, "keyboard"))
        if action == "undo":
            self._say(ks, "undone", now)

    # -- school day (#822)
    def school_target(self, v: "Viewer") -> Any:
        """The ``BoardDef`` of today's override when the page on screen shows a school day, else None."""
        from ttywall.core import boards as B
        from ttywall.core import schoolday as S

        source = S.page_target(self.reg.config, v.page)
        return None if source is None else next(iter(B.engine().defs(source)), None)

    def _do_school(self, v, ks, now, d, name: str) -> None:
        from ttywall.core import boards as B

        act = K.SCHOOL_KEYS[name]
        action, fid, value = "undo", None, None
        if act == "school_plan":  # "" = as timetabled, then every plan and "No school"
            plan = d.field_def("plan")
            seq = ["", *plan.choices]
            current = B.engine().value(d, plan) or ""
            action, fid, value = "set", "plan", seq[(seq.index(current) + 1) % len(seq)]
        out: dict = {}
        try:
            self.reg.command_by_keyboard(lambda c: out.update(c.board_command(
                d.key, action, fid, value, by=self.origin(v), origin="keyboard", audit=False)))
        except B.BoardError as e:
            self._say(ks, e.message, now)
            return
        if not out.get("changed"):
            return
        self._audit(v, "board_" + action, self.reg.controller.board_audit_text(out, "keyboard"))
        self._say(ks, "undone" if action == "undo" else f"today: {value or 'as timetabled'}", now)

    # -- households (#825)
    def household_target(self, v: "Viewer") -> Any:
        """The ``BoardDef`` of the household on the page on screen, else None."""
        from ttywall.core import boards as B
        from ttywall.core import household as H

        g = dash.page_graphics(self.reg.config, v.page)
        if g is None or g.get("scene") != H.KIND:
            return None
        return next(iter(B.engine().defs(str(g.get("source") or "").strip())), None)

    def _do_household(self, v, ks, now, d, name: str) -> None:
        from ttywall.core import boards as B

        act = K.HOUSEHOLD_KEYS[name]
        if act == "home_swap":
            ks.home_swap_until = now + MESSAGE_SECONDS + 2
            self._say(ks, "swap: press the number of the turn", now)
            return
        swap, ks.home_swap_until = now < ks.home_swap_until, 0.0
        action, fid, value, said = "undo", None, None, "undone"
        if act == "home_digit":
            action, value = "swap" if swap else "done", name
            said = f"turn {name}: {'swapped' if swap else 'done'}"
        elif act == "home_privacy":  # one key: everything hidden, and back to the source's setting
            hidden = B.engine().privacy(d) == "hidden"
            action, fid, value = "clear" if hidden else "set", "privacy", None if hidden else "hidden"
            said = "names: as set in the source" if hidden else "names hidden"
        out: dict = {}
        try:
            self.reg.command_by_keyboard(lambda c: out.update(c.board_command(
                d.key, action, fid, value, by=self.origin(v), origin="keyboard", audit=False)))
        except B.BoardError as e:
            self._say(ks, e.message, now)
            return
        if not out.get("changed"):
            return
        self._audit(v, "board_" + action, self.reg.controller.board_audit_text(out, "keyboard"))
        if action in ("done", "swap"):  # a toggle: say what it is now
            turn = B.engine().turns(d)[int(name) - 1]
            if not turn["done" if action == "done" else "swapped"]:
                said = f"turn {name}: {'not done' if action == 'done' else 'swapped back'}"
        self._say(ks, said, now)

    # -- counters (#818)
    def counter_target(self, v: "Viewer") -> Any:
        """The ``BoardDef`` of the counter on the page on screen, else None."""
        from ttywall.core import boards as B
        from ttywall.core import counter as C

        hit = C.page_target(self.reg.config, v.page)
        return None if hit is None else B.engine().counter(hit[0], hit[1])

    def _do_counter(self, v, ks, now, d, name: str) -> None:
        from ttywall.core import boards as B
        from ttywall.core import counter as C

        act = K.COUNTER_KEYS[name][len("counter_"):]
        typed = ks.counter_typed if now < ks.counter_until else ""
        ks.counter_typed, ks.counter_until = "", 0.0
        if act != "reset":
            ks.counter_reset_until = 0.0
        if act == "digit":
            typed = (typed + name).lstrip("0")[-len(str(C.MAX_NUMBER)):]
            ks.counter_typed, ks.counter_until = typed, now + COUNTER_SECONDS
            if typed:
                self._say(ks, f"number {typed}: Enter ready, O new order, C collected", now)
            return
        if act == "reset" and now >= ks.counter_reset_until:
            ks.counter_reset_until = now + MESSAGE_SECONDS + 2
            self._say(ks, "press r again to take all numbers off", now)
            return
        ks.counter_reset_until = 0.0
        value = typed or None if act in C.ACTIONS else None
        out: dict = {}
        try:
            self.reg.command_by_keyboard(lambda c: out.update(c.board_command(
                d.key, act, None, value, by=self.origin(v), origin="keyboard", audit=False)))
        except B.BoardError as e:
            self._say(ks, e.message, now)
            return
        if not out.get("changed"):
            self._say(ks, f"number {value} is ready already" if value else
                      {"call": "no order is waiting", "collect": "nothing is ready"}.get(act, ""), now)
            return
        self._audit(v, "board_" + act, self.reg.controller.board_audit_text(out, "keyboard"))
        if act in C.ACTIONS:
            word = {"order": "new order", "call": "ready", "collect": "collected"}[act]
            self._say(ks, f"{word}: {out.get('value')}", now)
        elif act == "undo":
            self._say(ks, "undone", now)

    # -- games (#604)
    def game_opts(self, v: "Viewer") -> dict | None:
        """The checked ``game`` option of the page on screen, or None (not a game page, or games are off here)."""
        if not self.reg.games_allowed(v.display_id):
            return None
        raw = self.reg.config.pages.get(v.page) if v.page else None
        g = raw.get("game") if isinstance(raw, dict) else None
        if g is None:
            return None
        try:
            return games.normalise(g)
        except ValueError:
            return None

    def game_session(self, v: "Viewer", now: float) -> GameSession | None:
        """The game of ``v`` (created on first use, in the ready state); None when this is no game page, the keyboard is
        off or the screen is too small."""
        ks, opts = v.keys, self.game_opts(v)
        size = field_size(*self.reg.view_size(v), opts["name"]) if opts is not None else None
        if ks is None or opts is None or size is None:
            return None
        g = ks.game
        if g is not None and (g.page != v.page or g.size != size):
            g = ks.game = None
        if g is None:
            seed = int(now * 1000) & 0xFFFFFF
            if opts["name"] == "paddle":
                eng = Paddle(size[0], size[1], seed=seed, speed=opts["speed"], players=opts["players"],
                             skill=opts["skill"], points=opts["points"])
            elif opts["name"] == "maze":
                eng = Maze(size[0], size[1], seed=seed, speed=opts["speed"], guards=opts["guards"], lives=opts["lives"])
            else:
                eng = Snake(size[0], size[1], seed=seed, speed=opts["speed"], walls=opts["walls"])
            eng.high = self.reg.store.game_high(v.display_id, opts["name"])
            g = ks.game = GameSession(v.page, size, eng, last_key=now, crits=self._crits())
        return g

    def _crits(self) -> frozenset:
        """The keys of the unacknowledged crit problems now."""
        return frozenset(p.key for p in self.reg.store.problems() if p.severity == Severity.CRIT and not p.acked)

    def game_state(self, v: "Viewer") -> str | None:
        """"ready" | "running" | "paused" | "over" on a game page with a game to play, else None."""
        if v.keys is None or self.game_opts(v) is None:
            return None
        g = self.game_session(v, self.reg.clock())
        return g.engine.state if g is not None else None

    def game_frame(self, v: "Viewer") -> Any:
        """The frame the page draws (None: keyboard off, or too small; ``GAMES_OFF``: the display's switch)."""
        if not self.reg.games_allowed(v.display_id):
            if v.keys is not None:
                v.keys.game = None
            return GAMES_OFF
        g = self.game_session(v, self.reg.clock()) if v.keys is not None else None
        return g.engine.frame(g.why) if g is not None else None

    def game_active(self, v: "Viewer") -> bool:
        """A game is running or paused on the page on screen: rotation holds (a server pause for a problem does not)."""
        g = v.keys.game if v.keys is not None else None
        return g is not None and g.page == v.page and g.engine.state in (RUNNING, PAUSED) and not g.why

    def _do_game(self, v, ks, now, action: str) -> None:
        g = self.game_session(v, now)
        if g is None:
            return
        g.last_key = now
        eng = g.engine
        if action.startswith("game_") and action[5:] in ("up", "down", "left", "right", "p1_up", "p1_down", "p2_up", "p2_down"):
            eng.key(action[5:])
        elif action in ("game_start", "game_pause"):
            if action == "game_start" and eng.state in (READY, OVER):
                eng.start()
            else:
                eng.toggle_pause()
            # the player has seen what is on screen now: only a crit problem that appears later pauses again
            g.why, g.next_tick, g.crits = "", now + eng.interval(), self._crits()
        elif action == "game_stop":
            ks.game = None
        elif action == "game_leave":
            self._step_page(v, ks, now, -1)

    def game_step(self, v: "Viewer", now: float, *, banner: bool = False) -> None:
        """Called every render pass: runs the steps that are due. Nothing is done (and nothing is scheduled) for a viewer
        that shows no game. A message banner on screen, a new unacknowledged crit problem (one the player has not
        resumed over) or a blanked screen pause a running game."""
        ks = v.keys
        g = ks.game if ks is not None else None
        if g is None:
            return
        if g.page != v.page or now - g.last_key >= GAME_IDLE:
            ks.game = None
            return
        eng = g.engine
        crits = self._crits()
        new_crit = bool(crits - g.crits)
        if eng.state != PAUSED or not g.why:
            g.crits &= crits  # a crit that went away and comes back pauses again (not while it waits for the player)
        why = "message" if banner else "problem" if new_crit else "" if v.screen_on else "screen"
        if why and eng.state == RUNNING:
            eng.pause()
            g.why = why
        elif not why and g.why and eng.state != PAUSED:
            g.why = ""
        if eng.state != RUNNING:
            return
        n = 0
        while now >= g.next_tick and eng.state == RUNNING and n < 4:
            eng.tick()
            g.next_tick += eng.interval()
            n += 1
        if now >= g.next_tick:  # far behind (a stalled loop): do not run to catch up
            g.next_tick = now + eng.interval()
        if eng.state == OVER:
            self.reg.store.set_game_high(v.display_id, eng.name, eng.record)

    def game_due(self, now: float) -> float | None:
        """Seconds until the next game step of any viewer (None: no game is running)."""
        due = [g.next_tick for v in self.reg.viewers() if (g := v.keys.game if v.keys is not None else None) is not None
               and g.engine.state == RUNNING and g.page == v.page]
        return max(0.0, min(due) - now) if due else None

    # -- graphics radar view
    def _gfx_touch(self, v, ks, now):
        """The view the next change starts from: the current one, or a fresh one when it has timed out."""
        self.gfx_view(v, now)
        ks.gfx.at = now
        return ks.gfx

    def _scene_info(self, v) -> tuple[str, float]:
        """(units, the range the page shows) of the running scene."""
        pump = getattr(v, "gfx_pump", None)
        info = pump.with_scene(lambda sc: (sc.units, sc.base_range_km)) if pump is not None else ("metric", 100.0)
        return info

    def _do_zoom_in(self, v, ks, now, a) -> None:
        self._zoom(v, ks, now, 1)

    def _do_zoom_out(self, v, ks, now, a) -> None:
        self._zoom(v, ks, now, -1)

    def _zoom(self, v, ks, now, d: int) -> None:
        units, base = self._scene_info(v)
        g = self._gfx_touch(v, ks, now)
        cur = g.range_km if g.range_km is not None else base
        new = zoom_step(cur, d, units)
        if abs(new - cur) < 1e-6 * cur:
            self._say(ks, "closest range" if d > 0 else "widest range", now)
            return
        g.range_km = None if abs(new - base) < 1e-6 * base else new
        # keep the view's centre inside the new range's reach
        self._clamp_pan(g, g.range_km or base)

    @staticmethod
    def _clamp_pan(g: GfxView, rng: float) -> None:
        g.de, g.dn = (max(-PAN_LIMIT_KM, min(PAN_LIMIT_KM, g.de)), max(-PAN_LIMIT_KM, min(PAN_LIMIT_KM, g.dn)))

    def _pan(self, v, ks, now, de: int, dn: int) -> None:
        _, base = self._scene_info(v)
        g = self._gfx_touch(v, ks, now)
        if g.follow:  # panning leaves the aircraft: the view stays where it is, the selection stays
            self._end_follow(v, g)
        step = (g.range_km if g.range_km is not None else base) / 4.0
        g.de += de * step
        g.dn += dn * step
        self._clamp_pan(g, g.range_km or base)

    def _do_pan_left(self, v, ks, now, a) -> None:
        self._pan(v, ks, now, -1, 0)

    def _do_pan_right(self, v, ks, now, a) -> None:
        self._pan(v, ks, now, 1, 0)

    def _do_pan_up(self, v, ks, now, a) -> None:
        self._pan(v, ks, now, 0, 1)

    def _do_pan_down(self, v, ks, now, a) -> None:
        self._pan(v, ks, now, 0, -1)

    def _do_gfx_centre(self, v, ks, now, a) -> None:
        g = self._gfx_touch(v, ks, now)
        g.follow, g.pre = False, None  # the selection stays
        g.range_km, g.de, g.dn, g.sweep = None, 0.0, 0.0, None  # back to the page's view (#339)

    # -- flight selection and follow
    def _end_follow(self, v, g: GfxView, restore: bool = False) -> None:
        """Stop following. The view stays where the aircraft took it, or (``restore``) returns to what it was."""
        if g.follow and restore and g.pre is not None:
            g.range_km, g.de, g.dn = g.pre
        elif g.follow:
            pump = getattr(v, "gfx_pump", None)
            if pump is not None:
                g.de, g.dn = pump.with_scene(lambda sc: (sc.view_de, sc.view_dn))
        g.follow, g.pre = False, None

    def _sel_move(self, v, ks, now, d: int) -> None:
        pump = getattr(v, "gfx_pump", None)
        order = pump.with_scene(lambda sc: sc.flight_order()) if pump is not None else []
        if not order:
            self._say(ks, "no flights", now)
            return
        g = self._gfx_touch(v, ks, now)
        keys = [k for k, _ in order]
        i = max(0, min(len(keys) - 1, keys.index(g.sel) + d)) if g.sel in keys else 0  # the first press: the top row
        if g.follow and keys[i] != g.sel:
            self._end_follow(v, g, restore=True)
        g.sel, g.sel_cs = order[i]

    def _do_gfx_sel_pgup(self, v, ks, now, a) -> None:
        self._sel_move(v, ks, now, -self._list_page(v))

    def _do_gfx_sel_pgdn(self, v, ks, now, a) -> None:
        self._sel_move(v, ks, now, self._list_page(v))

    @staticmethod
    def _list_page(v) -> int:
        """Rows of the flight list on screen (a page step), at least 1."""
        pump = getattr(v, "gfx_pump", None)
        n = pump.with_scene(lambda sc: getattr(sc, "list_rows", 0)) if pump is not None else 0
        return max(1, int(n) - 1) if n else 8

    def _do_gfx_sel_up(self, v, ks, now, a) -> None:
        self._sel_move(v, ks, now, -1)

    def _do_gfx_sel_down(self, v, ks, now, a) -> None:
        self._sel_move(v, ks, now, 1)

    def _do_gfx_control(self, v, ks, now, a) -> None:
        g = self._gfx_touch(v, ks, now)
        g.control, g.focus = True, "map"  # the focus starts on the map

    def _do_gfx_focus(self, v, ks, now, a) -> None:
        g = self._gfx_touch(v, ks, now)
        g.focus = "map" if g.focus == "list" else "list"

    def _do_gfx_follow(self, v, ks, now, a) -> None:
        g = self._gfx_touch(v, ks, now)
        if not g.sel:
            self._say(ks, "up/down selects a flight", now)
            return
        if g.follow:  # Enter again: stop
            self._end_follow(v, g, restore=True)
            return
        units, base = self._scene_info(v)
        cur = g.range_km if g.range_km is not None else base
        close = FOLLOW_KM if units != "aviation" else 10.0 * NM_KM
        g.pre = (g.range_km, g.de, g.dn)
        new = min(cur, close)
        g.range_km = None if abs(new - base) < 1e-6 * base else new
        g.follow, g.pick = True, 0

    def _radar_pick(self, v, ks, now, n: int) -> None:
        """F-key ``n`` (#443): follow the flight in row ``n`` of the list on screen. The key that started the follow
        releases it, whatever its row holds now (the follow zooms in, so the list gets shorter and moves up), and so
        does the key of the row the followed flight is in."""
        g = self._gfx_touch(v, ks, now)
        pump = getattr(v, "gfx_pump", None)
        order = pump.with_scene(lambda sc: sc.list_order()) if pump is not None else []
        key, cs = order[n - 1] if n <= len(order) else ("", "")
        if g.follow and (g.pick == n or g.sel == key):
            if g.control:  # as Enter does: the selection stays
                self._end_follow(v, g, restore=True)
            else:
                self._do_gfx_release(v, ks, now, "")
            return
        if not key:
            self._say(ks, f"no flight {n} in the list" if order else "no flights", now)
            return
        self._end_follow(v, g, restore=True)  # from the view before the previous follow
        g.sel, g.sel_cs = key, cs
        self._do_gfx_follow(v, ks, now, "")
        g.pick = n

    def _do_gfx_release(self, v, ks, now, a) -> None:
        """Esc outside radar control with a flight picked by F-key: the view from before, nothing selected."""
        g = self._gfx_touch(v, ks, now)
        self._end_follow(v, g, restore=True)
        g.sel, g.sel_cs = "", ""

    def _do_gfx_clear(self, v, ks, now, a) -> None:
        g = self._gfx_touch(v, ks, now)
        if g.follow:  # one level per press: the follow (the selection stays), the selection, radar control
            self._end_follow(v, g, restore=True)
        elif g.sel:
            g.sel, g.sel_cs = "", ""
        else:
            g.control, g.focus = False, "map"

    def _do_sweep(self, v, ks, now, a) -> None:
        pump = getattr(v, "gfx_pump", None)
        can = pump.with_scene(lambda sc: getattr(sc, "look", "phosphor") == "phosphor") if pump is not None else True
        if not can:                    # the atc and tracker looks have no beam
            self._say(ks, "sweep: phosphor look only", now)
            return
        page_on = pump.with_scene(lambda sc: sc.sweep_opt) if pump is not None else True
        g = self._gfx_touch(v, ks, now)
        cur = g.sweep if g.sweep is not None else page_on
        g.sweep = None if (not cur) == page_on else (not cur)
        self._say(ks, "sweep on" if not cur else "sweep off", now)

    def gfx_view(self, v: "Viewer", now: float) -> GfxView:
        """The radar view of ``v`` (a default view when there is none or it timed out)."""
        ks = v.keys
        if ks is None:
            return GfxView()
        self._sync_view(v, ks)
        if ks.view_unsaved and now - ks.view_saved >= VIEW_SAVE_EVERY:
            self.reg.store.flush_radar_views()
            ks.view_saved, ks.view_unsaved = now, False
        if not ks.gfx.live_default() and now - ks.gfx.at >= GFX_VIEW_IDLE:
            # selection, follow and control end; the remembered view stays (#339)
            if ks.gfx.follow and ks.gfx.pre is not None:
                ks.gfx.range_km, ks.gfx.de, ks.gfx.dn = ks.gfx.pre
            ks.gfx = GfxView(*ks.gfx.view()[:3], sweep=ks.gfx.sweep)
        g = ks.gfx
        pump = getattr(v, "gfx_pump", None)
        if self.reg.page_saver_of(v):  # the picture is the screensaver's page, not the radar this view belongs to (#905)
            pump = None
        if g.sel and pump is not None:
            ready, cs = pump.with_scene(lambda sc: sc.track_state(g.sel))
            if cs is not None:
                g.sel_cs = cs or g.sel_cs
            elif ready:  # the aircraft is gone: a short note, then the view before the follow (a plain selection just ends)
                self._say(ks, f"lost {g.sel_cs or g.sel}", now)
                ks.message_until = now + LOST_NOTE_S
                if g.follow and g.pre is not None:
                    g.range_km, g.de, g.dn = g.pre
                ks.gfx = g = (GfxView(*g.view()[:3], sweep=g.sweep, at=g.at, control=g.control, focus=g.focus)
                              if g.follow else dataclasses.replace(g, sel="", sel_cs=""))
        return g

    def _do_chooser(self, v, ks, now, action) -> None:
        names = self.reachable(v, ks.cfg)
        if len(names) < 2:
            return
        cur = self.reg.dashboard_for(v.display_id)
        ks.overlay = Overlay(K.CHOOSER, choices=names, index=names.index(cur.id) if cur and cur.id in names else 0)

    # -- the go-to page list (#232)
    def _do_goto(self, v, ks, now, action) -> None:
        pages = self.reg.pages_for(v.display_id)
        if not pages:
            return
        ks.overlay = Overlay(K.GOTO, choices=tuple(pages), index=pages.index(v.page) if v.page in pages else 0)

    def _goto_move(self, ks, to: int) -> None:
        ov = ks.overlay
        if ov is not None and ov.choices:
            ov.index = min(len(ov.choices) - 1, max(0, to))
            ov.typed = ""

    def _do_goto_up(self, v, ks, now, a) -> None:
        self._goto_move(ks, ks.overlay.index - 1 if ks.overlay else 0)

    def _do_goto_down(self, v, ks, now, a) -> None:
        self._goto_move(ks, ks.overlay.index + 1 if ks.overlay else 0)

    def _do_goto_pgup(self, v, ks, now, a) -> None:
        self._goto_move(ks, ks.overlay.index - self._goto_room(v) if ks.overlay else 0)

    def _do_goto_pgdn(self, v, ks, now, a) -> None:
        self._goto_move(ks, ks.overlay.index + self._goto_room(v) if ks.overlay else 0)

    def _do_goto_home(self, v, ks, now, a) -> None:
        self._goto_move(ks, 0)

    def _do_goto_end(self, v, ks, now, a) -> None:
        self._goto_move(ks, 10 ** 6)

    def _goto_room(self, v) -> int:
        """Rows the list shows at once (a page step moves this far): the overlay's rows on a text page, at most 20
        on a picture."""
        if self.picture(v) is None:
            return max(1, O.overlay_rect(*self.reg.view_size(v))[3] - 2)
        return max(3, min(self.reg.view_size(v)[1] - 6, 20))

    def _goto_page(self, v, ks, now, index: int) -> None:
        ov, ks.overlay = ks.overlay, None
        if ov is not None and 0 <= index < len(ov.choices) and ov.choices[index] != v.page:
            self._go(v, ov.choices[index])

    def _do_goto_go(self, v, ks, now, a) -> None:
        if ks.overlay is not None and ks.overlay.choices:
            self._goto_page(v, ks, now, ks.overlay.index)
        else:
            ks.overlay = None

    def _goto_digit(self, v, ks, now, digit: str) -> None:
        """Digits typed in the list: ``1`` then ``2`` within GOTO_TYPE_GAP is page 12. The match is highlighted as
        you type; the jump comes at once when no page number can continue the digits, else after the pause (tick)."""
        ov = ks.overlay
        if ov is None or not ov.choices:
            return
        typed = (ov.typed + digit) if ov.typed and now - ov.typed_at <= GOTO_TYPE_GAP else digit
        n = int(typed)
        count = len(ov.choices)
        if n < 1 or n > count:
            ov.typed = ""
            self._say(ks, f"no page {n}" if n else "pages start at 1", now)
            return
        ov.typed, ov.typed_at, ov.index = typed, now, n - 1
        if n * 10 > count:
            self._goto_page(v, ks, now, n - 1)

    def _goto_tick(self, v, ks, now) -> None:
        ov = ks.overlay
        if ov is not None and ov.kind == K.GOTO and ov.typed and now - ov.typed_at >= GOTO_TYPE_GAP:
            self._goto_page(v, ks, now, ov.index)

    def page_rows(self, v, cfg: KeyboardConfig) -> list[tuple[str, str, bool, bool]]:
        """The Pages section of the help (#575): title, the custom keys that open the page, shown, too small."""
        keys: dict[str, list[str]] = {}
        for k, b in self.bindings(v, cfg).items():
            if b.kind == "page":
                keys.setdefault(b.arg, []).append(K.key_text(k))
        conf = self.reg.config
        cols, rows = self.reg.view_size(v)
        return [(str((conf.pages.get(n) or {}).get("title") or n), ",".join(keys.get(n, ())), n == v.page,
                 not dash.page_fits(conf, n, cols, rows)) for n in self.reg.pages_for(v.display_id)]

    def page_note(self, v, ks, now: float) -> str:
        if ks.held(now):
            return "Rotation waits: a page chosen by key is held."
        if now < v.pause_until:
            return "Rotation paused by a command."
        return ""

    def goto_lines(self, v, ov: Overlay) -> list[str]:
        """One line per page: the cursor, the number, the name, and ``(shown)`` on the page on screen. Never colour
        alone: the cursor line starts with ``>`` and is drawn in reverse."""
        w = len(str(len(ov.choices)))
        return [f"{'>' if i == ov.index else ' '} {i + 1:>{w}}  {name}" + ("  (shown)" if name == v.page else "")
                for i, name in enumerate(ov.choices)]

    def goto_picture(self, v, ov: Overlay) -> list[tuple[str, str]]:
        """The list as key rows for a picture (the help channel): a window of ``_goto_room`` pages around the cursor."""
        room = self._goto_room(v)
        top = min(max(0, ov.index - room // 2), max(0, len(ov.choices) - room))
        rows: list[tuple[str, str]] = [("Go to page", "Enter jumps, digits type a number, Esc closes")]
        for i in range(top, min(len(ov.choices), top + room)):
            rows.append((f"{'>' if i == ov.index else ' '} {i + 1}",
                         ov.choices[i] + ("  (shown)" if ov.choices[i] == v.page else "")))
        if top + room < len(ov.choices):
            rows.append(("...", f"{len(ov.choices) - top - room} more"))
        return rows

    # -- focus and selection
    def _do_focus_next(self, v, ks, now, action) -> None:
        self._cycle_focus(v, ks, 1)

    def _do_focus_prev(self, v, ks, now, action) -> None:
        self._cycle_focus(v, ks, -1)

    def _cycle_focus(self, v, ks, d: int) -> None:
        boxes = self._focusable(v)
        if not boxes:
            return
        idx = next((i for i, m in enumerate(boxes) if m.index == ks.focus), None)
        nxt = boxes[0 if d > 0 else -1] if idx is None else boxes[(idx + d) % len(boxes)]
        ks.focus = nxt.index

    def _focused(self, v: "Viewer", ks: KeyState) -> BoxMark | None:
        return self._mark(v, ks.focus)

    def _select(self, ks: KeyState, m: BoxMark, i: int) -> None:
        i = max(0, min(len(m.keys) - 1, i))
        ks.sel[m.index], ks.sel_idx[m.index] = m.keys[i], i
        cap = max(1, len(m.rows))
        off = ks.scroll.get(m.index, m.first)
        if i < off:
            off = i
        elif i >= off + cap:
            off = i - cap + 1
        if off:
            ks.scroll[m.index] = off
        else:
            ks.scroll.pop(m.index, None)

    def _cur(self, ks: KeyState, m: BoxMark) -> int:
        k = ks.sel.get(m.index)
        return m.keys.index(k) if k in m.keys else -1

    def _move(self, v, ks, now, how: str) -> None:
        m = self._focused(v, ks)
        if m is None:
            boxes = [b for b in self._focusable(v) if b.keys]  # Down with nothing focused: the first list (problems)
            if not boxes:
                return
            m = boxes[0]
            ks.focus = m.index
            self._select(ks, m, 0)
            return
        if m.moves is not None:     # a log tail: the box scrolls, the value is the line at the bottom
            if how in m.moves:
                if m.moves[how]:
                    ks.scroll[m.index] = m.moves[how]
                else:
                    ks.scroll.pop(m.index, None)
            return
        if not m.keys:
            return
        cur, cap = self._cur(ks, m), max(1, len(m.rows))
        target = {"up": cur - 1 if cur > 0 else 0, "down": cur + 1, "pgup": cur - cap, "pgdn": cur + cap,
                  "home": 0, "end": len(m.keys) - 1}[how]
        self._select(ks, m, max(0, target))

    def _do_sel_up(self, v, ks, now, a) -> None:
        self._move(v, ks, now, "up")

    def _do_sel_down(self, v, ks, now, a) -> None:
        self._move(v, ks, now, "down")

    def _do_sel_pgup(self, v, ks, now, a) -> None:
        self._move(v, ks, now, "pgup")

    def _do_sel_pgdn(self, v, ks, now, a) -> None:
        self._move(v, ks, now, "pgdn")

    def _do_sel_home(self, v, ks, now, a) -> None:
        self._move(v, ks, now, "home")

    def _do_sel_end(self, v, ks, now, a) -> None:
        self._move(v, ks, now, "end")

    def _do_back(self, v, ks, now, a) -> None:
        if ks.focus is not None and ks.focus in ks.sel:
            ks.sel.pop(ks.focus, None)
            ks.sel_idx.pop(ks.focus, None)
            ks.scroll.pop(ks.focus, None)
        elif ks.scroll.get(ks.focus):
            ks.scroll.pop(ks.focus, None)
        else:
            ks.focus = None

    def _do_close(self, v, ks, now, a) -> None:
        if ks.overlay is not None:
            ks.overlay = None
        else:
            self._do_back(v, ks, now, a)

    def _problem(self, key: str | None) -> Problem | None:
        return next((p for p in self.reg.store.problems() if p.key == key), None) if key else None

    def _row(self, key: str | None) -> "Problem | ProblemGroup | None":
        """What a list row with ``key`` stands for: a problem, or a group of alike ones (problemgroups.py)."""
        if key and key.startswith(GROUP_PREFIX):
            return find_group(self.reg.store.problems(), key)
        return self._problem(key)

    def _do_details(self, v, ks, now, a) -> None:
        m = self._focused(v, ks)
        if m is None:
            self._say(ks, "Tab selects a box", now)
            return
        p = self._row(ks.sel.get(m.index))
        if isinstance(p, ProblemGroup):
            ks.overlay = Overlay(K.PROBLEM, problem_key=p.key, group=p)
        elif p is not None:
            ks.overlay = Overlay(K.PROBLEM, problem_key=p.key, problem=p)
        else:
            ks.overlay = Overlay(K.BOX, box=m.index)

    # -- timers (#105): in the details of a timer box, in operate mode
    def _timer_target(self, v, ks) -> tuple[str, dict] | None:
        """(command key, row) of the timer a box overlay acts on: the first one the box shows."""
        from ttywall.plugins import timer as TP
        from ttywall.render.layout import parse_page

        ov = ks.overlay
        m = self._mark(v, ov.box) if ov is not None and ov.kind == K.BOX else None
        cfg = self.reg.config
        if m is None or not m.source or not any(p.id == m.source and p.type == "timer" for p in cfg.plugins):
            return None
        try:
            page = parse_page(v.page, cfg.pages[v.page])
            options = page.boxes[m.index].options
            rows = TP.rows_for(self.reg.store.view(m.source), {**options, "from": []})
        except Exception:  # noqa: BLE001 a broken page must not break a key press
            return None
        if not rows:
            return None
        from ttywall.core import timers as T

        try:   # the page shows the last published rows: the engine knows what a command just did
            return rows[0]["key"], T.engine().row(T.engine().get(rows[0]["key"]))
        except T.TimerError:
            return rows[0]["key"], rows[0]

    def _timer_do(self, v, ks, now, action: str, value=None) -> None:
        from ttywall.core.timers import TimerError

        t = self._timer_target(v, ks)
        if t is None:
            return   # not a timer box: these keys mean nothing there
        key, row = t
        try:
            self.reg.command_by_keyboard(lambda c: c.timer_command(key, action, value, by=self.origin(v)))
        except TimerError as e:
            self._say(ks, e.message, now)
            return
        self._audit(v, "timer_" + action, key)
        self._say(ks, f"{row.get('label', key)}: {action}", now)

    def _do_timer_start(self, v, ks, now, a) -> None:
        self._timer_do(v, ks, now, "start")

    def _do_timer_pause(self, v, ks, now, a) -> None:
        t = self._timer_target(v, ks)
        self._timer_do(v, ks, now, "resume" if t is not None and t[1].get("state") == "paused" else "pause")

    def _do_timer_cancel(self, v, ks, now, a) -> None:
        self._timer_do(v, ks, now, "cancel")

    def _do_timer_add(self, v, ks, now, a) -> None:
        self._timer_do(v, ks, now, "add", 60)

    # -- boards (#812): in the details of a board box; the selected row is the field (or list row) the keys change
    def _board_box(self, v, index) -> BoxMark | None:
        """The mark of box ``index`` when it shows a board: its own two widgets only (a ``value`` box of a board source
        says nothing about which field is shown, so the keys must not change one)."""
        m = self._mark(v, index)
        if m is None or not m.source:
            return None
        kinds = {"board": (".fields", ".list"), "due_dates": (".list", ".next")}
        if not any(p.id == m.source and m.widget.endswith(kinds.get(p.type, ())) for p in self.reg.config.plugins
                   if p.type in kinds):
            return None
        return m

    def _is_due(self, v, index) -> bool:
        """The box shows due dates (#993)."""
        m = self._board_box(v, index)
        return m is not None and any(p.id == m.source and p.type == "due_dates" for p in self.reg.config.plugins)

    def _due_target(self, v, ks) -> tuple[Any, list, str | None] | None:
        """(board, its rows as they are now, the id of the row ``d`` acts on) of an opened due dates box."""
        from ttywall.core import boards as B

        if ks.overlay is None or not self._is_due(v, ks.overlay.box):
            return None
        m = self._mark(v, ks.overlay.box)
        d = next(iter(B.engine().defs(m.source)), None)
        if d is None or d.due is None:
            return None
        rows = B.engine().due_rows(d)
        ids = [r["id"] for r in rows]
        picked = ks.sel.get(m.index)
        if m.widget.endswith(".next") or picked not in ids:  # nothing picked yet: the one shown first
            picked = ids[0] if ids else None
        return d, rows, picked

    def _due_do(self, v, ks, now, action: str) -> None:
        from ttywall.core.boards import BoardError

        t = self._due_target(v, ks)
        if t is None:
            return
        d, rows, picked = t
        row = next((r for r in rows if r["id"] == picked), None)
        if action == "undo":
            ks.due_done_at = -1e9
        else:
            last, ks.due_done_at = ks.due_done_at, now
            if action != "inc" or row is None or now - last < DUE_REPEAT:
                return
        out: dict = {}
        try:
            self.reg.command_by_keyboard(lambda c: out.update(c.board_command(
                d.key, "undo" if action == "undo" else "done", None, None if action == "undo" else picked,
                by=self.origin(v), origin="keyboard", audit=False)))
        except BoardError as e:
            self._say(ks, e.message, now)
            return
        if not out.get("changed"):
            return
        if action != "undo" and (m := self._mark(v, ks.overlay.box)) is not None and not m.widget.endswith(".next"):
            ks.sel[m.index] = picked  # the mark ">" stays on this row when the list is sorted again
        self._audit(v, "board_" + out["action"], self.reg.controller.board_audit_text(out, "keyboard"))
        self._say(ks, "undone" if action == "undo" else f"{row['name']}: {'not done' if row['done'] else 'done'}", now)

    def _board_target(self, v, ks) -> tuple[str, dict, str | None] | None:
        """(board key, the field, the selected list row or None) the keys act on."""
        from ttywall.core import boards as B
        from ttywall.plugins import board as BP
        from ttywall.render.layout import parse_page

        m = self._board_box(v, ks.overlay.box) if ks.overlay is not None else None
        if m is None:
            return None
        try:
            options = parse_page(v.page, self.reg.config.pages[v.page]).boxes[m.index].options
            rows = B.engine().rows(m.source)  # the engine, not the published rows: it knows what a key just did
            board = BP.board_of(SimpleNamespace(facts={"boards": rows}), options)
            key = ks.sel.get(m.index)
            if board is None:
                return None
            if m.widget.endswith(".list"):
                f = BP.list_field(board, options)
                return None if f is None else (board["key"], f, key if key in m.keys else None)
            fields = BP.shown_fields(board, options)
        except Exception:  # noqa: BLE001 a broken page must not break a key press
            return None
        f = next((x for x in fields if x["id"] == key), fields[0] if fields else None)
        return None if f is None else (board["key"], f, None)

    def _board_rows(self, v, ks) -> list[dict]:
        """The fields a ``board.fields`` box shows, as they are now."""
        from ttywall.core import boards as B
        from ttywall.plugins import board as BP
        from ttywall.render.layout import parse_page

        m = self._board_box(v, ks.overlay.box)
        if m is None or m.widget.endswith(".list"):
            return []
        try:
            options = parse_page(v.page, self.reg.config.pages[v.page]).boxes[m.index].options
            board = BP.board_of(SimpleNamespace(facts={"boards": B.engine().rows(m.source)}), options)
            return BP.shown_fields(board, options) if board else []
        except Exception:  # noqa: BLE001
            return []

    def _board_do(self, v, ks, now, action: str) -> None:
        from ttywall.core.boards import BoardError

        if ks.overlay is not None and self._is_due(v, ks.overlay.box):
            self._due_do(v, ks, now, action)
            return
        t = self._board_target(v, ks)
        if t is None:
            return
        key, f, row = t
        fid, value = f["id"], None
        if action != "undo":
            if f["type"] == "list":
                if action == "inc":
                    self._say(ks, "rows are added on the Boards page", now)
                    return
                action, value = "remove", None if row is None else int(row)
            elif f["type"] == "text":
                self._say(ks, "text is typed on the Boards page", now)
                return
        out: dict = {}
        try:
            self.reg.command_by_keyboard(lambda c: out.update(c.board_command(
                key, action, None if action == "undo" else fid, value, by=self.origin(v), origin="keyboard",
                audit=False)))
        except BoardError as e:
            self._say(ks, e.message, now)
            return
        if not out.get("changed"):
            return
        self._audit(v, "board_" + action, self.reg.controller.board_audit_text(out, "keyboard"))
        shown = self._board_target(v, ks)
        value = shown[1].get("value") if shown else None
        self._say(ks, "undone" if action == "undo" else "row removed" if action == "remove"
                  else f"{f['label']}: {'-' if value in (None, '') else value}", now)

    def _board_move(self, v, ks, now, how: str) -> None:
        ks.due_done_at = -1e9  # another row: "d" acts at once
        m = self._focused(v, ks)
        if m is not None and m.keys and (not m.widget.endswith(".list") or self._is_due(v, m.index)) and self._cur(ks, m) < 0:
            self._select(ks, m, 0)  # the first field is marked before anything is picked: move from there
        self._move(v, ks, now, how)

    def _do_board_up(self, v, ks, now, a) -> None:
        self._board_move(v, ks, now, "up")

    def _do_board_down(self, v, ks, now, a) -> None:
        self._board_move(v, ks, now, "down")

    def _do_board_inc(self, v, ks, now, a) -> None:
        self._board_do(v, ks, now, "inc")

    def _do_board_dec(self, v, ks, now, a) -> None:
        self._board_do(v, ks, now, "dec")

    def _do_board_undo(self, v, ks, now, a) -> None:
        self._board_do(v, ks, now, "undo")

    def _do_help(self, v, ks, now, a) -> None:
        if ks.overlay is not None and ks.overlay.kind == K.HELP:
            ks.overlay = None
        else:
            ks.overlay = Overlay(K.HELP)

    def _do_pause(self, v, ks, now, a) -> None:
        if ks.paused(now):
            ks.paused_until = 0.0
            ks.hold_until = now + ks.cfg.hold if ks.cfg.hold > 0 else 0.0
            self._say(ks, "rotation resumed", now)
        else:
            ks.paused_until = now + PAUSE_MAX
            self._say(ks, "rotation paused", now)
        if self.is_photos(v):                                  # the photo holds with the page, and goes on with it
            if not ks.paused(now):
                ks.photo.paused, ks.photo.at = False, now
            elif self._photo_browse(v, ks, now):
                ks.photo.paused = True

    def _do_repaint(self, v, ks, now, a) -> None:
        if now - ks.last_repaint >= REPAINT_GAP:
            ks.last_repaint = now
            for m in self.reg._wall_peers(v):
                self.reg.request_repaint(m)

    # -- overlays
    def _do_scroll(self, ks, how: str) -> None:
        ov = ks.overlay
        if ov is None:
            return
        ov.scroll = {"up": ov.scroll - 1, "down": ov.scroll + 1, "pgup": ov.scroll - 10, "pgdn": ov.scroll + 10,
                     "home": 0, "end": 10 ** 6}[how]
        ov.scroll = max(0, ov.scroll)

    def _do_scroll_up(self, v, ks, now, a) -> None:
        self._do_scroll(ks, "up")

    def _do_scroll_down(self, v, ks, now, a) -> None:
        self._do_scroll(ks, "down")

    def _do_scroll_pgup(self, v, ks, now, a) -> None:
        self._do_scroll(ks, "pgup")

    def _do_scroll_pgdn(self, v, ks, now, a) -> None:
        self._do_scroll(ks, "pgdn")

    def _do_scroll_home(self, v, ks, now, a) -> None:
        self._do_scroll(ks, "home")

    def _do_scroll_end(self, v, ks, now, a) -> None:
        self._do_scroll(ks, "end")

    def _step(self, ks, d: int) -> None:
        ov = ks.overlay
        if ov is None or ov.kind != K.PROBLEM:
            return
        keys = [r.key for r in group_problems(self.reg.store.problems())]
        if not keys:
            return
        i = keys.index(ov.problem_key) if ov.problem_key in keys else (-1 if d > 0 else 0)
        ov.problem_key = keys[(i + d) % len(keys)]
        cur = self._row(ov.problem_key)
        ov.group = cur if isinstance(cur, ProblemGroup) else None
        ov.problem = None if isinstance(cur, ProblemGroup) else cur
        ov.resolved_at, ov.scroll = None, 0

    def _do_step_prev(self, v, ks, now, a) -> None:
        self._step(ks, -1)

    def _do_step_next(self, v, ks, now, a) -> None:
        self._step(ks, 1)

    def _do_choose_up(self, v, ks, now, a) -> None:
        if ks.overlay:
            ks.overlay.index = max(0, ks.overlay.index - 1)

    def _do_choose_down(self, v, ks, now, a) -> None:
        if ks.overlay:
            ks.overlay.index = min(len(ks.overlay.choices) - 1, ks.overlay.index + 1)

    def _do_choose(self, v, ks, now, a) -> None:
        ov, ks.overlay = ks.overlay, None
        if ov is None or not ov.choices:
            return
        name = ov.choices[ov.index]
        cur = self.reg.dashboard_for(v.display_id)
        if cur is not None and cur.id == name:
            return
        for d in self._displays(v):
            self.reg.command_by_keyboard(lambda c, d=d: c.set_dashboard(d, name, by=self.origin(v)))
        self._audit(v, "dashboard", f"{v.display_id} {name}")
        self._say(ks, f"dashboard {name}", now)

    # -- operate
    def _do_ack(self, v, ks, now, a) -> None:
        if ks.overlay is not None and ks.overlay.kind == K.PROBLEM:
            p = self._row(ks.overlay.problem_key)
        else:
            m = self._focused(v, ks)
            p = self._row(ks.sel.get(m.index)) if m is not None else None
        if p is None:
            self._say(ks, "select a problem first", now)
            return
        if isinstance(p, ProblemGroup):
            todo = tuple(q.key for q in p.members if not q.acked)
            if not todo:
                self._say(ks, "already acknowledged", now)
                return
            ks.overlay = Overlay(K.CONFIRM, count=len(todo), ack_keys=todo, what=p.label())
            return
        self.reg.command_by_keyboard(lambda c: c.ack(p.key))
        self.reg.store.set_ack_by([p.key], self.origin(v))
        self._audit(v, "ack", p.key)
        self._say(ks, f"acknowledged {p.source_id} / {p.item_key}", now)

    def _do_ack_all(self, v, ks, now, a) -> None:
        n = sum(1 for p in self.reg.store.problems() if not p.acked)
        if not n:
            self._say(ks, "nothing to acknowledge", now)
            return
        ks.overlay = Overlay(K.CONFIRM, count=n)

    def _do_yes(self, v, ks, now, a) -> None:
        ov, ks.overlay = ks.overlay, None
        if ov is not None and ov.ack_keys:  # one grouped row: its members only
            live = {p.key for p in self.reg.store.problems() if not p.acked}
            todo = [k for k in ov.ack_keys if k in live]
            if not todo:  # resolved or acknowledged elsewhere while the question was open
                self._say(ks, "nothing left to acknowledge", now)
                return
            by = self.origin(v)
            self.reg.command_by_keyboard(lambda c: c.ack_many(todo, by))
            self._audit(v, "ack_group", f"{len(todo)} {ov.what}")
            self._say(ks, f"acknowledged {len(todo)} problems ({ov.what})", now)
            return
        todo = [p.key for p in self.reg.store.problems() if not p.acked]
        n = len(todo)
        by = self.origin(v)
        self.reg.command_by_keyboard(lambda c: c.ack_many(todo, by))
        self._audit(v, "ack_all", str(n))
        self._say(ks, f"acknowledged {n} problems", now)

    def _do_no(self, v, ks, now, a) -> None:
        ks.overlay = None
        self._say(ks, "cancelled", now)

    def _do_mute(self, v, ks, now, a) -> None:
        store = self.reg.store
        if store.is_muted:
            self.reg.command_by_keyboard(lambda c: c.unmute())
            self._audit(v, "unmute", None)
            self._say(ks, "unmuted", now)
            return
        minutes = store.policy.mute_default / 60
        self.reg.command_by_keyboard(lambda c: c.mute(minutes))
        self._audit(v, "mute", f"{minutes:g} min")
        self._say(ks, f"muted {minutes:g} min", now)

    def _do_screen_off(self, v, ks, now, a) -> None:
        ks.wake = None
        self._screen(v, False, self.origin(v))
        self._audit(v, "screen_off", v.display_id)

    # ---- the footer and the layer ----------------------------------------------------------------------------

    def footer(self, v: "Viewer", now: float, *, graphics: bool = False) -> tuple[tuple, str, str]:
        """(hints, message, hold text) for the footer row; ``graphics``: for the picture of a graphics page (the page
        context only, without the keys that need a text layer)."""
        ks = v.keys
        if ks is None:
            return (), "", ""
        hints: tuple = ()
        show = ks.cfg.hints == "always" or (ks.cfg.hints == "auto" and ks.active(now))
        pic = self.picture(v) if graphics else None
        radar = graphics and pic not in ("cameras", "clock")
        npages, gk = len(self.reg.pages_for(v.display_id)), self.goto_key(v, ks.cfg)
        score = self.score_target(v) if show and ks.cfg.mode == K.OPERATE and ks.overlay is None else None
        counter = self.counter_target(v) if show and ks.cfg.mode == K.OPERATE and ks.overlay is None else None
        household = self.household_target(v) if show and ks.cfg.mode == K.OPERATE and ks.overlay is None else None
        school = self.school_target(v) if show and ks.cfg.mode == K.OPERATE and ks.overlay is None else None
        if score is not None:  # as text or as a picture: its keys are not the page's (#813)
            hints = tuple(K.score_hints(score.score))
        elif school is not None:  # and for a school day (#822)
            hints = tuple(K.school_hints())
        elif household is not None:  # and for a household (#825)
            hints = tuple(K.household_hints())
        elif counter is not None:  # the same for a counter (#818)
            hints = tuple(K.counter_hints())
        elif show and graphics and self.is_photos(v):
            hints = tuple(K.with_custom(K.photo_hints(ks.cfg.mode, manual=not self.photo_view(v, now).is_default(), pages=npages, goto_key=gk), K.custom_hints(self.bindings(v, ks.cfg))))
        elif show and graphics and pic == "clock":
            hints = tuple(K.with_custom(K.clock_hints(ks.cfg.mode, pages=npages, goto_key=gk, span=self.wx_shown(v, now) if self.is_weather(v) else None), K.custom_hints(self.bindings(v, ks.cfg))))
            if self.news_target(v) is not None:  # Up/Down and Enter read the stories (#903)
                hints = (*K.news_hints(self.news_view(v, now)[1]), *hints)
        elif show and graphics and not radar:
            hints = tuple(K.with_custom(K.picture_hints(ks.cfg.mode, self.cam_state(v, now), pages=npages, goto_key=gk), K.custom_hints(self.bindings(v, ks.cfg))))
        elif show and not graphics and ks.overlay is None and (gst := self.game_state(v)) is not None:
            go = self.game_opts(v)
            hints = tuple(K.game_hints(gst, go["name"], go.get("players", 1)))  # a game page (#604): the game's keys
        elif show:
            ctx = ks.overlay.kind if ks.overlay and not graphics else K.PAGE
            if ctx == K.BOX and self._board_box(v, ks.overlay.box) is not None:
                ctx = K.DUE if self._is_due(v, ks.overlay.box) else K.BOARD
            hints = tuple(K.hints_for(ctx, ks.cfg.mode, chooser=len(self.reachable(v, ks.cfg)) > 1,
                                      pages=npages, goto_key=gk,
                                      graphics=graphics, flight=graphics and bool(ks.gfx.sel),
                                      control=graphics and ks.gfx.control, focus=ks.gfx.focus,
                                      reset=graphics and not ks.gfx.view_default()))
            if ctx == K.PAGE:  # custom keys after the built-ins, before "? help" (#155)
                hints = tuple(K.with_custom(hints, K.custom_hints(self.bindings(v, ks.cfg))))
        msg = ks.message if now < ks.message_until else ""
        hold = ""
        if ks.paused(now):
            hold = "PAUSED"
        elif now < ks.hold_until and v.rotating:
            left = int(ks.hold_until - now + 0.99)
            hold = f"HOLD {left // 60}:{left % 60:02d}"
        if not radar and graphics and pic == "cameras":
            st = self.cam_state(v, now)
            if st in ("full", "override"):
                hold = f"{'FULL SCREEN' if st == 'full' else 'CAMERA'}  PAUSED" if ks.paused(now) else (
                    "FULL SCREEN" if st == "full" else "CAMERA")
        if radar and (ks.gfx.control or ks.gfx.follow):
            ctl = f"FOLLOW {ks.gfx.sel_cs or ks.gfx.sel}" if ks.gfx.follow else "RADAR CONTROL"
            hold = f"{ctl}  PAUSED" if ks.paused(now) else ctl  # a rotation hold count-down gives way
        return hints, msg, hold

    def gfx_help(self, v: "Viewer") -> list[tuple[str, str]] | None:
        """The key list to draw into a radar picture while the help is open, else None."""
        ks = v.keys
        if ks is not None and ks.overlay is not None and ks.overlay.kind == K.GOTO:
            return self.goto_picture(v, ks.overlay)
        if ks is None or ks.overlay is None or ks.overlay.kind != K.HELP:
            return None
        rows = K.gfx_key_help(ks.cfg.mode, K.custom_help(self.bindings(v, ks.cfg)), radar=self.picture(v) == "radar", clock=self.picture(v) == "clock",
                              goto_key=self.goto_key(v, ks.cfg), weather=self.is_weather(v), photos=self.is_photos(v))
        if self.news_target(v) is not None:
            rows = K.news_help() + rows
        if ks.cfg.mode == K.OPERATE and (sd := self.score_target(v)) is not None:
            rows = K.score_help(sd.score) + [row for row in rows if row[0] not in ("Space", "1-9")]
        if ks.cfg.mode == K.OPERATE and self.school_target(v) is not None:
            rows = K.school_help() + rows
        if ks.cfg.mode == K.OPERATE and self.household_target(v) is not None:
            rows = K.household_help() + [row for row in rows if row[0] != "1-9"]
        if ks.cfg.mode == K.OPERATE and self.counter_target(v) is not None:
            rows = K.counter_help() + [row for row in rows if row[0] != "1-9"]
        return rows

    def scroll_for(self, v: "Viewer") -> tuple[tuple[int, int], ...]:
        ks = v.keys
        return tuple(sorted((k, s) for k, s in ks.scroll.items() if s)) if ks else ()

    def reconcile(self, v: "Viewer", grid: Grid) -> None:
        """The selection follows its item; when the item is gone it moves to the row that took its place."""
        ks = v.keys
        if ks is None:
            return
        by_idx = {m.index: m for m in grid.marks}
        for box, key in list(ks.sel.items()):
            m = by_idx.get(box)
            if m is None:
                continue
            if key in m.keys:
                ks.sel_idx[box] = m.keys.index(key)
            elif m.keys:
                i = min(ks.sel_idx.get(box, 0), len(m.keys) - 1)
                ks.sel[box], ks.sel_idx[box] = m.keys[i], i
            else:
                del ks.sel[box]
                ks.sel_idx.pop(box, None)
        if ks.focus is not None and ks.focus not in by_idx:
            ks.focus = None

    def layer(self, v: "Viewer", grid: Grid, now: float, *, tz: str = "UTC", page_no: int = 1, pages: int = 1,
              profile: Any = None) -> Grid:
        """The page with selection, focus and the open overlay drawn on a copy of it (``profile``: the terminal profile of
        ``grid`` when it is not that of ``v``: a wall of mixed terminals)."""
        ks = v.keys
        if ks is None or not ks.has_view():
            return grid
        out = grid.copy()
        by_idx = {m.index: m for m in out.marks}
        for box, key in ks.sel.items():
            m = by_idx.get(box)
            if m is not None:
                O.draw_selection(out, m, key)
        if ks.focus is not None and ks.focus in by_idx:
            O.draw_focus(out, by_idx[ks.focus])
        ov = ks.overlay
        if ov is not None and out.rows >= 3:
            self._draw_overlay(v, ks, ov, out, now, tz, page_no, pages, by_idx, profile or v.profile)
        return out

    def _draw_overlay(self, v, ks, ov, out, now, tz, page_no, pages, by_idx, prof) -> None:
        store = self.reg.store
        title, right, lines, selected = "", "", [], None
        if ov.kind == K.HELP:
            d = self.reg.dashboard_for(v.display_id)
            title = "HELP"
            lines = O.help_lines(ks.cfg.mode, chooser=len(self.reachable(v, ks.cfg)) > 1,
                                 display=v.label or v.display_id, dashboard=d.id if d else "", page=page_no,
                                 pages=pages, client=v.client, page_rows=self.page_rows(v, ks.cfg),
                                 page_note=self.page_note(v, ks, now), web=v.web_url,
                                 goto_key=K.key_text(self.goto_key(v, ks.cfg) or K.GOTO_DEFAULT),
                                 rows_key=K.key_help(
                                     ks.cfg.mode, chooser=len(self.reachable(v, ks.cfg)) > 1,
                                     custom=K.custom_help(self.bindings(v, ks.cfg)), goto_key=self.goto_key(v, ks.cfg)))
        elif ov.kind == K.PROBLEM:
            cur = self._row(ov.problem_key)
            if isinstance(cur, ProblemGroup):
                ov.group, ov.resolved_at = cur, None
            elif cur is not None:
                ov.problem, ov.resolved_at = cur, None
            elif ov.resolved_at is None:
                ov.resolved_at = now
            if ov.group is not None and not isinstance(cur, Problem):
                title = "PROBLEMS (GROUP)"
                lines = O.group_lines(store, ov.group, now=now, tz=tz) if cur is not None else ["(gone)"]
            else:
                title = "PROBLEM"
                lines = O.problem_lines(store, ov.problem, now=now, tz=tz, resolved_at=ov.resolved_at) \
                    if ov.problem is not None else ["(gone)"]
        elif ov.kind == K.BOX:
            m = by_idx.get(ov.box)
            title = "BOX " + (m.title.upper() if m else "")
            lines = O.box_lines(store, m, self.reg.config, now=now) if m else ["(gone)"]
            if m is not None and self._is_due(v, ov.box):
                t = self._due_target(v, ks)
                if t is not None:
                    title = "DUE DATES"
                    lines, selected = O.due_lines(t[1], t[2], ks.cfg.mode == K.OPERATE)
                    room = max(1, O.overlay_rect(out.cols, out.rows)[3] - 2)
                    ov.scroll = max(0, (selected or 0) - room + 2)
            elif m is not None and self._board_box(v, ov.box) is not None:
                t = self._board_target(v, ks)
                if t is not None:
                    title = "BOARD " + t[0].partition("/")[2].upper()
                    lines, selected = O.board_lines(t[1], t[2], ks.cfg.mode == K.OPERATE,
                                                    self._board_rows(v, ks))
                    room = max(1, O.overlay_rect(out.cols, out.rows)[3] - 2)
                    ov.scroll = max(0, (selected or 0) - room + 2)
        elif ov.kind == K.CHOOSER:
            title = "DASHBOARD"
            lines = [(("> " if i == ov.index else "  ") + c) for i, c in enumerate(ov.choices)]  # never colour alone
            selected = ov.index
        elif ov.kind == K.GOTO:
            title = "GO TO PAGE"
            right = ov.typed
            lines = self.goto_lines(v, ov)
            selected = ov.index
            room = max(1, O.overlay_rect(out.cols, out.rows)[3] - 2)
            ov.scroll = min(max(ov.scroll, ov.index - room + 1), ov.index)  # keep the cursor in view
        elif ov.kind == K.CONFIRM:
            title = "CONFIRM"
            what = f" ({ov.what})" if ov.what else ""
            lines = [(f"Acknowledge {ov.count} problem{'s' if ov.count != 1 else ''}{what}?", W_WHITE, True), "",
                     "Enter = yes, any other key = no"]
        ms = O.draw_overlay(out, prof, title, lines, ov.scroll, right, selected)
        ov.scroll = min(ov.scroll, ms)


W_WHITE = 15
