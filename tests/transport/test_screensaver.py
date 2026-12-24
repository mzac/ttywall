"""Screensavers on a display (#89): idle trigger, problems and keys end it, command/schedule, failure falls back."""
from __future__ import annotations

import dataclasses

import pytest

from tests.transport.test_viewers import mk
from ttywall.config import build_config
from ttywall.core import screensaver as ss
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render import widgets as W
from ttywall.render.term import LINUX
from ttywall.transport.viewers import Viewer


def setup(keys, clock, style="rain", after=1.0, **kw):
    store, cfg, reg = mk(keys, clock)
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], screensaver=ss.ScreensaverConfig(style=style, after=after, **kw))
    out: list = []
    v = Viewer("d1", 60, 12, LINUX, "", out.append)
    reg.add(v)
    reg.render_pass()
    return store, reg, v, out


def run(reg, clock, seconds, step=1.0):
    for _ in range(int(seconds / step)):
        clock.advance(step)
        reg.render_pass()


def test_off_by_default(keys, clock):
    store, reg, v, out = setup(keys, clock, style="off")
    run(reg, clock, 3600, 60)
    assert v.saver is None


def test_shows_after_quiet_time_and_not_before(keys, clock):
    store, reg, v, out = setup(keys, clock)
    run(reg, clock, 50)
    assert v.saver is None
    run(reg, clock, 15)
    assert v.saver is not None
    assert reg.saver_state("d1")["showing"] is True
    assert reg.metrics.gauge("ttywall_screensaver_showing", labelnames=["display"]).value(display="d1") == 1


def test_problem_ends_it_at_once_and_blocks_it(keys, clock):
    store, reg, v, out = setup(keys, clock)
    run(reg, clock, 70)
    assert v.saver is not None
    store.publish("src", Snapshot(items=[Item("a", "a", Severity.WARN)]))
    n = len(out)
    reg.render_pass()
    assert v.saver is None and v.last_grid is not None
    assert len(out) == n + 1  # the dashboard, painted in full
    assert reg.saver_state("d1")["reason"] == "problem"
    run(reg, clock, 600)
    assert v.saver is None
    store.publish("src", Snapshot(items=[Item("a", "a", Severity.OK)]))
    run(reg, clock, 50)
    assert v.saver is None
    run(reg, clock, 20)
    assert v.saver is not None


def test_acknowledged_problem_does_not_block(keys, clock):
    store, reg, v, out = setup(keys, clock)
    store.publish("src", Snapshot(items=[Item("a", "a", Severity.WARN)]))
    for p in store.problems():
        store.ack(p.key)
    run(reg, clock, 70)
    assert v.saver is not None


def test_message_ends_it(keys, clock):
    store, reg, v, out = setup(keys, clock)
    run(reg, clock, 70)
    assert v.saver is not None
    store.messages.post("hello", ttl=300)
    reg.render_pass()
    assert v.saver is None
    run(reg, clock, 120)
    assert v.saver is None  # while the message is there
    run(reg, clock, 200)  # the message ran out
    run(reg, clock, 70)
    assert v.saver is not None


def test_identify_ends_it(keys, clock):
    store, reg, v, out = setup(keys, clock)
    run(reg, clock, 70)
    reg.command_identify("d1")
    reg.render_pass()
    assert v.saver is None


def test_key_ends_it_and_is_swallowed(keys, clock):
    store, reg, v, out = setup(keys, clock)
    run(reg, clock, 70)
    assert v.saver is not None
    assert reg.end_saver(v) is True
    assert v.saver is None and reg.end_saver(v) is False
    run(reg, clock, 30)
    assert v.saver is None  # the quiet time starts again
    run(reg, clock, 40)
    assert v.saver is not None


def test_command_starts_it_soon(keys, clock):
    store, reg, v, out = setup(keys, clock, style="off")
    from ttywall.control.controller import StoreController

    c = StoreController(store, reg)
    c.set_screensaver("d1", "starfield", by="test")
    run(reg, clock, 20)
    assert v.saver is None
    run(reg, clock, 15)
    assert v.saver is not None and v.saver.name == "starfield"
    c.set_screensaver("d1", None, by="test")
    reg.render_pass()
    assert v.saver is None


def test_frame_rate_and_byte_budget(keys, clock):
    store, reg, v, out = setup(keys, clock, fps=2, max_kbytes=4.0)
    run(reg, clock, 70, 0.1)
    frames = reg.metrics.counter("ttywall_screensaver_frames_total", labelnames=["display"]).value(display="d1")
    assert 1 <= frames <= 22  # at 2 fps over the ~10 s it showed (10 fps would be 100)


