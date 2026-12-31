"""M11 acceptance, viewer registry side: rotation with dwell and hold-on-problem, dashboards per display, themes
on the wire, console font requests (docs/architecture.md 17.1-17.4)."""

from __future__ import annotations

import json

from tests.transport.conftest import fake_diff, fake_render
from ttywall.config import build_config
from ttywall.control.controller import StoreController
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render.cells import Grid
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM
from ttywall.transport.viewers import Viewer, ViewerRegistry


def cfg(**over):
    data = {
        "pages": {
            "p1": {"boxes": [{"widget": "clock.clock", "at": [0, 0, 12, 12]}]},
            "p2": {"boxes": [{"widget": "nas.summary", "at": [0, 0, 12, 12]}]},
            "p3": {"boxes": [{"widget": "k8s.pods", "at": [0, 0, 12, 12]}]},
            "big": {"min_size": {"cols": 100, "rows": 30}, "boxes": []},
        },
        "dashboards": {
            "main": {"pages": ["p1", "p2", "p3"], "every": 10, "dwell": {"p2": 30}},
            "alt": {"pages": ["p3", "p1"], "every": 5, "theme": "amber"},
            "wide": {"pages": ["p1", "big", "p2"], "every": 10},
            "sub": {"pages": ["p1", "p2", "p3"], "every": 10, "rotate_pages": ["p1", "p3"], "hold_on_problem": False},
        },
        "displays": {"d1": {"dashboard": "main"}, "d2": {"dashboard": "alt"}, "d3": {"dashboard": "wide"},
                     "d4": {"dashboard": "sub"}, "old": {"pages": ["p1", "p2"], "rotate": 7}},
        "themes": {"mine": {"palette": ["000000", "ff0000", "00ff00", "ffff00", "0000ff", "ff00ff", "00ffff", "eeeeee",
                                        "111111", "aa0000", "00aa00", "aaaa00", "0000aa", "aa00aa", "00aaaa", "ffffff"],
                            "roles": {"crit": 3}}},
        **over,
    }
    return build_config(data)


def mk(clock, config=None, render=None):
    store = Store(clock=clock)
    c = config or cfg()
    reg = ViewerRegistry(store, c, clock=clock, render=render or fake_render, differ=fake_diff, attach=lambda p: b"A")
    return store, c, reg, StoreController(store, reg)


def viewer(did="d1", profile=XTERM, cols=100, rows=40, **kw):
    out, ctl = [], []
    v = Viewer(did, cols, rows, profile, "", out.append, ctl.append, **kw)
    return v, out, ctl


def crit(store, source, key="k"):
    store.publish(source, Snapshot(items=[Item(key, "down", Severity.CRIT)]))


# ---- rotation ----------------------------------------------------------------------------------------


def test_dwell_and_rotation_order(clock):
    store, c, reg, _ = mk(clock)
    v, *_ = viewer("d1")
    reg.add(v)
    assert v.page == "p1" and v.rotating
    seen = []
    for _ in range(60):
        clock.advance(1)
        reg.render_pass()
        if not seen or seen[-1][1] != v.page:
            seen.append((int(clock.t - 1_000_000), v.page))
    # p1 for 10 s, p2 for its 30 s dwell, p3 for 10 s, then round again
    assert seen[:4] == [(1, "p1"), (10, "p2"), (40, "p3"), (50, "p1")]


