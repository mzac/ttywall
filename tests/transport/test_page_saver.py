"""A page as screensaver (``page:<name>``, #905): it starts and ends by the savers' rules, the page underneath, the
rotation and what is reported stay as they were. Synthetic data only."""
from __future__ import annotations

import dataclasses

import pytest

from tests.transport.conftest import fake_diff
from ttywall.config import build_config
from ttywall.control.controller import StoreController
from ttywall.core import screensaver as ss
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render.term import XTERM
from ttywall.transport.viewers import PageSaver, Viewer, ViewerRegistry

PAGES = {"main": {"boxes": []}, "other": {"boxes": []}, "quiet": {"boxes": []},
         "big": {"boxes": [], "min_size": {"cols": 200, "rows": 50}}, "snake": {"boxes": [], "game": {"name": "snake"}}}


def cfg(saver=None, **top):
    d = {"pages": ["main", "other"], "rotate": "60s"}
    if saver:
        d["screensaver"] = saver
    return build_config({"pages": PAGES, "displays": {"d1": d}, **top})


class Rig:
    def __init__(self, clock, config, cols=100, rows=20):
        self.clock = clock
        self.store = Store(clock=clock)
        self.store.pages = config.pages
        self.config = config
        self.reg = ViewerRegistry(self.store, config, clock=clock, differ=fake_diff, attach=lambda p: b"A")
        self.ctl: list = []
        self.v = Viewer("d1", cols, rows, XTERM, "", lambda b: None, self.ctl.append)
        self.reg.add(self.v)
        self.reg.render_pass()

    def run(self, seconds, step=1.0):
        for _ in range(int(seconds / step)):
            self.clock.advance(step)
            self.reg.render_pass()

    def text(self):
        g = self.v.last_grid
        return [g.row_text(y) for y in range(g.rows)]

    def shows(self, page):
        return any(page in row for row in self.text())

    def status_row(self):
        t = self.text()
        return t[0] if int(self.clock() // 600) % 2 == 0 else t[-1]

    def problem(self, sev=Severity.WARN, obj="a"):
        self.store.publish("src", Snapshot(items=[Item(obj, obj, sev)]))


def page_saver(clock, style="page:quiet", after=1, **kw):
    return Rig(clock, cfg({"style": style, "after": after, **kw}))


def test_the_page_shows_with_the_status_line_and_the_page_underneath_stays(clock):
    r = page_saver(clock, after=0.5)
    r.run(20)
    assert r.v.saver is None
    before = r.store.display_state("d1").get("page"), r.v.page
    r.run(15)
    assert isinstance(r.v.saver, PageSaver) and r.shows("page 'quiet' has no boxes")
    assert "all clear" in r.status_row()
    assert (r.store.display_state("d1").get("page"), r.v.page) == before
    assert r.reg.current_page("d1") == before[1] and r.v.keys is None
    assert not r.store.display_prov("d1")
    assert r.reg.saver_state("d1") == {"style": "page:quiet", "showing": True, "reason": ""}
    assert r.reg.screensaver_showing("d1")


def test_rotation_waits_and_the_rest_of_the_dwell_runs_on(clock):
    r = page_saver(clock, after=1.5)  # rotates every 60 s: on "other" from 60, the saver at 90
    r.run(91)
    assert r.v.saver is not None and r.v.page == "other"
    left = r.v.next_rotate - r.v.ss_started
    r.run(500)
    assert r.v.page == "other"
    r.problem()
    r.run(1)
    assert r.v.saver is None and r.v.page == "other"
    assert r.v.next_rotate - clock() == pytest.approx(left, abs=1.5)
    assert r.shows("other")
    r.run(left + 1)
    assert r.v.page == "main"


def test_a_page_of_the_rotation_may_be_the_saver(clock):
    r = page_saver(clock, style="page:main", after=1.5)
    r.run(95)
    assert r.v.saver is not None and r.v.page == "other" and r.shows("page 'main'")
    r.run(300)
    assert r.v.page == "other"


def test_a_key_ends_it_and_takes_back_a_command(clock):
    r = Rig(clock, cfg())
    c = StoreController(r.store, r.reg)
    c.set_screensaver("d1", "page:quiet", by="test")
    r.run(35)
    assert r.v.saver is not None
    page = r.v.page
    assert r.reg.end_saver(r.v) is True
    r.reg.render_pass()
    assert r.v.saver is None and r.v.page == page and r.shows(page)
    assert "screensaver" not in r.store.display_state("d1")
    r.run(300)
    assert r.v.saver is None


def test_any_key_ends_it(clock):
    r = Rig(clock, cfg({"style": "page:quiet", "after": 1}))
    r.v.caps = ("keys",)
    r.run(65)
    assert r.ctl[-1]["keys"]["any"] is True
    page = r.v.page
    assert r.reg.keyboard.on_key(r.v, "any") == "accepted"
    r.reg.render_pass()
    assert r.v.saver is None and r.v.page == page and r.ctl[-1]["keys"]["any"] is False


def test_with_problems_the_line_counts_them_and_a_new_one_ends_it(clock):
    r = page_saver(clock, with_problems=True)
    r.problem()
    r.run(70)
    assert r.v.saver is not None and "1 problem open" in r.status_row()
    r.run(120)
    assert r.v.saver is not None
    r.store.publish("src", Snapshot(items=[Item("a", "a", Severity.WARN), Item("b", "b", Severity.CRIT)]))
    r.run(1)
    assert r.v.saver is None


@pytest.mark.parametrize("style,reason", [("page:gone", "no_page"), ("page:big", "page_unfit"), ("page:snake", "page_unfit")])
def test_a_page_that_cannot_show_leaves_the_dashboard(clock, style, reason):
    r = page_saver(clock, style=style)
    r.run(120)
    assert r.v.saver is None and r.reg.saver_state("d1")["reason"] == reason
    assert r.v.page in ("main", "other")


def test_a_deleted_page_ends_it(clock):
    r = page_saver(clock)
    r.run(65)
    assert r.v.saver is not None
    pages = {k: v for k, v in PAGES.items() if k != "quiet"}
    r.reg.reconfigure(build_config({"pages": pages, "displays": {"d1": {
        "pages": ["main", "other"], "screensaver": {"style": "page:quiet", "after": 1}}}}))
    r.run(2)
    assert r.v.saver is None and r.v.ss_rot is None and r.reg.saver_state("d1")["reason"] == "no_page"


def test_screen_off_ends_it(clock):
    r = page_saver(clock)
    r.v.framed = True
    r.run(65)
    assert r.v.saver is not None
    r.reg.command_screen("d1", False)
    r.run(2)
    assert r.v.saver is None and r.v.ss_rot is None


def test_a_dashboard_default_and_a_schedule_value(clock):
    c = build_config({"pages": PAGES, "dashboards": {"dd": {"pages": ["main"], "screensaver": "page:quiet"}},
                      "displays": {"d1": {"dashboard": "dd"}},
                      "schedules": {"n": {"start": "23:00", "end": "07:00", "set": {"screensaver": "page:quiet"}}}})
    assert ss.effective(c, {}, "d1") == ("page:quiet", False)
    assert c.schedules[0].set["screensaver"] == "page:quiet"
    r = Rig(clock, c)
    r.run(11 * 60, 10)
    assert r.v.saver is not None and r.v.page == "main"


def test_a_playlist_with_pages(clock):
    heavy = frozenset({"fire", "plasma"})
    cfg_ = ss.parse({"style": "random", "playlist": ["page:quiet", "rain", "page:gone"]})
    assert cfg_.playlist == ("page:quiet", "rain", "page:gone")
    assert {ss.pick(cfg_, n, heavy, frozenset({"page:quiet"})) for n in range(4)} == {"page:quiet", "rain"}
    assert {ss.pick(cfg_, n, heavy) for n in range(4)} == {"rain"}  # no page can show
    assert not any(ss.page_of(ss.pick(ss.ScreensaverConfig("random"), n, heavy, frozenset({"page:quiet"})))
                   for n in range(60))  # only a playlist brings a page in
    r = page_saver(clock, style="random", playlist=["page:quiet", "rain"], every=1)
    seen = set()
    for _ in range(300):
        r.run(1)
        if r.v.saver is not None:
            seen.add(r.v.saver.name)
            assert r.v.ss_rot is None or r.v.saver.name == "page:quiet"
    assert seen == {"page:quiet", "rain"}


def test_a_video_wall_shows_no_page_saver(clock):
    c = build_config({"pages": PAGES, "displays": {"d1": {"pages": ["main"], "screensaver": {"style": "page:quiet", "after": 1}},
                                                   "d2": {"pages": ["main"]}},
                      "walls": {"w": {"grid": [["d1", "d2"]]}}})
    r = Rig(clock, c)
    r.run(200)
    assert r.v.saver is None and r.v.page == "main"


def test_the_setting_accepts_a_page_name_and_offers_no_games():
    c = cfg({"style": "page:gone", "playlist": ["page:big"]})  # a deleted page never makes the configuration invalid
    assert c.displays["d1"].screensaver.style == "page:gone"
    assert ss.styles(c.pages)[-5:] == ("page:main", "page:other", "page:quiet", "page:big", "random")
    assert ss.parse_playlist("rain,page:quiet", c.pages) == ("rain", "page:quiet")
    assert ss.parse_playlist("page:gone", c.pages) is None and ss.page_of("page:a,b") is None


# ---- graphics ------------------------------------------------------------------------------------------------------


def test_a_graphics_page_gets_the_line_in_its_pictures(clock):
    pytest.importorskip("PIL")
    from tests.transport.test_gfx_pages import RADAR, FakePump, Rig as GfxRig

    class StatusPump(FakePump):
        status = None

        def set_status(self, s):
            self.status = s

    c = build_config({"plugins": [{"id": "sky", "type": "adsb", "url": "http://192.0.2.10/tar1090"}],
                      "pages": {"text": {"boxes": []}, "radar": {"boxes": [], "graphics": RADAR}},
                      "displays": {"d1": {"pages": ["text"], "mode": "graphics",
                                          "screensaver": {"style": "page:radar", "after": 1}}}})
    r = GfxRig(clock, c)

    def start(make, fps=15.0, max_kbs=0.0, scale=1):
        r.pumps.append(StatusPump(r.log, make, fps, max_kbs))
        return r.pumps[-1]

    r.v.gfx_start = start
    r.sky()
    r.reg.add(r.v)
    r.reg.render_pass()
    assert not r.pumps
    for _ in range(35):
        clock.advance(2)
        r.sky()
        r.reg.render_pass()
    pump = r.v.gfx_pump
    assert isinstance(r.v.saver, PageSaver) and pump is r.pumps[0] and r.v.page == "text"
    assert "all clear" in pump.status[0] and not pump.status[1]
    assert r.reg.end_saver(r.v)
    r.log.clear()
    r.reg.render_pass()
    assert r.v.saver is None and r.v.gfx_pump is None and ("G off",) in r.log


def test_the_same_page_underneath_keeps_its_stream_and_loses_the_line(clock):
    pytest.importorskip("PIL")
    from tests.transport.test_gfx_pages import FakePump, Rig as GfxRig, cfg as gcfg

    class StatusPump(FakePump):
        status = None

        def set_status(self, s):
            self.status = s

    c = gcfg("graphics", pages=["radar"])
    c.displays["d1"] = dataclasses.replace(c.displays["d1"], screensaver=ss.ScreensaverConfig(style="page:radar", after=1.0))
    r = GfxRig(clock, c)
    r.v.gfx_start = lambda make, fps=15.0, max_kbs=0.0, scale=1: r.pumps.append(StatusPump(r.log, make, fps, max_kbs)) or r.pumps[-1]
    r.sky()
    r.reg.add(r.v)
    r.reg.render_pass()
    for _ in range(35):
        clock.advance(2)
        r.sky()
        r.reg.render_pass()
    assert r.v.saver is not None and len(r.pumps) == 1 and r.pumps[0].status
    r.reg.end_saver(r.v)
    r.reg.render_pass()
    assert len(r.pumps) == 1 and r.pumps[0].status is None


@pytest.mark.parametrize("mode", ["RGB", "P"])
def test_the_line_is_drawn_on_a_copy(mode):
    pytest.importorskip("PIL")
    from PIL import Image

    from ttywall.render.gfx.status import draw_status

    img = Image.new(mode, (640, 360), 0 if mode == "P" else (0, 0, 90))
    if mode == "P":
        img.putpalette(bytes((0, 0, 90, 0, 0, 0, 230, 230, 230, 250, 185, 0)) + bytes(756))
    before = img.tobytes()
    for top in (True, False):
        out = draw_status(img, "14:05  all clear", False, top, 4)
        assert img.tobytes() == before and out.mode == mode
        box = out.convert("RGB")
        band = box.crop((0, 0, 640, 40) if top else (0, 320, 640, 360))
        assert {(0, 0, 0)} <= {c for _n, c in band.getcolors(5000)}
        assert box.crop((0, 100, 640, 260)).getcolors() == [(640 * 160, (0, 0, 90))]


@pytest.mark.asyncio
async def test_the_pump_sends_a_new_line_on_a_still_picture():
    pytest.importorskip("PIL")
    from PIL import Image

    from ttywall.transport.gfxpump import GfxPump

    class Still:
        truecolour = True
        exact = True

        def __init__(self, w, h, fmt):
            self.img = Image.new("RGB", (w, h), (0, 0, 90))

        def render(self, t):
            return self.img

    class Session:
        gfx = {"w": 320, "h": 200, "bpp": 16, "fmt": "rgb565", "scale": [1], "fps": 20, "enc": ["rgb565z"]}
        viewer, dead, queued = None, False, 0

    pump = GfxPump(Session(), lambda w, h, fmt: Still(w, h, fmt))
    first, _p, _s = pump._work(0.0, True)
    assert first and pump._work(1.0, False)[0] == []
    pump.set_status(("14:05  all clear", False, True, 4))
    assert pump._work(2.0, False)[0] and pump._work(3.0, False)[0] == []
    pump.set_status(None)
    assert pump._work(4.0, False)[0]


@pytest.mark.asyncio
async def test_photos_as_the_screensaver_are_asked_for_only_while_it_shows(clock):
    pytest.importorskip("PIL")
    from tests.photofakes import FakePhotos, source
    from tests.transport.test_photo_pages import PAGE, Pump
    from ttywall.core.photos import PhotoHub

    c = build_config({"plugins": [{"id": "album1", "type": "adsb", "url": "http://192.0.2.10/x"}],
                      "pages": {"text": {"boxes": []}, "family": {"boxes": [], "graphics": PAGE}},
                      "displays": {"d1": {"pages": ["text"], "mode": "graphics",
                                          "screensaver": {"style": "page:family", "after": 1}}}})
    store = Store(clock=clock)
    store.register_source("album1", 3000.0)
    store.publish("album1", Snapshot())
    plugin = FakePhotos(range(3))
    hub = PhotoHub(lambda sid: source(plugin), autorun=False, clock=clock)
    reg = ViewerRegistry(store, c, clock=clock, differ=fake_diff, attach=lambda p: b"A")
    store.pages = c.pages
    reg.photos = store.photos = hub
    v = Viewer("d1", 100, 40, XTERM, "", lambda b: None, lambda o: None)
    v.gfx = {"w": 256, "h": 160, "bpp": 16, "fmt": "rgb565", "scale": [1], "fps": 20, "enc": ["idx8z", "rgb565z"]}
    pumps: list = []
    v.gfx_start = lambda make, **kw: pumps.append(Pump(make(640, 360, "rgb565"))) or pumps[-1]
    v.gfx_stop = lambda: None
    reg.add(v)
    reg.render_pass()
    assert pumps == [] and hub._shows == {}
    clock.advance(61)
    reg.render_pass()
    clock.advance(1)
    reg.render_pass()
    assert type(pumps[0].scene).__name__ == "PhotosScene" and hub._shows and v.page == "text"
    assert reg.end_saver(v)
    reg.render_pass()
    assert v.gfx_pump is None and v.saver is None


def test_a_rename_moves_the_commanded_saver(clock):
    from ttywall.core.renamestate import move_renamed

    r = Rig(clock, cfg())
    r.store.set_display_state("d1", screensaver="page:quiet", ss_playlist="rain,page:quiet")
    r.store.set_display_state("d2", screensaver="rain")
    move_renamed([("pages", "quiet", "calm")], store=r.store)
    st = r.store.display_state("d1")
    assert (st["screensaver"], st["ss_playlist"]) == ("page:calm", "rain,page:calm")
    assert r.store.display_state("d2")["screensaver"] == "rain"


def test_a_selected_flight_underneath_does_not_read_the_savers_picture(clock):
    """The keyboard's timers run while the saver shows: its scene has no flights (#905)."""
    r = page_saver(clock, after=0.5)
    r.v.caps = ("keys",)
    r.reg.keyboard.attach(r.v)
    r.run(35)
    assert isinstance(r.v.saver, PageSaver) and r.v.keys is not None

    class OtherScene:
        running = True

        def with_scene(self, fn):
            return fn(object())

        with_scene_async = with_scene

    r.v.gfx_pump, r.v.keys.gfx.sel, r.v.keys.gfx.at = OtherScene(), "abc123", clock()
    r.reg.keyboard.tick(r.v, clock())
    assert r.v.keys.gfx.sel == "abc123"