def test_failing_saver_falls_back_and_stays_off(keys, clock, monkeypatch):
    store, reg, v, out = setup(keys, clock)
    run(reg, clock, 70)
    assert v.saver is not None
    monkeypatch.setattr(v.saver, "step", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    clock.advance(1)
    reg.render_pass()
    assert v.saver is None and v.ss_failed
    run(reg, clock, 300, 10)
    assert v.saver is None
    assert reg.saver_state("d1")["reason"] == "failed"


def test_screen_off_and_small_screens_show_none(keys, clock):
    store, reg, v, out = setup(keys, clock)
    v.cols = 30
    run(reg, clock, 120)
    assert v.saver is None


def test_config_validates():
    cfg = build_config({"displays": {"d1": {"screensaver": {"style": "rain", "after": 5, "fps": 4}}},
                        "schedules": {"night": {"start": "23:00", "end": "07:00", "set": {"screensaver": "rain"}}}})
    assert cfg.displays["d1"].screensaver == ss.ScreensaverConfig("rain", 5.0, 4, ss.DEFAULT_KBYTES)
    import pytest

    from ttywall.config import ConfigError

    with pytest.raises(ConfigError):
        build_config({"displays": {"d1": {"screensaver": {"style": "nope"}}}})
    with pytest.raises(ConfigError):
        build_config({"schedules": {"n": {"start": "23:00", "end": "07:00", "set": {"screensaver": "nope"}}}})


def test_resize_makes_a_saver_for_the_new_size(keys, clock):
    store, reg, v, out = setup(keys, clock)
    run(reg, clock, 70)
    first = v.saver
    assert first is not None and (first.cols, first.rows) == (60, 11)
    reg.resize(v, 160, 45)
    run(reg, clock, 1)
    assert v.saver is not None and v.saver is not first and (v.saver.cols, v.saver.rows) == (160, 44)
    assert not v.ss_failed


def test_style_off_resets_the_quiet_time(keys, clock):
    from ttywall.control.controller import StoreController

    store, reg, v, out = setup(keys, clock)
    c = StoreController(store, reg)
    run(reg, clock, 70)
    assert v.saver is not None
    c.set_screensaver("d1", "off", by="test")
    reg.render_pass()
    assert v.saver is None and v.ss_since is None
    c.set_screensaver("d1", None, by="test")  # back to the setting: the full quiet time again
    run(reg, clock, 50)
    assert v.saver is None
    run(reg, clock, 15)
    assert v.saver is not None


def test_registry_reports_showing_for_the_mqtt_sensor(keys, clock):
    store, reg, v, out = setup(keys, clock)
    assert reg.screensaver_showing("d1") is False and reg.screensaver_showing("nope") is False
    run(reg, clock, 70)
    assert reg.screensaver_showing("d1") is True


def test_blocked_by_acked_keeps_it_away(keys, clock):
    store, reg, v, out = setup(keys, clock, blocked_by=("acked",))
    store.publish("src", Snapshot(items=[Item("a", "a", Severity.WARN)]))
    for p in store.problems():
        store.ack(p.key)
    run(reg, clock, 120)
    assert v.saver is None


def test_interrupt_on_without_problem_keeps_saver_running(keys, clock):
    store, reg, v, out = setup(keys, clock, interrupt_on=("key",))
    run(reg, clock, 70)
    assert v.saver is not None
    store.publish("src", Snapshot(items=[Item("a", "a", Severity.WARN)]))
    run(reg, clock, 5)
    assert v.saver is not None
    assert reg.end_saver(v) is True and v.saver is None


def test_interrupt_on_without_key_swallows_the_key(keys, clock):
    store, reg, v, out = setup(keys, clock, interrupt_on=("problem", "message"))
    run(reg, clock, 70)
    assert reg.end_saver(v) is True
    assert v.saver is not None
    store.messages.post("hello", ttl=300)
    reg.render_pass()
    assert v.saver is None


def test_resume_after_is_the_quiet_time_after_an_interruption(keys, clock):
    store, reg, v, out = setup(keys, clock, resume_after=3.0)
    run(reg, clock, 70)
    assert v.saver is not None
    reg.end_saver(v)
    run(reg, clock, 100)
    assert v.saver is None  # 3 minutes, not the 1 of "after"
    run(reg, clock, 90)
    assert v.saver is not None
    reg.end_saver(v)
    assert v.ss_resume is True


def test_playlist_random_picks_from_it_and_rotates(keys, clock):
    store, reg, v, out = setup(keys, clock, style="random", playlist=("starfield",), every=1.0)
    run(reg, clock, 70)
    assert v.saver.name == "starfield"


def test_parse_new_options():
    c = ss.parse({"style": "random", "blocked_by": ["acked", "x"], "interrupt_on": ["key"], "resume_after": 2,
                  "allow_heavy": True, "playlist": ["rain", "nope"], "every": 5})
    assert c.blocked_by == ("acked",) and c.interrupt_on == ("key",) and c.resume_after == 2.0
    assert c.allow_heavy and c.playlist == ("rain",) and c.every == 5.0
    d = ss.parse({})
    assert d.interrupt_on == ss.INTERRUPTS and d.blocked_by == () and d.playlist == ()


def test_pick_never_falls_back_to_a_heavy_saver():
    """#556: a playlist of only heavy savers (without allow_heavy) falls back to the light ones, not to every saver."""
    cfg = ss.parse({"style": "random", "playlist": ["rain"]})
    light = {n for n in ss.SAVERS if n != "rain"}
    assert all(ss.pick(cfg, n, frozenset({"rain"})) in light for n in range(30)) and {ss.pick(cfg, n, frozenset({"rain"})) for n in range(30)} == light
    assert ss.pick(ss.parse({"style": "random", "playlist": ["rain"], "allow_heavy": True}), 0, frozenset({"rain"})) == "rain"


def test_dashboard_default_saver(keys, clock):  # #556
    from ttywall.core.dashboards import Dashboard

    store, cfg, reg = mk(keys, clock)
    cfg.dashboards["dd"] = Dashboard(id="dd", pages=("main",), screensaver="starfield")
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], dashboard="dd")
    assert ss.effective(cfg, {}, "d1") == ("starfield", False)
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], screensaver=ss.ScreensaverConfig(style="rain"))
    assert ss.effective(cfg, {}, "d1") == ("rain", False)  # the display's own style wins
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], screensaver=ss.ScreensaverConfig())
    assert ss.effective(cfg, {"screensaver": "off"}, "d1") == ("off", False)  # a command wins