def test_rotate_pages_subset_and_pages_too_small_are_skipped(clock):
    store, c, reg, _ = mk(clock)
    v4, *_ = viewer("d4")
    reg.add(v4)
    seen = []
    for _ in range(35):
        clock.advance(1)
        reg.render_pass()
        if not seen or seen[-1] != v4.page:
            seen.append(v4.page)
    assert seen == ["p1", "p3", "p1", "p3"]  # p2 is reachable on command only
    assert reg.command_page("d4", "p2") and v4.page == "p2"
    v3, *_ = viewer("d3", cols=80, rows=24)  # below the page's stated minimum
    reg.add(v3)
    pages = []
    for _ in range(45):
        clock.advance(1)
        reg.render_pass()
        if not pages or pages[-1] != v3.page:
            pages.append(v3.page)
    assert "big" not in pages and pages[:2] == ["p1", "p2"]
    big, *_ = viewer("d3", cols=120, rows=40)
    reg.add(big)
    for _ in range(45):
        clock.advance(1)
        reg.render_pass()
        pages.append(big.page)
    assert "big" in pages


def test_hold_on_the_page_with_an_unacknowledged_crit_then_resume(clock):
    store, c, reg, ctl = mk(clock)
    v, *_ = viewer("d1")
    reg.add(v)
    clock.advance(1)
    reg.render_pass()
    assert v.page == "p1"
    crit(store, "k8s")  # p3 shows the k8s source
    clock.advance(1)
    reg.render_pass()
    assert v.page == "p3"  # jumped at once, not at the next dwell
    for _ in range(80):  # far longer than any dwell: it stays
        clock.advance(1)
        reg.render_pass()
        assert v.page == "p3"
    store.ack_all()  # acknowledged: rotation resumes
    pages = set()
    for _ in range(25):
        clock.advance(1)
        reg.render_pass()
        pages.add(v.page)
    assert pages >= {"p1", "p2"}
    # a resolved crit also releases it
    crit(store, "k8s", "k2")
    clock.advance(1)
    reg.render_pass()
    assert v.page == "p3"
    store.publish("k8s", Snapshot(items=[]))
    clock.advance(11)
    reg.render_pass()
    assert v.page != "p3"


def test_hold_follows_a_problems_box_and_can_be_turned_off(clock):
    cfg2 = cfg(pages={"p1": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]},
                      "p2": {"boxes": []}, "p3": {"boxes": []}, "big": {"boxes": []}})
    store, c, reg, _ = mk(clock, cfg2)
    v, *_ = viewer("d1")
    reg.add(v)
    reg.command_page("d1", "p2")
    clock.advance(31)  # a page command paused rotation for one period; then hold applies
    crit(store, "anything")
    reg.render_pass()
    assert v.page == "p1"  # "problems" holds any unacknowledged crit
    v4, *_ = viewer("d4")  # hold_on_problem: false
    reg.add(v4)
    for _ in range(25):
        clock.advance(1)
        reg.render_pass()
    assert v4.page in ("p1", "p3")


def test_a_page_command_pauses_rotation_for_one_period(clock):
    store, c, reg, _ = mk(clock)
    v, *_ = viewer("d1")
    reg.add(v)
    reg.command_page("d1", "p3")
    clock.advance(9)
    reg.render_pass()
    assert v.page == "p3"
    clock.advance(2)  # period over: rotation continues from there
    reg.render_pass()
    assert v.page == "p1"


def test_rotate_switch_is_kept_and_restored(clock):
    store, c, reg, ctl = mk(clock)
    v, *_ = viewer("d1")
    reg.add(v)
    ctl.rotate("d1", False)
    assert not v.rotating and store.display_state("d1")["rotate"] is False
    clock.advance(100)
    reg.render_pass()
    assert v.page == "p1"
    reg.remove(v)
    v2, *_ = viewer("d1")
    reg.add(v2)
    assert not v2.rotating  # restored across a reconnect (and, through the runtime state, a restart)


def test_legacy_display_pages_and_rotate_still_work(clock):
    store, c, reg, _ = mk(clock)
    v, *_ = viewer("old")
    reg.add(v)
    assert v.rotating
    clock.advance(8)
    reg.render_pass()
    assert v.page == "p2"


# ---- dashboards per display, overrides ------------------------------------------------------------------


