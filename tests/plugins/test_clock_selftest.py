from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import jsonschema
import pytest

from ttywall.plugins.base import validate_options
from ttywall.core.severity import Severity
from ttywall.core.state import Snapshot, SourceState, SourceStatus, SourceView
from ttywall.plugins.base import AuthError, Context, load_registry
from ttywall.plugins.clock import ClockPlugin, clock_facts
from ttywall.plugins.selftest import (
    DEMO_SCENARIO,
    SelfTestFailure,
    SelfTestPlugin,
    scenario_at,
)
from ttywall.render.cells import Canvas, Grid
from ttywall.render.term import LINUX, XTERM


def ctx_for(config, interval=0.0):
    got: list[Snapshot] = []
    return Context("t", config, publish=got.append, set_status=lambda s, e: None, interval=interval), got


def canvas(w, h, prof=LINUX):
    g = Grid(w, h)
    return Canvas(g, 0, 0, w, h, prof.glyphs), g


def view(items=(), facts=None, state=SourceState.FRESH):
    return SourceView("t", tuple(items), facts or {}, SourceStatus(state=state, last_ok=100.0), 110.0)


# ---- registry / schema ---------------------------------------------------------


def test_registry_finds_both():
    reg = load_registry()
    assert {"clock", "selftest"} <= set(reg.names())