def test_option_overrides_from_state(keys, clock):  # #556
    store, cfg, reg = mk(keys, clock)
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], screensaver=ss.ScreensaverConfig(style="rain", after=5, blocked_by=("acked",)))
    s = ss.settings(cfg, "d1", {"ss_after": 2.0, "ss_resume_after": 1.0, "ss_blocked_acked": False})
    assert (s.after, s.resume_after, s.blocked_by) == (2.0, 1.0, ())
    assert ss.settings(cfg, "d1", {}).after == 5
    store.set_display_state("d1", ss_after=3, by="test")
    assert store.display_state("d1")["ss_after"] == 3.0


def test_dashboard_default_from_config_and_runtime_after(keys, clock):  # #556
    import pytest

    from ttywall.config import ConfigError

    cfg = build_config({"pages": {"main": {"boxes": []}}, "dashboards": {"dd": {"pages": ["main"], "screensaver": "life"}},
                       "displays": {"d1": {"dashboard": "dd"}}})
    assert cfg.dashboards["dd"].screensaver == "life" and ss.effective(cfg, {}, "d1") == ("life", False)
    with pytest.raises(ConfigError):
        build_config({"pages": {"main": {"boxes": []}}, "dashboards": {"dd": {"pages": ["main"], "screensaver": "nope"}}})
    # the MQTT "after" override shortens the quiet time of a showing registry
    store, reg, v, out = setup(keys, clock, after=10.0)
    store.set_display_state("d1", ss_after=1, by="mqtt")
    run(reg, clock, 70)
    assert v.saver is not None


def test_the_byte_cap_holds_for_heavy_savers(keys, clock):
    """With the display's budget (max_kbytes) the governor skips frames, so even fire at 10 fps stays near the cap."""
    store, reg, v, out = setup(keys, clock, style="fire", after=0.5, fps=10, max_kbytes=8.0)
    run(reg, clock, 40, 0.1)
    assert v.saver is not None
    out.clear()
    run(reg, clock, 30, 0.1)
    assert sum(len(b) for b in out) / 30 < 8.0 * 1000 * 1.6


def test_saver_gets_the_display_name_and_a_density_from_the_budget(keys, clock):
    store, reg, v, out = setup(keys, clock, style="flyby", max_kbytes=8.0)
    run(reg, clock, 70)
    assert v.saver is not None and v.saver.label == "d1" and v.saver.density == 0.25
    cfg = reg.config  # a new budget while it shows: a new saver with the new density
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], screensaver=ss.ScreensaverConfig(style="flyby", after=1.0, max_kbytes=32.0))
    run(reg, clock, 2)
    assert v.saver is not None and v.saver.density == 1.0


def _ctl_setup(keys, clock, caps=("keys",)):
    store, cfg, reg = mk(keys, clock)
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], screensaver=ss.ScreensaverConfig(style="rain", after=1.0))
    ctl: list = []
    v = Viewer("d1", 60, 12, LINUX, "", lambda b: None, caps=caps, send_control=ctl.append)
    reg.add(v)
    reg.render_pass()
    return reg, v, ctl


def test_any_key_asked_only_while_saver_shows(keys, clock):
    reg, v, ctl = _ctl_setup(keys, clock)
    run(reg, clock, 70)
    assert v.saver is not None
    assert ctl[-1]["keys"]["any"] is True and "send" in ctl[-1]["keys"]  # "send" is repeated for older clients
    assert reg.keyboard.on_key(v, "any") == "accepted"
    assert v.saver is None
    reg.render_pass()
    assert ctl[-1]["keys"]["any"] is False
    assert reg.keyboard.on_key(v, "any") == "ignored"  # no saver: a stray "any" does nothing


def test_any_key_not_asked_of_client_without_keys(keys, clock):
    reg, v, ctl = _ctl_setup(keys, clock, caps=())
    run(reg, clock, 70)
    assert v.saver is not None
    assert not any("any" in c.get("keys", {}) for c in ctl)
    assert reg.keyboard.on_key(v, "any") == "ignored"


def _row(v):
    return "".join(chr(c) for c in v.last_grid.cp[: v.cols]) + "".join(chr(c) for c in v.last_grid.cp[-v.cols:])


