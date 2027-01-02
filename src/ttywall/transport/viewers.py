"""Viewer registry and the render loop.

A ``Viewer`` is one attached terminal (a display's WebSocket stream, or an SSH pty viewer whose id is
``viewer:<key name>``).
The registry owns the per-viewer page/screen state and one render task that
re-renders every viewer when the store changes (coalesced to at most 10 passes
per second) and at least once per second: the header clock shows seconds, so
a 1 Hz pass is needed whatever flashes (the flash phase is ``int(now) % 2`` of
the same pass; a separate flash clock would add nothing).
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from ttywall.config import Config
from ttywall.control.metrics import Metrics
from ttywall.core import boards, pagescenes, photoopts, photowall, scoreboard
from ttywall.core import dashboards as dash
from ttywall.core.keyboard import VIEWER_PREFIX  # noqa: F401  re-exported: registry id of an SSH pty viewer (#266)
from ttywall.core.camentry import MIN_INTERVAL, VIDEO_MAX_CAMERAS, VIDEO_MIN_INTERVAL, CamEntry, parse_entry, parse_grid, reading_order
from ttywall.core.pictures import PICTURE_SOURCE
from ttywall.plugins._adsb import home_of
from ttywall.core.severity import Severity
from ttywall.core.state import SourceState, Store
from ttywall.core import screensaver as ss
from ttywall.core import walls as W_
from ttywall.render import night, savers, themes
from ttywall.render import widgets as W
from ttywall.render.term import profile_for_term
from ttywall.render.cells import Grid
from ttywall.render.jitter import jitter_offset, shift_grid
from ttywall.render.info import HeaderInfo
from ttywall.render.term import TermProfile
from ttywall.transport import wallgfx
from ttywall.transport.keysession import GfxView, Keyboard
from ttywall.transport.wallgfx import pixel_layout, upright

log = logging.getLogger(__name__)

MIN_PASS_INTERVAL = 0.1  # at most 10 render passes per second
FULL_REPAINT_EVERY = 300.0  # seconds
MAX_LAYER_BOXES = 16  # pixel boxes per page (docs/wire.md 5.5)
IDENTIFY_SECONDS = 5.0
BELL_COUNT = 3  # BELs per ring (#135)
BELL_REPEAT_EVERY = 60.0  # bell "repeat": seconds between rings while a critical problem is unacknowledged
BELL_REPEAT_MAX = 10  # ... and at most this many rings per episode
BELL_MIN_GAP = 10.0  # seconds between two rings of one display: a flapping problem waits instead of ringing each return
FONT_WAIT = 2.0  # seconds a viewer is not painted while its client loads a new console font (17.4)


FULL_INTERVAL = 1.0  # a camera shown full screen (by key or command) refreshes this often unless it has its own


@dataclass
class CamOverride:
    """A camera command is showing one camera full screen on this display (memory only; the latest command wins)."""

    source: str
    camera: str
    name: str
    until: float  # clock time it ends; 0 = until cleared
    by: str = ""
    at: float = 0.0


@dataclass(eq=False)
class Viewer:
    display_id: str
    cols: int
    rows: int
    profile: TermProfile
    page: str
    send: Callable[[bytes], None]
    send_control: Callable[[dict], None] | None = None
    last_grid: Grid | None = None
    connected_since: float = 0.0
    framed: bool = False
    status: dict = field(default_factory=dict)
    screen_on: bool = True
    rotating: bool = False
    close: Callable[[], None] | None = None
    # what the client told us (hello): console font in use, fonts it has, capabilities (17.4)
    font: str = ""
    fonts: tuple[str, ...] = ()
    caps: tuple[str, ...] = ()
    font_requested: str = ""  # the font the server last asked for (no second request until the setting changes)
    font_wait_until: float = 0.0  # no paint until the client reports the new font (or this time passes)
    font_trial: str = ""  # a font tried from the web interface for a few seconds (try_font), then the old one again
    font_trial_until: float = 0.0
    font_trial_back: str = ""  # the font in use when the trial started (used when no font is configured)
    # private render bookkeeping
    base_profile: TermProfile | None = None  # the terminal's own profile; ``profile`` is it plus the theme
    theme_key: tuple[str, str] | None = None
    pause_until: float = 0.0  # a page command pauses rotation (and hold-on-problem) until then
    identify_until: float = 0.0
    update_note: dict | None = None  # #279: "requested" (or the answer for a client that cannot) until the client reports
    next_rotate: float = 0.0
    next_full: float = 0.0
    attached: bool = False
    # D26 graphics: what the client can draw (None = text only) and the session's way to start/stop the picture stream
    gfx: dict | None = None
    gfx_start: Callable[..., Any] | None = None
    gfx_stop: Callable[..., None] | None = None
    gfx_pump: Any = None
    gfx_key: tuple | None = None  # (scene options, fps, bandwidth) the running pump was built for
    layer_photos: bool = False  # its pixel boxes show photos: nothing of them is kept while the screen is off
    gfx_fed: tuple | None = None  # (source state, last_ok) of the facts the scene has
    mirror_grid: Grid | None = None  # the text version of a graphics page, kept for the text mirror (never sent)
    mirror_at: float = 0.0
    mirror_wanted_until: float = 0.0  # the mirror is only kept current while someone looks at it (want_mirror)
    last_key: tuple | None = None  # what the last diffed grid was rendered from (render skip)
    last_version: tuple[int, ...] = ()  # the store version of that render
    cam_override: Any = None  # CamOverride: a camera command is showing one camera on every page (docs/plugins/camera.md)
    msg_banner: tuple = ()  # the message banner shown now (core.messages.banner_for), () when none (#130)
    msg_dismissed: set = field(default_factory=set)  # ids of messages put away on this display (memory only)
    bell_seen: set | None = None  # crit problem keys this display has rung for (None: not initialised, #135)
    bell_next: float = 0.0  # repeat: the next ring while a critical problem stays unacknowledged
    bell_rung: int = 0  # repeat: rings of the current episode
    bell_ev_seen: float | None = None  # messages and timers that asked for a ring are older than this (#256)
    bell_last: float = -1e9  # when this display last rang
    cam_count: int = 0  # cameras of the camera page on screen (the keyboard's Up/Down range)
    cam_tiles: int = 0  # ... of which the grid shows
    gfx_retry_at: float = 0.0  # a pump that died is not restarted before this time (the page shows its text)
    gfx_seen: dict = field(default_factory=dict)  # pump counters already exported to the metrics
    # keyboard (17.8): the view state (None while the keyboard is off or the client has no ``keys``), the boxes of
    # the last page rendered for this viewer, the key names the client was asked for, display name and client
    keys: Any = None
    marks: list = field(default_factory=list)
    sent_keys: tuple[str, ...] = ()
    sent_any: bool = False  # the client was told to send K "any" (a saver shows; wire 4.3a)
    vt_sent: bool | None = None  # the console-switching lock last sent to the client (#272); None: not yet
    label: str = ""
    client: str = ""
    web_url: str = ""  # the address the display connected to: the help overlay shows it as the web interface (#560)
    client_hello: dict = field(default_factory=dict)  # the hello as kept (sha256, build, caps, gfx): update tracking (#154)
    # screensaver (#89): the running saver (None = the dashboard shows), the style it was asked for, since when the
    # display has had nothing to attend to (None = something does), the next frame time, bytes sent lately, and a
    # saver that raised (off for the rest of the session)
    saver: Any = None
    # pixel savers (#793): the styles this client can draw itself; while it draws one, what it was last told
    # (None = the saver, if any, is sent as text) and the steps a slow or fast text saver still owes
    pixel_savers: frozenset = frozenset()
    saver_pixels: dict | None = None
    saver_seed: int = 0
    ss_owed: float = 0.0
    ss_req: str = ""
    ss_size: tuple = (0, 0)
    ss_since: float | None = None
    ss_next: float = 0.0
    ss_sent: list = field(default_factory=list)
    ss_failed: bool = False
    ss_resume: bool = False  # the last saver was interrupted: the quiet time before the next is ``resume_after``
    ss_block: str = ""  # what kept the saver away at the last look: problem, message, key or other
    ss_known: dict[str, int] = field(default_factory=dict)  # with_problems: the open problems already seen -> severity
    ss_started: float = 0.0  # when the showing saver started (the playlist)
    ss_rot: tuple | None = None  # a page saver holds the rotation: (next_rotate, when it started) to put back


@dataclass
class PageSaver:
    """The running saver of a ``page:<name>`` style (#905): the page is rendered and streamed as any page, so there is
    nothing to step or draw. ``density`` and ``options`` are what the other savers are compared by."""

    name: str
    density: float = 1.0
    options: dict = field(default_factory=dict)

    @property
    def page(self) -> str:
        return ss.page_of(self.name) or ""


def _default_render(*a: Any, **kw: Any) -> Grid:
    from ttywall.render.layout import render_page

    return render_page(*a, **kw)


def _default_diff(prev: Grid | None, new: Grid, profile: TermProfile) -> bytes:
    from ttywall.render.diff import diff

    return diff(prev, new, profile)


def _default_attach(profile: TermProfile) -> bytes:
    from ttywall.render.diff import attach_sequence

    return attach_sequence(profile)


PRUNE_GRACE = 3600.0  # seconds a display may be missing from the config before its runtime state is dropped


# status key -> (metric, help): what a display reports about its own health (#16)
HEALTH_GAUGES = {
    "cpu_pct": ("ttywall_display_cpu_percent", "CPU busy share of the display device, percent"),
    "mem_pct": ("ttywall_display_memory_percent", "Memory in use on the display device, percent"),
    "disk_pct": ("ttywall_display_disk_percent", "Root file system used on the display device, percent"),
    "load1": ("ttywall_display_load1", "One-minute load average of the display device"),
    "temp_c": ("ttywall_display_temperature_celsius", "Temperature of the display device"),
    "host_uptime": ("ttywall_display_host_uptime_seconds", "Uptime of the display device"),
    "throttled": ("ttywall_display_throttled_bits", "Raspberry Pi vcgencmd get_throttled bits"),
}
# the sizes of the ``health`` object (MB in the frame) as bytes, plus the disk ratio (#16)
HEALTH_BYTES = {
    "mem_used_mb": ("ttywall_display_memory_used_bytes", "Memory in use on the display device, bytes"),
    "mem_total_mb": ("ttywall_display_memory_total_bytes", "Memory of the display device, bytes"),
    "disk_used_mb": ("ttywall_display_disk_used_bytes", "Root file system used on the display device, bytes"),
    "disk_total_mb": ("ttywall_display_disk_total_bytes", "Root file system size of the display device, bytes"),
}
DISK_RATIO = ("ttywall_display_disk_used_ratio", "Root file system used on the display device, 0 to 1")


class ViewerRegistry:
    """Implements ``control.controller.ViewerControl``."""

    def __init__(
        self,
        store: Store,
        config: Config,
        metrics: Metrics | None = None,
        clock: Callable[[], float] = time.time,
        *,
        render: Callable[..., Grid] | None = None,
        differ: Callable[[Grid | None, Grid, TermProfile], bytes] | None = None,
        attach: Callable[[TermProfile], bytes] | None = None,
    ) -> None:
        self.store = store
        self.config = config
        self.clock = clock
        self.max_viewers = config.max_viewers
        self.min_pass_interval = MIN_PASS_INTERVAL
        self._render = render or _default_render
        self._diff = differ or _default_diff
        self._attach = attach or _default_attach
        self._viewers: dict[str, Viewer] = {}
        self._wake = asyncio.Event()
        self.passes = 0  # number of completed render passes (for tests)
        m = metrics or Metrics()
        self.metrics = m
        self._wall_views: dict[str, Viewer] = {}  # #134: per wall, the stand-in viewer of its graphics pictures
        self._wall_shapes: dict[str, tuple] = {}
        self._m_viewers = m.gauge("ttywall_viewers", "Attached viewers")
        self._m_render = m.histogram("ttywall_render_seconds", "Render pass duration")
        self._m_bytes = m.counter("ttywall_tx_bytes_total", "Bytes sent to viewers", ["display"])
        self._m_full = m.counter("ttywall_full_repaints_total", "Full repaints", ["display"])
        self._m_conn = m.gauge("ttywall_display_connected", "Display has a live session", ["display"])
        self._m_screen = m.gauge("ttywall_display_screen_on", "Display screen state", ["display"])
        self._m_outdated = m.gauge("ttywall_display_client_outdated",
                                   "The connected display's client differs from the one this server serves (1) or not (0)", ["display"])
        self._m_skew = m.gauge("ttywall_display_clock_skew_seconds",
                               "The display's clock minus the server's, seconds, as of its last status frame (#278)", ["display"])
        self._m_rtt = m.gauge("ttywall_display_rtt_seconds",
                              "Heartbeat round trip to the display, seconds, as of its last status frame (#427)", ["display"])
        self._m_offset = m.gauge("ttywall_display_clock_offset_seconds",
                                 "Offset the display's time service estimates (positive: the display is behind)", ["display"])
        self._m_sync_age = m.gauge("ttywall_display_clock_sync_age_seconds",
                                   "Age of the last sync of the display's time service, as of its last check", ["display"])
        self._m_health = {k: m.gauge(name, h, ["display"]) for k, (name, h) in HEALTH_GAUGES.items()}
        self._m_health.update({k: m.gauge(name, h, ["display"]) for k, (name, h) in HEALTH_BYTES.items()})
        self._m_health["disk_ratio"] = m.gauge(*DISK_RATIO, ["display"])
        self._m_gfx_frames = m.counter("ttywall_gfx_frames_total", "Graphics pictures sent", ["display"])
        self._m_gfx_skipped = m.counter("ttywall_gfx_skipped_total", "Graphics ticks skipped (window, queue or cap)",
                                        ["display"])
        self._m_gfx_bytes = m.counter("ttywall_gfx_bytes_total", "Graphics picture bytes sent", ["display"])
        self._m_gfx_render = m.counter("ttywall_gfx_render_seconds_total", "Seconds spent rendering graphics",
                                       ["display"])
        self._m_gfx_on = m.gauge("ttywall_gfx_active", "The display shows a graphics page", ["display"])
        self._m_gfx_fps = m.gauge("ttywall_gfx_fps", "Pictures per second the graphics pump aims for now (lowered when the "
                                  "server cannot keep up, #174)", ["display"])
        self._m_gfx_motion = m.gauge("ttywall_gfx_motion", "Pixel box animation: 1 full, 0.5 slowed, 0 stopped "
                                     "(off for the display, or stopped because the link is overloaded) (#562)", ["display"])
        self._m_ss_on = m.gauge("ttywall_screensaver_showing", "The display shows a screensaver", ["display"])
        self._m_ss_frames = m.counter("ttywall_screensaver_frames_total", "Screensaver frames sent", ["display"])
        self._m_ss_bytes = m.counter("ttywall_screensaver_bytes_total", "Screensaver bytes sent", ["display"])
        self._m_ss_fallbacks = m.counter("ttywall_screensaver_fallbacks_total",
                                         "Screensavers that failed and left the dashboard showing", ["display"])
        self._gfx_ok: bool | None = None
        self.last_pass_at: float | None = None  # monotonic time of the last render pass
        self.controller: Any = None  # StoreController for keyboard commands (made on first use when not given)
        self.audit: Callable[[str, str, str | None], None] | None = None  # (actor, action, target)
        self._by_keyboard = False
        # SSH pty viewers (#266): viewer key name -> keyboard mode, set by the SSH server; the keyboard setting of a
        # ``viewer:<name>`` id comes from here instead of ``displays.<id>.keyboard``
        self.viewer_modes: Callable[[], dict[str, str]] = lambda: {}
        self.keyboard = Keyboard(self)
        self._missing_since: dict[str, float] = dict(getattr(self.store, "display_missing", {}))  # kept across restarts
        self._next_prune = 0.0
        self._ring_events: list[float] = []  # when timers that ask for a bell finished (#256)
        self._init_display_metrics()
        self.prune_unknown_displays()

    def prune_unknown_displays(self) -> None:
        """Drop the metric series of displays that are neither configured nor attached (removed from the bootstrap
        file or by ``ttywall config delete``, or an SSH viewer key gone), and the runtime state of configured-away
        displays that stayed missing for ``PRUNE_GRACE`` seconds (a display only briefly missing keeps its state)."""
        known = set(self.config.displays)
        seen = {k[self._m_conn.labelnames.index("display")] for k in list(self._m_conn._children)}
        for d in seen:
            if d not in known and d not in self._viewers:
                self.forget_metrics(d)
        # a display settings object that is switched off keeps its runtime state (its metric series still go)
        known |= set(getattr(self.config, "disabled_displays", ()))
        now = self.clock()
        gone = {d for d in self.store.display_ids() if d not in known and d not in self._viewers}
        for d in list(self._missing_since):
            if d not in gone:
                del self._missing_since[d]
        for d in gone:
            since = self._missing_since.setdefault(d, now)
            if now - since >= PRUNE_GRACE:
                self.store.forget_display(d)
                self._missing_since.pop(d, None)
        if self.config.pages:  # remembered radar views of pages that no longer exist (#339)
            for d in list(self.store.display_ids()):
                self.store.prune_radar_views(d, self.config.pages)
        self.store.set_display_missing(self._missing_since)

    def _init_display_metrics(self) -> None:
        """Every configured display gets a ``ttywall_display_connected`` series
        (0 until it connects) so a display that never connects still alerts."""
        for d in self.config.displays:
            if d not in self._viewers:
                self._m_conn.set(0, display=d)

    def reconfigure(self, config: Config) -> list[str]:
        """Swap in a reloaded config. Viewers whose display was removed are
        closed; viewers whose page vanished move to the display's first page.
        Returns the ids of displays that changed page or were closed."""
        self.config = config
        self.max_viewers = config.max_viewers
        for wid in [w for w in self._wall_views if w not in config.walls or not config.walls[w].enabled]:  # the others: next pass
            del self._wall_views[wid], self._wall_shapes[wid]
        touched: list[str] = []
        for v in list(self._viewers.values()):
            if v.display_id not in config.displays and not v.display_id.startswith("viewer:"):
                self.remove(v)
                self._m_conn.remove(display=v.display_id)
                self._m_outdated.remove(display=v.display_id)
                self._m_skew.remove(display=v.display_id)
                self._m_rtt.remove(display=v.display_id)
                self._m_offset.remove(display=v.display_id)
                self._m_sync_age.remove(display=v.display_id)
                for g in self._m_health.values():
                    g.remove(display=v.display_id)
                for mm in (self._m_gfx_frames, self._m_gfx_skipped, self._m_gfx_bytes, self._m_gfx_render,
                           self._m_gfx_on, self._m_gfx_motion, self._m_gfx_fps, self._m_bytes, self._m_full, self._m_screen):
                    mm.remove(display=v.display_id)
                touched.append(v.display_id)
                if v.close:
                    try:
                        v.close()
                    except Exception:
                        log.exception("closing viewer of removed display failed")
                continue
            if v.page not in self.pages_for(v.display_id):
                self._set_page(v, self.initial_page(v.display_id))
                touched.append(v.display_id)
            wall = self.wall_for(v.display_id)
            if wall is not None:
                v.cam_override = None  # a camera shown by command does not outlive joining a wall: it would hold the rotation
                host = self.keyboard_host(v)
                if wall.page or host.page != v.page:
                    self._set_page(host, host.page)
            v.last_grid = None  # page definitions may have changed: full repaint
            self.sync_font(v)
            self.sync_vt_lock(v)
            self.keyboard.attach(v)  # the keyboard setting may have changed
        self._init_display_metrics()
        self._wake.set()
        return touched

    def render_stalled(self, max_age: float = 30.0) -> str | None:
        """Liveness probe: a reason when the render loop has not run lately."""
        if self.last_pass_at is None:
            return None
        age = time.monotonic() - self.last_pass_at
        return f"render loop idle for {age:.0f} s" if age > max_age else None

    # ---- registry ---------------------------------------------------------------------

    def pages_for(self, display_id: str) -> list[str]:
        """The pages a display can show now: its dashboard (a command's or schedule's override, else the
        assignment), else its own list, else all pages."""
        display_id = self.lead_of(display_id)
        return self.config.page_names_for(display_id, dashboard=self.store.display_state(display_id).get("dashboard"))

    def games_allowed(self, display_id: str) -> bool:
        """The display's ``games`` switch (#604); a video wall follows its lead, like its pages."""
        c = self.config.displays.get(self.lead_of(display_id))
        return c is not None and c.games

    def dashboard_for(self, display_id: str) -> dash.Dashboard | None:
        display_id = self.lead_of(display_id)
        return dash.effective_dashboard(self.config, self.store.display_state(display_id), display_id)

    def look_for(self, display_id: str) -> night.Look:
        """The night look and brightness in force on a display (#799)."""
        return dash.effective_look(self.config, self.store.display_state(display_id), display_id)

    def theme_for(self, display_id: str) -> themes.Theme:
        """The theme as the display's text shows it: with its night look and brightness applied."""
        return themes.for_look(self.base_theme_for(display_id), self.look_for(display_id))

    def pixel_theme_for(self, display_id: str) -> themes.Theme:
        """The theme of the pixel boxes on a text page: the pump filters their picture, so no brightness here; in the
        red look they start from the red theme, so a light theme does not turn them into bright red blocks."""
        theme = self.base_theme_for(display_id)
        return themes.for_look(theme, night.Look("red")) if self.look_for(display_id).red else theme

    def base_theme_for(self, display_id: str) -> themes.Theme:
        """The theme without them: what pictures take their accents from (the pump filters the finished picture)."""
        name = dash.effective_theme_name(self.config, self.store.display_state(display_id), display_id)
        return themes.resolve(name, self.config.themes)

    def rotation_pages(self, v: Viewer) -> list[str]:
        """The pages that rotate for this viewer: the dashboard's rotating subset, minus pages the display is
        too small for (17.1: skipped rather than shown broken)."""
        d = self.dashboard_for(v.display_id)
        names = list(d.rotation_pages()) if d else self.pages_for(v.display_id)
        names = [n for n in names if n in self.config.pages or not self.config.pages]
        if d and not self.games_allowed(v.display_id):  # #604: a dashboard's own rotation list
            names = [n for n in names if not self.config.is_game_page(n)]
        cols, rows = self.view_size(v)
        return [n for n in names if dash.page_fits(self.config, n, cols, rows)]

    def initial_page(self, display_id: str) -> str:
        pages = self.pages_for(display_id)
        want = self.store.display_state(display_id).get("page")
        if want in pages:
            return want
        return pages[0] if pages else ""

    def add(self, v: Viewer) -> bool:
        old = self._viewers.get(v.display_id)
        if old is None and len(self._viewers) >= self.max_viewers:
            return False
        now = self.clock()
        if old is not None:
            self._viewers.pop(v.display_id, None)
            if old.close:
                try:
                    old.close()
                except Exception:
                    log.exception("closing replaced viewer failed")
        self._viewers[v.display_id] = v
        st = self.store.display_state(v.display_id)
        pages = self.pages_for(v.display_id)
        if v.page not in pages:
            v.page = self.initial_page(v.display_id)
        v.screen_on = bool(st.get("screen", True))
        v.connected_since = v.connected_since or now
        rot = self._rotate_interval(v.display_id, v.page)
        v.rotating = self._rotates(v.display_id)
        v.next_rotate = now + rot
        v.next_full = now + FULL_REPAINT_EVERY
        self._wall_join(v)
        v.base_profile = v.base_profile or v.profile
        th = self.theme_for(v.display_id)
        v.profile, v.theme_key = themes.apply_profile(v.base_profile, th), th.key
        v.last_grid = None
        v.sent_keys = ()
        v.sent_any = False
        v.vt_sent = None
        self.sync_vt_lock(v)
        self.keyboard.attach(v)  # C {"keys"} right after the name (and font) of the attach sequence
        if v.send_control:
            # screen state first: a client kept dark across a reconnect must not
            # wake up for the attach bytes (docs/wire.md)
            self._safe_control(v, {"screen": "on" if v.screen_on else "off"})
        self._safe_send(v, self._attach(v.profile))
        v.attached = True
        self.sync_font(v)
        self._m_viewers.set(len(self._viewers))
        self._m_conn.set(1, display=v.display_id)
        upd = self.client_update(v.display_id)
        if upd is not None:
            self._m_outdated.set(1 if upd["outdated"] else 0, display=v.display_id)
        self._m_screen.set(1 if v.screen_on else 0, display=v.display_id)
        self._wake.set()
        return True

    def forget_metrics(self, display_id: str) -> None:
        """A display was deleted: drop every metric series labelled with it. A viewer still attached is detached
        first: its session ends later (the close is asynchronous), and detaching then would set the
        connected/graphics gauges of the deleted display to 0 again."""
        v = self._viewers.get(display_id)
        if v is not None:
            self.remove(v)
        for mm in (self._m_conn, self._m_outdated, self._m_skew, self._m_rtt, self._m_offset, self._m_sync_age,
                   self._m_gfx_frames, self._m_gfx_skipped, self._m_gfx_bytes,
                   self._m_gfx_render, self._m_gfx_on, self._m_gfx_motion, self._m_gfx_fps, self._m_bytes, self._m_full, self._m_screen,
                   self.keyboard._m_keys, *self._m_health.values()):
            mm.remove_matching(display=display_id)

    def close_viewer(self, display_id: str) -> bool:
        """End the session of the attached viewer ``display_id`` (the viewer key was deleted): the registry no
        longer feeds it, so close it instead of leaving a frozen screen. True if one was attached."""
        v = self._viewers.get(display_id)
        self.forget_metrics(display_id)
        if v is None:
            return False
        if v.close:
            v.close()
        return True

    def remove(self, v: Viewer) -> None:
        if v.gfx_pump is not None:
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None
            self._m_gfx_on.set(0, display=v.display_id)
        self.keyboard.detach(v)
        self.store.flush_radar_views()  # a radar view changed by a held key less than a second ago (#365)
        if self._viewers.get(v.display_id) is v:
            del self._viewers[v.display_id]
            self._m_viewers.set(len(self._viewers))
            self._m_conn.set(0, display=v.display_id)
            self._m_outdated.remove(display=v.display_id)
            self._m_skew.remove(display=v.display_id)
            self._m_rtt.remove(display=v.display_id)
            self._m_offset.remove(display=v.display_id)
            self._m_sync_age.remove(display=v.display_id)
            for g in self._m_health.values():
                g.remove(display=v.display_id)
            if v.display_id.startswith("viewer:"):
                # an SSH pty viewer is not a configured display: nothing keeps its series, so none outlive the session
                self.forget_metrics(v.display_id)

    def client_update(self, display: str) -> dict | None:
        """Update tracking of the connected display's client (``core.clientver.assess``); None without a client hello."""
        v = self._viewers.get(display)
        if v is None or not v.client_hello:
            return None
        from ttywall.core import clientver
        from ttywall.web.clientpack import server_info

        return clientver.assess(v.client_hello, server_info(), clientver.wanted(
            self.config.displays.get(display), dash.effective_mode(self.config, self.store.display_state(display), display)))

    def get(self, display_id: str) -> Viewer | None:
        return self._viewers.get(display_id)

    def viewers(self) -> list[Viewer]:
        return list(self._viewers.values())

    def request_repaint(self, v: Viewer) -> None:
        v.last_grid = None
        self._m_full.inc(display=v.display_id)
        self._wake.set()

    def resize(self, v: Viewer, cols: int, rows: int) -> None:
        if cols <= 0 or rows <= 0:
            return
        v.cols, v.rows = cols, rows
        v.last_grid = None
        self._wake.set()

    def set_status(self, v: Viewer, status: dict) -> None:
        v.status = dict(status)
        if status.get("saver_error") and v.pixel_savers:  # it cannot draw: text savers for this connection (#793)
            log.warning("display %s: screensaver: %s", v.display_id, status["saver_error"])
            v.pixel_savers = frozenset()
            self._wake.set()
        if isinstance(status.get("font"), str):
            v.font = status["font"]
        g = status.get("glyphs")
        base = v.base_profile or v.profile
        if g in ("blocks", "basic") and base.name.startswith("linux"):
            want = profile_for_term("linux", g, status.get("borders"))
            if want.name != base.name:
                # the console font changed its glyph coverage (a font the client could not patch, or could):
                # lay out with the glyphs it has, in full
                v.base_profile = want
                th = self.theme_for(v.display_id)
                v.profile, v.theme_key = themes.apply_profile(want, th), th.key
                v.last_grid = None
                self._wake.set()
        if v.font_wait_until and (v.font == v.font_requested or status.get("font_error")):
            # the font change is done (or failed): lay out for the size this status carries, repaint in full
            v.font_wait_until = 0.0
            v.last_grid = None
            self._wake.set()
        self._m_screen.set(1 if v.screen_on else 0, display=v.display_id)
        if isinstance(status.get("clock_skew"), (int, float)):
            self._m_skew.set(status["clock_skew"], display=v.display_id)
        rtt = status.get("rtt_ms")
        if isinstance(rtt, (int, float)) and not isinstance(rtt, bool) and 0 <= rtt <= 60000:
            self._m_rtt.set(rtt / 1000.0, display=v.display_id)
        net = status.get("net") if isinstance(status.get("net"), dict) else {}
        for key, g, scale in (("clock_offset_ms", self._m_offset, 0.001), ("clock_synced_ago", self._m_sync_age, 1)):
            if isinstance(net.get(key), (int, float)):
                g.set(net[key] * scale, display=v.display_id)
            elif "net" in status:
                g.remove(display=v.display_id)
        extra = status.get("health") if isinstance(status.get("health"), dict) else {}
        for k, g in self._m_health.items():  # the device's own health (#16); a value not reported (any more) is removed
            if k in HEALTH_BYTES:
                val = extra.get(k)
                val = val * 1048576 if isinstance(val, (int, float)) and not isinstance(val, bool) else None
            elif k == "disk_ratio":
                u, t = extra.get("disk_used_mb"), extra.get("disk_total_mb")
                val = min(u / t, 1.0) if isinstance(u, (int, float)) and isinstance(t, (int, float)) and t > 0 else None
            else:
                val = status.get(k)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                g.set(val, display=v.display_id)
            else:
                g.remove(display=v.display_id)

    # ---- page control -------------------------------------------------------------------

    def _rotate_interval(self, display_id: str, page: str | None = None) -> float:
        """Seconds per page: the dashboard's ``every`` (a page's ``dwell`` overrides it), else the display's own."""
        d = self.dashboard_for(display_id)
        if d is not None:
            return d.dwell_for(page) if page else d.every
        c = self.config.displays.get(self.lead_of(display_id))
        return c.rotate if c else 0.0

    def _rotates(self, display_id: str) -> bool:
        """Rotation on or off: the last command, else on when the dashboard or display has an interval."""
        st = self.store.display_state(self.lead_of(display_id))
        return bool(st["rotate"]) if "rotate" in st else self._rotate_interval(display_id) > 0

    def _set_page(self, v: Viewer, page: str, *, manual: bool = False) -> None:
        wall = self.wall_for(v.display_id)
        if wall is not None and wall.page:
            page = wall.page
        changed = page != v.page
        now = self.clock()
        for m in self._wall_peers(v):  # a wall has one page and one rotation clock (#134)
            if page != m.page:
                m.page = page
                m.last_grid = None
            m.next_rotate = now + self._rotate_interval(m.display_id, page)
            if manual:  # a command shows the page and pauses rotation for one period (17.2)
                m.pause_until = m.next_rotate
                m.cam_override = None  # the latest command wins: a page ends a shown camera
        if changed:
            for d in wall.members() if wall is not None else (v.display_id,):
                self.store.set_display_state(d, page=page)
        self._wake.set()

    def select_page_index(self, v: Viewer, index: int) -> bool:
        """Select the ``index``-th (0-based) page of the display; False if out of range."""
        pages = self.pages_for(v.display_id)
        if 0 <= index < len(pages):
            self._set_page(v, pages[index], manual=True)
            return True
        return False

    def next_page(self, v: Viewer, step: int = 1) -> None:
        pages = self.pages_for(v.display_id)
        if not pages:
            return
        try:
            i = pages.index(v.page)
        except ValueError:
            i = -1 if step > 0 else 0
        self._set_page(v, pages[(i + step) % len(pages)], manual=True)

    # ---- ViewerControl --------------------------------------------------------------------

    def command_screen(self, display: str, on: bool) -> bool:
        v = self._viewers.get(display)
        if v is None:
            return False
        if not on and v.saver_pixels is not None:
            self._saver_end(v)  # the client drops its saver when it goes dark; off and on again starts a new one (#793)
        v.screen_on = on
        self._m_screen.set(1 if on else 0, display=display)
        if v.send_control:
            self._safe_control(v, {"screen": "on" if on else "off"})
        if on:
            v.last_grid = None
        self._wake.set()
        return True

    # ---- the camera command (docs/plugins/camera.md "Showing a camera by command") -------------------------------

    def command_camera(self, display: str, camera: str, seconds: float | None = None, *, by: str = "",
                       at: float | None = None) -> str:
        """Show ``camera`` (a name as shown, or ``<source>/<camera>``) full screen on ``display`` for ``seconds``
        (None = 2 min, 0 = until cleared). Raises ``CameraRefused``; returns the name shown."""
        from ttywall.core import camctl

        v = self._viewers.get(display)
        if v is None:
            raise camctl.CameraRefused("not_connected", "the display is not connected")
        secs = camctl.check_seconds(seconds)
        if self.wall_for(display) is not None:
            raise camctl.CameraRefused("not_graphics", "a display in a video wall cannot show a camera by command")
        if dash.effective_mode(self.config, self.store.display_state(display), display) != "graphics" or v.gfx is None:
            raise camctl.CameraRefused("not_graphics", "this display shows text pages: set its mode to graphics (and use "
                                       "a client with a framebuffer) to show a camera picture")
        from ttywall.render.gfx.truecolour import truecolour_format

        name = truecolour_format(v.gfx["fmt"])
        if name is None or name not in v.gfx.get("enc", ()):
            raise camctl.CameraRefused("no_truecolour", "this display's client cannot show true-colour pictures")
        if self.cameras is None or not self._gfx_available():
            raise camctl.CameraRefused("not_graphics", "camera pictures are not available on this server")
        c = camctl.resolve(self.config, self.store, display, camera)
        now = self.clock()
        v.cam_override = CamOverride(c.source, c.camera, c.name, now + secs if secs else 0.0, by, at if at is not None else time.time())
        if v.keys is not None:
            v.keys.cam = type(v.keys.cam)()
        v.last_grid = None
        self._wake.set()
        return c.name

    def clear_camera(self, display: str, *, by: str = "") -> bool:
        v = self._viewers.get(display)
        if v is None or v.cam_override is None:
            return False
        v.cam_override = None
        v.last_grid = None
        self._wake.set()
        return True

    def reset_radar_view(self, display: str, page: str | None = None, *, by: str = "") -> list[str]:
        """Forget the remembered radar view of a display (one page or all) and show the page's own view at once (#365).
        Works for a display that is offline too; returns the pages that had a remembered view."""
        gone = self.store.reset_radar_views(display, page)
        v = self._viewers.get(display)
        ks = getattr(v, "keys", None) if v is not None else None
        if ks is not None and (page is None or page == v.page):
            g = ks.gfx
            g.follow, g.pre = False, None
            g.range_km, g.de, g.dn, g.sweep = None, 0.0, 0.0, None
            v.last_grid = None
            self._wake.set()
        return gone

    def camera_of(self, display: str) -> str | None:
        """The name of the camera a command is showing on ``display`` now, or None."""
        v = self._viewers.get(display)
        return v.cam_override.name if v is not None and v.cam_override is not None else None

    def camera_note(self, display: str) -> dict[str, Any] | None:
        """What the mirror says while a camera command is active: the camera's name, the seconds left and the end
        as ``HH:MM`` in the server's zone (both None = until cleared). Never a picture (docs/design/cameras.md)."""
        v = self._viewers.get(display)
        ov = v.cam_override if v is not None else None
        now = self.clock()
        if ov is None or (ov.until and now >= ov.until):  # ran out: the next render pass shows the page again
            return None
        if not ov.until:
            return {"name": ov.name, "seconds_left": None, "until": None}
        from datetime import datetime, timezone
        from zoneinfo import ZoneInfo

        try:
            tz: Any = ZoneInfo(self.config.timezone or "UTC")
        except Exception:  # noqa: BLE001 - an unknown zone name: UTC, like the schedules
            tz = timezone.utc
        # the end in the server's zone (the display's own clock uses it), not the browser's
        until = datetime.fromtimestamp(time.time() + (ov.until - now), tz).strftime("%H:%M")
        return {"name": ov.name, "seconds_left": max(1, int(ov.until - now + 0.999)), "until": until}

    def command_by_keyboard(self, fn: Callable[[Any], Any]) -> None:
        """Run a controller call as a keyboard command (origin ``keyboard``, 17.8): the latest command wins like
        any other; the keyboard's own hold on the page is not cleared by it."""
        if self.controller is None:
            from ttywall.control.controller import StoreController

            self.controller = StoreController(self.store, self)
        self._by_keyboard = True
        try:
            fn(self.controller)
        finally:
            self._by_keyboard = False

    def _foreign_command(self, v: Viewer) -> None:
        """A page/rotation command from anywhere else ends the keyboard's hold: it wins (17.8)."""
        if not self._by_keyboard and v.keys is not None:
            v.keys.hold_until = 0.0
            v.keys.paused_until = 0.0

    def command_page(self, display: str, page: str) -> bool:
        v = self._viewers.get(display)
        if v is None or page not in self.pages_for(display) or self._fixed_wall(display):
            return False
        self._foreign_command(v)
        self._set_page(v, page, manual=True)
        return True

    def current_page(self, display: str) -> str | None:
        """The page a connected display shows now (None when it is not connected): what a ``for:`` webhook puts back."""
        v = self._viewers.get(display)
        return v.page if v is not None else None

    def command_next_page(self, display: str) -> bool:
        v = self._viewers.get(display)
        if v is None or self._fixed_wall(display):
            return False
        self._foreign_command(v)
        self.next_page(v)
        return True

    def command_prev_page(self, display: str) -> bool:
        v = self._viewers.get(display)
        if v is None or self._fixed_wall(display):
            return False
        self._foreign_command(v)
        self.next_page(v, -1)
        return True

    def screensaver_showing(self, display: str) -> bool:
        v = self._viewers.get(display)
        return bool(v is not None and v.saver is not None)

    def keyboard_active(self, display: str) -> bool:
        return self.keyboard.keyboard_active(self._viewers.get(display))

    def command_rotate(self, display: str, on: bool) -> bool:
        v = self._viewers.get(display)
        if v is None:
            return False
        self._foreign_command(v)
        for m in self._wall_peers(v):
            m.rotating = on
            m.next_rotate = self.clock() + (self._rotate_interval(m.display_id, m.page) or 10.0)
            m.pause_until = 0.0
        wall = self.wall_for(display)
        for d in wall.members() if wall is not None else ():
            if d != display:
                self.store.set_display_state(d, rotate=on)  # whichever member drives the wall after a restart
        self._wake.set()
        return True

    def refresh(self, display: str) -> bool:
        """A dashboard, theme, flash or rotation override changed (command or schedule): the next pass picks up
        the theme and flashing; pages and rotation are re-read here."""
        wall = self.wall_for(display)
        v = self._viewers.get(display) or (self._wall_driver(wall) if wall is not None and wall.lead == display else None)
        if v is None:
            return False
        self._reselect(v, clock=wall is None or wall.lead == display)
        self.sync_vt_lock(v)
        self._wake.set()
        return True

    def _reselect(self, v: Viewer, *, clock: bool = True) -> None:
        """After a dashboard change: stay on the page when the new dashboard has it, else go to its first page;
        take the rotation setting again (``clock``; not for an override of a wall member other than the lead)."""
        if v.page not in self.pages_for(v.display_id):
            self._set_page(v, self.initial_page(v.display_id))
        if not clock:
            return
        for m in self._wall_peers(v):
            m.rotating = self._rotates(m.display_id)
            m.next_rotate = self.clock() + (self._rotate_interval(m.display_id, m.page) or 10.0)
            m.pause_until = 0.0

    def command_update_client(self, display: str) -> str:
        """#279: hint the display's client that the server has another client. The device decides and verifies.
        Returns ``requested``, ``not_allowed`` (its client did not offer updates), ``not_connected``,
        ``no_client`` (this server has no client files) or ``up_to_date`` (also: newer than the server)."""
        from ttywall.core import clientver
        from ttywall.web.clientpack import server_info

        v = self._viewers.get(display)
        if v is None or v.send_control is None or not getattr(v, "client_hello", None):
            return "not_connected"
        info = server_info()
        if info is None:
            return "no_client"
        status = clientver.assess(v.client_hello, info)["status"]
        if status not in (clientver.UPDATE, clientver.UNKNOWN):
            return "up_to_date"
        result = "requested" if "update" in v.caps else "not_allowed"
        note = {"state": "requested" if result == "requested" else "refused", "version": info["client_version"],
                "sha256": info["sha256"], "time": int(time.time())}
        if result == "not_allowed":
            note["reason"] = "not_allowed"
        v.update_note = note
        v.status = {**v.status, "update": note}
        self._safe_control(v, {"update": {"version": info["client_version"], "sha256": info["sha256"]}})
        self._wake.set()
        return result

    def update_status(self, display: str) -> dict | None:
        """The last update state of a connected display (#279), else None."""
        v = self._viewers.get(display)
        return (v.status or {}).get("update") if v is not None else None

    def command_console_rotate(self, display: str, turns: int) -> str:
        """Turn the console of one display (quarter turns clockwise, 0-3). The client remembers it and restarts
        itself. Returns ``requested``, ``not_supported`` (its client did not offer it: older, or no root step on the
        device) or ``not_connected``."""
        v = self._viewers.get(display)
        if v is None or v.send_control is None:
            return "not_connected"
        if "rotate" not in v.caps:
            return "not_supported"
        self._safe_control(v, {"rotate": turns})
        return "requested"

    def console_rotation_of(self, display: str) -> int | None:
        """The console rotation a connected display reports (0-3); None when it cannot be turned from here."""
        v = self._viewers.get(display)
        if v is None or "rotate" not in v.caps:
            return None
        r = (v.client_hello or {}).get("rotate")
        return r if r in (1, 2, 3) else 0

    def command_identify(self, display: str) -> bool:
        v = self._viewers.get(display)
        if v is None:
            return False
        v.identify_until = self.clock() + IDENTIFY_SECONDS
        if v.send_control:
            self._safe_control(v, {"identify": True})
        self._wake.set()
        return True

    # ---- rendering ------------------------------------------------------------------------

    def _safe_send(self, v: Viewer, data: bytes) -> None:
        if not data:
            return
        try:
            v.send(data)
            self._m_bytes.inc(len(data), display=v.display_id)
        except Exception:
            log.exception("send to viewer %s failed", v.display_id)

    def _safe_control(self, v: Viewer, obj: dict) -> None:
        try:
            assert v.send_control is not None
            v.send_control(obj)
        except Exception:
            log.exception("control send to viewer %s failed", v.display_id)

    def sync_vt_lock(self, v: Viewer) -> None:
        """#272: tell the client whether to refuse console switching, at attach and whenever the effective value
        changes (setting, MQTT). Sent only to a client with the ``vtlock`` capability (an older one has no lock
        control and keeps its own ``lock_vt``)."""
        if not v.send_control or "vtlock" not in v.caps:
            return
        want = dash.effective_vt_lock(self.config, self.store.display_state(v.display_id), v.display_id)
        if want != v.vt_sent:
            v.vt_sent = want
            self._safe_control(v, {"vt_lock": want})

    def sync_font(self, v: Viewer) -> None:
        """17.4: ask the client for the font configured for this display when it differs from the one in use. A
        font the device did not list is never requested; one request per setting (a failed one is not retried
        until the setting changes). The client's status frame then carries the new size and the layout reflows."""
        c = self.config.displays.get(v.display_id)
        want = (c.font or "") if c else ""
        if v.font_trial:
            if self.clock() < v.font_trial_until:
                want = v.font_trial
            else:  # the trial is over: back to the configured font, or to the one the device ran before
                want = want or v.font_trial_back
                v.font_trial, v.font_trial_until = "", 0.0
        if not want or not v.send_control or "font" not in v.caps or want == v.font or want == v.font_requested:
            return
        if v.fonts and want not in v.fonts:
            return
        v.font_requested = want
        # 17.4: the server waits up to 2 s for the status frame with the new size before it paints again, so no
        # frame laid out for the old grid lands on the resized console
        v.font_wait_until = self.clock() + FONT_WAIT
        self._safe_control(v, {"font": {"file": want}})

    def try_font(self, display_id: str, file: str, seconds: float) -> None:
        """Show ``file`` on a connected display for ``seconds`` (the web interface's "Try it"), then go back to the
        configured font (or the one in use before). Nothing is stored. Raises ``ValueError`` with a reason."""
        v = self._viewers.get(display_id)
        if v is None or not v.send_control:
            raise ValueError("the display is not connected")
        if "font" not in v.caps:
            raise ValueError("this display's client cannot change its console font")
        if v.fonts and file not in v.fonts:
            raise ValueError("the device does not have that font")
        if not v.font_trial:
            v.font_trial_back = v.font
        v.font_trial, v.font_trial_until = file, self.clock() + seconds
        v.font_requested = "" if v.font != file else v.font_requested
        self.sync_font(v)
        self._wake.set()

    def _rotate_due(self, now: float) -> None:
        """Rotation (17.2). While a page holds an unacknowledged crit (``hold_on_problem``) the display jumps to it
        and stays; otherwise the next page comes after the dwell time. A page command pauses both for one period."""
        for v in list(self._viewers.values()):
            if not v.rotating or now < v.pause_until or isinstance(v.saver, PageSaver):
                continue  # a page shown as screensaver holds the rotation of the page underneath (#905)
            wall = self.wall_for(v.display_id)
            if wall is not None and (wall.page or v is not self.keyboard_host(v)):
                continue  # the wall rotates once, as its host; a fixed page does not rotate
            ks = v.keys
            if self.keyboard.picture(v) == "cameras" and (
                    v.cam_override is not None or (ks is not None and ks.cam.full)):
                continue  # a camera is open full screen (by key or command) and shown: the page holds (a command
                # that cannot be shown now, e.g. the display went to text mode, does not stop the rotation)
            if self._match_holds(v):
                v.next_rotate = now + (self._rotate_interval(v.display_id, v.page) or 10.0)
                continue  # a running match (#813): no rotation and no jump to a problem, whose border and count show
            if self.keyboard.game_active(v):
                continue  # a game is being played on this page (#604): it holds the display like an open camera
            if ks is not None and ks.active(now):
                continue  # someone is at the keyboard: nothing moves under their hands, a new crit included (17.8)
            kb_held = ks is not None and ks.held(now)
            d = self.dashboard_for(v.display_id)
            if d is not None and d.hold_on_problem:
                cols, rows = self.view_size(v)
                held = dash.holding_pages(self.store, self.config, [
                    n for n in d.pages if dash.page_fits(self.config, n, cols, rows)])
                if held:
                    if v.page not in held:
                        self._set_page(v, held[0])
                    else:
                        v.next_rotate = now + (self._rotate_interval(v.display_id, v.page) or 10.0)
                    continue
            if now >= v.next_rotate and not kb_held:
                if self._rotate_interval(v.display_id) <= 0:
                    continue  # rotation switched on by hand on a dashboard with no ``every``: stay
                self._rotate_next(v)

    def _match_holds(self, v: Viewer) -> bool:
        """The page on screen shows a scoreboard of a running match and may keep it."""
        hit = scoreboard.page_target(self.config, v.page)
        return hit is not None and hit[2] and boards.engine().match_running(hit[0], hit[1])

    def _rotate_next(self, v: Viewer) -> None:
        names = self.rotation_pages(v)
        if not names:
            v.next_rotate = self.clock() + (self._rotate_interval(v.display_id) or 10.0)
            return
        try:
            i = names.index(v.page)
        except ValueError:
            i = -1
        self._set_page(v, names[(i + 1) % len(names)])

    def render_pass(self) -> None:
        """Render every viewer once (synchronous; ``run`` calls this)."""
        t0 = time.perf_counter()
        now = self.clock()
        # 1 Hz = the phase changes every second; 0.5 Hz = every two seconds (17.6, never above 1 Hz)
        phase = (int(now) if self.store.policy.flash_rate >= 1 else int(now) // 2) % 2
        self._rotate_due(now)
        self.store.messages.prune()
        if now >= self._next_prune:
            self._next_prune = now + 60.0
            self.prune_unknown_displays()
        crit = self._bell_crit()
        cache: dict[tuple, Grid] = {}
        walls: dict[tuple, Any] = {}  # per pass: a wall's graphics decision and keyboard layer are worked out once
        bodies: dict[tuple, Any] = {}  # page bodies shared by displays that differ only in header/footer/banner (#543)
        for v in list(self._viewers.values()):
            self._bell_tick(v, now, crit)
            ov = v.cam_override
            if ov is not None and ov.until and now >= ov.until:
                v.cam_override, v.last_grid = None, None  # the camera command ran out: the page shows again
            if v.keys is not None and (not self.in_wall(v) or v is self.keyboard_host(v)):
                try:
                    self.keyboard.tick(v, now)
                except Exception:
                    log.exception("keyboard timers of %s failed", v.display_id)
            if not v.screen_on and v.framed:
                if v.saver_pixels is not None or isinstance(v.saver, PageSaver):  # the client dropped its saver (#793)
                    self._saver_end(v)
                self._photos_dark(v)
                continue  # the client blanks its own screen; nothing to draw
            if now < v.font_wait_until:
                continue  # a console font is being loaded (sync_font)
            swapped: tuple | None = None
            try:
                pages = self.pages_for(v.display_id)
                try:
                    idx = pages.index(v.page)
                except ValueError:
                    idx = 0
                dp = self.store.policy.displays.get(v.display_id)
                dstate = self.store.display_state(v.display_id)
                theme = self.theme_for(v.display_id)
                if theme.key != v.theme_key:
                    self._retheme(v, theme)
                self.sync_font(v)
                wall = self.wall_for(v.display_id)
                if wall is not None:  # #134: this display shows its slice of the wall's page
                    if v.saver is not None:
                        self._saver_end(v)
                    self.keyboard.sync_any(v)
                    self._wall_pass(v, wall, now, phase, theme, cache, bodies, walls)
                    continue
                msgs, banner = self._messages(v, now, bool(dp and dp.never_flash) or dstate.get("flash") is False)
                showing = self._screensaver(v, now, msgs, dstate, theme)
                self.keyboard.sync_any(v)
                if showing:
                    continue
                shown = v.saver if isinstance(v.saver, PageSaver) else None
                if shown is not None:  # #905: draw that page instead; page and keyboard state come back below
                    swapped = (v.page, v.keys)
                    v.page, v.keys, pages, idx = shown.page, None, [shown.page], 0
                if v.keys is not None and v.keys.game is not None:  # a game (#604): the steps that are due
                    self.keyboard.game_step(v, now, banner=bool(banner))  # a dismissed or widget-only message does not pause
                hints, kmsg, khold = self.keyboard.footer(v, now) if v.keys is not None else ((), "", "")
                scroll = self.keyboard.scroll_for(v) if v.keys is not None else ()
                hdr = dash.effective_header(self.config, dstate, v.display_id)
                dash_kpi = () if shown is not None else self._dashboard_kpi(v.display_id)
                info = HeaderInfo(
                    display_id=v.display_id,
                    page_name=v.page,
                    page_index=idx,
                    page_count=len(pages),
                    now=float(int(now)),
                    timezone=self.config.timezone,
                    time_format=self.config.time_format,
                    header_clock=hdr["clock"],
                    header_date=hdr["date"],
                    header_seconds=hdr["seconds"],
                    header_spinner=hdr["spinner"],
                    kpi=dash_kpi,
                    connected_since=v.connected_since or None,
                    screen_on=v.screen_on,
                    rotating=v.rotating and shown is None,
                    identify=now < v.identify_until,
                    no_flash=bool(dp and dp.never_flash) or dstate.get("flash") is False,
                    screen_signal=(dp.screen_signal if dp and dp.screen_signal else self.store.policy.screen_signal),
                    hints=hints, message=kmsg, hold=khold, banner=banner, messages=msgs,
                    game=self.keyboard.game_frame(v) if v.keys is not None and v.page in self.config.pages
                    and "game" in self.config.pages[v.page] else None,
                )
                lk = self.look_for(v.display_id)
                self._drop_stale_look(v, lk)
                gfx_on = self._graphics(v, now, no_flash=info.no_flash)
                self._apply_look(v, lk)
                self._saver_status(v, now, shown)
                if gfx_on and (now >= v.mirror_wanted_until or (v.mirror_grid is not None and now < v.mirror_at + 1.0)):
                    v.last_grid = None  # nobody looks at the text mirror (or it is current): no render for it
                    continue
                if not gfx_on and self._thumbnails(v.page):
                    info = replace(info, thumbnails=True)   # half-block camera pictures, for a display only (#283)
                penv = None if gfx_on else self._layer_env(v, now, self.pixel_theme_for(v.display_id))     # pixel boxes over the text (#149)
                if penv is None and self._is_layer(v):    # S2: G off first, then the text paints over the old boxes
                    self._gfx_stop(v)
                    v.last_grid = None
                key = (v.page, v.cols, v.rows, v.profile.name, phase, info, theme.key, scroll, penv is not None)
                srcs = self._stamp_sources(v.page, dash_kpi)
                stamp = self.store.page_stamp(srcs)  # read before the render: a change made
                # while drawing (an expiry) only costs one more render
                jit = jitter_offset(now) if self._jitter_on(v.display_id) and penv is None else (0, 0)
                key = key + (jit,)  # a new hour moves the picture: one more render
                if (v.last_grid is not None and key == v.last_key and v.keys is None and penv is None
                        and stamp == v.last_version and now < v.next_full):
                    continue  # the same page from the same data in the same second: the differ would find nothing
                grid = cache.get(key[:-1])
                if grid is None:
                    kw: dict[str, Any] = {} if penv is None else {"pixels": penv}
                    if scroll:  # a box the keyboard scrolled is drawn for this display alone
                        kw["scroll"] = dict(scroll)
                    if self._render is _default_render:
                        kw["bodies"] = bodies
                    grid = self._render(self.store, v.page, v.cols, v.rows, v.profile, phase, info, **kw)
                    remap = theme.remap()
                    grid = themes.recolour(grid, remap)
                    cache[key[:-1]] = grid
                if shown is not None:  # the line with the time, over the page's header or footer
                    grid = self._with_status(grid, now, theme, banner=bool(banner))
                if gfx_on:  # the text layout is painted when the page leaves graphics (full); the mirror keeps it
                    v.mirror_grid, v.mirror_at, v.last_grid = grid, now, None
                    continue
                if v.keys is not None:
                    v.marks = list(getattr(grid, "marks", ()))
                    self.keyboard.reconcile(v, grid)
                    grid = self.keyboard.layer(v, grid, now, tz=self.config.timezone, page_no=idx + 1,
                                               pages=len(pages))
                if penv is not None:
                    self._layer(v, grid, now, theme, info, phase, status=shown is not None)
                    self._apply_look(v, lk)
                if jit != (0, 0):
                    grid = shift_grid(grid, *jit)  # against burn-in (#85): the whole picture one cell over
                if now >= v.next_full:
                    v.last_grid = None
                    v.next_full = now + FULL_REPAINT_EVERY
                if v.last_grid is None:
                    self._m_full.inc(display=v.display_id)
                data = self._diff(v.last_grid, grid, v.profile)
                if data:
                    self._safe_send(v, data)
                v.last_grid = grid
                v.last_key, v.last_version = key, stamp
            except Exception:
                log.exception("render for viewer %s failed", v.display_id)
            finally:
                if swapped is not None:
                    v.page, v.keys = swapped
            if v.gfx_pump is not None and v.last_grid is not None and not self._is_layer(v):
                # the text of the page that follows is queued (the console keeps it invisibly), now G off shows it
                self._gfx_stop(v)
        self._m_render.observe(time.perf_counter() - t0)
        self.passes += 1
        self.last_pass_at = time.monotonic()

    def _thumbnails(self, page: str) -> bool:
        """The page asks for half-block camera pictures on text displays (#283)."""
        return (dash.page_graphics(self.config, page) or {}).get("thumbnail") is True

    def _jitter_on(self, display_id: str) -> bool:
        d = self.config.displays.get(display_id)
        return bool(d and d.jitter)

    def wall_for(self, display_id: str) -> W_.Wall | None:
        return W_.wall_of(self.config.walls, display_id) if self.config.walls else None

    def lead_of(self, display_id: str) -> str:
        """The display whose pages, dashboard, rotation and keyboard setting count: the lead of its wall, else itself."""
        wall = self.wall_for(display_id)
        return wall.lead if wall is not None else display_id

    def _fixed_wall(self, display_id: str) -> bool:
        wall = self.wall_for(display_id)
        return wall is not None and bool(wall.page)

    def view_size(self, v: Viewer) -> tuple[int, int]:
        """The cells a page is laid out in for ``v``: its screen, or the whole wall it belongs to."""
        wall = self.wall_for(v.display_id)
        lay = self.wall_layout(wall) if wall is not None else None
        return (lay.cols, lay.rows) if lay is not None else (v.cols, v.rows)

    def keyboard_host(self, v: Viewer) -> Viewer:
        """The one viewer a wall's keys act as: the first connected member in reading order that has a keyboard state
        (the lead, normally), else the first connected one. ``v`` itself outside a wall. Members share one state."""
        wall = self.wall_for(v.display_id)
        if wall is None:
            return v
        members = [m for d in wall.members() if (m := self._viewers.get(d)) is not None]
        return next((m for m in members if m.keys is not None), members[0] if members else v)

    def _wall_join(self, v: Viewer) -> None:
        """A member that attaches takes over the page and rotation the wall already has."""
        wall = self.wall_for(v.display_id)
        if wall is None:
            return
        peer = next((m for d in wall.members() if d != v.display_id and (m := self._viewers.get(d)) is not None), None)
        if peer is not None:
            v.page, v.rotating, v.next_rotate, v.pause_until = peer.page, peer.rotating, peer.next_rotate, peer.pause_until
        if wall.page:
            v.page, v.rotating = wall.page, False

    def wall_layout(self, wall: W_.Wall) -> W_.Layout | None:
        """Combined size of the wall from the displays connected now (None while none is)."""
        sizes = {d: (v.cols, v.rows) for d in wall.members() if (v := self._viewers.get(d)) is not None}
        return W_.layout(wall, sizes)

    def _wall_driver(self, wall: W_.Wall) -> Viewer | None:
        """The member whose page, messages and flash setting the whole wall uses: the lead (top left) when it is
        connected, else the first connected member in reading order. Every member renders the same page from the
        same header and banner, so the boxes line up across the screens."""
        for d in wall.members():
            if (m := self._viewers.get(d)) is not None:
                return m
        return None

    def _wall_messages(self, wall: W_.Wall, lead: Viewer, now: float, no_flash: bool) -> tuple[tuple, tuple]:
        """Like ``_messages`` for the whole wall: a message for any member (or its dashboard) is shown once, as the
        lead's ``messages`` setting says, so every member renders the same banner."""
        from ttywall.core.messages import banner_for

        c = self.config.displays.get(lead.display_id)
        mode = c.messages if c else "banner"
        members = [m for d in wall.members() if (m := self._viewers.get(d)) is not None]
        for m in members:
            m.msg_banner = ()
        if mode == "off":
            return (), ()
        targets = [(d, own.id if (own := dash.effective_dashboard(self.config, self.store.display_state(d), d)) else None)
                   for d in wall.members()]
        msgs = tuple(m for m in self.store.messages.active(now) if any(m.matches(d, b) for d, b in targets))
        if mode != "banner":
            return msgs, ()
        # dismissed on the wall = dismissed on any connected member: a member (the lead too) that reconnects comes back
        # with an empty set and must not bring a put-away banner back on every screen
        ids = {m.id for m in msgs}
        dismissed = set().union(*(m.msg_dismissed for m in members)) & ids if members else lead.msg_dismissed & ids
        for m in members or [lead]:
            m.msg_dismissed = set(dismissed)
        live = [m for m in msgs if m.id not in dismissed]
        flash_ok = not no_flash and self.store.flashing_enabled and not self.store.is_muted
        lead.msg_banner = banner_for(live, now, flash_ok=flash_ok)
        for m in members:  # ``x`` on any member of the wall reaches the banner (dismissed for the whole wall)
            m.msg_banner = lead.msg_banner
        return msgs, lead.msg_banner

    def _wall_identify(self, v: Viewer, now: float, phase: int, theme: themes.Theme, page: str, pages: list[str],
                       lead: Viewer, no_flash: bool) -> None:
        """The identify screen of one wall member, at its own size (not a slice of the wall)."""
        key = ("wall-identify", int(now), phase, v.cols, v.rows, v.profile.name, theme.key)
        if v.last_grid is not None and key == v.last_key:
            return
        info = HeaderInfo(
            display_id=v.display_id, page_name=page, page_index=pages.index(page) if page in pages else 0,
            page_count=len(pages), now=float(int(now)), timezone=self.config.timezone,
            time_format=self.config.time_format, header_clock=self.config.header_clock,
            header_date=self.config.header_date, header_seconds=self.config.header_seconds,
            header_spinner=self.config.header_spinner, connected_since=v.connected_since or None,
            screen_on=True, rotating=lead.rotating, identify=True, no_flash=no_flash,
            screen_signal=self.store.policy.screen_signal)
        grid = self._render(self.store, page, v.cols, v.rows, v.profile, phase, info)
        grid = themes.recolour(grid, theme.remap())
        data = self._diff(v.last_grid, grid, v.profile)
        if data:
            self._safe_send(v, data)
        v.last_grid, v.last_key, v.last_version = grid, key, ()

    def _wall_pass(self, v: Viewer, wall: W_.Wall, now: float, phase: int, theme: themes.Theme,
                   cache: dict, bodies: dict, done: dict) -> None:
        """One member of a wall in a render pass: pictures when the whole wall can show them, else its text slice."""
        if self._is_layer(v):
            self._gfx_stop(v)
            v.last_grid = None
        if wall.id not in done:
            done[wall.id] = self._wall_graphics(wall, now)
        pixels = done[wall.id] and now >= v.identify_until
        if not pixels or (now < v.mirror_wanted_until and (v.mirror_grid is None or now >= v.mirror_at + 1.0)):
            self._wall_send(v, wall, now, phase, theme, cache, bodies, done, mirror=pixels)
        if pixels:
            v.last_grid = None  # a full paint when the wall leaves graphics
        elif v.gfx_pump is not None and v.last_grid is not None:
            self._gfx_stop(v)  # the text is queued (the console keeps it invisibly), now G off shows it

    def _wall_graphics(self, wall: W_.Wall, now: float) -> bool:
        """Graphics pages across a wall (#134). The safe rule: pixels only when EVERY connected member is in graphics
        mode with a framebuffer of the same pixel format; else the whole wall shows text. The scene is built by the same
        code as for one display, given a stand-in viewer of the combined size whose "pump" is one pump per member."""
        members = [(d, m) for d in wall.members() if (m := self._viewers.get(d)) is not None]
        wv = self._wall_views.get(wall.id)
        able = bool(members) and all(
            m.gfx is not None and m.gfx_start is not None
            and dash.effective_mode(self.config, self.store.display_state(d), d) == "graphics" for d, m in members
        ) and len({m.gfx["fmt"] for _, m in members}) == 1
        if able:
            lay = pixel_layout(wall, members)
            able = lay.cols * lay.rows <= wallgfx.MAX_PIXELS  # the picture is held in memory several times
        host = self.keyboard_host(members[0][1]) if members else None
        page = (wall.page or host.page) if host is not None else ""
        if not able or page not in self.config.pages or dash.page_graphics(self.config, page) is None:
            if wv is not None:
                wv.gfx_pump = wv.gfx_key = None
            return False
        gfx = [m.gfx for _, m in members]
        # an identify takes that member's pump away for a while: the pumps are made again when it starts and ends
        shape = tuple((d, id(m), upright(m.gfx), m.gfx.get("rotate", 0), now < m.identify_until)
                      for d, m in members) + (wall,)
        if wv is None or self._wall_shapes.get(wall.id) != shape:
            caps = {"w": lay.cols, "h": lay.rows, "member_px": max(g["w"] * g["h"] for g in gfx), "bpp": gfx[0]["bpp"], "fmt": gfx[0]["fmt"],
                    "scale": [n for n in gfx[0]["scale"] if all(n in g["scale"] for g in gfx)] or [1],
                    "fps": min(g["fps"] for g in gfx),
                    "enc": [e for e in gfx[0].get("enc", ()) if all(e in g.get("enc", ()) for g in gfx)]}
            wv = Viewer(wall.lead, 0, 0, host.profile, page, lambda _b: None, gfx=caps)
            wv.gfx_start = lambda make, _w=wall, _m=members, **kw: self._wall_start(_w, _m, make, **kw)
            wv.gfx_stop = lambda _m=members: [self._gfx_stop(m) for _, m in _m if m.gfx_pump is not None]
            self._wall_views[wall.id], self._wall_shapes[wall.id] = wv, shape
        driver = members[0][1]  # as for the text version: the lead when it is connected
        dp = self.store.policy.displays.get(driver.display_id)
        no_flash = bool(dp and dp.never_flash) or self.store.display_state(driver.display_id).get("flash") is False
        self._wall_messages(wall, driver, now, no_flash)
        wv.cols, wv.rows = self.view_size(host)
        wv.page, wv.profile, wv.keys, wv.msg_banner = page, host.profile, host.keys, host.msg_banner
        wv.screen_on = any(m.screen_on for _, m in members)
        self._drop_stale_look(wv, self.look_for(wv.display_id))
        if not self._graphics(wv, now, no_flash=no_flash):
            wv.gfx_pump = wv.gfx_key = None
            return False
        self._apply_look(wv, self.look_for(wv.display_id))
        for _, m in members:
            m.gfx_key = (*wv.gfx_key, "wall", wall.id)  # never equal to a key of the display on its own
            m.cam_count, m.cam_tiles = wv.cam_count, wv.cam_tiles
            self._m_gfx_on.set(1, display=m.display_id)
        return True

    def _wall_start(self, wall: W_.Wall, members: list, make: Any, **kw: Any) -> Any:
        group = wallgfx.start(wall, members, make, **kw)
        for m, pump in group.members if group is not None else ():
            m.gfx_pump, m.gfx_seen = pump, {}
        return group

    def _wall_send(self, v: Viewer, wall: W_.Wall, now: float, phase: int, theme: themes.Theme,
                   cache: dict, bodies: dict, done: dict, *, mirror: bool = False) -> None:
        """Draw the wall's page once at the combined size (shared by its members through ``cache``) and send ``v``
        its slice; with ``mirror`` (the wall shows pictures) the slice only feeds the member's text mirror."""
        lay = self.wall_layout(wall)
        host = self.keyboard_host(v)
        driver = self._wall_driver(wall) or v
        dp = self.store.policy.displays.get(driver.display_id)
        no_flash = bool(dp and dp.never_flash) or self.store.display_state(driver.display_id).get("flash") is False
        msgs, banner = self._wall_messages(wall, driver, now, no_flash)
        page = wall.page or host.page
        if lay is None or page not in self.config.pages:
            return
        pages = self.pages_for(wall.lead)
        if now < v.identify_until:  # one member's identify (#134): its id on its own screen, the rest keep the page
            self._wall_identify(v, now, phase, theme, page, pages, host, no_flash)
            return
        ks = host.keys
        hints, kmsg, khold, scroll, game = (), "", "", (), None
        if ks is not None:
            if ("step", wall.id) not in done:
                done["step", wall.id] = True
                if ks.game is not None:
                    self.keyboard.game_step(host, now, banner=bool(banner))
            hints, kmsg, khold = self.keyboard.footer(host, now)
            scroll = self.keyboard.scroll_for(host)
            if "game" in self.config.pages[page]:
                game = self.keyboard.game_frame(host)
        info = HeaderInfo(
            display_id=wall.id, page_name=page, page_index=pages.index(page) if page in pages else 0,
            page_count=len(pages), now=float(int(now)), timezone=self.config.timezone,
            time_format=self.config.time_format, header_clock=self.config.header_clock,
            header_date=self.config.header_date, header_seconds=self.config.header_seconds,
            header_spinner=self.config.header_spinner, connected_since=driver.connected_since or None,
            screen_on=True, rotating=host.rotating and not wall.page, no_flash=no_flash,
            screen_signal=self.store.policy.screen_signal, banner=banner, messages=msgs,
            hints=hints, message=kmsg, hold=khold, game=game,
            thumbnails=not mirror and self._thumbnails(page),
            kpi=self._dashboard_kpi(wall.lead))  # #11: the lead's strip, across the combined width
        key = ("wall", wall.id, page, lay.cols, lay.rows, v.profile.name, phase, info, theme.key, scroll)
        stamp = self.store.page_stamp(self._stamp_sources(page, info.kpi))
        k2 = key + (v.cols, v.rows)
        if (not mirror and ks is None and v.last_grid is not None and k2 == v.last_key and stamp == v.last_version
                and now < v.next_full):
            return
        full = cache.get(key)
        if full is None:
            kw: dict[str, Any] = {"bodies": bodies} if self._render is _default_render else {}
            if scroll:
                kw["scroll"] = dict(scroll)
            full = self._render(self.store, page, lay.cols, lay.rows, v.profile, phase, info, **kw)
            full = themes.recolour(full, theme.remap())
            if ks is not None:  # selection, focus and overlays are drawn once, across the whole wall
                marks = list(getattr(full, "marks", ()))
                for d in wall.members():
                    if (m := self._viewers.get(d)) is not None:
                        m.marks = marks
                self.keyboard.reconcile(host, full)
                full = self.keyboard.layer(host, full, now, tz=self.config.timezone,
                                           page_no=info.page_index + 1, pages=len(pages), profile=v.profile)
            cache[key] = full
        x0, y0 = lay.origin[v.display_id]
        grid = W_.slice_grid(full, x0, y0, v.cols, v.rows)
        if mirror:
            v.mirror_grid, v.mirror_at = grid, now
            return
        if now >= v.next_full:
            v.last_grid = None
            v.next_full = now + FULL_REPAINT_EVERY
        if v.last_grid is None:
            self._m_full.inc(display=v.display_id)
        data = self._diff(v.last_grid, grid, v.profile)
        if data:
            self._safe_send(v, data)
        v.last_grid = grid
        v.last_key, v.last_version = k2, stamp

    def _dashboard_kpi(self, display_id: str) -> tuple:
        """The KPI strip (#11) of the dashboard the display shows now."""
        d = dash.effective_dashboard(self.config, self.store.display_state(display_id), display_id)
        return d.kpi if d else ()

    def _stamp_sources(self, page: str, kpi: tuple) -> frozenset[str] | None:
        """``_page_sources`` plus the sources the KPI strip (#11) reads."""
        srcs = self._page_sources(page)
        if srcs is not None and kpi:
            srcs = srcs | {str(c.get("source") or "") for c in kpi}
        return srcs

    def _page_sources(self, page: str) -> frozenset[str] | None:
        """The sources a page shows when every box is a plain ``<source>.<widget>`` of a known source (#543); None = it may read anything, the whole store version decides. Counts in the header and footer
        follow the problem counts, which the store stamp covers."""
        raw = (getattr(self.store, "pages", None) or self.config.pages).get(page)  # what render_page reads
        boxes = raw.get("boxes") if isinstance(raw, Mapping) else None
        if not boxes or raw.get("game") is not None:
            return None
        known = set(self.store.source_ids())
        out: set[str] = set()
        for b in boxes:
            w = str(b.get("widget", ""))
            opts = b.get("options") or {}
            sid, dot, name = w.partition(".")
            if not dot or sid not in known or (isinstance(opts, dict) and {"source", "sources", "values"} & set(opts)):
                return None
            factory = self.store.widget_factories(sid).get(name)
            if getattr(factory, "group", None) or hasattr(factory, "render_group"):
                return None  # a group widget shows every source of its group
            out.add(sid)
        return frozenset(out)

    # ---- screensavers (#89) -----------------------------------------------------------------------------------

    def client_savers(self, display: str) -> frozenset[str] | None:
        """The savers the connected client of a display can draw itself; None when it is not connected."""
        v = self._viewers.get(display)
        return None if v is None else v.pixel_savers

    @staticmethod
    def page_saver_of(v: Viewer) -> bool:
        """A page is showing as the screensaver of ``v`` (#905): its picture is not that of ``v.page``."""
        return isinstance(getattr(v, "saver", None), PageSaver)

    def saver_state(self, display: str) -> dict[str, Any]:
        """What the screensaver of a display is doing, for the web interface: ``style`` in force, ``showing`` and
        ``reason`` it is not (``off``, ``not_installed``, ``no_page``, ``page_unfit``, ``problem``, ``message``, ``key``, ``other``, ``waiting``, ``not_connected``,
        ``failed``)."""
        st = self.store.display_state(display)
        style, _ = ss.effective(self.config, st, display)
        v = self._viewers.get(display)
        out: dict[str, Any] = {"style": style, "showing": bool(v and v.saver is not None), "reason": ""}
        if style == "off":
            out["reason"] = "off"
        elif ss.page_of(style) and (why := self._page_refused(v, style)):
            out["reason"] = why
        elif style != "random" and not ss.page_of(style) and not savers.known(style):
            out["reason"] = "not_installed"
        elif v is None:
            out["reason"] = "not_connected"
        elif v.ss_failed:
            out["reason"] = "failed"
        elif v.saver is None:
            out["reason"] = v.ss_block if v.ss_since is None and v.ss_block else "waiting"
        return out

    def _page_refused(self, v: Viewer | None, style: str) -> str:
        """Why the page of a ``page:`` style cannot be shown: ``no_page`` (missing or deleted), ``page_unfit`` (a game,
        or the display is smaller than the page's ``min_size``), "" when it can (#905)."""
        name = ss.page_of(style)
        if name not in self.config.pages:
            return "no_page"
        if self.config.is_game_page(name) or (v is not None and not dash.page_fits(self.config, name, v.cols, v.rows)):
            return "page_unfit"
        return ""

    def _rotation_back(self, v: Viewer, now: float) -> None:
        """A page saver is over: what was left of the dwell time and of a command's pause runs on, unless something set
        the rotation clock meanwhile (a page command)."""
        if v.ss_rot is None:
            return
        due, since = v.ss_rot
        v.ss_rot = None
        if v.next_rotate == due:
            v.next_rotate = now + max(0.0, due - since)
            if v.pause_until > since:
                v.pause_until += now - since

    def _saver_blocked(self, v: Viewer, now: float, msgs: tuple, dstate: dict) -> set[str]:
        """What keeps a saver away (or ends it): a subset of ``problem``, ``message``, ``key`` (the three that
        ``interrupt_on`` may switch off for a showing saver) and ``other`` (identify, a camera command, the screen
        off, a display too small: always). A problem that is acknowledged does not block unless ``blocked_by`` has
        ``acked``; a muted one does (mute is not "all clear"). With ``with_problems`` only a problem that is new or
        got worse since the last look blocks, for that one look: the quiet time then starts again (#792). With
        ``problem`` not in ``interrupt_on`` as well, problems concern the saver not at all: none restarts the quiet
        time before it either, or with frequent alerts it might never start (#879)."""
        out: set[str] = set()
        cfg = ss.settings(self.config, v.display_id, dstate)
        if msgs:
            out.add("message")
        if now < v.identify_until or v.cam_override is not None or not v.screen_on or self._match_holds(v):
            out.add("other")
        if v.keys is not None and v.keys.active(now):
            out.add("key")
        if v.cols < savers.Saver.min_size[0] or v.rows < savers.Saver.min_size[1] + 1:
            out.add("other")
        acked_counts = "acked" in cfg.blocked_by
        counted = {p.key: int(p.severity) for p in self.store.problems() if acked_counts or not p.acked}
        if not cfg.with_problems:
            if counted:
                out.add("problem")
        elif "problem" in cfg.interrupt_on and any(sev > v.ss_known.get(k, -1) for k, sev in counted.items()):
            out.add("problem")
        v.ss_known = counted
        return out

    def _saver_end(self, v: Viewer) -> None:
        self._saver_pixels_off(v)
        v.ss_resume = v.ss_resume or v.saver is not None
        v.saver = None
        v.last_grid, v.last_key = None, None  # the dashboard is painted in full
        v.mirror_at = 0.0
        self._rotation_back(v, self.clock())
        self._m_ss_on.set(0, display=v.display_id)
        self._wake.set()

    def end_saver(self, v: Viewer) -> bool:
        """A key ends a saver (and is not passed on); with ``interrupt_on`` lacking ``key`` it is swallowed and the
        saver stays. A saver started by a command is over for good (#902); one of a setting or a schedule may come
        back after the quiet time, which starts again. True when one was showing."""
        if v.saver is None:
            v.ss_since = self.clock()
            return False
        if "key" not in ss.settings(self.config, v.display_id, self.store.display_state(v.display_id)).interrupt_on:
            return True
        v.ss_since = self.clock()
        self._saver_end(v)
        self.command_by_keyboard(lambda c: c.end_screensaver(v.display_id, by=self.keyboard.origin(v)))
        return True

    def _screensaver(self, v: Viewer, now: float, msgs: tuple, dstate: dict, theme: themes.Theme) -> bool:
        """True when a saver is showing on this viewer (this pass is then fully handled). A problem, a message, a
        key or a change of setting ends it: the same pass paints the dashboard in full."""
        style, forced = ss.effective(self.config, dstate, v.display_id)
        if ss.page_of(style):
            if self._page_refused(v, style):
                style = "off"
        elif style != "random" and not savers.known(style):  # "off", or an external saver this server does not have
            style = "off"
        if style == "off":  # the common case: no problem scan, and the quiet time starts when a saver is turned on
            v.ss_since = None
            if v.saver is not None:
                self._saver_end(v)
            return False
        cfg = ss.settings(self.config, v.display_id, dstate)
        blocked = self._saver_blocked(v, now, msgs, dstate)
        if v.saver is not None:  # a showing saver ends only on what interrupt_on names (and on "other", always)
            blocked = {b for b in blocked if b == "other" or b in cfg.interrupt_on}
        v.ss_block = next((b for b in ("problem", "message", "key", "other") if b in blocked), "")
        if blocked:
            v.ss_since = None
        elif v.ss_since is None:
            v.ss_since = now
        wait = ss.FORCED_AFTER if forced else (cfg.after * 60.0 if cfg.after > 0 else None)
        if v.ss_resume and wait is not None and not forced and cfg.resume_after > 0:
            wait = cfg.resume_after * 60.0
        want = (style != "off" and not v.ss_failed and v.ss_since is not None and wait is not None
                and now - v.ss_since >= wait)
        if not want:
            if v.saver is not None:
                self._saver_end(v)
            return False
        try:
            if (v.saver is not None and style == "random" and cfg.every > 0
                    and now - v.ss_started >= cfg.every * 60.0):
                v.saver = None  # the playlist moves on
            if isinstance(v.saver, PageSaver) and self._page_refused(v, v.saver.name):
                v.saver = None  # the page was deleted or no longer fits: the playlist picks another
            if v.saver is not None and (v.saver_pixels is not None) != self._draws_pixels(v, v.saver.name):
                v.saver = None  # the display's mode changed: from pixels to text or back
            density = savers.density_for(cfg.max_kbytes, ss.DEFAULT_KBYTES)
            if v.saver is not None and (v.ss_req != style or v.ss_size != (v.cols, v.rows) or v.saver.density != density
                                        or (not isinstance(v.saver, PageSaver) and v.saver.options
                                            != ss.option_values(v.saver.name, cfg.options.get(v.saver.name))[0])):
                v.saver = None  # another style, size, byte budget or options: a new saver for it
            if v.saver is None:
                name = style if style != "random" else ss.pick(cfg, int(now // (cfg.every * 60.0)) if cfg.every > 0 else int(now),
                               savers.heavy_names(), frozenset(
                                   n for n in cfg.playlist if ss.page_of(n) and not self._page_refused(v, n)))
                options, wrong = ss.option_values(name, cfg.options.get(name))
                for why in wrong:
                    log.warning("display %s: screensaver option ignored: %s", v.display_id, why)
                if ss.page_of(name):
                    v.saver = PageSaver(name, density)
                    v.ss_rot = v.ss_rot or (v.next_rotate, now)
                else:
                    self._rotation_back(v, now)
                    v.saver = savers.make(name, v.cols, v.rows - 1, v.profile.glyphs, seed=int(now),
                                          density=density, label=v.display_id.removeprefix("viewer:"), options=options)
                pixels = self._draws_pixels(v, name)
                if not pixels:
                    self._saver_pixels_off(v)
                v.saver_pixels, v.saver_seed, v.ss_owed = ({} if pixels else None), int(now), 0.0
                v.ss_req, v.ss_size, v.ss_next, v.ss_sent = style, (v.cols, v.rows), now, []
                v.ss_resume, v.ss_started = False, now
                v.last_grid = None
                # a graphics display (#792): the picture ends, text shows. A page saver keeps the stream: its page follows
                if not pixels and not ss.page_of(name) and (v.gfx_pump is not None or self._is_layer(v)):
                    self._gfx_stop(v)
                self._m_ss_on.set(1, display=v.display_id)
            if isinstance(v.saver, PageSaver):
                v.ss_next = now + 1.0
                return False  # the render pass draws the page
            if v.saver_pixels is not None:
                self._saver_tell(v, now, cfg, theme)
                return True
            if now < v.ss_next and v.last_grid is not None:
                return True
            v.ss_next = now + 1.0 / max(ss.MIN_FPS, min(ss.MAX_FPS, cfg.fps))
            v.ss_owed += ss.SPEEDS.get(cfg.speed, 1.0)
            while v.ss_owed >= 1.0:
                v.saver.step()
                v.ss_owed -= 1.0
            v.ss_sent = [e for e in v.ss_sent if now - e[0] < 5.0]
            if v.last_grid is not None and sum(e[1] for e in v.ss_sent) / 5.0 > cfg.max_kbytes * 1000.0:
                return True  # over the byte budget: this frame is skipped, the next one diffs against what is shown
            grid = self._saver_grid(v, now, theme)
            if now >= v.next_full:
                v.last_grid, v.next_full = None, now + FULL_REPAINT_EVERY
            if v.last_grid is None:
                self._m_full.inc(display=v.display_id)
            data = self._diff(v.last_grid, grid, v.profile)
            if data:
                self._safe_send(v, data)
                v.ss_sent.append((now, len(data)))
                self._m_ss_bytes.inc(len(data), display=v.display_id)
            self._m_ss_frames.inc(display=v.display_id)
            v.last_grid, v.last_key = grid, None
            return True
        except Exception:
            log.exception("screensaver of %s failed; the dashboard shows", v.display_id)
            v.ss_failed = True
            self._m_ss_fallbacks.inc(display=v.display_id)
            self._saver_end(v)
            return False

    def _open_counts(self) -> tuple[int, int]:
        """(critical, other) open problems nobody acknowledged."""
        open_ = [p for p in self.store.problems() if not p.acked]
        crit = sum(1 for p in open_ if p.severity == Severity.CRIT)
        return crit, len(open_) - crit

    def _all_clear_since(self, now: float) -> float | None:
        """The time for "all clear since": when the last problem ended (``Store.clear_since``). None when unknown, or
        a day or more ago: the line has a time without a date."""
        since = self.store.clear_since
        return since if since is not None and now - since < 86400.0 else None

    def _status_line(self, now: float) -> tuple[str, bool]:
        """(text, alert) of the line a saver always leaves: the clock and "all clear since", or how many problems are
        open."""
        clock = W.format_hhmm(now, self.config.timezone, self.config.time_format)
        crit, others = self._open_counts()
        if crit or others:  # never "all clear" while something is open
            note = ", ".join(t for t, n in ((f"{crit} critical", crit), (f"{others} other" if crit else
                             f"{others} problem{'s' if others != 1 else ''}", others)) if n) + " open"
        else:
            since = self._all_clear_since(now)
            note = "all clear" + (f" since {W.format_hhmm(since, self.config.timezone, self.config.time_format)}"
                                  if since else "")
        return f"{clock}  {note}", bool(crit or others)

    def _with_status(self, grid: Grid, now: float, theme: themes.Theme, *, banner: bool = False) -> Grid:
        """A copy of a page shown as screensaver (#905) with the status line in place of its header or footer row (they
        swap every 10 minutes; always the footer while a message banner is up)."""
        slot = int(now // 600)
        line = Grid(grid.cols, 1)
        text, alert = self._status_line(now)
        savers.status_row(line, 0, (slot * 3) % 8, text, alert=alert)
        line = themes.recolour(line, theme.remap())
        out = grid.copy()
        a = 0 if slot % 2 == 0 and not banner else (grid.rows - 1) * grid.cols
        b = a + grid.cols
        out.cp[a:b], out.fg[a:b], out.bg[a:b], out.attrs[a:b] = line.cp, line.fg, line.bg, line.attrs
        return out

    def _saver_status(self, v: Viewer, now: float, shown: PageSaver | None) -> None:
        """The same line drawn into the pictures of a page shown as screensaver; taken away again otherwise. Pixel
        boxes over a text page need none: the line is in the text."""
        set_status = getattr(v.gfx_pump, "set_status", None)
        if set_status is None:
            return
        status = None
        if shown is not None and not self._is_layer(v):
            slot = int(now // 600)
            text, alert = self._status_line(now)
            status = (text, alert, slot % 2 == 0 and not v.msg_banner, (slot * 3) % 8)
        set_status(status)

    def _saver_grid(self, v: Viewer, now: float, theme: themes.Theme) -> Grid:
        """One frame of the text saver: the animation and the status line."""
        slot = int(now // 600)  # the clock row swaps between the top and the bottom every 10 minutes
        at_top = slot % 2 == 0
        grid = Grid(v.cols, v.rows)
        clock = W.format_hhmm(now, self.config.timezone, self.config.time_format)
        line, alert = self._status_line(now)
        v.saver.clock_text = clock
        v.saver.date_text = W.format_date(now, self.config.timezone)
        v.saver.draw(grid, 1 if at_top else 0)
        savers.status_row(grid, 0 if at_top else v.rows - 1, (slot * 3) % 8, line, alert=alert)
        return themes.recolour(grid, theme.remap())

    # ---- savers the client draws itself (#793, docs/wire.md 2.5a) --------------------------------------------

    def _draws_pixels(self, v: Viewer, name: str) -> bool:
        """This display is in graphics mode and its client can draw this saver."""
        return (name in v.pixel_savers and v.gfx is not None and v.send_control is not None
                and dash.effective_mode(self.config, self.store.display_state(v.display_id), v.display_id) == "graphics")

    def _saver_tell(self, v: Viewer, now: float, cfg: ss.ScreensaverConfig, theme: themes.Theme) -> None:
        """``C {"saver"}`` when the client's saver starts and whenever something in it changes (the number of open
        problems, the colours, the time zone offset); nothing otherwise, the client animates on its own."""
        from zoneinfo import ZoneInfo

        colours = themes.for_look(themes.for_saver(self.base_theme_for(v.display_id)), self.look_for(v.display_id))
        remap = colours.remap()
        offset = datetime.fromtimestamp(now, ZoneInfo(self.config.timezone)).utcoffset()
        crit, others = self._open_counts()
        msg = {"style": v.saver.name, "seed": v.saver_seed, "speed": cfg.speed,
               "fps": max(ss.MIN_PIXEL_FPS, min(ss.MAX_PIXEL_FPS, cfg.pixel_fps)),
               "clock": "12h" if self.config.time_format == "12h" else "24h",
               "tz": int(offset.total_seconds()) if offset else 0, "since": int(self._all_clear_since(now) or 0),
               "crit": min(crit, ss.MAX_OPEN), "other": min(others, ss.MAX_OPEN),
               "colours": [colours.palette[remap[i]].lstrip("#").lower() for i in range(16)]}
        if msg != v.saver_pixels:
            v.send_control({"saver": {**msg, "t": round(now, 3)}})
            v.saver_pixels = msg
            if v.gfx_pump is not None or self._is_layer(v):  # after the saver: the client keeps the screen
                self._gfx_stop(v)
        v.ss_next = now + 1.0
        if v.last_grid is None or now - v.mirror_at >= 1.0:  # the text mirror shows the text version (never sent)
            v.saver.step()
            v.last_grid, v.mirror_at, v.last_key = self._saver_grid(v, now, theme), now, None

    def _saver_pixels_off(self, v: Viewer) -> None:
        """End the client's own saver: the text console is cleared first so that no old page shows, then the page is
        painted by the pass that ended it."""
        if v.saver_pixels is None:
            return
        v.saver_pixels = None
        v.send(b"\x1b[0m\x1b[2J")
        v.send_control({"saver": None})
        v.last_grid, v.last_key = None, None

    def saver_due(self, now: float) -> float | None:
        """Seconds until the next saver frame of any viewer (None when no saver shows)."""
        due = [v.ss_next for v in self._viewers.values() if v.saver is not None]
        return max(0.0, min(due) - now) if due else None

    # ---- bell on critical (#135, docs/wire.md 2.5) -----------------------------------------------------------

    def _bell_crit(self) -> set[str] | None:
        """Keys of the open, unacknowledged critical problems; None while the wall is muted (it never rings then)."""
        if self.store.is_muted:
            return None
        return {p.key for p in self.store.problems() if p.severity is Severity.CRIT and not p.acked}

    def _bell_tick(self, v: Viewer, now: float, crit: set[str] | None) -> None:
        """``once``: one ring when a problem turns critical. ``repeat``: and again every BELL_REPEAT_EVERY s while a
        critical problem stays unacknowledged, at most BELL_REPEAT_MAX times. The server decides, the client only
        rings; an ack, a resolve or a mute ends it by itself. A display that attaches does not ring for what is
        already open."""
        ds = self.store.display_state(v.display_id)
        mode = dash.effective_bell(self.config, ds, v.display_id)
        dc = self.config.displays.get(v.display_id)
        count, every, maxrings = dc.bell_pattern if dc else (BELL_COUNT, BELL_REPEAT_EVERY, BELL_REPEAT_MAX)  # #543
        quiet = dash.bell_quiet_now(self.config, v.display_id, now, ds)  # #256: quiet hours force off, or down to once
        if quiet is not None and (mode == "repeat" or quiet == "off"):
            mode = quiet
        if mode == "off" or not v.send_control or "bell" not in v.caps:
            v.bell_seen = None
            v.bell_ev_seen = now
            return
        self._bell_events(v, now, crit is None)
        if crit is None:  # muted: nothing rings, and what turns critical now stays quiet after the mute ends
            seen = set(v.bell_seen or ())
            v.bell_seen = seen | {p.key for p in self.store.problems() if p.severity is Severity.CRIT}
            v.bell_rung = 0
            return
        if v.bell_seen is None:
            v.bell_seen = set(crit)
            return
        new = crit - v.bell_seen
        if new and now - v.bell_last < BELL_MIN_GAP:
            v.bell_seen = (v.bell_seen & crit)  # too soon after the last ring: these stay new and ring when the gap is over
            return
        v.bell_seen = set(crit)  # resolved ones drop out, so a return rings again
        if not crit:
            v.bell_rung = 0
            return
        ring = False
        if new:
            ring = True
            v.bell_rung = 1
            v.bell_next = now + every
        elif mode == "repeat" and now >= v.bell_next and v.bell_rung < maxrings:
            ring = True
            v.bell_rung += 1
            v.bell_next = now + every
        if ring:
            v.bell_last = now
            self._safe_control(v, {"bell": {"count": count}})

    def on_timer_event(self, ev: Any) -> None:
        """A timer finished (``TimerEngine`` listener): when it asks for a bell, every display that rings may ring."""
        if getattr(ev, "bell", False):
            self._ring_events = (self._ring_events + [self.clock()])[-20:]

    def _bell_events(self, v: Viewer, now: float, muted: bool) -> None:
        """One ring for the messages posted with ``bell`` for this display and the timers that finished with ``bell``
        since the last look (#256). Never for what was there when the display attached, never while muted, and not
        again within BELL_MIN_GAP (it waits; anything older than a minute is dropped)."""
        seen = v.bell_ev_seen
        v.bell_ev_seen = now
        if seen is None or muted:
            return
        due = any(seen < t <= now and now - t < 60.0 for t in self._ring_events)
        c = self.config.displays.get(v.display_id)
        if not due and (c.messages if c else "banner") != "off":  # a display that shows no messages does not ring for them
            eff = self.dashboard_for(v.display_id)
            dashboard = eff.id if eff else None
            due = any(m.bell and m.matches(v.display_id, dashboard) and seen < m.created and now - m.created < 60.0
                      for m in self.store.messages.active(now))
        if due and now - v.bell_last < BELL_MIN_GAP:
            v.bell_ev_seen = seen  # too soon after the last ring: it waits
        elif due:
            v.bell_last = now
            self._safe_control(v, {"bell": {"count": c.bell_pattern[0] if c else BELL_COUNT}})

    # ---- message board (#130, docs/messages.md) ---------------------------------------------------------------

    def _messages(self, v: Viewer, now: float, no_flash: bool) -> tuple[tuple, tuple]:
        """(every active message for this display, the banner it shows now). ``displays.<id>.messages``: ``banner``
        (default), ``widget-only`` (the widget lists them, no banner) or ``off`` (nothing)."""
        from ttywall.core.messages import banner_for

        c = self.config.displays.get(v.display_id)
        mode = c.messages if c else "banner"
        v.msg_banner = ()
        if mode == "off":
            return (), ()
        board = self.store.messages
        dash = self.dashboard_for(v.display_id)
        msgs = tuple(m for m in board.active(now) if m.matches(v.display_id, dash.id if dash else None))
        if v.msg_dismissed:
            v.msg_dismissed &= {m.id for m in msgs}
        if mode != "banner":
            return msgs, ()
        live = [m for m in msgs if m.id not in v.msg_dismissed]
        flash_ok = not no_flash and self.store.flashing_enabled and not self.store.is_muted
        v.msg_banner = banner_for(live, now, flash_ok=flash_ok)
        return msgs, v.msg_banner

    def _wall_peers(self, v: Viewer) -> list[Viewer]:
        """``v`` and, when it belongs to a wall, every connected member: a banner is one for the whole wall (#134), so
        putting it away on one member puts it away on all of them and the boxes stay lined up."""
        wall = self.wall_for(v.display_id)
        if wall is None:
            return [v]
        return [m for d in wall.members() if (m := self._viewers.get(d)) is not None] or [v]

    def in_wall(self, v: Viewer) -> bool:
        return self.wall_for(v.display_id) is not None

    def dismiss_message(self, v: Viewer, mid: str) -> None:
        for m in self._wall_peers(v):
            m.msg_dismissed.add(mid)
            m.last_grid = None
        self._wake.set()

    def dismiss_messages(self, v: Viewer) -> None:
        """Put away every banner message of this display (going to another page by key)."""
        if v.msg_banner or self.store.messages.active(self.clock()):
            ids = {m.id for m in self.store.messages.active(self.clock())}
            for m in self._wall_peers(v):
                m.msg_dismissed |= ids
            self._wake.set()

    # ---- graphics pages (D26) ---------------------------------------------------------------------------------

    def _gfx_available(self) -> bool:
        if self._gfx_ok is None:
            from ttywall.render import gfx

            self._gfx_ok = gfx.available()
        return self._gfx_ok

    def graphics_spec(self, v: Viewer) -> tuple[str, dict[str, Any]] | None:
        """(source id, scene options) when ``v`` should show its page as pixels now, else None (text). All of:
        the display's mode is graphics (never the default), the page has a ``graphics`` option, the client reported
        a framebuffer it can write, Pillow is installed here and the page's source exists."""
        if v.gfx is None or v.gfx_start is None:
            return None
        if dash.effective_mode(self.config, self.store.display_state(v.display_id), v.display_id) != "graphics":
            return None
        g = dash.page_graphics(self.config, v.page)
        if g is None or g.get("scene") != "radar" or not self._gfx_available():
            return None
        src = g.get("source") or next((p.id for p in self.config.plugins if p.type == "adsb"), None)
        if not src or src not in self.store.source_ids():
            return None
        rng = g.get("range", "auto")
        kc = self.keyboard.config_for(v.display_id)
        # the key bar takes a strip at the bottom of the picture whenever the display has a keyboard (a strip that
        # came and went with the idle timeout would resize the scope at every key)
        keybar = v.keys is not None and kc.mode != "off" and kc.hints != "off"
        opts: dict[str, Any] = {"kind": g.get("phosphor", "p7"), "clutter": bool(g.get("clutter", False)),
                                "labels": bool(g.get("labels", True)), "hide_ground": not g.get("ground", True),
                                "period": float(g.get("period", 10.0)),
                                "data": g.get("data"), "icon": g.get("icon", "plane"),
                                "look": g.get("look", "atc"), "colour_by": g.get("colour_by"),
                                "range_km": None if rng == "auto" else float(rng),
                                "sweep": bool(g.get("sweep", True)), "list_size": g.get("list_size", "small"),
                                "scope": g.get("scope", "square"),
                                "keybar": keybar}
        if g.get("map", "none") != "none":     # #153; the receiver position is never an option (see _gfx_feed)
            opts.update(map=g["map"], map_style=g.get("map_style", "phosphor"), map_airports=bool(g.get("map_airports", True)),
                        map_brightness=float(g.get("map_brightness", 0.7)))
            if g["map"] == "tiles":
                opts.update(map_tiles=g.get("map_tiles") or None, map_attribution=g.get("map_attribution") or None,
                            tile_cache=self._tile_cache_dir())
            elif g["map"] == "detailed":
                opts.update(map_detail=g.get("map_detail", "normal"), map_labels=bool(g.get("map_labels", True)),
                            map_refresh_days=int(g.get("map_refresh_days", 30)),
                            overpass_url=g.get("overpass_url") or None, map_file=g.get("map_file") or None,
                            osm_cache=self._osm_cache_dir())
            elif g.get("map_attribution"):
                opts["map_attribution"] = g["map_attribution"]
        return src, opts

    def _osm_cache_dir(self) -> str | None:
        """``<data dir>/cache/osm``: not in the database, so never in a backup."""
        d = getattr(self.config, "data_dir", None)
        return os.path.join(d, "cache", "osm") if d else None

    def _tile_cache_dir(self) -> str | None:
        """``<data dir>/cache/tiles``: not part of the database, so never in a backup (settings/backup.py)."""
        d = getattr(self.config, "data_dir", None)
        return os.path.join(d, "cache", "tiles") if d else None

    @staticmethod
    def _drop_stale_look(v: Viewer, lk: night.Look) -> None:
        """A scene draws its second cues for the night look it was made with (#799): switching it replaces the pump."""
        if v.gfx_pump is not None and v.gfx_key and getattr(v.gfx_pump, "night", lk.red) != lk.red:
            v.gfx_key = (v.gfx_key[0], "stale look")  # [0] stays: it says what kind of stream runs (_is_layer)

    @staticmethod
    def _apply_look(v: Viewer, lk: night.Look) -> None:
        set_look = getattr(v.gfx_pump, "set_look", None)
        if set_look is not None:
            set_look(lk)

    def _graphics(self, v: Viewer, now: float, *, no_flash: bool = False) -> bool:
        """Keep the picture stream of ``v`` in step with what it should show. True = the page is drawn as pixels
        (no text paint); False = text (a running pump is stopped by the caller after the text paint)."""
        spec = self.graphics_spec(v) if v.cam_override is None else None
        if spec is None:
            return self._graphics_cameras(v, now, no_flash)
        src, opts = spec
        if self.look_for(v.display_id).red:   # #799: altitude bands differ by colour alone; the labels give the level
            opts = {**opts, "colour_by": "none"}
        opts = {**opts, "tc": self.base_theme_for(v.display_id).scene_colours()}   # the theme's accents (#404)
        if v.gfx_pump is not None and not v.gfx_pump.running:  # a scene bug stopped it: text for a while
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None
            v.gfx_retry_at = now + 30.0
            self._m_gfx_on.set(0, display=v.display_id)
        if now < v.gfx_retry_at:
            return False
        c = self.config.displays.get(v.display_id)
        fps, kbs = (c.fps, c.bandwidth) if c else (15, 500.0)
        key = (src, tuple(sorted(opts.items(), key=lambda kv: kv[0])), fps, kbs)
        if v.gfx_pump is not None and v.gfx_key != key:
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None  # replaced below (the stream stays in graphics: no G off between)
        if v.gfx_pump is None:
            from ttywall.render import gfx

            def make(w: int, h: int, fmt: str, _o: dict = opts) -> Any:
                return gfx.make_scene("radar", w, h, fmt=fmt, **_o)

            try:
                assert v.gfx_start is not None
                v.gfx_pump = v.gfx_start(make, fps=float(fps), max_kbs=float(kbs))
            except Exception:
                log.exception("graphics for %s could not start; showing text", v.display_id)
                v.gfx_pump = None
            if v.gfx_pump is None:
                return False
            v.gfx_key, v.gfx_fed, v.gfx_seen = key, None, {}
            self._m_gfx_on.set(1, display=v.display_id)
        self._gfx_feed(v, src, now, no_flash)
        self._gfx_export(v)
        return True

    # ---- camera pages (#150, docs/design/cameras.md) ---------------------------------------------------------------

    photos: Any = None    # the PhotoHub (set by app.py); without it a photo page is a text page
    cameras: Any = None   # the CameraHub (set by app.py); without it a camera page is a text page

    def camera_spec(self, v: Viewer) -> dict[str, Any] | None:
        """The scene options of a camera page when ``v`` should show it as pixels now, else None (text): display in
        graphics mode, the page's ``graphics`` option has ``scene: cameras``, the client offers a true-colour encoding
        for its framebuffer, Pillow and the camera hub are here. A camera command (``v.cam_override``) shows its one
        camera full screen on ANY page of such a display."""
        if v.gfx is None or v.gfx_start is None or self.cameras is None:
            return None
        if dash.effective_mode(self.config, self.store.display_state(v.display_id), v.display_id) != "graphics":
            return None
        ov = v.cam_override
        g = dash.page_graphics(self.config, v.page)
        if (ov is None and (g is None or g.get("scene") != "cameras")) or not self._gfx_available():
            return None
        from ttywall.render.gfx.truecolour import truecolour_format

        name = truecolour_format(v.gfx["fmt"])
        if name is None or name not in v.gfx.get("enc", ()):
            return None
        if ov is not None:
            if not self._camera_source(ov.source):
                return None
            e = CamEntry(ov.source, ov.camera, ov.name)
            return {"cameras": [e], "layout": "1", "fit": "fit", "interval": FULL_INTERVAL, "captions": True,
                    "sharpen": False, "resolution": "auto", "tolerance": 8, "title": ov.name[:40], "override": True}
        cams = []
        for raw in g.get("cameras") or []:
            try:
                e = parse_entry(raw, video=bool(g.get("video")))
            except ValueError:
                continue
            if self._camera_source(e.source):
                cams.append(e)
        if not cams:
            return None
        layout = g.get("layout", "auto")
        if layout == "custom":
            cams = [e for e in cams if e.at is not None]
            if not cams:
                return None
            cams = reading_order(cams)           # the keyboard's Up/Down walks the screen by row, then column
        try:
            grid = parse_grid(g.get("grid"))
        except ValueError:
            grid = (12, 8)
        return {"cameras": cams, "grid": grid, "layout": layout, "fit": g.get("fit", "fit"),
                "interval": max(VIDEO_MIN_INTERVAL if g.get("video") and len(cams) <= VIDEO_MAX_CAMERAS else MIN_INTERVAL,
                                float(g.get("interval", 2.0))),
                "captions": bool(g.get("captions", True)),
                "sharpen": bool(g.get("sharpen", False)), "resolution": g.get("resolution", "auto"),
                "tolerance": int(g.get("tolerance", 8)), "title": v.page, "video": bool(g.get("video"))}

    def _camera_source(self, sid: str) -> bool:
        """A source a camera entry may name: a configured one, or the uploaded pictures."""
        return sid == PICTURE_SOURCE or sid in self.store.source_ids()

    def _camera_label(self, source: str, camera: str, label: str) -> str:
        if label or source == PICTURE_SOURCE:
            return label or camera
        facts = self.store.view(source).facts
        return str(facts.get(f"camera/{camera}/name") or facts.get(f"entity/{camera}/name") or camera.split(".", 1)[-1])

    def _graphics_cameras(self, v: Viewer, now: float, no_flash: bool) -> bool:
        """The camera counterpart of ``_graphics``: same pump lifecycle, scene fed with the hub's shared states."""
        opts = self.camera_spec(v)
        if opts is None:
            return self._graphics_clock(v, now, no_flash)
        if v.gfx_pump is not None and not v.gfx_pump.running:
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None
            v.gfx_retry_at = now + 30.0
            self._m_gfx_on.set(0, display=v.display_id)
        if now < v.gfx_retry_at:
            return False
        c = self.config.displays.get(v.display_id)
        fps, kbs = (c.fps, c.bandwidth) if c else (15, 500.0)
        interval = opts["interval"]
        scale = 1
        if opts["resolution"] == "half" or (opts["resolution"] == "auto" and kbs and 2 in v.gfx["scale"]
                                            and v.gfx.get("member_px", v.gfx["w"] * v.gfx["h"]) * (v.gfx["bpp"] // 8) * 0.85 / interval > kbs * 1000
                                            and any(e.source != PICTURE_SOURCE for e in opts["cameras"])):   # stills only: sent once
            scale = 2 if 2 in v.gfx["scale"] else 1
        entries: list[CamEntry] = opts["cameras"]
        labels = tuple((e.source, e.camera, self._camera_label(e.source, e.camera, e.label)) for e in entries)
        scene_opts = {"cameras": labels, "layout": opts["layout"], "fit": opts["fit"], "captions": opts["captions"],
                      "sharpen": opts["sharpen"], "tz": self.config.timezone, "title": opts["title"],
                      "tile_opts": tuple(e.tile_opts() for e in entries),
                      "tc": self.base_theme_for(v.display_id).scene_colours()}
        if opts["layout"] == "custom":
            scene_opts.update(grid=tuple(opts["grid"]), at=tuple(e.at for e in entries))
        key = ("cameras", tuple(sorted(scene_opts.items(), key=lambda kv: kv[0])), fps, kbs, scale, opts["tolerance"])
        if v.gfx_pump is not None and v.gfx_key != key:
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None
        if v.gfx_pump is None:
            from ttywall.render import gfx

            def make(w: int, h: int, fmt: str, _o: dict = scene_opts) -> Any:
                return gfx.make_scene("cameras", w, h, fmt=fmt, **_o)

            try:
                assert v.gfx_start is not None
                v.gfx_pump = v.gfx_start(make, fps=float(fps), max_kbs=float(kbs), scale=scale,
                                         tolerance=opts["tolerance"])
            except Exception:
                log.exception("camera page for %s could not start; showing text", v.display_id)
                v.gfx_pump = None
            if v.gfx_pump is None:
                return False
            v.gfx_key, v.gfx_fed, v.gfx_seen = key, None, {}
            self._m_gfx_on.set(1, display=v.display_id)
        sel, full = (0, True) if opts.get("override") else self.keyboard.cam_scene_view(v, now)
        if opts.get("override"):
            v.cam_count = v.cam_tiles = 1
        else:
            from ttywall.render.gfx.cameras import tile_rects

            v.cam_count = len(entries)
            v.cam_tiles = len(tile_rects(opts["layout"], len(entries), 0, 0, 100, 100, at=[e.at for e in entries],
                                         grid=tuple(opts["grid"])))
        # only the cameras on screen are asked for (the hub lets the others lapse): all of the grid's tiles, or the
        # one shown full screen at its own interval, else one second (docs/plugins/camera.md)
        states: list[Any] = [None] * len(entries)
        for i, e in enumerate(entries):
            if full and i != sel:
                continue
            if not full and i >= v.cam_tiles:
                continue
            page_iv = interval if not full else min(interval, FULL_INTERVAL) if opts.get("video") else FULL_INTERVAL
            states[i] = self.cameras.want(e.source, e.camera, e.interval if e.interval is not None else page_iv)
        self._gfx_feed_cameras(v, states, now, no_flash, sel, full)
        self._gfx_export(v)
        return True

    @staticmethod
    def _feed_scene(v: Viewer, fn: Any) -> None:
        """Feed the pump's scene without making the event loop wait for a render in progress."""
        pump = v.gfx_pump
        (getattr(pump, "with_scene_async", None) or pump.with_scene)(fn)

    # ---- the studio clock (#164, render/gfx/studioclock.py) ----------------------------------------------------------

    def clock_spec(self, v: Viewer) -> dict[str, Any] | None:
        """The scene options of a clock page when ``v`` should show it as pixels now, else None (the text version): display
        in graphics mode, the page's ``graphics`` option has ``scene: clock``, the client offers a true-colour encoding."""
        if v.gfx is None or v.gfx_start is None:
            return None
        if dash.effective_mode(self.config, self.store.display_state(v.display_id), v.display_id) != "graphics":
            return None
        g = dash.page_graphics(self.config, v.page)
        if g is None or g.get("scene") != "clock" or not self._gfx_available():
            return None
        from ttywall.render.gfx.truecolour import truecolour_format

        name = truecolour_format(v.gfx["fmt"])
        if name is None or name not in v.gfx.get("enc", ()):
            return None
        from ttywall.core import clockopts

        try:
            o = clockopts.normalise(g, self.config.timezone)
        except ValueError:
            return None
        if o["hour_format"] == "inherit":
            o["hour_format"] = "12h" if self.config.time_format == "12h" else "24h"
        return o

    def _graphics_clock(self, v: Viewer, now: float, no_flash: bool) -> bool:
        """The clock counterpart of ``_graphics_cameras``: the pump lifecycle is the same; the scene gets the alert counts
        and the state of its lamps (facts and items of other sources)."""
        opts = self.clock_spec(v)
        if opts is None:
            return self._graphics_weather(v, now, no_flash)
        opts = {**opts, "tc": self.base_theme_for(v.display_id).scene_colours()}   # the theme's accents (#404)
        if v.gfx_pump is not None and not v.gfx_pump.running:
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None
            v.gfx_retry_at = now + 30.0
            self._m_gfx_on.set(0, display=v.display_id)
        if now < v.gfx_retry_at:
            return False
        c = self.config.displays.get(v.display_id)
        fps, kbs = (c.fps, c.bandwidth) if c else (15, 500.0)
        key = ("studioclock", tuple(sorted(opts.items(), key=lambda kv: kv[0])), fps, kbs)
        if v.gfx_pump is not None and v.gfx_key != key:
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None
        if v.gfx_pump is None:
            from ttywall.render import gfx

            def make(w: int, h: int, fmt: str, _o: dict = opts) -> Any:
                return gfx.make_scene("clock", w, h, fmt=fmt, **_o)

            try:
                assert v.gfx_start is not None
                v.gfx_pump = v.gfx_start(make, fps=float(fps), max_kbs=float(kbs))
            except Exception:
                log.exception("clock page for %s could not start; showing text", v.display_id)
                v.gfx_pump = None
            if v.gfx_pump is None:
                return False
            v.gfx_key, v.gfx_fed, v.gfx_seen = key, None, {}
            self._m_gfx_on.set(1, display=v.display_id)
        from ttywall.core.lamps import lamp_state

        probs = self.store.problems()
        crit = sum(1 for p in probs if p.severity.label == "crit" and not p.acked)
        warn = sum(1 for p in probs if p.severity.label == "warn" and not p.acked)
        unknown = sum(1 for p in probs if p.severity.label == "unknown" and not p.acked)
        muted = self.store.is_muted
        flash = not no_flash and any(self.store.is_flashing(p) for p in probs)
        lamps = [lamp_state(self.store, lp[1], lp[2], lp[3], lp[4]) for lp in opts["lamps"]]
        banner = v.msg_banner
        hints = self.keyboard.footer(v, now, graphics=True) if v.keys is not None else ((), "", "")
        help_rows = self.keyboard.gfx_help(v) if v.keys is not None else None

        def apply(scene: Any) -> None:
            scene.set_alert(crit, warn, muted, flash=flash, unknown=unknown)
            scene.set_lamps(lamps)
            scene.set_banner(banner)
            scene.set_hints(hints[0], hints[2], hints[1])   # the key bar (#369) and the help / go-to list (#273)
            scene.set_help(help_rows)

        self._feed_scene(v, apply)
        self._gfx_export(v)
        return True

    # ---- the weather scene (#599, render/gfx/weather.py) ----------------------------------------------------------------

    def weather_spec(self, v: Viewer) -> dict[str, Any] | None:
        """The scene options of a weather page when ``v`` should show it as pixels now, else None (the page's text boxes):
        display in graphics mode, the page's ``graphics`` option has ``scene: weather`` and a known ``source``, the client
        offers a true-colour encoding."""
        if v.gfx is None or v.gfx_start is None:
            return None
        if dash.effective_mode(self.config, self.store.display_state(v.display_id), v.display_id) != "graphics":
            return None
        g = dash.page_graphics(self.config, v.page)
        if g is None or g.get("scene") != "weather" or not self._gfx_available():
            return None
        from ttywall.render.gfx.truecolour import truecolour_format

        name = truecolour_format(v.gfx["fmt"])
        if name is None or name not in v.gfx.get("enc", ()):
            return None
        from ttywall.core import weatheropts

        try:
            o = weatheropts.normalise(g, self.config.timezone)
        except ValueError:
            return None
        if o["hour_format"] == "inherit":
            o["hour_format"] = "12h" if self.config.time_format == "12h" else "24h"
        return o

    def _graphics_weather(self, v: Viewer, now: float, no_flash: bool) -> bool:
        """The weather counterpart of ``_graphics_clock``: same pump lifecycle; the scene gets the alert counts, the motion
        setting and the facts of the page's source (fields it lacks filled from the ``fallback`` sources; and the forecast
        source) whenever they change."""
        opts = self.weather_spec(v)
        if opts is None:
            return self._graphics_page(v, now, no_flash)
        src, fsrc, fbs = opts.pop("source"), opts.pop("forecast"), opts.pop("fallback")
        opts = {**opts, "tc": self.base_theme_for(v.display_id).scene_colours()}   # the theme's accents (#404)
        if v.gfx_pump is not None and not v.gfx_pump.running:
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None
            v.gfx_retry_at = now + 30.0
            self._m_gfx_on.set(0, display=v.display_id)
        if now < v.gfx_retry_at:
            return False
        c = self.config.displays.get(v.display_id)
        fps, kbs = (c.fps, c.bandwidth) if c else (15, 500.0)
        key = ("weather", tuple(sorted(opts.items(), key=lambda kv: kv[0])), fps, kbs)
        if v.gfx_pump is not None and v.gfx_key != key:
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None
        if v.gfx_pump is None:
            from ttywall.render import gfx

            def make(w: int, h: int, fmt: str, _o: dict = opts) -> Any:
                return gfx.make_scene("weather", w, h, fmt=fmt, **_o)

            try:
                assert v.gfx_start is not None
                v.gfx_pump = v.gfx_start(make, fps=float(fps), max_kbs=float(kbs))
            except Exception:
                log.exception("weather page for %s could not start; showing text", v.display_id)
                v.gfx_pump = None
            if v.gfx_pump is None:
                return False
            v.gfx_key, v.gfx_fed, v.gfx_seen = key, None, {}
            self._m_gfx_on.set(1, display=v.display_id)
        probs = self.store.problems()
        crit = sum(1 for p in probs if p.severity.label == "crit" and not p.acked)
        warn = sum(1 for p in probs if p.severity.label == "warn" and not p.acked)
        unknown = sum(1 for p in probs if p.severity.label == "unknown" and not p.acked)
        muted = self.store.is_muted
        flash = not no_flash and any(self.store.is_flashing(p) for p in probs)
        banner = v.msg_banner
        hints = self.keyboard.footer(v, now, graphics=True) if v.keys is not None else ((), "", "")
        help_rows = self.keyboard.gfx_help(v) if v.keys is not None else None
        span = self.keyboard.wx_span(v, now) if v.keys is not None else None
        motion = dash.effective_motion(self.config, self.store.display_state(v.display_id), v.display_id)
        ids = self.store.source_ids()
        views = [self.store.view(i) if i and i in ids else None for i in (src, fsrc, *fbs)]
        stamp = tuple(None if w is None else (w.status.last_ok, w.status.state.value) for w in views)
        feed = v.gfx_fed != stamp
        facts = dict(views[0].facts) if views[0] is not None else {}
        if fbs and feed:   # #587: the fields the source lacks from the page's fallback sources
            from ttywall.plugins import _weather as wx
            facts = wx.merge(facts, *(w.facts for w in views[2:] if w is not None))
        fc_facts = dict(views[1].facts) if views[1] is not None else None

        def apply(scene: Any) -> None:
            scene.set_alert(crit, warn, muted, flash=flash, unknown=unknown)
            scene.set_banner(banner)
            scene.set_hints(hints[0], hints[2], hints[1])
            scene.set_help(help_rows)
            scene.set_motion(motion)
            scene.set_span(span)
            if feed:
                scene.set_data(facts, fc_facts)

        self._feed_scene(v, apply)
        v.gfx_fed = stamp
        self._gfx_export(v)
        return True

    # ---- full-screen source pages (#742, core/pagescenes.py) --------------------------------------------------------------

    def page_spec(self, v: Viewer) -> tuple[str, dict[str, Any]] | None:
        """``(scene, options)`` when ``v`` should show a source page as pixels now, else None (its text version):
        display in graphics mode, the page's ``graphics`` option names a scene of ``PAGE_SCENES`` and the client offers
        a true-colour encoding."""
        if v.gfx is None or v.gfx_start is None:
            return None
        if dash.effective_mode(self.config, self.store.display_state(v.display_id), v.display_id) != "graphics":
            return None
        g = dash.page_graphics(self.config, v.page)
        if g is None or g.get("scene") not in pagescenes.PAGE_SCENES or not self._gfx_available():
            return None
        from ttywall.render.gfx.truecolour import truecolour_format

        name = truecolour_format(v.gfx["fmt"])
        if name is None or name not in v.gfx.get("enc", ()):
            return None
        if g["scene"] in ("photos", "picture", "museum") and self.photos is None:
            return None
        try:
            o = pagescenes.normalise(g, self.config.timezone)
        except ValueError:
            return None
        if o.get("hour_format") == "inherit":
            o["hour_format"] = "12h" if self.config.time_format == "12h" else "24h"
            if g["scene"] in ("satellites", "rooms", "prayer", "schoolday", "household") and o["source"] in self.store.source_ids():      # the source's option (#782)
                from ttywall.render.satmodel import source_format

                o["hour_format"] = source_format(self.store.view(o["source"])) or o["hour_format"]
        return str(g["scene"]), o

    def _graphics_page(self, v: Viewer, now: float, no_flash: bool) -> bool:
        """The source page counterpart of ``_graphics_weather``: same pump lifecycle; the scene gets the alert counts
        and the view of its source (the scene decides itself when its picture changed)."""
        spec = self.page_spec(v)
        if spec is None:
            return False
        scene_name, opts = spec
        src = opts.pop("source")
        opts = {**opts, "tc": self.base_theme_for(v.display_id).scene_colours()}
        if scene_name in ("energy", "observatory", "daypicture"):      # named in the header even when there is no such source
            opts["source"] = src
        if scene_name == "ships":
            opts["osm_cache"] = self._osm_cache_dir()
        companions = pagescenes.PAGE_SCENES[scene_name].companions
        if v.gfx_pump is not None and not v.gfx_pump.running:
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None
            v.gfx_retry_at = now + 30.0
            self._m_gfx_on.set(0, display=v.display_id)
        if now < v.gfx_retry_at:
            return False
        c = self.config.displays.get(v.display_id)
        fps, kbs = (c.fps, c.bandwidth) if c else (15, 500.0)
        key = ("page", scene_name, src, tuple(sorted(opts.items(), key=lambda kv: kv[0])), fps, kbs)
        if v.gfx_pump is not None and v.gfx_key != key:
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None
        if v.gfx_pump is None:
            from ttywall.render import gfx

            def make(w: int, h: int, fmt: str, _n: str = scene_name, _o: dict = opts) -> Any:
                return gfx.make_scene(_n, w, h, fmt=fmt, **_o)

            try:
                assert v.gfx_start is not None
                v.gfx_pump = v.gfx_start(make, fps=float(fps), max_kbs=float(kbs))
            except Exception:
                log.exception("%s page for %s could not start; showing text", scene_name, v.display_id)
                v.gfx_pump = None
            if v.gfx_pump is None:
                return False
            v.gfx_key, v.gfx_fed, v.gfx_seen = key, None, {}
            self._m_gfx_on.set(1, display=v.display_id)
        probs = self.store.problems()
        crit = sum(1 for p in probs if p.severity.label == "crit" and not p.acked)
        warn = sum(1 for p in probs if p.severity.label == "warn" and not p.acked)
        unknown = sum(1 for p in probs if p.severity.label == "unknown" and not p.acked)
        muted = self.store.is_muted
        flash = not no_flash and any(self.store.is_flashing(p) for p in probs)
        banner = v.msg_banner
        hints = self.keyboard.footer(v, now, graphics=True) if v.keys is not None else ((), "", "")
        help_rows = self.keyboard.gfx_help(v) if v.keys is not None else None
        view = self.store.view(src) if src in self.store.source_ids() else None
        record = None
        if scene_name == "daypicture":     # #827: the store's own record and incident history, taken on this loop
            from ttywall.core import daypictureopts

            mine = {**opts, "source": src}
            record = self.store.daylog.record(daypictureopts.log_key(mine), mine["tz"] or mine["server_tz"],
                                              self.store.timeline, self.store.clock())
        photos, own = None, None
        if scene_name == "photos" and view is not None:   # asked only while the screen is on: that is the demand
            args = self._photo_args(v, src, opts)
            own = self.keyboard.photo_view(v, now) if v.keys is not None else None
            if own is not None and own.browse and v.screen_on:     # this display's own view (keys)
                photos = self.photos.view_state(v.display_id, *args, paused=own.paused and v.keys.paused(now))
            if photos is None:
                self.photos.end_view(v.display_id)
                if own is not None:
                    own.browse = own.paused = False
                photos = (self.photos.want if v.screen_on else self.photos.peek)(*args)

        pictures = None
        if scene_name in ("picture", "museum") and view is not None:   # as for photos: only a lit screen is a demand
            pictures = self.photos.picture_set(src, fetch=v.screen_on)

        def apply(scene: Any) -> None:
            scene.set_alert(crit, warn, muted, flash=flash, unknown=unknown)
            scene.set_banner(banner)
            scene.set_hints(hints[0], hints[2], hints[1])
            scene.set_help(help_rows)
            scene.set_data(view)
            if scene_name in ("picture", "museum"):
                scene.set_pictures(pictures)
            if scene_name == "daypicture":
                scene.set_record(record)
            if scene_name == "news":
                scene.set_view(*self.keyboard.news_view(v, now))
            if scene_name == "scoreboard":
                scene.set_operable(v.keys is not None and v.keys.cfg.mode == "operate")
            if scene_name == "photos":
                scene.set_photos(photos)
                scene.set_view(bool(own and own.details), own.fit if own else "")
            if companions:
                named = {k: opts[k] for k in companions if opts[k]}
                named.update({f"source:{s}": s for s in getattr(scene, "extra_sources", ())})
                scene.set_companions({k: self.store.view(s) if s in self.store.source_ids() else None
                                      for k, s in named.items()})
            if opts.get("show_position") or getattr(scene, "wants_home", False):
                scene.set_home(home_of(src))     # memory only, as for the radar's map (#775)

        self._feed_scene(v, apply)
        self._gfx_export(v)
        return True

    @staticmethod
    def _photo_args(v: Viewer, src: str, opts: dict) -> tuple:
        """(source, order, duration, screen shape, wall) of the slideshow a photo page shows on ``v``."""
        wall = opts["layout"] if opts["layout"] in photowall.WALLS else ""
        pair = 0.0
        if v.gfx and (wall or opts["layout"] in photoopts.PAIRING):
            pw, ph = v.gfx["w"], v.gfx["h"]
            if int(v.gfx.get("rotate", 0)) % 2:           # a console turned by a quarter: the upright picture
                pw, ph = ph, pw
            pair = pw / ph
        return src, opts["order"], opts["duration"], pair, wall

    def photo_args(self, v: Viewer) -> tuple | None:
        """``_photo_args`` of the photo page ``v`` shows as pixels (for the keys), else None."""
        if self.photos is None:
            return None
        wall = self.wall_for(v.display_id)
        shown = self._wall_views.get(wall.id) if wall is not None else v
        spec = self.page_spec(shown) if shown is not None else None
        if spec is None or spec[0] != "photos":
            return None
        return self._photo_args(shown, spec[1]["source"], spec[1])

    def _photos_dark(self, v: Viewer) -> None:
        """The screen is off: the pump of a photo page or of a page with photo boxes goes, and with it the composed
        picture in its scene and encoder (#905: photos are kept only while a display shows them). A wall's pumps go
        when all its screens are off."""
        if self._is_layer(v) and v.layer_photos:
            self._gfx_stop(v)
            v.last_grid = None
            return
        if v.gfx_pump is None or not v.gfx_key or v.gfx_key[:2] != ("page", "photos"):
            return
        wall = self.wall_for(v.display_id)
        if wall is not None:
            members = [m for d in wall.members() if (m := self._viewers.get(d)) is not None]
            if any(m.screen_on for m in members):
                return
            wv = self._wall_views.get(wall.id)
            if wv is not None:
                wv.gfx_pump = wv.gfx_key = None
        else:
            members = [v]
        for m in members:
            if m.gfx_pump is not None:
                self._gfx_stop(m)

    def _gfx_feed_cameras(self, v: Viewer, states: list[Any], now: float, no_flash: bool, sel: int | None = None,
                          full: bool = False) -> None:
        probs = self.store.problems()
        crit = sum(1 for p in probs if p.severity.label == "crit" and not p.acked)
        warn = sum(1 for p in probs if p.severity.label == "warn" and not p.acked)
        unknown = sum(1 for p in probs if p.severity.label == "unknown" and not p.acked)
        muted = self.store.is_muted
        flash = not no_flash and any(self.store.is_flashing(p) for p in probs)
        hints = self.keyboard.footer(v, now, graphics=True) if v.keys is not None else ((), "", "")
        help_rows = self.keyboard.gfx_help(v) if v.keys is not None else None
        banner = v.msg_banner

        def apply(scene: Any) -> None:
            scene.set_alert(crit, warn, muted, flash=flash, unknown=unknown)
            scene.set_hints(hints[0], hints[2], hints[1])
            scene.set_help(help_rows)
            scene.set_banner(banner)
            scene.set_view(sel, full)
            scene.feed(states)

        self._feed_scene(v, apply)

    def _gfx_feed(self, v: Viewer, src: str, now: float, no_flash: bool = False) -> None:
        """Facts of the source, the alert counts and the source's freshness go to the scene (at most once per
        change for the facts; the counts every pass: they are cheap)."""
        view = self.store.view(src)
        fresh = view.status.state is SourceState.FRESH and view.status.last_ok is not None
        at = view.facts.get("fetched_at")  # a source that polls slowly stays fresh in between
        if not isinstance(at, (int, float)):
            at = view.status.last_ok
        fed = (fresh, at)
        probs = self.store.problems()
        crit = sum(1 for p in probs if p.severity.label == "crit" and not p.acked)
        warn = sum(1 for p in probs if p.severity.label == "warn" and not p.acked)
        unknown = sum(1 for p in probs if p.severity.label == "unknown" and not p.acked)
        muted = self.store.is_muted
        # the border flashes as the text pages do: flash policy, ack, mute, the display's own flash switch
        flash = not no_flash and any(self.store.is_flashing(p) for p in probs)

        hints = self.keyboard.footer(v, now, graphics=True) if v.keys is not None else ((), "", "")

        help_rows = self.keyboard.gfx_help(v) if v.keys is not None else None
        gv = self.keyboard.gfx_view(v, now) if v.keys is not None else GfxView()
        fed_before = v.gfx_fed

        banner = v.msg_banner

        def apply(scene: Any) -> None:
            scene.set_alert(crit, warn, muted, flash=flash, unknown=unknown)
            scene.set_banner(banner)
            if getattr(scene, "map_mode", "none") != "none":
                scene.set_home(home_of(src))
            if hasattr(scene, "set_hints"):  # a hint change is a picture change: the pump draws every tick
                scene.set_hints(hints[0], hints[2], hints[1])
                scene.set_help(help_rows)
                scene.set_view(gv.range_km, gv.de, gv.dn, gv.sweep, gv.sel, gv.follow,
                               gv.focus if gv.control else "")
            if feed_facts:
                if fresh:
                    scene.update(view.facts, float(at or now))
                else:
                    scene.set_no_data(view.status.last_ok or view.status.since or now)

        feed_facts = fed != v.gfx_fed
        v.gfx_fed = fed  # decided here, on the loop: the feed itself may run a moment later in the worker
        self._feed_scene(v, apply)
        if v.keys is not None and gv.sel and fed != fed_before:
            # new facts: a selected flight that is no longer there ends the selection (and a follow) at once
            gv2 = self.keyboard.gfx_view(v, now)
            if gv2 is not gv:
                self._feed_scene(v, lambda sc: sc.set_view(gv2.range_km, gv2.de, gv2.dn, gv2.sweep, gv2.sel, gv2.follow,
                                                                  gv2.focus if gv2.control else ""))

    # ---- pixel boxes over a text page (#149, docs/design/cameras.md 1.2 and 2.6) -------------------------------

    @staticmethod
    def _is_layer(v: Viewer) -> bool:
        return v.gfx_pump is not None and bool(v.gfx_key) and v.gfx_key[0] == "layer"

    def _layer_env(self, v: Viewer, now: float, theme: Any = None) -> Any:
        """The ``PixelEnv`` to render ``v``'s page with when the display can show pixel boxes now, else None (every
        widget draws its text): graphics mode, a client that offered a layer (true-colour encoding, cell size, the
        text grid fits the framebuffer), Pillow, and no pump that failed lately."""
        g = v.gfx
        if g is None or v.gfx_start is None or not g.get("layer") or not g.get("cell") or now < v.gfx_retry_at:
            return None
        if dash.effective_mode(self.config, self.store.display_state(v.display_id), v.display_id) != "graphics":
            return None
        cw, ch = g["cell"]
        gw, gh = wallgfx.upright(g)     # the text grid lies on the turned console (#543)
        if v.cols * cw > gw or v.rows * ch > gh or not self._gfx_available():
            return None
        from ttywall.render.gfx.truecolour import truecolour_format

        name = truecolour_format(g["fmt"])
        if name is None or name not in g.get("enc", ()):
            return None
        from ttywall.plugins import _ais_chart
        from ttywall.plugins.base import PixelEnv

        _ais_chart.CACHE["dir"] = self._osm_cache_dir()  # where the ships chart keeps its map extract
        kw: dict[str, Any] = {}
        if theme is not None:  # colours that fit the display's text (#157): bright white, background, cyan accent,
            remap = theme.remap()  # through the theme's roles like the text cells (a ``title`` role moves slot 15)

            def rgb(i: int) -> tuple[int, int, int]:
                hx = theme.palette[remap[i]].lstrip("#")
                return int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16)
            state = (("state_crit", rgb(9)), ("state_warn", rgb(11)), ("state_ok", rgb(2)), ("state_unknown", rgb(7)))
            kw = {"fg": rgb(15), "bg": rgb(0), "accent": rgb(6), "colours": theme.pixel_colours() + state}
        return PixelEnv(cameras=self.cameras, timezone=self.config.timezone, photos=self.photos, fmt=g["fmt"], **kw)

    @staticmethod
    def _blank(grid: Grid, m: Any) -> bool:
        """S1: the interior cells of the pixel box are still blank in the final grid (no overlay over them)."""
        for yy in range(m.y, m.y + m.h):
            a = yy * grid.cols + m.x
            if grid.cp[a:a + m.w].count(32) != m.w:
                return False
        return True

    def _layer(self, v: Viewer, grid: Grid, now: float, theme: Any, info: Any, phase: int, *,
               status: bool = False) -> None:
        """Keep the pixel layer of ``v`` in step with the page's pixel boxes (S2: any change of the box list sends
        ``G`` first and a full text paint after it; the key picture follows at the pump's next tick)."""
        cw, ch = v.gfx["cell"]
        items, boxes = [], []
        gw, gh = wallgfx.upright(v.gfx)
        for m in grid.pixel_marks:
            if (m.x + m.w) * cw <= gw and (m.y + m.h) * ch <= gh and self._blank(grid, m):
                boxes.append((m.x * cw, m.y * ch, m.w * cw, m.h * ch))
                items.append((m.widget, m.view, m.env, m.token))
        boxes, items = boxes[:MAX_LAYER_BOXES], items[:MAX_LAYER_BOXES]
        if v.gfx_pump is not None and self._is_layer(v) and not v.gfx_pump.running:   # it died: text for a while
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None
            v.gfx_retry_at = now + 30.0
            self._m_gfx_on.set(0, display=v.display_id)
            v.last_grid = None
            return
        if not boxes:
            if self._is_layer(v):
                self._gfx_stop(v)
                v.last_grid = None
            return
        c = self.config.displays.get(v.display_id)
        fps, kbs = (c.fps, c.bandwidth) if c else (15, 500.0)
        # boxes follow slow data at 10 pictures a second; a game (#604) gets the display's own rate, so no step waits
        if not any(getattr(m.widget, "pixel_live", False) for m in grid.pixel_marks):
            fps = min(float(fps), 10.0)
        key = ("layer", tuple(boxes), (cw, ch), fps, kbs)
        if v.gfx_pump is not None and v.gfx_key != key:
            self._gfx_export(v)
            v.gfx_pump = v.gfx_key = None  # replaced below: the new pump's G is sent at once (S2)
        if v.gfx_pump is None:
            from ttywall.render import gfx

            def make(w: int, h: int, fmt: str, _b: list = boxes) -> Any:
                return gfx.make_scene("layer", w, h, fmt=fmt, boxes=_b)

            try:
                assert v.gfx_start is not None
                v.gfx_pump = v.gfx_start(make, fps=float(fps), max_kbs=float(kbs), layer=list(boxes),
                                         cell=(cw, ch))
            except Exception:
                log.exception("pixel boxes for %s could not start; showing text", v.display_id)
                v.gfx_pump = None
            if v.gfx_pump is None:
                v.gfx_retry_at = now + 30.0
                v.last_grid = None
                return
            v.gfx_key, v.gfx_fed, v.gfx_seen = key, None, {}
            v.last_grid = None  # S2: a full text paint follows the G
            self._m_gfx_on.set(1, display=v.display_id)
        v.layer_photos = any(getattr(i[0], "pixel_photos", False) for i in items)
        motion = dash.effective_motion(self.config, self.store.display_state(v.display_id), v.display_id)
        self._feed_scene(v, lambda sc, _i=items, _m=motion: (sc.set(_i), sc.set_motion(_m)))
        self._gfx_export(v)
        if v.mirror_at + 1.0 <= now < v.mirror_wanted_until:       # the text mirror (only while it is looked at) shows the placeholders (never sent to the display)
            tgrid = self._render(self.store, v.page, v.cols, v.rows, v.profile, phase, info)
            remap = theme.remap()
            v.mirror_grid = themes.recolour(tgrid, remap)
            if status:
                v.mirror_grid = self._with_status(v.mirror_grid, now, theme, banner=bool(info.banner))
            v.mirror_at = now

    def _gfx_export(self, v: Viewer) -> None:
        """Move the pump's counters into the metrics (deltas since the last export)."""
        pump = v.gfx_pump
        if pump is None:
            return
        if isinstance(pump, wallgfx.WallPumps):  # a wall's stand-in: every member counts its own
            for m, p in pump.members:
                if m.gfx_pump is p:
                    self._gfx_export(m)
            return
        st = pump.stats()
        self._m_gfx_fps.set(st["fps"], display=v.display_id)
        if "motion" in st:
            self._m_gfx_motion.set(st["motion"] if getattr(pump.scene, "motion", True) else 0, display=v.display_id)
        seen = v.gfx_seen
        d = v.display_id
        for name, metric in (("frames", self._m_gfx_frames), ("skipped", self._m_gfx_skipped),
                             ("bytes", self._m_gfx_bytes), ("render_seconds", self._m_gfx_render)):
            delta = st[name] - seen.get(name, 0)
            if delta > 0:
                metric.inc(delta, display=d)
            seen[name] = st[name]

    def _gfx_stop(self, v: Viewer) -> None:
        self._gfx_export(v)
        v.gfx_pump = v.gfx_key = None
        v.gfx_fed = v.mirror_grid = None
        self._m_gfx_on.set(0, display=v.display_id)
        if v.gfx_stop is not None:
            try:
                v.gfx_stop()
            except Exception:
                log.exception("stopping graphics of %s failed", v.display_id)

    def _retheme(self, v: Viewer, theme: themes.Theme) -> None:
        """A theme change (17.3): new palette to the terminal, then one full repaint."""
        from ttywall.render.diff import palette_sequence

        v.base_profile = v.base_profile or v.profile
        v.profile = themes.apply_profile(v.base_profile, theme)
        v.theme_key = theme.key
        self._safe_send(v, palette_sequence(v.profile, reset=True))
        v.last_grid = None
        self._m_full.inc(display=v.display_id)

    def want_mirror(self, v: Viewer, seconds: float = 15.0) -> None:
        """Someone is looking at the text mirror of ``v`` (a graphics or pixel-box page): keep it current for a
        while. It is rendered only then."""
        now = self.clock()
        if now >= v.mirror_wanted_until or v.mirror_grid is None or now - v.mirror_at > 2.0:
            self.poke()
        v.mirror_wanted_until = now + seconds

    def poke(self) -> None:
        """Something outside the store changed (a camera picture): render soon."""
        self._wake.set()

    async def run(self) -> None:
        loop = asyncio.get_running_loop()
        last = -1e9
        while True:
            gap = self.min_pass_interval - (loop.time() - last)
            if gap > 0:
                await asyncio.sleep(gap)
            self._wake.clear()
            version = self.store.version
            last = loop.time()
            self.render_pass()
            wait_store = asyncio.ensure_future(self.store.wait_changed(version, None))
            wait_wake = asyncio.ensure_future(self._wake.wait())
            timeout = max(0.05, 1.0 - (self.clock() % 1.0) + 0.005)
            sd = self.saver_due(self.clock())
            if sd is not None:
                timeout = min(timeout, max(0.05, sd))
            gd = self.keyboard.game_due(self.clock())  # a running game steps between the one-second wakes (#604)
            if gd is not None:
                timeout = min(timeout, max(0.02, gd))
            try:
                await asyncio.wait({wait_store, wait_wake}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for t in (wait_store, wait_wake):
                    t.cancel()
