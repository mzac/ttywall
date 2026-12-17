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
    c, g = canvas(20, 4)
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


def test_big_number_glyph_profiles():
    from ttywall.render.bignum import big_number, big_size, fit_scale
    from ttywall.render.term import ASCII_GLYPHS, LINUX_BLOCKS
    c, g = canvas(20, 6, LINUX_BLOCKS)
    big_number(c, 0, 0, "10", 15, 1)
    used = set("".join(g.text_lines()))
    assert used <= {" ", "█", "▀", "▄"} and used & {"▀", "▄"}
    for prof in (LINUX, XTERM.with_glyphs(ASCII_GLYPHS)):
        c, g = canvas(20, 6, prof)
        big_number(c, 0, 0, "10:5", 15, 1)
        used = set("".join(g.text_lines())) - {" ", "\n"}
        assert used <= {"█"} or used <= {"#"}  # stock console: only the full block (no half blocks)
    assert big_size("00:00", LINUX_BLOCKS.glyphs, 2) == (34, 5)
    assert big_size("00:00", LINUX.glyphs, 2) == (68, 10)
    assert fit_scale("00:00", 40, 8, LINUX.glyphs) == 1
    assert fit_scale("00:00", 10, 8, LINUX.glyphs) == 0


def test_clock_big_digits_sizes():
    from ttywall.render.term import LINUX_BLOCKS
    v = view(facts=clock_facts(0.0))
    for w, h, prof in ((40, 8, LINUX_BLOCKS), (80, 24, LINUX), (240, 67, LINUX_BLOCKS)):
        c, g = canvas(w, h, prof)
        ClockPlugin.widgets["clock"]({}).render(v, c, prof)
        t = "\n".join(g.text_lines())
        assert "█" in t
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
    """The stock console font has no half blocks: at every size the linux profile draws only full blocks."""
    from ttywall.render.term import LINUX_BLOCKS
    v = view(facts=clock_facts(1_800_000_000.0))
    for w, h in ((40, 8), (80, 24), (160, 45), (240, 67)):
        for prof in (LINUX, LINUX_BLOCKS, XTERM):
            for opts in ({}, {"seconds": True}, {"size": "small"}, {"size": "large", "date": False}):
                c, g = canvas(w, h, prof)
                ClockPlugin.widgets["clock"](opts).render(v, c, prof)
                t = "\n".join(g.text_lines())
                if w >= 80 or prof.glyphs.half_blocks:  # 40x8 stock console: HH:MM:SS falls back to text
                    assert "█" in t, (w, h, prof.name, opts)
                if not prof.glyphs.half_blocks:
                    assert not set(t) & {"▀", "▄", "▌", "▐", "▓"}, (w, h, prof.name, opts)


def test_clock_auto_seconds():
    from ttywall.render.term import LINUX_BLOCKS
    v = view(facts=clock_facts(1_800_000_000.0))  # 08:00:00 UTC
    # 40x8 stock console: HH:MM:SS does not fit as big digits, HH:MM does -> auto drops the (default) seconds
    c, g = canvas(40, 8, LINUX)
    ClockPlugin.widgets["clock"]({}).render(v, c, LINUX)
    t = "\n".join(g.text_lines())
    assert "█" in t and "08:00" not in t
    # an explicit seconds: true is kept: plain text there
    c, g = canvas(40, 8, LINUX)
    ClockPlugin.widgets["clock"]({"seconds": True}).render(v, c, LINUX)
    assert "08:00:00" in "\n".join(g.text_lines())
    # explicit seconds on linux-blocks: six digits drawn (big digits wide enough for HH:MM:SS)
    c, g = canvas(40, 8, LINUX_BLOCKS)
    ClockPlugin.widgets["clock"]({"seconds": True}).render(v, c, LINUX_BLOCKS)
    widest = max(len(ln.rstrip()) - (len(ln) - len(ln.lstrip())) for ln in g.text_lines() if "█" in ln or "▀" in ln)
    assert widest == 27  # 6 digits x 3 + 2 colons + 7 gaps, scale 1


def test_big_number_untrusted_text_is_blank():
    from ttywall.render.bignum import big_number
    c, g = canvas(30, 5)
    big_number(c, 0, 0, "\x1b[2J9", 15, 1)
    t = "\n".join(g.text_lines())
    assert "\x1b" not in t and "[" not in t and "█" in t