def test_with_problems_runs_and_only_a_new_or_worse_one_ends_it(keys, clock):
    """#792: open problems do not keep it away; the status line counts them."""
    store, reg, v, out = setup(keys, clock, with_problems=True, resume_after=2.0)
    a, b = Item("a", "a", Severity.CRIT), Item("b", "b", Severity.WARN)
    store.publish("src", Snapshot(items=[a]))
    run(reg, clock, 70)
    assert v.saver is not None
    assert "1 critical open" in _row(v) and "all clear" not in _row(v)
    store.publish("src", Snapshot(items=[a, b]))  # new
    reg.render_pass()
    assert v.saver is None
    run(reg, clock, 100)
    assert v.saver is None  # the quiet time after an interruption
    run(reg, clock, 30)
    assert v.saver is not None and "1 critical, 1 other open" in _row(v)
    store.publish("src", Snapshot(items=[a, Item("b", "b", Severity.CRIT)]))  # worse
    reg.render_pass()
    assert v.saver is None
    run(reg, clock, 130)
    assert v.saver is not None
    store.publish("src", Snapshot(items=[a]))  # one less: no reason to end it
    reg.render_pass()
    assert v.saver is not None


def test_with_problems_and_no_problem_in_interrupt_on_keeps_running(keys, clock):
    store, reg, v, out = setup(keys, clock, with_problems=True, interrupt_on=("message", "key"))
    run(reg, clock, 70)
    store.publish("src", Snapshot(items=[Item("a", "a", Severity.CRIT)]))
    reg.render_pass()
    assert v.saver is not None


def test_with_problems_and_no_problem_in_interrupt_on_alerts_do_not_restart_the_wait(keys, clock):
    """#879: with alerts arriving often the saver must still start after the quiet time."""
    store, reg, v, out = setup(keys, clock, with_problems=True, interrupt_on=("message", "key"))
    for i in range(8):                    # a new or worse problem every 10 s, the quiet time is a minute
        sev = Severity.CRIT if i % 2 else Severity.WARN
        store.publish("src", Snapshot(items=[Item(f"p{j}", f"p{j}", sev) for j in range(i + 1)]))
        run(reg, clock, 10)
    assert v.saver is not None


def test_with_problems_a_new_problem_restarts_the_wait_when_it_interrupts(keys, clock):
    store, reg, v, out = setup(keys, clock, with_problems=True)
    for i in range(8):
        store.publish("src", Snapshot(items=[Item(f"p{j}", f"p{j}", Severity.WARN) for j in range(i + 1)]))
        run(reg, clock, 10)
    assert v.saver is None


def test_a_graphics_display_shows_it_and_the_picture_comes_back(clock):
    """#792: the picture stops for the saver and starts again after it."""
    from tests.transport.test_gfx_pages import Rig, cfg

    c = cfg("graphics")
    c.displays["d1"] = dataclasses.replace(c.displays["d1"], screensaver=ss.ScreensaverConfig(style="rain", after=1.0))
    r = Rig(clock, c)
    r.sky()
    r.reg.add(r.v)
    r.go("radar")
    assert r.v.gfx_pump is not None and len(r.pumps) == 1
    for _ in range(35):
        clock.advance(2)
        r.sky()
        r.reg.render_pass()
    assert r.v.saver is not None and r.v.gfx_pump is None and ("G off",) in r.log
    assert r.reg.end_saver(r.v)
    r.reg.render_pass()
    assert r.v.saver is None and r.v.gfx_pump is not None and len(r.pumps) == 2


# ---- savers the client draws itself (#793) ----------------------------------------------------------------------


def pixel_setup(keys, clock, style="starfield", pixel=True, mode="graphics", **kw):
    store, cfg, reg = mk(keys, clock)
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], mode=mode, screensaver=ss.ScreensaverConfig(style=style, after=1.0, **kw))
    out: list = []
    ctl: list = []
    v = Viewer("d1", 60, 12, LINUX, "", out.append, ctl.append, framed=True,
               gfx={"w": 640, "h": 400, "fmt": "rgb565", "enc": ["idx8z"], "scale": [1]},
               pixel_savers=frozenset(ss.PIXEL_SAVERS if pixel is True else pixel or ()))
    reg.add(v)
    reg.render_pass()
    return store, cfg, reg, v, out, ctl


def orders(ctl):
    return [m["saver"] for m in ctl if "saver" in m]


def test_a_capable_client_is_told_and_gets_no_frames(keys, clock):
    store, cfg, reg, v, out, ctl = pixel_setup(keys, clock, speed="fast", pixel_fps=20)
    run(reg, clock, 70)
    [m] = orders(ctl)
    assert (m["style"], m["speed"], m["fps"], m["clock"], m["crit"], m["other"], m["tz"]) == ("starfield", "fast", 20, "24h", 0, 0, 0)
    assert len(m["colours"]) == 16 and all(len(c) == 6 for c in m["colours"]) and m["t"] > 0 and m["since"] > 0
    assert reg.saver_state("d1")["showing"] is True
    assert v.last_grid is not None          # the text mirror shows the text version
    n = len(out)
    run(reg, clock, 120)
    assert len(out) == n and len(orders(ctl)) == 1      # nothing changed: nothing sent