def test_two_displays_two_dashboards_and_an_override_that_does_not_change_the_assignment(clock):
    store, c, reg, ctl = mk(clock)
    a, *_ = viewer("d1")
    b, *_ = viewer("d2", cols=160, rows=45)
    reg.add(a), reg.add(b)
    assert (a.page, a.cols) == ("p1", 100) and (b.page, b.cols) == ("p3", 160)
    ctl.set_dashboard("d1", "alt")
    assert reg.pages_for("d1") == ["p3", "p1"] and a.page == "p1"
    ctl.set_dashboard("d1", "nope" if False else None)
    assert reg.pages_for("d1") == ["p1", "p2", "p3"]  # back to the assignment
    assert c.displays["d1"].dashboard == "main"


# ---- themes ------------------------------------------------------------------------------------------------


def test_theme_change_sends_the_palette_then_repaints_linux_and_xterm(clock):
    store, c, reg, ctl = mk(clock)
    lin, lout, _ = viewer("d4", LINUX)
    xt, xout, _ = viewer("d1", XTERM)
    reg.add(lin), reg.add(xt)
    assert lout[0] == b"A" and xout[0] == b"A"
    reg.render_pass()
    n_l, n_x = len(lout), len(xout)
    ctl.set_theme("d4", "amber")
    ctl.set_theme("d1", "mine")
    reg.render_pass()
    pal_l, pal_x = lout[n_l], xout[n_x]
    assert pal_l.startswith(b"\x1b]P0000000") and len(pal_l) == 16 * 10  # ESC ] P n rrggbb, 16 entries
    assert pal_x.startswith(b"\x1b]4;0;rgb:00/00/00\x1b\\") and pal_x.count(b"\x1b]4;") == 16
    assert len(lout) > n_l + 1 and len(xout) > n_x + 1  # a full repaint follows
    ctl.set_theme("d1", None)  # back to the default palette: an xterm is told to reset its own colours
    reg.render_pass()
    assert b"\x1b]104\x1b\\" in b"".join(xout[n_x + 1:])
    reg.render_pass()
    n = len(xout)
    reg.render_pass()
    assert len(xout) == n  # idle again: nothing more is sent


def test_theme_precedence_override_display_dashboard_default(clock):
    store, c, reg, ctl = mk(clock)
    assert reg.theme_for("d2").id == "amber"  # the dashboard's
    assert reg.theme_for("d1").id == "dark16"
    ctl.set_theme("d2", "light16")
    assert reg.theme_for("d2").id == "light16"  # a command beats it
    ctl.set_theme("d2", None)
    assert reg.theme_for("d2").id == "amber"


def test_role_mapping_recolours_the_grid_sent_to_the_differ(clock):
    seen = []

    def render(store, page, cols, rows, profile, phase, info):
        g = Grid(cols, rows)
        g.set(0, 0, "X", 9, 0, False)  # crit (bright red)
        g.set(1, 0, "Y", 7, 0, False)
        return g

    store, c, reg, ctl = mk(clock, render=render)
    reg.render = None
    reg._diff = lambda prev, new, profile: seen.append(new) or b"x"
    ctl.set_theme("d1", "mine")  # roles: crit -> palette entry 3
    v, *_ = viewer("d1")
    reg.add(v)
    reg.render_pass()
    g = seen[-1]
    assert g.fg[0] == 3 and g.fg[1] == 7  # crit slots follow the role; the others stay


def test_line_style_ascii_changes_the_glyphs_the_renderer_gets(clock):
    got = []

    def render(store, page, cols, rows, profile, phase, info):
        got.append(profile.glyphs.single.h)
        return Grid(cols, rows)

    c = cfg(themes={"plain": {"palette": ["000000"] * 16, "lines": "ascii"}})
    store, c, reg, ctl = mk(clock, c, render)
    ctl.set_theme("d1", "plain")
    v, *_ = viewer("d1", LINUX)
    reg.add(v)
    reg.render_pass()
    assert got[-1] == "-"


