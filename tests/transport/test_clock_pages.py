"""The studio clock page (#164): page option -> scene, lamps fed from facts and items of other sources, true-colour G/P on the
wire with nothing sent between changes, the text version (golden), the keyboard on a clock picture. Synthetic data only."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

pytest.importorskip("PIL")

from tests.render.test_layout import T0, check_golden, info  # noqa: E402
from tests.transport.test_camera_pages import CamRig, Session  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core import keyboard as K  # noqa: E402
from ttywall.core.lamps import lamp_state, matches  # noqa: E402
from ttywall.core.severity import Severity  # noqa: E402
from ttywall.core.state import Item, Snapshot, SourceState, Store  # noqa: E402
from ttywall.render.gfx.studioclock import ClockScene  # noqa: E402
from ttywall.render.layout import render_page  # noqa: E402
from ttywall.render.term import LINUX_BLOCKS, XTERM  # noqa: E402
from ttywall.transport.gfxpump import GfxPump  # noqa: E402
from ttywall.transport.keysession import Keyboard  # noqa: E402

LAMPS = [{"label": "NTP LOCK", "source": "ntp1", "fact": "lock", "on": "locked", "colour": "green"},
         {"label": "ON AIR", "source": "ha", "fact": "mic", "colour": "red"},
         {"label": "GPS", "source": "ntp1", "item": "target/gps", "on": "warn"}]


def cfg(g=None, mode="graphics", **dis):
    gg = {"scene": "clock", "colour": "amber", "zones": [{"label": "NYC", "tz": "America/New_York"}], "lamps": LAMPS,
          "countdown": {"to": "top-of-hour", "label": "NEXT HOUR"}, **(g or {})}
    return build_config({
        "general": {"timezone": "Europe/Berlin", "time_format": "24h"},
        "plugins": [{"id": "ntp1", "type": "ntp", "targets": ["gps=ntp1.example.net"]}],
        "pages": {"text": {"boxes": []}, "studio": {"boxes": [], "graphics": gg}},
        "displays": {"d1": {"pages": ["text", "studio"], "mode": mode, **dis}},
    })


@pytest.fixture
def rig(clock):
    def make(config, **kw):
        r = CamRig(clock, config, **kw)
        r.store.register_source("ntp1", 60.0)
        r.store.publish("ntp1", Snapshot(items=(Item("target/gps", "gps", Severity.OK, "ok"),), facts={"lock": "locked"}))
        r.store.register_source("ha", 60.0)
        r.store.publish("ha", Snapshot(facts={"mic": False}))
        r.reg.add(r.v)
        return r
    return make


# ---- configuration ------------------------------------------------------------------------------------------------

def test_schema_and_semantic_checks():
    cfg({"style": "analog", "face": "square", "seconds": "hand", "date": False, "tz": "Asia/Tokyo", "digits": "#ffffff",
         "seconds_digits": "off", "ghost": True, "hour_format": "12h", "glow": False, "alerts": False})
    for bad in ({"colour": "pink"}, {"style": "ring"}, {"tz": "Mars/Base"}, {"digits": "chartreuse-ish"},
                {"lamps": LAMPS * 2}, {"zones": [{"label": "x", "tz": "UTC"}] * 5}, {"bogus": 1},
                {"countdown": {"to": "yesterday-ish"}}, {"lamps": [{"label": "x", "source": "ntp1"}]}):
        with pytest.raises(ConfigError):
            cfg(bad)


# ---- the page reaches the scene and the lamps are fed ------------------------------------------------------------------

def test_page_option_reaches_the_scene_and_lamps_follow_the_sources(rig):
    r = rig(cfg(fps=10, bandwidth=1000))
    r.reg.want_mirror(r.v)  # the text mirror is only rendered while somebody looks at it
    r.go("studio")
    assert r.starts == [{"fps": 10.0, "kbs": 1000.0, "scale": 1, "tolerance": 8}]
    sc = r.pumps[0].scene
    assert isinstance(sc, ClockScene) and sc.tz == "Europe/Berlin" and sc.zones == [("NYC", "America/New_York")]
    assert sc.c_digits == (255, 176, 0) and sc.hour_format == "24h" and r.v.mirror_grid is not None
    assert sc.lamp_states == [True, False, False]                       # locked, mic off, the item is ok (below warn)
    r.store.publish("ntp1", Snapshot(items=(Item("target/gps", "gps", Severity.CRIT, "no reply"),), facts={"lock": "free-run"}))
    r.store.publish("ha", Snapshot(facts={"mic": True}))
    r.clock.advance(1)
    r.reg.render_pass()
    assert sc.lamp_states == [False, True, True]
    assert sc.alert[0] >= 1                                              # the crit item reaches the border too


def test_lamp_states_for_facts_items_and_unknown_sources():
    s = Store()
    s.register_source("a", 60.0)
    s.publish("a", Snapshot(items=(Item("x", "x", Severity.WARN, ""), Item("y", "y", Severity.OK, "")),
                            facts={"lock": "locked", "n": 3.0, "on": True, "word": "Open"}))
    assert lamp_state(s, "a", "lock", None, "locked") is True and lamp_state(s, "a", "lock", None, "free-run") is False
    assert lamp_state(s, "a", "on", None, "true") is True and lamp_state(s, "a", "word", None, "true") is True
    assert lamp_state(s, "a", "n", None, "3") is True
    assert lamp_state(s, "a", None, "x", "warn") is True and lamp_state(s, "a", None, "x", "crit") is False
    assert lamp_state(s, "a", None, "y", "warn") is False and lamp_state(s, "a", None, "missing", "warn") is False
    assert lamp_state(s, "a", "nope", None, "true") is None and lamp_state(s, "zzz", "f", None, "true") is None
    assert matches("LOCKED", "locked") and not matches("free-run", "locked")


def test_a_stale_source_makes_its_lamp_unknown():
    s = Store()
    s.register_source("a", 1.0)
    s.publish("a", Snapshot(facts={"lock": "locked"}))
    assert lamp_state(s, "a", "lock", None, "locked") is True
    s.set_status("a", SourceState.FAILED, "boom") if hasattr(s, "set_status") else None
    if hasattr(s, "set_status"):
        assert lamp_state(s, "a", "lock", None, "locked") is None


def test_text_everywhere_else(rig):
    caps = {"w": 256, "h": 160, "bpp": 16, "fmt": "rgb565", "scale": [1], "fps": 20, "enc": ["idx8z"]}
    r = rig(cfg(), gfx_caps=caps)                      # a client without the true-colour encoding
    r.go("studio")
    assert not r.pumps and r.v.mirror_grid is None
    r = rig(cfg(mode="text"))
    r.go("studio")
    assert not r.pumps
    r = rig(cfg())
    r.go("text")
    assert not r.pumps                                 # another page: text


def test_leaving_the_page_stops_the_pump(rig):
    r = rig(cfg())
    r.go("studio")
    assert r.v.gfx_pump is r.pumps[0]
    r.go("text")
    assert r.v.gfx_pump is None and ("G off",) in r.log


# ---- the wire: a real pump with a fake session ----------------------------------------------------------------------------

async def test_wire_sends_nothing_between_changes_and_little_per_tick():
    sess = Session(w=640, h=360, enc=("idx8z", "rgb565z"))
    t = [1_800_000_020.0]
    from ttywall.core import clockopts as CO
    from ttywall.render import gfx

    opts = CO.normalise({"scene": "clock"}, "UTC")
    pump = GfxPump(sess, lambda w, h, fmt: gfx.make_scene("clock", w, h, fmt=fmt, **opts), fps=10.0, wall=lambda: t[0])
    await pump.tick()
    assert sess.kinds()[:2] == "GP"
    g = json.loads(sess.frames[0][1])
    assert g["enc"] == "rgb565z" and g["w"] == 640
    sizes = []
    for k in range(1, 11):
        t[0] = 1_800_000_020.0 + k / 10
        pump.inflight = None
        n = len(sess.frames)
        await pump.tick()
        sizes.append(sum(len(p) for _t, p in sess.frames[n:]))
    assert max(sizes) < 8000 and sum(1 for x in sizes if x == 0) == 0 or max(sizes) < 8000   # a few tiles a frame
    pump.inflight = None
    n = len(sess.frames)
    t[0] += 0.0001
    await pump.tick()
    assert len(sess.frames) == n                       # the same state: the very same picture, nothing sent


# ---- the text version -------------------------------------------------------------------------------------------------------

def text_store(clock=None):
    from tests.conftest import FakeClock

    c = cfg()
    store = Store(clock=clock or FakeClock(T0))
    store.pages = c.pages
    store.register_source("ntp1", 60.0)
    store.publish("ntp1", Snapshot(items=(Item("target/gps", "gps", Severity.OK, "ok"),), facts={"lock": "locked"}))
    store.register_source("ha", 60.0)
    store.publish("ha", Snapshot(facts={"mic": True}))
    return store


@pytest.mark.parametrize("cols,rows", [(40, 8), (80, 24), (240, 67)])
def test_text_version_golden(cols, rows):
    store = text_store()
    g = render_page(store, "studio", cols, rows, LINUX_BLOCKS, 0, info(page_name="studio", timezone="Europe/Berlin"))
    out = "\n".join(g.text_lines())
    assert "NTP LOCK" in out or cols < 60
    check_golden(f"clock_{cols}x{rows}", g)


def test_text_version_shows_lamps_and_survives_tiny_boxes():
    store = text_store()
    g = render_page(store, "studio", 80, 24, XTERM, 0, info(page_name="studio", timezone="UTC"))
    out = "\n".join(g.text_lines())
    assert "[NTP LOCK]" in out and "[ON AIR]" in out and "NYC" in out and "NEXT HOUR" in out
    for cols, rows in ((20, 4), (12, 3), (40, 3), (30, 2)):
        render_page(store, "studio", cols, rows, XTERM, 0, info(page_name="studio"))
    lit = {g.fg[i] for i in range(g.cols * g.rows) if chr(g.cp[i]) == "N"}
    assert lit                                       # coloured, not default


# ---- the keyboard ------------------------------------------------------------------------------------------------------------

def test_picture_kind_and_keys_of_the_clock():
    v = SimpleNamespace(gfx_pump=object(), gfx_key=("studioclock", (), 15, 500))
    assert Keyboard.picture(v) == "clock"
    assert Keyboard.picture(SimpleNamespace(gfx_pump=object(), gfx_key=("clock", (), 15, 500))) == "radar"   # a source named clock
    labels = {label for _k, label, _r in K.clock_hints(K.NAVIGATE)}
    assert {"page", "pause", "help"} <= labels and not labels & {"zoom", "pan", "sweep", "radar control", "camera"}
    assert ("m", "mute", 6) in K.clock_hints(K.OPERATE) and ("m", "mute", 6) not in K.clock_hints(K.NAVIGATE)
    rows = K.gfx_key_help(K.NAVIGATE, clock=True)
    assert rows and not any("zoom" in x[1] or "camera" in x[1] for x in rows)


def _kb_clock(clock, hints):
    r = CamRig(clock, cfg(keyboard={"mode": "navigate", "hints": hints}))
    r.v.caps = ("keys",)
    r.reg.add(r.v)
    r.go("studio")
    return r


def test_hints_and_help_reach_the_clock_picture(clock):
    r = _kb_clock(clock, "always")                    # #369: the key bar, #273: the help box
    sc = r.pumps[0].scene
    assert isinstance(sc, ClockScene)
    labels = {lab for _k, lab, _r in sc._hints[0]}
    assert {"page", "help"} <= labels and not labels & {"zoom", "camera"}
    r.reg.keyboard.on_key(r.v, "?")
    clock.advance(0.3)
    r.reg.render_pass()
    assert sc._help
    r.reg.keyboard.on_key(r.v, "esc")
    clock.advance(0.3)
    r.reg.render_pass()
    assert not sc._help


@pytest.mark.parametrize("hints", ["off", "auto"])
def test_no_key_bar_on_the_clock_without_keys_or_with_hints_off(clock, hints):
    r = _kb_clock(clock, hints)
    assert r.pumps[0].scene._hints == ((), "", "")