def test_open_count_updates_and_a_problem_ends_it(keys, clock):
    store, cfg, reg, v, out, ctl = pixel_setup(keys, clock, with_problems=True)
    store.publish("src", Snapshot(items=[Item("a", "a", Severity.WARN), Item("b", "b", Severity.CRIT)]))
    reg.render_pass()
    run(reg, clock, 70)
    assert [(m["crit"], m["other"]) for m in orders(ctl)] == [(1, 1)]
    store.publish("src", Snapshot(items=[Item("b", "b", Severity.CRIT)]))
    reg.render_pass()
    assert [(m["crit"], m["other"]) for m in orders(ctl)][1:] == [(1, 0)]
    assert orders(ctl)[1]["seed"] == orders(ctl)[0]["seed"]            # the same saver goes on
    n = len(out)
    store.publish("src", Snapshot(items=[Item("b", "b", Severity.CRIT), Item("c", "c", Severity.WARN)]))
    reg.render_pass()
    assert orders(ctl)[-1] is None and v.saver is None
    assert out[n].endswith(b"\x1b[2J") and len(out) == n + 2            # cleared, then the dashboard


def test_old_client_or_text_mode_or_style_gets_the_text_saver(keys, clock):
    for kw in ({"pixel": False}, {"mode": "text"}):
        store, cfg, reg, v, out, ctl = pixel_setup(keys, clock, **kw)
        run(reg, clock, 70)
        assert v.saver is not None and v.saver_pixels is None and not orders(ctl), kw
        n = len(out)
        run(reg, clock, 5)
        assert len(out) > n, kw


@pytest.mark.parametrize("style", ["fire", "plasma"])
def test_the_heavy_savers_are_drawn_by_the_client_too(keys, clock, style):
    store, cfg, reg, v, out, ctl = pixel_setup(keys, clock, style=style)
    run(reg, clock, 70)
    assert [m["style"] for m in orders(ctl)] == [style] and v.saver_pixels
    assert set(ss.PIXEL_SAVERS) == set(ss.SAVERS)


def test_a_client_of_the_first_seven_styles_keeps_the_text_version_of_the_others(keys, clock):
    seven = frozenset(("rain", "starfield", "wireframe", "bounce", "clock", "fireworks", "snow"))
    for style, pixels in (("life", False), ("fire", False), ("plasma", False), ("scribe", False), ("orb", False), ("snow", True)):
        store, cfg, reg, v, out, ctl = pixel_setup(keys, clock, style=style)
        v.pixel_savers = seven
        run(reg, clock, 70)
        assert v.saver is not None and (v.saver_pixels is not None) is pixels and bool(orders(ctl)) is pixels


def test_new_options_start_the_saver_again(keys, clock):
    from ttywall.plugin_api import Screensaver
    from ttywall.render import extsaver

    class Fill(Screensaver):
        api = 1
        name = "fill"
        options_schema = {"properties": {"glyph": {"type": "string", "default": "*"}}}

        def start(self, ctx):
            self.glyph = ctx.options["glyph"]

        def draw(self, canvas):
            canvas.put(0, 0, self.glyph, 7)

    style = extsaver.register(Fill, "test")
    try:
        store, cfg, reg, v, out, ctl = pixel_setup(keys, clock, style=style, mode="text")
        run(reg, clock, 70)
        first = v.saver
        assert first.options == {"glyph": "*"}
        run(reg, clock, 2)
        assert v.saver is first
        d = cfg.displays["d1"]
        cfg.displays["d1"] = dataclasses.replace(d, screensaver=dataclasses.replace(d.screensaver, options={style: {"glyph": "+", "gone": 1}}))
        run(reg, clock, 2)
        assert v.saver is not first and v.saver.options == {"glyph": "+"}
    finally:
        extsaver.unregister(style)


def test_mode_change_screen_off_and_a_client_that_cannot(keys, clock):
    store, cfg, reg, v, out, ctl = pixel_setup(keys, clock)
    run(reg, clock, 70)
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], mode="text")
    reg.render_pass()
    assert orders(ctl)[-1] is None and v.saver is not None and v.saver_pixels is None
    cfg.displays["d1"] = dataclasses.replace(cfg.displays["d1"], mode="graphics")
    clock.advance(1)
    reg.render_pass()
    assert orders(ctl)[-1]["style"] == "starfield"
    reg.set_status(v, {"screen": "off"})
    v.screen_on = False
    reg.render_pass()
    assert orders(ctl)[-1] is None and v.saver is None
    v.screen_on = True
    run(reg, clock, 70)
    assert v.saver_pixels
    reg.set_status(v, {"saver_error": "framebuffer: gone"})
    clock.advance(1)
    reg.render_pass()
    assert orders(ctl)[-1] is None and v.saver is not None and v.saver_pixels is None


def test_screen_off_and_on_before_the_next_pass_starts_it_again(keys, clock):
    """The client drops its saver at once when it goes dark, so the server may not think it still runs."""
    store, cfg, reg, v, out, ctl = pixel_setup(keys, clock)
    run(reg, clock, 70)
    assert reg.command_screen("d1", False) and reg.command_screen("d1", True)
    assert v.saver_pixels is None
    run(reg, clock, 70)
    assert orders(ctl)[-1]["style"] == "starfield" and len([m for m in orders(ctl) if m]) == 2