# ---- fonts (17.4) ---------------------------------------------------------------------------------------------


def test_font_is_requested_once_per_setting_and_only_when_the_device_has_it(clock):
    c = cfg(displays={"d1": {"dashboard": "main", "font": "Uni2-Terminus24x12"}, "d2": {"font": "Missing"},
                      "d3": {}, "d4": {}, "old": {}})
    store, c, reg, ctl = mk(clock, c)
    v, _, ctl_out = viewer("d1", LINUX, font="Uni2-Terminus16", fonts=("Uni2-Terminus16", "Uni2-Terminus24x12"),
                           caps=("blank", "font"))
    reg.add(v)
    assert [m for m in ctl_out if "font" in m] == [{"font": {"file": "Uni2-Terminus24x12"}}]
    reg.render_pass()
    reg.render_pass()
    assert len([m for m in ctl_out if "font" in m]) == 1  # not again, even though no status came yet
    reg.set_status(v, {"font": "Uni2-Terminus24x12", "cols": 160, "rows": 45})
    assert v.font == "Uni2-Terminus24x12"
    reg.resize(v, 160, 45)
    reg.render_pass()
    assert (v.cols, v.rows) == (160, 45) and v.last_grid.cols == 160
    v2, _, c2 = viewer("d2", LINUX, font="Uni2-Terminus16", fonts=("Uni2-Terminus16",), caps=("font",))
    reg.add(v2)
    assert not [m for m in c2 if "font" in m]  # not listed by the device: never asked for
    v3, _, c3 = viewer("d1", LINUX, font="Uni2-Terminus16", fonts=("Uni2-Terminus24x12",), caps=())
    reg.add(v3)
    assert not [m for m in c3 if "font" in m]  # no font capability (terminal window, SSH viewer)


def test_changing_the_font_setting_asks_again(clock):
    c = cfg(displays={"d1": {"font": "Uni2-Terminus16"}, "d2": {}, "d3": {}, "d4": {}, "old": {}})
    store, c, reg, ctl = mk(clock, c)
    v, _, out = viewer("d1", LINUX, font="Uni2-Terminus24x12", fonts=("Uni2-Terminus16", "Uni2-Terminus32x16"),
                       caps=("font",))
    reg.add(v)
    assert out[-1] == {"font": {"file": "Uni2-Terminus16"}}
    c2 = cfg(displays={"d1": {"font": "Uni2-Terminus32x16"}, "d2": {}, "d3": {}, "d4": {}, "old": {}})
    reg.reconfigure(c2)
    assert out[-1] == {"font": {"file": "Uni2-Terminus32x16"}}


def test_no_paint_while_the_client_loads_a_font_then_one_full_repaint_at_the_new_size(clock):
    """17.4: after a font request the server waits (up to 2 s) for the status frame with the new size, so nothing
    laid out for the old grid reaches the resized console."""
    c = cfg(displays={"d1": {"font": "Uni2-Terminus16"}, "d2": {}, "d3": {}, "d4": {}, "old": {}})
    store, c, reg, ctl = mk(clock, c)
    v, out, ctl_out = viewer("d1", LINUX, font="Uni2-Terminus16", fonts=("Uni2-Terminus16", "Uni2-Terminus32x16"),
                             caps=("font",))
    reg.add(v)
    reg.render_pass()
    assert out[-1].endswith(b"|100x40]")
    reg.reconfigure(cfg(displays={"d1": {"font": "Uni2-Terminus32x16"}, "d2": {}, "d3": {}, "d4": {}, "old": {}}))
    assert ctl_out[-1] == {"font": {"file": "Uni2-Terminus32x16"}}
    n = len(out)
    clock.advance(1.0)
    reg.render_pass()
    assert len(out) == n  # waiting for the client
    reg.set_status(v, {"font": "Uni2-Terminus32x16", "cols": 50, "rows": 20})
    reg.resize(v, 50, 20)
    reg.render_pass()
    assert out[-1].endswith(b"|50x20]") and len(out) == n + 1
    # a client that never answers: painting resumes after the wait, at the size it has
    reg.reconfigure(cfg(displays={"d1": {"font": "Uni2-Terminus16"}, "d2": {}, "d3": {}, "d4": {}, "old": {}}))
    n = len(out)
    clock.advance(1.0)
    reg.render_pass()
    assert len(out) == n
    clock.advance(1.5)
    reg.render_pass()
    assert len(out) == n + 1