def test_schemas_accept_minimal_entries():
    validate_options(ClockPlugin, {"id": "c", "type": "clock", "interval": "1s"})
    validate_options(SelfTestPlugin, {"id": "s", "type": "selftest"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(SelfTestPlugin, {"id": "s", "type": "selftest", "bogus": 1})


def test_demo_scenario_validates():
    validate_options(SelfTestPlugin, {"id": "s", "type": "selftest", **DEMO_SCENARIO})


# ---- clock ---------------------------------------------------------------------


def test_clock_facts_timezone():
    now = datetime(2026, 1, 15, 23, 30, 5, tzinfo=timezone.utc).timestamp()
    f = clock_facts(now, "Europe/Berlin")
    assert f["time"] == "00:30:05"
    assert f["date"] == "2026-01-16"
    assert f["weekday"] == "Friday"
    assert f["tz_abbr"] == "CET"
    assert clock_facts(now)["time"] == "23:30:05"


async def test_clock_poll_and_bad_timezone():
    p = ClockPlugin(now=lambda: 0.0)
    ctx, _ = ctx_for({"timezone": "America/New_York"})
    snap = await p.poll(ctx)
    assert snap.facts["time"] == "19:00:00" and snap.facts["date"] == "1969-12-31"
    ctx2, _ = ctx_for({"timezone": "Not/AZone"})
    with pytest.raises(ValueError):
        await p.poll(ctx2)


def test_clock_widget_renders_and_small_canvas():
    w = ClockPlugin.widgets["clock"]({})
    v = view(facts=clock_facts(0.0))
    c, g = canvas(20, 2)  # too short for big digits (3 rows at the smallest): plain text
    w.render(v, c, LINUX)
    lines = g.text_lines()
    assert "00:00:00" in lines[0] or "00:00:00" in lines[1]
    assert any("Thursday 1970-01-01" in ln for ln in lines)
    c1, g1 = canvas(3, 1)
    w.render(v, c1, XTERM)  # must not raise
    c2, g2 = canvas(10, 2)
    ClockPlugin.widgets["clock"]({"seconds": False}).render(v, c2, LINUX)
    assert "00:00:00" not in "".join(g2.text_lines()) and "00:00" in "".join(g2.text_lines())
    c3, _ = canvas(10, 2)
    w.render(view(), c3, LINUX)  # no facts yet


def _at(h, m, s=0):
    return datetime(2026, 1, 15, h, m, s, tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize("h, m, t12, ap", [(0, 7, "12:07:09", "AM"), (12, 7, "12:07:09", "PM"), (23, 59, "11:59:09", "PM"),
                                           (9, 5, "9:05:09", "AM")])
def test_clock_facts_12h(h, m, t12, ap):
    f = clock_facts(_at(h, m, 9), "UTC", "12h")
    assert f["time_12"] == f"{t12} {ap}" and f["ampm"] == ap
    assert f["time"] == f"{t12} {ap}" and f["time_hm"] == f"{t12[:-3]} {ap}"
    assert f["time_24"] == f"{h:02d}:{m:02d}:09"
    f24 = clock_facts(_at(h, m, 9))  # the default stays as it was; the other facts are always there
    assert f24["time"] == f"{h:02d}:{m:02d}:09" and f24["time_12"] == f"{t12} {ap}" and f24["ampm"] == ap


async def test_clock_poll_hour_format():
    p = ClockPlugin(now=lambda: _at(21, 5, 12))
    ctx, _ = ctx_for({"hour_format": "12h"})
    assert (await p.poll(ctx)).facts["time"] == "9:05:12 PM"
    validate_options(ClockPlugin, {"id": "c", "type": "clock", "hour_format": "12h"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(ClockPlugin, {"id": "c", "type": "clock", "hour_format": "13h"})


def test_clock_widget_12h_text_and_override():
    v12 = view(facts=clock_facts(_at(21, 5, 12), "UTC", "12h"))
    c, g = canvas(20, 2)
    ClockPlugin.widgets["clock"]({}).render(v12, c, LINUX)
    assert "9:05:12 PM" in "".join(g.text_lines())
    c, g = canvas(20, 2)  # the box overrides the source
    ClockPlugin.widgets["clock"]({"hour_format": "24h"}).render(v12, c, LINUX)
    assert "21:05:12" in "".join(g.text_lines()) and "PM" not in "".join(g.text_lines())
    v24 = view(facts=clock_facts(_at(21, 5, 12)))
    c, g = canvas(20, 2)
    ClockPlugin.widgets["clock"]({"hour_format": "12h"}).render(v24, c, LINUX)
    assert "9:05:12 PM" in "".join(g.text_lines())


@pytest.mark.parametrize("w, h", [(40, 8), (30, 7), (14, 5)])
@pytest.mark.parametrize("prof", [LINUX, XTERM])
def test_clock_widget_12h_marker_fits(w, h, prof):
    v = view(facts=clock_facts(_at(21, 5, 12), "UTC", "12h"))
    c, g = canvas(w, h, prof)
    ClockPlugin.widgets["clock"]({"seconds": False}).render(v, c, prof)
    assert "PM" in "".join(g.text_lines()) or "PM" in "\n".join(g.text_lines())


def test_clock_widget_12h_golden():
    from tests.plugins.harness import check_golden
    for h, m in ((9, 59), (10, 0)):
        v = view(facts=clock_facts(_at(h, m, 7), "UTC", "12h"))
        check_golden(f"clock_12h_{h:02d}{m:02d}_secs", ClockPlugin.widgets["clock"]({}), v)
        check_golden(f"clock_12h_{h:02d}{m:02d}", ClockPlugin.widgets["clock"]({"seconds": False}), v)


# ---- selftest scenario ---------------------------------------------------------

SCN = {
    "items": [{"key": "base", "title": "Base", "severity": "ok"}],
    "events": [{"at": 10, "until": "30s", "key": "disk", "title": "Disk", "severity": "crit", "detail": "full"}],
    "flaps": [{"key": "fl", "severity": "warn", "period": 10}],
    "stale": [{"at": 100, "for": 20}],
    "fail": [{"at": 200, "for": 10}, {"at": 300, "for": 10, "auth": True}],
    "loop": 400,
}


def sev(out, key):
    return {i.key: i.severity for i in out.snapshot.items}[key]


def test_event_window():
    assert "disk" not in {i.key for i in scenario_at(SCN, 9.9).snapshot.items}
    out = scenario_at(SCN, 10)
    assert sev(out, "disk") is Severity.CRIT
    assert [i for i in out.snapshot.items if i.key == "disk"][0].detail == "full"
    assert "disk" not in {i.key for i in scenario_at(SCN, 30).snapshot.items}


def test_flap_alternates():
    assert sev(scenario_at(SCN, 1), "fl") is Severity.WARN
    assert sev(scenario_at(SCN, 6), "fl") is Severity.OK
    assert sev(scenario_at(SCN, 11), "fl") is Severity.WARN


def test_stale_and_fail_windows():
    assert scenario_at(SCN, 110).snapshot is None and scenario_at(SCN, 110).fail is None
    assert scenario_at(SCN, 205).fail == "error"
    assert scenario_at(SCN, 305).fail == "auth"
    assert scenario_at(SCN, 120).snapshot is not None


def test_loop_wraps():
    assert scenario_at(SCN, 400 + 11).snapshot is not None
    assert sev(scenario_at(SCN, 400 + 11), "disk") is Severity.CRIT


def test_facts_counts():
    f = scenario_at(SCN, 12).snapshot.facts
    assert f["problems"] == 2 and f["items"] == 3


async def test_plugin_poll_follows_clock_and_raises():
    t = [1000.0]
    p = SelfTestPlugin(now=lambda: t[0])
    ctx, _ = ctx_for(SCN)
    s0 = await p.poll(ctx)
    assert "disk" not in {i.key for i in s0.items}
    t[0] += 11
    assert "disk" in {i.key for i in (await p.poll(ctx)).items}
    t[0] = 1000 + 205
    with pytest.raises(SelfTestFailure):
        await p.poll(ctx)
    t[0] = 1000 + 305
    with pytest.raises(AuthError):
        await p.poll(ctx)


async def test_collect_skips_publish_in_stale_window():
    t = [0.0]
    p = SelfTestPlugin(now=lambda: t[0])
    ctx, got = ctx_for({"stale": [{"at": 1, "for": 5}], "items": [{"key": "a"}]}, interval=0.001)
    task = asyncio.create_task(p.run(ctx))
    await asyncio.sleep(0.02)
    n = len(got)
    assert n >= 1
    t[0] = 2.0
    await asyncio.sleep(0.02)
    assert len(got) == n  # nothing published while stale
    t[0] = 7.0
    await asyncio.sleep(0.02)
    task.cancel()
    assert len(got) > n


async def test_default_demo_scenario_used():
    p = SelfTestPlugin(now=lambda: 0.0)
    ctx, _ = ctx_for({})
    snap = await p.poll(ctx)
    assert {"demo/ok", "demo/flap"} <= {i.key for i in snap.items}


# ---- selftest widgets ----------------------------------------------------------


def test_widgets_render():
    snap = scenario_at(SCN, 12).snapshot
    v = view(snap.items, snap.facts)
    c, g = canvas(40, 8)
    SelfTestPlugin.widgets["summary"]({}).render(v, c, LINUX)
    t = "\n".join(g.text_lines())
    assert "CRIT" in t and "crit 1" in t and "warn 1" in t
    c, g = canvas(40, 8)
    SelfTestPlugin.widgets["items"]({}).render(v, c, LINUX)
    lines = g.text_lines()
    assert "Disk" in lines[0] and "full" in lines[0]  # worst first
    c, g = canvas(40, 8)
    SelfTestPlugin.widgets["items"]({"all": True}).render(v, c, XTERM)
    assert "Base" in "\n".join(g.text_lines())


def test_widgets_tiny_and_empty():
    for name in ("summary", "items"):
        for w, h in ((40, 8), (5, 1), (0, 0), (1, 1)):
            c, _ = canvas(w, h)
            SelfTestPlugin.widgets[name]({}).render(view(), c, LINUX)
            snap = scenario_at(SCN, 12).snapshot
            SelfTestPlugin.widgets[name]({"max": 1}).render(view(snap.items), c, LINUX)


# ---- big digits ----------------------------------------------------------------


LINES = set("─│┌┐└┘├┤┬┴┼")
DOUBLES = set("═║╔╗╚╝╠╣╦╩╬")


def _used(g):
    return set("".join(g.text_lines())) - {" ", "\n"}


def test_big_number_styles_and_glyph_profiles():
    """thin = half-block segments (one pixel strokes), line/double = box drawing, solid = the chunky block font;
    auto = bold (thin shapes, strokes growing with the size) where the font has half blocks, else solid (filled full blocks), else line (ASCII). The stock
    console never gets a half block."""
    from ttywall.render.bignum import big_number, big_size, fit_scale
    from ttywall.render.term import ASCII_GLYPHS, LINUX_BLOCKS
    c, g = canvas(30, 6, LINUX_BLOCKS)
    big_number(c, 0, 0, "10", 15, 2)  # auto -> bold
    assert _used(g) <= {"█", "▀", "▄"} and _used(g) & {"▀", "▄"}
    c, g = canvas(40, 6, LINUX)
    big_number(c, 0, 0, "10:58", 15, 1)  # auto -> solid filled blocks on the stock font (it has the full block)
    assert _used(g) == {"█"}
    c, g = canvas(30, 6, LINUX)
    big_number(c, 0, 0, "10:58", 15, 1, style="line")
    assert _used(g) <= LINES | {"•", ":"} and "┌" in _used(g) | {"┌"}
    c, g = canvas(40, 9, LINUX)
    big_number(c, 0, 0, "08:30", 15, 3, style="double")
    assert _used(g) <= DOUBLES | {"•"} and "╔" in _used(g)
    c, g = canvas(40, 9, LINUX)
    big_number(c, 0, 0, "88", 15, 1, style="thin")  # no half blocks in the font: line instead
    assert not _used(g) & {"▀", "▄"}
    c, g = canvas(40, 9, XTERM.with_glyphs(ASCII_GLYPHS))
    big_number(c, 0, 0, "12:34", 15, 2)
    assert _used(g) <= set("+-|.o:")  # no full block in the ASCII set: lines
    c, g = canvas(40, 10, LINUX)
    big_number(c, 0, 0, "10", 15, 1, style="solid")
    assert _used(g) == {"█"}
    # sizes: a digit grows with the scale, the stroke does not
    assert big_size("00:00", LINUX_BLOCKS.glyphs, 1) == (17, 3)
    assert big_size("00:00", LINUX_BLOCKS.glyphs, 4) == (33, 6)  # 4 digits x 6 + colon + 4 gaps x 2
    assert big_size("00:00", LINUX.glyphs, 1) == (34, 5)  # solid on the stock font
    assert big_size("00:00", LINUX.glyphs, 1, "line") == (17, 3)
    assert big_size("00:00", LINUX.glyphs, 2, "solid") == (68, 10)
    assert fit_scale("00:00", 40, 8, LINUX.glyphs) >= 1 and fit_scale("00:00", 40, 8, LINUX.glyphs, style="line") >= 3
    assert fit_scale("00:00", 10, 8, LINUX.glyphs) == 0


def test_line_digits_do_not_fuse_at_the_smallest_size():
    """At 3 rows the top and middle bars sit on adjacent rows: they must stay separate lines (no ┬ ┼)."""
    from ttywall.render.bignum import big_number
    c, g = canvas(20, 3, LINUX)
    big_number(c, 0, 0, "8", 15, 1, style="line")
    assert g.text_lines()[:3] == ["┌─┐" + " " * 17, "├─┤" + " " * 17, "└─┘" + " " * 17]
    c, g = canvas(20, 3, LINUX)
    big_number(c, 0, 0, "9", 15, 1, style="line")
    assert [ln[:3] for ln in g.text_lines()] == ["┌─┐", "└─┤", "──┘"]


def test_clock_big_digits_sizes():
    from ttywall.render.term import LINUX_BLOCKS
    v = view(facts=clock_facts(0.0))
    for w, h, prof in ((40, 8, LINUX_BLOCKS), (80, 24, LINUX), (240, 67, LINUX_BLOCKS)):
        c, g = canvas(w, h, prof)
        ClockPlugin.widgets["clock"]({}).render(v, c, prof)
        assert _used(g) & ({"▀", "▄", "█"} | LINES), (w, h, prof.name)
    c, g = canvas(240, 67, LINUX_BLOCKS)
    ClockPlugin.widgets["clock"]({"size": "small", "date": False}).render(v, c, LINUX_BLOCKS)
    assert sum(1 for ln in g.text_lines() if ln.strip()) == 3 and "Thursday" not in "\n".join(g.text_lines())


def test_golden_clock_and_summary():
    from tests.plugins.harness import check_golden
    check_golden("clock_clock", ClockPlugin.widgets["clock"]({"seconds": False}), view(facts=clock_facts(1_800_000_000.0)))
    check_golden("clock_clock_seconds", ClockPlugin.widgets["clock"]({}), view(facts=clock_facts(1_800_000_000.0)))
    check_golden("clock_big", ClockPlugin.widgets["big"]({"seconds": True}), view(facts=clock_facts(1_800_000_000.0)))
    snap = scenario_at(SCN, 12).snapshot
    check_golden("selftest_summary", SelfTestPlugin.widgets["summary"]({}), view(snap.items, snap.facts))


def test_clock_glyphs_every_profile_and_size():
    """Every style at every size: the stock console font never gets a half block or shade."""
    from ttywall.render.term import LINUX_BLOCKS
    v = view(facts=clock_facts(1_800_000_000.0))
    for w, h in ((40, 8), (80, 24), (160, 45), (240, 67)):
        for prof in (LINUX, LINUX_BLOCKS, XTERM):
            for opts in ({}, {"seconds": True}, {"size": "small"}, {"size": "large", "date": False},
                         {"style": "line"}, {"style": "double"}, {"style": "solid"}, {"style": "thin"}):
                c, g = canvas(w, h, prof)
                ClockPlugin.widgets["clock"](opts).render(v, c, prof)
                t = "\n".join(g.text_lines())
                assert "08:00" not in t or w < 80 and "seconds" in opts, (w, h, prof.name, opts)  # big digits drawn
                if not prof.glyphs.half_blocks:
                    assert not set(t) & {"▀", "▄", "▌", "▐", "▓"}, (w, h, prof.name, opts)


def test_clock_auto_seconds():
    from ttywall.render.term import LINUX_BLOCKS
    v = view(facts=clock_facts(1_800_000_000.0))  # 08:00:00 UTC
    # 30x3 stock console: HH:MM:SS (27 wide at the smallest) fits but HH:MM is not twice as big -> seconds stay
    c, g = canvas(30, 3, LINUX)
    ClockPlugin.widgets["clock"]({}).render(v, c, LINUX)
    assert "08:00" not in "\n".join(g.text_lines()) and _used(g) & LINES
    # 20x3: only HH:MM fits as big digits -> auto drops the (default) seconds
    c, g = canvas(20, 3, LINUX)
    ClockPlugin.widgets["clock"]({}).render(v, c, LINUX)
    assert "08:00" not in "\n".join(g.text_lines()) and _used(g) & LINES
    # an explicit seconds: true is kept: plain text there
    c, g = canvas(20, 3, LINUX)
    ClockPlugin.widgets["clock"]({"seconds": True}).render(v, c, LINUX)
    assert "08:00:00" in "\n".join(g.text_lines())


def test_big_number_untrusted_text_is_blank():
    from ttywall.render.bignum import big_number
    c, g = canvas(30, 5)
    big_number(c, 0, 0, "\x1b[2J9", 15, 1)
    t = "\n".join(g.text_lines())
    assert "\x1b" not in t and "[" not in t and set(t) & {"█"}  # only the 9 is drawn


def test_big_digits_with_ones_stay_centred():
    """A 1 is a centred bar: "11:11" or "18:11:53" must not lean to the right (seven-segment 1s leave a hole)."""
    from ttywall.render.bignum import big_number, big_size, fit_scale
    from ttywall.render.term import LINUX_BLOCKS
    for prof in (LINUX, LINUX_BLOCKS):
        for t in ("11:11", "18:11:53", "21:10"):
            c, g = canvas(60, 12, prof)
            k = fit_scale(t, 60, 12, prof.glyphs)
            bw, _ = big_size(t, prof.glyphs, k)
            big_number(c, (60 - bw) // 2, 0, t, 15, k)
            cols = [i for i in range(60) if any(ln[i] != " " for ln in g.text_lines())]
            assert abs(cols[0] - (59 - cols[-1])) <= 3, (prof.name, t, cols[0], 59 - cols[-1])


@pytest.mark.parametrize("w, h", [(40, 8), (80, 24), (240, 67), (60, 12)])
@pytest.mark.parametrize("prof", [LINUX, XTERM])
@pytest.mark.parametrize("opts", [{}, {"seconds": False}, {"seconds": True}])
def test_clock_widget_12h_does_not_jump_at_ten(w, h, prof, opts):
    """9:59 -> 10:00: same digit size, the minutes and the AM marker stay in place (the hour is right-aligned)."""
    def frame(hh, mm):
        c, g = canvas(w, h, prof)
        ClockPlugin.widgets["clock"](opts).render(view(facts=clock_facts(_at(hh, mm, 7), "UTC", "12h")), c, prof)
        lines = g.text_lines()
        rows = [i for i, s in enumerate(lines) if s.strip()]
        am = next((i, s.index("AM")) for i, s in enumerate(lines) if "AM" in s)
        right = max(len(s.rstrip()) for s in lines if "AM" not in s and s.strip() and not s.strip()[0].isalpha())
        return am, right, (rows[0], rows[-1])
    assert frame(9, 59) == frame(10, 0)


def test_fit_best_falls_back_to_lines_when_solid_digits_do_not_fit():
    """Stock console font: filled digits (5 rows at least) when the box has room, else the 3-row line digits."""
    from ttywall.render.bignum import big_number, fit_best
    k, st = fit_best("12:34", 60, 8, LINUX.glyphs)
    assert st == "solid" and k >= 1
    k, st = fit_best("12:34", 30, 3, LINUX.glyphs)
    assert st == "line" and k >= 1
    c, g = canvas(30, 3)
    big_number(c, 0, 0, "12:34", 15, k, style=st)
    assert _used(g) & LINES


def test_big_digits_on_block_fonts_are_filled_not_outlines():
    """linux-blocks / xterm: at a big size the strokes are several cells wide (a "1" is a thick bar, not one
    stroke), while ``thin`` keeps one-pixel strokes."""
    from ttywall.render.bignum import big_number, fit_scale
    from ttywall.render.term import LINUX_BLOCKS
    for style, widest in (("auto", 3), ("thin", 1)):
        c, g = canvas(60, 12, LINUX_BLOCKS)
        k = fit_scale("1", 60, 12, LINUX_BLOCKS.glyphs, style=style)
        big_number(c, 0, 0, "1", 15, k, style=style)
        mid = g.text_lines()[5]
        assert mid.strip() == "█" * widest, (style, mid)