def test_random_moves_between_pixel_and_text_savers(keys, clock):
    store, cfg, reg, v, out, ctl = pixel_setup(keys, clock, style="random", every=1.0, playlist=("snow", "plasma"), allow_heavy=True,
                                             pixel=("snow",))
    seen = []
    for _ in range(400):
        clock.advance(1)
        reg.render_pass()
        if v.saver is not None:
            seen.append((v.saver.name, v.saver_pixels is not None))
    assert set(seen) == {("snow", True), ("plasma", False)}
    assert None in orders(ctl)


def test_speed_of_the_text_saver(keys, clock):
    ticks = {}
    for speed in ("slow", "normal", "fast"):
        store, reg, v, out = setup(keys, clock, speed=speed, fps=1)
        run(reg, clock, 62)
        a = v.saver.tick
        run(reg, clock, 40)
        ticks[speed] = v.saver.tick - a
    assert ticks == {"slow": 20, "normal": 40, "fast": 80}


def test_settings_of_speed_and_pixel_fps(keys, clock):
    import jsonschema

    jsonschema.validate({"style": "rain", "speed": "slow", "pixel_fps": 60}, ss.SCHEMA)
    for bad in ({"speed": "warp"}, {"pixel_fps": 61}, {"pixel_fps": 4}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(bad, ss.SCHEMA)
    assert ss.parse({}).speed == "normal" and ss.parse({}).pixel_fps == 30
    assert set(ss.PIXEL_SAVERS) <= set(ss.SAVERS) and set(ss.SPEEDS) == {"slow", "normal", "fast"}


def test_the_reason_names_what_keeps_the_saver_away(keys, clock, monkeypatch):
    store, reg, v, out = setup(keys, clock)
    v.identify_until = clock() + 1000
    run(reg, clock, 70)
    assert v.saver is None and reg.saver_state("d1")["reason"] == "other"
    v.identify_until = 0.0
    run(reg, clock, 1)
    assert reg.saver_state("d1")["reason"] == "waiting"
    monkeypatch.setattr(reg, "_saver_blocked", lambda *a: {"key"})
    run(reg, clock, 70)
    assert v.saver is None and reg.saver_state("d1")["reason"] == "key"


def test_the_night_look_reaches_a_saver_the_client_draws(keys, clock):
    """#799: the client animates with the colours it is told, so a switch sends them again, once."""
    store, cfg, reg, v, out, ctl = pixel_setup(keys, clock)
    run(reg, clock, 70)
    assert len(orders(ctl)) == 1 and any(c[2:] != "0000" for c in orders(ctl)[0]["colours"])
    store.set_display_state("d1", night="red", brightness=50)
    run(reg, clock, 5)
    assert len(orders(ctl)) == 2 and v.saver is not None
    colours = orders(ctl)[1]["colours"]
    assert all(c[2:] == "0000" for c in colours) and colours[15] == "800000"


def test_a_light_theme_gets_colours_that_show_on_black(keys, clock):
    """#89: the client draws on black, where the black "bright text" of a light theme cannot be seen."""
    from ttywall.render.themes import BUILTIN, DARK16_PALETTE

    store, cfg, reg, v, out, ctl = pixel_setup(keys, clock)
    store.set_display_state("d1", theme="light16")
    run(reg, clock, 70)
    assert orders(ctl)[-1]["colours"] == list(DARK16_PALETTE)
    store.set_display_state("d1", theme="light16", brightness=50)
    run(reg, clock, 5)
    dimmed = orders(ctl)[-1]["colours"][15]
    assert dimmed != DARK16_PALETTE[15] and int(dimmed[:2], 16) > 0x60
    store.set_display_state("d1", theme="green", brightness=100)
    run(reg, clock, 5)
    assert orders(ctl)[-1]["colours"][15] == BUILTIN["green"].palette[15]


# ---- external savers (#89) ----------------------------------------------------------------------------------------


def test_external_saver_shows_and_a_raising_one_falls_back(keys, clock):
    from ttywall.plugin_api import Screensaver
    from ttywall.render import extsaver

    class Line(Screensaver):
        api, name, boom = 1, "line", False

        def draw(self, canvas):
            if Line.boom:
                raise RuntimeError("boom")
            canvas.text(0, 0, "external saver")

    extsaver.register(Line, "test")
    try:
        store, reg, v, out = setup(keys, clock, style="x-line")
        run(reg, clock, 70)
        assert v.saver is not None and v.saver.name == "x-line"
        assert any("external saver" in v.last_grid.row_text(y) for y in range(v.rows))
        Line.boom = True
        run(reg, clock, 2)
        assert v.saver is None and reg.saver_state("d1")["reason"] == "failed"
    finally:
        extsaver.unregister("x-line")


def test_a_saver_that_is_not_installed_leaves_the_dashboard(keys, clock):
    store, reg, v, out = setup(keys, clock, style="x-gone")
    run(reg, clock, 300, 10)
    assert v.saver is None and not v.ss_failed
    assert reg.saver_state("d1")["reason"] == "not_installed"


def test_all_clear_since_is_when_the_last_problem_ended(keys, clock):  # #556
    store, reg, v, out = setup(keys, clock)
    store.publish("src", Snapshot(items=[Item("a", "a", Severity.WARN)]))
    run(reg, clock, 300, 10)
    assert store.clear_since is None
    store.publish("src", Snapshot(items=[]))
    ended = clock()
    store.tick()
    run(reg, clock, 90)
    assert v.saver is not None and store.clear_since == ended
    reg.end_saver(v)  # a key restarts the quiet time, not "since"
    run(reg, clock, 70)
    assert v.saver is not None and v.ss_since > ended and store.clear_since == ended
    hhmm = W.format_hhmm(ended, reg.config.timezone, reg.config.time_format)
    assert f"all clear since {hhmm}" in _row(v)
    clock.advance(86400)
    store.publish("src", Snapshot(items=[]))
    reg.render_pass()
    assert "all clear" in _row(v) and "since" not in _row(v)


def test_all_clear_since_ack_and_restart(clock, tmp_path):  # #556
    path = tmp_path / "state.json"
    store = Store(path=path, clock=clock)
    store.register_source("src")
    store.register_source("late")
    store.publish("src", Snapshot(items=[Item("a", "a", Severity.WARN)]))
    store.publish("late", Snapshot(items=[]))
    assert store.clear_since is None
    clock.advance(100)
    store.publish("src", Snapshot(items=[Item("a", "a", Severity.WARN)]))
    store.publish("late", Snapshot(items=[]))
    assert store.ack(store.problems()[0].key)
    assert store.clear_since == clock()
    store.save()

    clock.advance(1000)
    again = Store(path=path, clock=clock)  # a restart: nothing is claimed about the time before
    again.register_source("src")
    again.register_source("late")
    again.publish("src", Snapshot(items=[]))
    assert again.clear_since is None  # "late" has not reported
    clock.advance(5)
    again.publish("late", Snapshot(items=[]))
    assert again.clear_since == clock()


def test_key_override_of_interrupt_on(keys, clock):  # #556
    store, reg, v, out = setup(keys, clock)
    run(reg, clock, 70)
    store.set_display_state("d1", ss_interrupt_on="problem")
    reg.render_pass()
    assert reg.end_saver(v) and v.saver is not None


def test_a_client_from_before_scribe_gets_its_text_version(keys, clock):
    """#889: every style but the new one in the client's list: the server draws scribe as text for that display."""
    older = frozenset(ss.PIXEL_SAVERS) - {"scribe"}
    store, cfg, reg, v, out, ctl = pixel_setup(keys, clock, style="scribe", pixel=older)
    run(reg, clock, 70)
    assert v.saver is not None and v.saver.name == "scribe" and v.saver_pixels is None and not orders(ctl)
    n = len(out)
    run(reg, clock, 20)
    assert len(out) > n


def test_a_client_from_before_orb_gets_its_text_version(keys, clock):
    """#892: every style but the new one in the client's list: the server draws orb as text for that display."""
    older = frozenset(ss.PIXEL_SAVERS) - {"orb"}
    store, cfg, reg, v, out, ctl = pixel_setup(keys, clock, style="orb", pixel=older)
    run(reg, clock, 70)
    assert v.saver is not None and v.saver.name == "orb" and v.saver_pixels is None and not orders(ctl)
    n = len(out)
    run(reg, clock, 20)
    assert len(out) > n


# ---- a key ends a saver that a command started (#902) -------------------------------------------------------------


def press(reg, v, how="any"):
    """A key as the display sends it (``K "any"``, wire 4.3a) or as the server's saver code takes it."""
    v.caps = frozenset({"keys"})
    assert reg.keyboard.on_key(v, how) == "accepted"


def commanded(keys, clock, style="off", after=1.0, **kw):
    from ttywall.control.controller import StoreController

    store, reg, v, out = setup(keys, clock, style=style, after=after, **kw)
    c = StoreController(store, reg)
    c.set_screensaver("d1", "starfield", by="MQTT command")
    run(reg, clock, 35)
    assert v.saver is not None and v.saver.name == "starfield"
    return store, c, reg, v


def test_key_takes_back_a_commanded_saver(keys, clock):
    store, c, reg, v = commanded(keys, clock)
    version = store.version
    press(reg, v)
    assert v.saver is None
    assert "screensaver" not in store.display_state("d1")  # what the web interface and MQTT report
    assert ss.effective(reg.config, store.display_state("d1"), "d1") == ("off", False)
    assert store.display_prov("d1")["screensaver"]["by"].startswith("keyboard at ")
    assert store.version > version
    run(reg, clock, 600, 10)
    assert v.saver is None


def test_key_returns_to_the_displays_own_saver_setting(keys, clock):
    store, c, reg, v = commanded(keys, clock, style="rain", after=2.0)
    press(reg, v)
    run(reg, clock, 100)
    assert v.saver is None
    run(reg, clock, 30)
    assert v.saver is not None and v.saver.name == "rain"
    press(reg, v)  # the setting's own saver: hidden, and back after its time
    run(reg, clock, 130)
    assert v.saver is not None and v.saver.name == "rain"


def test_taken_back_command_stays_so_after_a_restart(keys, clock, tmp_path):
    store, c, reg, v = commanded(keys, clock)
    store.path = tmp_path / "state.json"
    press(reg, v)
    store.save()
    again = Store(path=store.path, clock=clock)
    assert "screensaver" not in again.display_state("d1")
    assert again.display_prov("d1")["screensaver"]["by"].startswith("keyboard at ")


def test_key_before_the_saver_shows_keeps_the_command(keys, clock):
    from ttywall.control.controller import StoreController

    store, reg, v, out = setup(keys, clock, style="off")
    StoreController(store, reg).set_screensaver("d1", "starfield", by="test")
    run(reg, clock, 10)
    v.caps = frozenset({"keys"})
    assert reg.keyboard.on_key(v, "any") == "ignored"
    assert reg.end_saver(v) is False
    assert store.display_state("d1")["screensaver"] == "starfield"
    run(reg, clock, 40)
    assert v.saver is not None


def test_key_not_in_interrupt_on_keeps_the_command(keys, clock):
    store, c, reg, v = commanded(keys, clock, interrupt_on=("problem",))
    press(reg, v)
    assert v.saver is not None and store.display_state("d1")["screensaver"] == "starfield"


def test_key_does_not_touch_an_off_command(keys, clock):
    store, reg, v, out = setup(keys, clock)
    from ttywall.control.controller import StoreController

    run(reg, clock, 70)
    StoreController(store, reg).set_screensaver("d1", "off", by="test")
    press(reg, v)  # before the render pass that would end the saver
    assert store.display_state("d1")["screensaver"] == "off"


def scheduled(keys, clock, start_in=0):
    """A display with one saver schedule, run by the real engine; ``clock`` starts just after its first boundary."""
    from datetime import datetime, timezone

    from ttywall.control.controller import StoreController
    from ttywall.core.schedules import ScheduleEngine, parse_schedule

    clock.t = datetime(2026, 3, 10, 23, 0, 5, tzinfo=timezone.utc).timestamp()
    store, reg, v, out = setup(keys, clock, style="off")
    night = parse_schedule("night", {"start": "23:00", "end": "23:30", "set": {"screensaver": "starfield"}})
    late = parse_schedule("late", {"start": "23:10", "end": "23:20", "set": {"screensaver": "rain"}})
    cfg = dataclasses.replace(reg.config, schedules=(night, late), timezone="UTC")
    c = StoreController(store, reg)
    return store, c, reg, v, ScheduleEngine(store, c, lambda: cfg, clock)


def test_key_only_hides_a_scheduled_saver_and_a_later_boundary_still_acts(keys, clock):
    store, c, reg, v, engine = scheduled(keys, clock)
    engine.evaluate()
    run(reg, clock, 35)
    assert v.saver is not None and v.saver.name == "starfield"
    press(reg, v)
    assert v.saver is None and store.display_state("d1")["screensaver"] == "starfield"
    assert store.display_prov("d1")["screensaver"]["by"] == "schedule night"
    run(reg, clock, 40)
    assert v.saver is not None  # its period goes on
    press(reg, v)
    clock.advance(600)
    engine.evaluate()
    run(reg, clock, 35)
    assert v.saver is not None and v.saver.name == "rain"


def test_after_a_key_took_back_a_command_the_next_boundary_acts(keys, clock):
    store, c, reg, v, engine = scheduled(keys, clock)
    engine.evaluate()
    c.set_screensaver("d1", "plasma", by="web (admin)")
    run(reg, clock, 35)
    assert v.saver is not None and v.saver.name == "plasma"
    press(reg, v)
    assert engine.evaluate() == [] and "screensaver" not in store.display_state("d1")
    clock.advance(600)
    engine.evaluate()
    run(reg, clock, 35)
    assert v.saver is not None and v.saver.name == "rain"


def test_key_after_a_reattach_ends_it_for_the_display(keys, clock):
    store, c, reg, v = commanded(keys, clock)
    out: list = []
    second = Viewer("d1", 60, 12, LINUX, "", out.append)
    reg.add(second)  # one viewer per display id: the newer takes over
    run(reg, clock, 35)
    assert second.saver is not None
    press(reg, second)
    third = Viewer("d1", 60, 12, LINUX, "", out.append)
    reg.add(third)
    run(reg, clock, 120)
    assert third.saver is None and "screensaver" not in store.display_state("d1")


def test_key_takes_back_a_commanded_saver_drawn_by_the_client(keys, clock):
    from ttywall.control.controller import StoreController

    store, reg, v, out = setup(keys, clock, style="off")
    sent: list = []
    v.send_control, v.pixel_savers, v.gfx = sent.append, frozenset({"starfield"}), object()
    reg._draws_pixels = lambda viewer, name: name in viewer.pixel_savers
    StoreController(store, reg).set_screensaver("d1", "starfield", by="test")
    run(reg, clock, 35)
    assert v.saver is not None and v.saver_pixels is not None
    press(reg, v)
    assert v.saver is None and {"saver": None} in sent
    assert "screensaver" not in store.display_state("d1")