def test_a_font_trial_shows_the_font_then_goes_back(clock):
    """The web interface's "Try it": the font for a few seconds, then the configured one (or the one before)."""
    c = cfg(displays={"d1": {"font": "Uni2-Terminus16"}, "d2": {}, "d3": {}, "d4": {}, "old": {}})
    store, c, reg, ctl = mk(clock, c)
    fonts = ("Uni2-Terminus16", "Uni2-Terminus32x16", "Lat15-Fixed16")
    v, _, out = viewer("d1", LINUX, font="Uni2-Terminus16", fonts=fonts, caps=("font",))
    reg.add(v)
    reg.try_font("d1", "Uni2-Terminus32x16", 10)
    assert out[-1] == {"font": {"file": "Uni2-Terminus32x16"}}
    reg.set_status(v, {"font": "Uni2-Terminus32x16", "cols": 120, "rows": 33})
    clock.advance(5); reg.render_pass()
    assert out[-1] == {"font": {"file": "Uni2-Terminus32x16"}}  # still trying
    clock.advance(6); reg.render_pass()
    assert out[-1] == {"font": {"file": "Uni2-Terminus16"}}  # back to the configured font
    # no font configured: back to the one the device ran before the trial
    v2, _, out2 = viewer("d2", LINUX, font="Lat15-Fixed16", fonts=fonts, caps=("font",))
    reg.add(v2)
    reg.try_font("d2", "Uni2-Terminus16", 3)
    reg.set_status(v2, {"font": "Uni2-Terminus16"})
    clock.advance(4); reg.render_pass()
    assert out2[-1] == {"font": {"file": "Lat15-Fixed16"}}
    import pytest as _pytest
    with _pytest.raises(ValueError):
        reg.try_font("d2", "NotThere", 5)
    with _pytest.raises(ValueError):
        reg.try_font("d3", "Uni2-Terminus16", 5)  # not connected


def test_health_sizes_are_exported_as_bytes_and_a_ratio(clock):
    store, c, reg, ctl = mk(clock, cfg(displays={"d1": {"dashboard": "main"}}))
    v, *_ = viewer("d1", LINUX)
    reg.add(v)
    reg.set_status(v, {"health": {"mem_used_mb": 100, "mem_total_mb": 400, "disk_used_mb": 1, "disk_total_mb": 4}})
    text = reg.metrics.exposition()
    assert 'ttywall_display_memory_used_bytes{display="d1"} 104857600' in text
    assert 'ttywall_display_disk_used_ratio{display="d1"} 0.25' in text
    reg.set_status(v, {})
    assert "ttywall_display_memory_used_bytes{" not in reg.metrics.exposition()


def test_status_borders_switch_the_profile(clock):
    """A client that patched the border glyphs in gets them; one that says nothing (an older one) does not (#543)."""
    _, _, reg, _ = mk(clock)
    v, _, _ = viewer(profile=LINUX_BLOCKS)
    reg.add(v)
    reg.set_status(v, {"glyphs": "blocks", "borders": ["heavy", "dashed"]})
    assert v.base_profile.name == "linux-blocks+heavy+dashed" and v.profile.glyphs.heavy is not None
    reg.set_status(v, {"glyphs": "blocks"})
    assert v.base_profile.name == "linux-blocks" and v.profile.glyphs.heavy is None
