"""D26 step 3: graphics as an option. Mode text|graphics per display (text is the default), the page option
``graphics``, the order text paint -> G off when a page leaves graphics, the text mirror, metrics, the bandwidth cap."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.transport.conftest import fake_diff, fake_render  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.control.controller import StoreController  # noqa: E402
from ttywall.core import dashboards as dash  # noqa: E402
from ttywall.core.severity import Severity  # noqa: E402
from ttywall.core.state import Item, Snapshot, SourceState, Store  # noqa: E402
from ttywall.render.term import XTERM  # noqa: E402
from ttywall.transport.gfxpump import GfxPump  # noqa: E402
from ttywall.transport.viewers import Viewer, ViewerRegistry  # noqa: E402

RADAR = {"scene": "radar", "source": "sky", "look": "phosphor"}   # the tests of the sweep key and the pump use the sweeping look


def cfg(mode=None, **dis):
    d = {"pages": ["text", "radar"], **dis}
    if mode:
        d["mode"] = mode
    return build_config({
        "plugins": [{"id": "sky", "type": "adsb", "url": "http://192.0.2.10/tar1090"}],
        "pages": {"text": {"boxes": []}, "radar": {"boxes": [], "graphics": RADAR}},
        "displays": {"d1": d},
    })


class FakePump:
    def __init__(self, log, make, fps, kbs):
        self.log, self.fps, self.kbs = log, fps, kbs
        self.scene = make(256, 160, "rgb565")
        self.running = True
        self.n = {"frames": 0, "skipped": 0, "bytes": 0, "render_seconds": 0.0}

    def with_scene(self, fn):
        return fn(self.scene)

    def stats(self):
        return {"fps": self.fps, **self.n}


class Rig:
    def __init__(self, clock, config, gfx=True):
        self.log: list = []
        self.store = Store(clock=clock)
        self.clock = clock
        self.reg = ViewerRegistry(self.store, config, clock=clock, render=fake_render, differ=fake_diff,
                                  attach=lambda p: b"A")
        self.pumps: list[FakePump] = []
        self.v = Viewer("d1", 100, 40, XTERM, "", lambda b: self.log.append(("D", b)), lambda o: None)
        if gfx:
            self.v.gfx = {"w": 256, "h": 160, "bpp": 16, "fmt": "rgb565", "scale": [1], "fps": 20}
            self.v.gfx_start = self.start
            self.v.gfx_stop = lambda: self.log.append(("G off",))

    def start(self, make, fps=15.0, max_kbs=0.0, scale=1):
        p = FakePump(self.log, make, fps, max_kbs)
        self.pumps.append(p)
        self.log.append(("G start", fps, max_kbs))
        return p

    def sky(self):
        facts = {"units": "aviation", "tracks": [], "names": [], "trails": []}
        self.store.register_source("sky", 2.0)
        self.store.publish("sky", Snapshot(items=[], facts=facts))

    def go(self, page):
        self.reg.command_page("d1", page)
        self.reg.render_pass()


@pytest.fixture
def rig_factory(clock):
    def make(config, **kw):
        r = Rig(clock, config, **kw)
        r.sky()
        r.reg.add(r.v)
        return r
    return make


def test_default_is_text_and_config_is_validated():
    assert cfg().displays["d1"].mode == "text"
    assert (cfg("graphics").displays["d1"].fps, cfg("graphics").displays["d1"].bandwidth) == (15, 500.0)
    for bad in ({"mode": "pixels"}, {"fps": 1}, {"fps": 99}, {"bandwidth": 1}):
        with pytest.raises(ConfigError):
            cfg(**bad) if "mode" not in bad else cfg(bad["mode"])
    with pytest.raises(ConfigError):
        build_config({"pages": {"r": {"boxes": [], "graphics": {"scene": "plasma"}}}})


def test_text_mode_never_starts_graphics(rig_factory):
    r = rig_factory(cfg())  # mode text (the default) although the page has a graphics option and the client can
    r.go("radar")
    assert not r.pumps and r.v.gfx_pump is None
    assert any(e[0] == "D" for e in r.log)


def test_graphics_mode_streams_instead_of_text_and_mirror_keeps_text(rig_factory, clock):
    r = rig_factory(cfg("graphics", fps=10, bandwidth=300))
    r.go("text")
    assert not r.pumps
    r.log.clear()
    r.reg.want_mirror(r.v)
    r.go("radar")
    assert r.log == [("G start", 10.0, 300.0)]  # no text paint, no G off
    assert r.v.gfx_pump is r.pumps[0] and r.v.last_grid is None
    assert r.v.mirror_grid is not None and "radar" in r.v.mirror_grid.row_text(0)  # the text version, never sent
    # the facts and the alert counts go to the scene; nothing more is sent as text
    scene = r.pumps[0].scene
    assert scene.alert == (0, 0, False, 0)
    r.store.publish("other", Snapshot(items=[Item("x", "boom", Severity.CRIT)]))
    clock.advance(2)
    r.reg.render_pass()
    assert scene.alert[0] == 1 and r.log == [("G start", 10.0, 300.0)]


def test_border_follows_the_flash_policy(rig_factory, clock):
    """The graphics border flashes only where a text page would flash: a flashing problem, not acknowledged, not
    switched off for the display; a warning under "warn: none" gives a steady border. Stale sources count as UNKN."""
    r = rig_factory(cfg("graphics"))
    r.go("radar")
    scene = r.pumps[0].scene
    r.store.publish("other", Snapshot(items=[Item("x", "boom", Severity.CRIT)]))
    clock.advance(2)
    r.reg.render_pass()
    assert scene.alert[0] == 1 and scene.flash is True
    r.store.set_display_state("d1", flash=False)
    clock.advance(2)
    r.reg.render_pass()
    assert scene.alert[0] == 1 and scene.flash is False      # the display's flash switch is off: steady border
    r.store.set_display_state("d1", flash=True)
    r.store.ack(r.store.problems()[0].key)
    clock.advance(2)
    r.reg.render_pass()
    assert scene.alert[:2] == (0, 0) and scene.flash is False
    r.store.publish("other", Snapshot(items=[Item("y", "slow", Severity.WARN)]))
    clock.advance(2)
    r.reg.render_pass()
    assert scene.alert[1] == 1 and scene.flash is False      # default policy: warnings do not flash
    r.store.register_source("dead", 2.0)
    clock.advance(60)
    r.reg.render_pass()
    assert scene.alert[3] >= 1                               # the synthetic unknown of a stale source


def test_leaving_graphics_paints_the_next_text_page_first_then_g_off(rig_factory):
    r = rig_factory(cfg("graphics"))
    r.go("radar")
    r.log.clear()
    r.go("text")
    assert [e[0] for e in r.log] == ["D", "G off"]  # paint queued before G off: no black frame, no stale text
    assert r.v.gfx_pump is None and r.v.mirror_grid is None
    r.log.clear()
    r.go("radar")
    r.go("text")
    assert [e[0] for e in r.log] == ["G start", "D", "G off"]


def test_no_capability_no_pillow_or_missing_source_means_text(rig_factory, monkeypatch):
    r = rig_factory(cfg("graphics"), gfx=False)
    r.go("radar")
    assert not r.pumps
    r2 = rig_factory(build_config({"pages": {"text": {"boxes": []}, "radar": {"boxes": [], "graphics": {"scene": "radar", "source": "nope"}}},
                                   "displays": {"d1": {"mode": "graphics"}}}))
    r2.go("radar")
    assert not r2.pumps
    r3 = rig_factory(cfg("graphics"))
    r3.reg._gfx_ok = False  # no Pillow with FreeType
    r3.go("radar")
    assert not r3.pumps and any(e[0] == "D" for e in r3.log)


def test_mode_override_from_a_command_and_back(rig_factory, clock):
    r = rig_factory(cfg())
    c = StoreController(r.store, r.reg)
    r.go("radar")
    assert not r.pumps
    c.set_mode("d1", "graphics", by="MQTT command")
    assert dash.effective_mode(r.reg.config, r.store.display_state("d1"), "d1") == "graphics"
    clock.advance(1)
    r.reg.render_pass()
    assert len(r.pumps) == 1
    c.set_mode("d1", None)  # back to the setting (text)
    clock.advance(1)
    r.reg.render_pass()
    assert r.log[-2:][0][0] == "D" and r.log[-1] == ("G off",) and r.v.gfx_pump is None


def test_pump_died_falls_back_to_text_and_retries_later(rig_factory, clock):
    r = rig_factory(cfg("graphics"))
    r.go("radar")
    r.pumps[0].running = False  # a scene bug stopped it
    r.log.clear()
    clock.advance(1)
    r.reg.render_pass()
    assert r.v.gfx_pump is None and any(e[0] == "D" for e in r.log) and len(r.pumps) == 1
    clock.advance(40)
    r.reg.render_pass()
    assert len(r.pumps) == 2


def test_metrics_follow_the_pump(rig_factory, clock):
    r = rig_factory(cfg("graphics"))
    r.go("radar")
    p = r.pumps[0]
    p.n.update(frames=30, skipped=2, bytes=9000, render_seconds=0.25)
    clock.advance(1)
    r.reg.render_pass()
    m = r.reg.metrics.exposition()
    assert 'ttywall_gfx_frames_total{display="d1"} 30' in m and 'ttywall_gfx_skipped_total{display="d1"} 2' in m
    assert 'ttywall_gfx_bytes_total{display="d1"} 9000' in m and 'ttywall_gfx_active{display="d1"} 1' in m
    p.n.update(frames=40)
    r.reg.remove(r.v)  # the last numbers are not lost
    assert 'ttywall_gfx_frames_total{display="d1"} 40' in r.reg.metrics.exposition()


def test_source_stale_goes_to_the_scene_as_no_data(rig_factory, clock):
    r = rig_factory(cfg("graphics"))
    r.go("radar")
    scene = r.pumps[0].scene
    assert scene.no_data_since is None
    r.store.set_source_status("sky", SourceState.FAILED, last_error="down")
    clock.advance(1)
    r.reg.render_pass()
    assert scene.no_data_since is not None


# ---- the bandwidth cap -------------------------------------------------------------------------------------


class _S:
    class V:
        screen_on = True
    gfx = {"w": 128, "h": 96, "bpp": 16, "fmt": "rgb565", "scale": [1], "fps": 30}
    viewer = V()
    dead = False
    queued = 0

    def __init__(self):
        self.frames = []

    def send_frame(self, t, payload, check=True):
        self.frames.append((t, len(payload)))


class _Noise:
    def __init__(self, w, h, fmt):
        self.size = (w, h)
        self.n = 0

    def palette(self):
        return bytes(768)

    def set_alert(self, *a):
        pass

    def render(self, t):
        import os
        from PIL import Image
        return Image.frombytes("L", self.size, os.urandom(self.size[0] * self.size[1]))


async def test_bandwidth_cap_skips_ticks():
    now = [0.0]
    s = _S()
    p = GfxPump(s, lambda w, h, f: _Noise(w, h, f), fps=30, max_kbs=20, clock=lambda: now[0], wall=lambda: now[0])
    sent = 0
    for _ in range(60):             # 2 seconds at 30 fps, every picture is ~12 kB of noise against a 20 kB/s cap
        now[0] += 1 / 30
        if p.inflight is not None:
            p.ack(p._enc.seq, 5)
        sent += bool(await p.tick())
    assert 1 <= sent <= 5 and p.capped > 40 and p.stats()["capped"] == p.capped
    assert p.skipped >= p.capped


# ---- key hints on the picture (docs/INTERFACES.md 16) ------------------------------------------------------------


def _kb_rig(clock, hints="always", mode="operate", **kw):
    config = cfg("graphics", keyboard={"mode": mode, "hints": hints, **kw})
    r = Rig(clock, config)
    r.v.caps = ("keys",)
    r.sky()
    r.reg.add(r.v)
    r.go("radar")
    return r


def _shown(r):
    return r.pumps[0].scene._hints


def test_hints_always_reach_the_scene_with_the_graphics_subset(clock):
    r = _kb_rig(clock)
    items, note, msg = _shown(r)
    keys = [i[0] for i in items]
    assert {"+/-", "</>", "Enter", "Space", "?"} <= set(keys)  # outside radar control
    assert not {"Tab", "d", "a", "^v"} & set(keys)  # keys that need a text layer are not offered
    assert (note, msg) == ("", "")


def test_hints_off_and_navigate_mode(clock):
    assert _shown(_kb_rig(clock, hints="off"))[0] == ()
    keys = [i[0] for i in _shown(_kb_rig(clock, mode="navigate"))[0]]
    assert "a" not in keys and "m" not in keys and "+/-" in keys


def test_auto_hints_appear_on_a_key_and_go_after_the_idle_time(clock):
    r = _kb_rig(clock, hints="auto", idle=20)
    assert _shown(r)[0] == ()
    r.reg.keyboard.on_key(r.v, "space")
    clock.advance(0.3)
    r.reg.render_pass()
    items, note, _ = _shown(r)
    assert items and note == "PAUSED"
    clock.advance(25)
    r.reg.render_pass()
    assert _shown(r)[0] == ()


def test_text_only_keys_answer_on_a_graphics_page(clock):
    r = _kb_rig(clock)
    for k in ("tab", "d", "a", "A"):
        r.reg.keyboard.on_key(r.v, k)
        clock.advance(0.3)
        r.reg.render_pass()
        assert _shown(r)[2] == "text pages only", k
        assert r.v.keys.overlay is None


def test_an_open_overlay_is_dropped_on_a_graphics_page(clock):
    """A picture draws no overlay, so a key never acts on one left over from a text page (e.g. an ack-all confirm)."""
    from ttywall.transport.keysession import Overlay
    from ttywall.core import keyboard as K

    r = _kb_rig(clock)
    r.v.keys.overlay = Overlay(K.CONFIRM, count=3)
    r.reg.keyboard.on_key(r.v, "enter")
    clock.advance(0.3)
    r.reg.render_pass()
    assert r.v.keys.overlay is None
    assert not any(p.acked for p in r.reg.store.problems())


# ---- zoom, pan, sweep on a radar picture (docs/INTERFACES.md 16) --------------------------------------------------


def _press(r, clock, *names):
    for n in names:
        r.reg.keyboard.on_key(r.v, n)
        clock.advance(0.3)
    r.reg.render_pass()


def _scene(r):
    return r.pumps[0].scene


def test_zoom_pan_and_centre_reach_the_scene(clock):
    r = _kb_rig(clock)
    sc = _scene(r)
    base = sc.base_range_km                      # 80 NM, the automatic range of the empty source
    _press(r, clock, "+")
    assert sc.view_range == pytest.approx(50 * 1.852) and sc.view_range < base
    _press(r, clock, "=")
    assert sc.view_range == pytest.approx(25 * 1.852)
    _press(r, clock, "-")
    assert sc.view_range == pytest.approx(50 * 1.852)
    _press(r, clock, "enter", "right", "sup")      # Enter takes radar control: the arrows pan
    assert (sc.view_de, sc.view_dn) == pytest.approx((50 * 1.852 / 4,) * 2)
    _press(r, clock, "left", "sleft", "pgdn")
    assert (sc.view_de, sc.view_dn) == pytest.approx((-50 * 1.852 / 4, 0.0))
    _press(r, clock, "0")
    assert sc.view_range is None and sc.range_km == base and (sc.view_de, sc.view_dn) == (0.0, 0.0)
    assert r.v.keys.gfx.control and not r.v.keys.gfx.sel


def test_zoom_stops_at_the_ends_of_the_table(clock):
    r = _kb_rig(clock)
    _press(r, clock, *["+"] * 12)
    assert _scene(r).view_range == pytest.approx(5 * 1.852)
    assert _shown(r)[2] == "closest range"
    _press(r, clock, *["-"] * 14)
    assert _scene(r).view_range == pytest.approx(250 * 1.852)


def test_arrows_pan_not_page_on_a_picture_but_page_on_text(clock):
    r = _kb_rig(clock)
    _press(r, clock, "enter", "right", "left", "pgup", "pgdn", "sup", "sdown")
    assert r.v.page == "radar" and r.v.keys.gfx.control
    _press(r, clock, ">")                         # next page: the text page (wraps); leaves radar control
    assert r.v.page == "text"
    _press(r, clock, "right")                     # text page: the arrow changes the page again
    assert r.v.page == "radar"
    _press(r, clock, "<")
    assert r.v.page == "text"
    assert r.v.keys.gfx.is_default()


def test_arrows_change_the_page_on_arriving_at_the_radar_until_enter(clock):
    r = _kb_rig(clock)
    r.go("text")
    _press(r, clock, "right")
    assert r.v.page == "radar" and not r.v.keys.gfx.control
    _press(r, clock, "right")                     # the arrow did not pan: it went on to the next page
    assert r.v.page == "text" and r.v.keys.gfx.is_default()
    _press(r, clock, "left")
    assert r.v.page == "radar"
    _press(r, clock, "up", "down", "pgup")        # nothing harmful: no selection, no pan
    assert r.v.page == "radar" and r.v.keys.gfx.is_default()
    _press(r, clock, "+", "s")                    # zoom and sweep need no control
    assert r.v.keys.gfx.range_km is not None and r.v.keys.gfx.sweep is not None and not r.v.keys.gfx.control


def test_enter_takes_control_and_esc_steps_back_one_level_per_press(clock):
    r = _kb_rig(clock)
    _press(r, clock, "enter")
    g = r.v.keys.gfx
    assert g.control and _shown(r)[1] == "RADAR CONTROL"
    _press(r, clock, "esc")
    assert not r.v.keys.gfx.control and r.v.page == "radar"


def test_key_bar_outside_and_inside_control(clock):
    r = _kb_rig(clock)
    out = [i[:2] for i in _shown(r)[0]]
    assert out[0] == ("Enter", "radar control") and ("</>", "page") in out and ("+/-", "zoom") in out
    assert ("^v", "select") not in out
    _press(r, clock, "enter")
    ins = [i[:2] for i in _shown(r)[0]]
    assert ins[:2] == [("Tab", "list"), ("<^v>", "pan")] and ("^v", "select") not in ins
    _press(r, clock, "tab")
    assert ("^v", "select") in [i[:2] for i in _shown(r)[0]]


def test_radar_control_ends_after_two_idle_minutes(clock):
    r = _kb_rig(clock)
    _press(r, clock, "enter")
    clock.advance(119)
    r.reg.render_pass()
    assert r.v.keys.gfx.control
    clock.advance(2)
    r.reg.render_pass()
    assert not r.v.keys.gfx.control and r.v.keys.gfx.is_default()


def test_the_view_is_remembered_across_idle_and_page_change_but_control_is_not(clock):
    r = _kb_rig(clock)
    _press(r, clock, "enter", "+", "right")
    assert not r.v.keys.gfx.is_default() and _scene(r).view_range
    clock.advance(119)
    r.reg.render_pass()
    assert _scene(r).view_range
    clock.advance(2)
    r.reg.render_pass()
    assert not r.v.keys.gfx.control and _scene(r).view_range and _scene(r).view_de > 0   # the view stays (#339)
    _press(r, clock, "+")
    r.go("text")
    r.go("radar")
    g = r.v.keys.gfx
    assert g.range_km is not None and not g.control and not g.sel and _scene(r).view_range


def test_the_view_is_per_page_and_survives_a_new_keyboard_session_and_a_restart(clock):
    r = _kb_rig(clock)
    _press(r, clock, "+", "s")
    want = (r.v.keys.gfx.range_km, 0.0, 0.0, False)
    assert r.store.radar_view("d1", "radar") == want
    assert r.store.radar_view("d1", "text") is None
    r.reg.remove(r.v)                              # a reconnect: a new viewer, a new keyboard state
    r.reg.add(r.v)
    r.go("radar")
    r.reg.render_pass()
    assert r.v.keys.gfx.view() == want and _scene(r).view_range
    # a server restart: the runtime state is saved and loaded
    doc = {}
    st = Store(clock=clock, runtime=type("R", (), {"runtime_write": lambda s, d: doc.update(d), "runtime_read": lambda s: doc or None})())
    st.set_radar_view("d1", "radar", want)
    st2 = Store(clock=clock, runtime=type("R", (), {"runtime_write": lambda s, d: None, "runtime_read": lambda s: doc})())
    assert st2.radar_view("d1", "radar") == want


def test_esc_outside_control_and_zero_reset_the_view_and_forget_it(clock):
    r = _kb_rig(clock)
    _press(r, clock, "+", "s")
    assert r.store.radar_view("d1", "radar") is not None
    assert ("Esc", "reset view") in [i[:2] for i in _shown(r)[0]]
    _press(r, clock, "esc")
    assert r.v.keys.gfx.view_default() and r.store.radar_view("d1", "radar") is None
    assert not any(i[1] == "reset view" for i in _shown(r)[0])
    _press(r, clock, "+", "enter", "right", "0")
    assert r.v.keys.gfx.view_default() and r.v.keys.gfx.control and r.store.radar_view("d1", "radar") is None


def test_a_follows_zoom_is_not_remembered(clock):
    r = _kb_rig(clock)
    _press(r, clock, "-")
    before = r.store.radar_view("d1", "radar")
    g = r.v.keys.gfx
    g.follow, g.pre, g.range_km = True, (g.range_km, 0.0, 0.0), 10.0
    _press(r, clock, "enter")                      # a key in control while following
    assert r.store.radar_view("d1", "radar") == before


def test_remembered_views_of_vanished_pages_are_pruned(clock):
    r = _kb_rig(clock)
    r.store.set_radar_view("d1", "gone", (50.0, 1.0, 2.0, None))
    r.store.set_radar_view("d1", "radar", (50.0, 1.0, 2.0, None))
    r.reg.prune_unknown_displays()
    assert r.store.radar_view("d1", "gone") is None and r.store.radar_view("d1", "radar") is not None
    r.store.forget_display("d1")
    assert r.store.radar_view("d1", "radar") is None


def test_sweep_key_toggles_per_display_and_resets(clock):
    r = _kb_rig(clock)
    sc = _scene(r)
    assert sc.sweeping
    _press(r, clock, "s")
    assert not sc.sweeping and r.v.keys.gfx.sweep is False
    _press(r, clock, "s")
    assert sc.sweeping and r.v.keys.gfx.sweep is None
    _press(r, clock, "s")
    clock.advance(130)
    r.reg.render_pass()
    assert not sc.sweeping                        # remembered (#339) until reset
    _press(r, clock, "0")
    assert sc.sweeping


def test_sweep_key_says_phosphor_only_on_the_other_looks(clock):
    config = build_config({
        "plugins": [{"id": "sky", "type": "adsb", "url": "http://192.0.2.10/tar1090"}],
        "pages": {"text": {"boxes": []}, "radar": {"boxes": [], "graphics": {"scene": "radar", "source": "sky"}}},
        "displays": {"d1": {"pages": ["text", "radar"], "mode": "graphics", "keyboard": {"mode": "navigate"}}},
    })
    r = Rig(clock, config)
    r.v.caps = ("keys",)
    r.sky()
    r.reg.add(r.v)
    r.go("radar")
    sc = _scene(r)
    assert sc.look == "atc" and not sc.sweeping           # the page names no look: atc, the default
    _press(r, clock, "s")
    assert not sc.sweeping and r.v.keys.gfx.sweep is None and "phosphor" in r.v.keys.message


def test_help_opens_in_the_picture_and_closes(clock):
    r = _kb_rig(clock)
    _press(r, clock, "?")
    assert r.v.keys.overlay is not None and _scene(r)._help
    _press(r, clock, "esc")
    assert r.v.keys.overlay is None and not _scene(r)._help


def test_a_page_with_sweep_off_and_the_list_size_reach_the_scene(clock):
    config = build_config({
        "plugins": [{"id": "sky", "type": "adsb", "url": "http://192.0.2.10/tar1090"}],
        "pages": {"text": {"boxes": []}, "radar": {"boxes": [], "graphics": {**RADAR, "sweep": False, "list_size": "normal"}}},
        "displays": {"d1": {"pages": ["text", "radar"], "mode": "graphics", "keyboard": {"mode": "navigate"}}},
    })
    r = Rig(clock, config)
    r.v.caps = ("keys",)
    r.sky()
    r.reg.add(r.v)
    r.go("radar")
    sc = _scene(r)
    assert not sc.sweeping and not sc.list_small and sc.bar_h > 0
    _press(r, clock, "s")
    assert sc.sweeping                            # the key overrides the page for this display


def test_no_bar_strip_when_the_keyboard_is_off_or_hints_are_off(clock):
    assert _scene(_kb_rig(clock, hints="off")).bar_h == 0
    assert _scene(_kb_rig(clock, mode="off")).bar_h == 0
    assert _scene(_kb_rig(clock, hints="auto")).bar_h > 0


def test_remembered_views_are_capped_and_bad_entries_dropped_on_load(clock):
    st = Store(clock=clock)
    for i in range(Store.RADAR_VIEWS_MAX + 5):
        st.set_radar_view("d1", f"p{i}", (50.0, 0.0, 0.0, None))
    assert st.radar_view("d1", "p0") is None and st.radar_view("d1", f"p{Store.RADAR_VIEWS_MAX + 4}") is not None
    doc = {"displays": {"d1": {"radar": {"ok": [25.0, 1.0, -2.0, True], "nan": [float("nan"), 0, 0, None],
                                         "neg": [-5.0, 0, 0, None], "short": [1.0], "str": ["x", 0, 0, None],
                                         "none": [None, 3.0, 0.0, None]}}}}
    st2 = Store(clock=clock, runtime=type("R", (), {"runtime_write": lambda s, d: None, "runtime_read": lambda s: doc})())
    assert st2.radar_view("d1", "ok") == (25.0, 1.0, -2.0, True)
    assert st2.radar_view("d1", "none") == (None, 3.0, 0.0, None)
    assert all(st2.radar_view("d1", p) is None for p in ("nan", "neg", "short", "str"))


def test_reset_radar_view_through_the_controller_clears_live_and_saved_view(clock):
    from ttywall.control.controller import StoreController

    r = _kb_rig(clock)
    _press(r, clock, "+", "s")
    assert r.store.radar_view("d1", "radar") is not None
    gone = StoreController(r.store, r.reg).reset_radar_view("d1")
    assert gone == ["radar"] and r.v.keys.gfx.view_default() and r.store.radar_view("d1", "radar") is None
    assert r.reg.reset_radar_view("d1") == []
    assert r.reg.reset_radar_view("nobody") == []        # an unknown or offline display: nothing, no error


def test_a_held_pan_key_writes_the_database_about_once_a_second(clock):
    r = _kb_rig(clock)
    writes = []
    orig = r.store._dirty_save
    r.store._dirty_save = lambda: (writes.append(1), orig())[1]
    _press(r, clock, "enter", "+")
    n = len(writes)
    for _ in range(10):
        clock.advance(0.05)
        r.reg.keyboard.on_key(r.v, "right")
    assert 1 <= len(writes) - n <= 2
    clock.advance(1.5)
    r.reg.render_pass()
    assert len(writes) - n <= 2 and r.store.radar_view("d1", "radar")[1] > 0
    assert not r.v.keys.view_unsaved


def test_a_view_changed_just_before_a_page_change_is_written_at_once(clock):
    r = _kb_rig(clock)
    writes = []
    orig = r.store._dirty_save
    r.store._dirty_save = lambda: (writes.append(1), orig())[1]
    _press(r, clock, "enter", "+")
    r.reg.keyboard.on_key(r.v, "right")          # within the second: memory only
    assert r.v.keys.view_unsaved
    n = len(writes)
    r.go("text")
    assert len(writes) > n and not r.v.keys.view_unsaved


def test_radar_views_doc_text_units_and_skipped_pages(clock):
    from types import SimpleNamespace

    from ttywall.web.api_displays import radar_views_doc

    config = build_config({
        "plugins": [{"id": "sky", "type": "adsb", "url": "http://192.0.2.10/tar1090"}],
        "pages": {"text": {"boxes": []}, "radar": {"boxes": [], "graphics": RADAR},
                  "cams": {"boxes": [], "graphics": {"scene": "clock"}}},
        "displays": {"d1": {"pages": ["text", "radar"]}},
    })
    st = Store(clock=clock)
    st.register_source("sky", 2.0)
    st.publish("sky", Snapshot(items=[], facts={"units": "metric"}))
    st.set_radar_view("d1", "radar", (50.0, 10.0, 10.0, False))
    st.set_radar_view("d1", "gone", (50.0, 0.0, 0.0, None))
    st.set_radar_view("d1", "cams", (50.0, 0.0, 0.0, None))
    ctx = SimpleNamespace(store=st)
    assert radar_views_doc(ctx, config, "d1") == [{"page": "radar", "range": "50 km", "offset": "14 km NE", "sweep": "off"}]
    st.publish("sky", Snapshot(items=[], facts={"units": "aviation"}))
    st.set_radar_view("d1", "radar", (None, 0.2, 0.0, None))
    assert radar_views_doc(ctx, config, "d1") == [{"page": "radar", "range": None, "offset": None, "sweep": None}]
