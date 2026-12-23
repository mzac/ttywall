"""Interface rates sampled by the snmp and mikrotik sources themselves (#319): fake servers, synthetic counters."""

from __future__ import annotations

import asyncio
from dataclasses import replace

import pytest

from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.test_snmp import NOW, O, PW, Clock, agents, mk  # noqa: F401 (agents is a fixture)
from ttywall.core.state import MAX_SERIES, SourceState, SourceStatus, SourceView
from ttywall.plugins import _rates as R
from ttywall.plugins import _snmp as S
from ttywall.plugins.base import validate_options
from ttywall.plugins.mikrotik import MikrotikPlugin
from ttywall.plugins.snmp import SnmpPlugin
from ttywall.render.cells import Canvas, Grid
from ttywall.render.gfx import graphpic as G
from ttywall.render.graphwidget import GraphWidget
from ttywall.render.term import XTERM

HC_IN, HC_OUT = O("1.3.6.1.2.1.31.1.1.1.6"), O("1.3.6.1.2.1.31.1.1.1.10")
T = NOW - NOW % 60


def points(snap, name):
    return dict(next(s for s in snap.series if s.name == name).points)


def test_buckets_average_peak_and_gaps():
    g = R.RateGraphs(["wan=ether1"], 60)
    g.add("wan", "rx", T, 0, 100)
    g.add("wan", "rx", T + 30, 3_750_000, 100)          # 1 Mbit/s
    g.add("wan", "rx", T + 60, 15_000_000, 100)         # 3 Mbit/s
    rx, rx_max = g.series()
    assert rx.name == "wan.rx" and rx.unit == "bit/s" and rx.points == ((T, 2_000_000.0),)
    assert rx_max.name == "wan.rx_max" and rx_max.points == ((T, 3_000_000.0),)
    g.add("wan", "rx", T + 120, 10, 100)                # counter went down: reset or wrap
    g.add("wan", "rx", T + 420, 7_500_010, 100)         # longer than max_dt: missed
    g.add("wan", "rx", T + 480, 15_000_010, 100)
    assert [t for t, _v in g.series()[0].points] == [T, T + 420]
    g.reset()                                           # a failed poll
    g.add("wan", "rx", T + 540, 99_000_000, 100)
    assert len(g.series()[0].points) == 2
    g.add("wan", "rx", T + 600, None, 100)              # the counter is not there
    g.add("wan", "rx", T + 660, 100_000_000, 100)
    assert len(g.series()[0].points) == 2


def test_an_interval_across_buckets_leaves_no_hole_and_is_bounded():
    g = R.RateGraphs(["wan=x"], 60)
    g.add("wan", "rx", T + 5, 0, 1000)
    for i in range(1, 4):
        g.add("wan", "rx", T + 5 + 61.5 * i, 1000 * i, 1000)     # polls slightly slower than the buckets
    assert [t - T for t, _ in g.series()[0].points] == [0, 60, 120, 180]
    for i in range(4, R.MAX_BUCKETS + 50):
        g.add("wan", "rx", T + 5 + 61.5 * i, 1000 * i, 1000)
    assert len(g.series()[0].points) == R.MAX_BUCKETS
    assert R.MAX_GRAPHS * 4 <= MAX_SERIES


def test_32_bit_counter_a_fast_link_could_wrap_twice_gives_no_rate():
    g = R.RateGraphs(["wan=x"])
    g.add("wan", "rx", T, 0, 500, wrap_bits=32, speed_bps=1e9)
    g.add("wan", "rx", T + 60, 1000, 500, wrap_bits=32, speed_bps=1e9)       # 1 Gbit/s wraps in 34 s
    assert g.series() == ()
    g.add("wan", "rx", T + 90, 2000, 500, wrap_bits=32, speed_bps=1e8)
    assert g.series()


def test_a_single_wrap_is_corrected_only_when_the_link_could_have_done_it():
    g = R.RateGraphs(["wan=x"])
    g.add("wan", "rx", T, 2 ** 32 - 3_750_000, 500, wrap_bits=32, speed_bps=1e8)
    g.add("wan", "rx", T + 60, 3_750_000, 500, wrap_bits=32, speed_bps=1e8)
    assert g.series()[0].points == ((T, 1_000_000.0),)
    for old, speed in ((1000, 1e8), (3 * 2 ** 30, 1e8), (2 ** 32 - 3_750_000, None)):    # a reset, or speed unknown
        g = R.RateGraphs(["wan=x"])
        g.add("wan", "rx", T, old, 500, wrap_bits=32, speed_bps=speed)
        g.add("wan", "rx", T + 60, 0, 500, wrap_bits=32, speed_bps=speed)
        assert g.series() == ()


def test_another_interface_behind_the_pattern_is_no_traffic():
    g = R.RateGraphs(["wan=ether*"])
    g.add("wan", "rx", T, 1000, 500, counter="ether1")
    g.add("wan", "rx", T + 60, 900_000_000_000, 500, counter="ether2")
    assert g.series() == ()
    g.add("wan", "rx", T + 120, 900_007_500_000, 500, counter="ether2")
    assert g.series()[0].points == ((T + 60, 1_000_000.0),)


def test_options():
    base = {"id": "s", "type": "snmp", "host": "sw1.example.net"}
    validate_options(SnmpPlugin, {**base, "graphs": ["wan=Gi1/0/1"], "graph_step": 300, "sample_interval": 10})
    validate_options(MikrotikPlugin, {"id": "m", "type": "mikrotik", "url": "https://192.0.2.1", "username": "u",
                                      "graphs": ["wan=ether1"], "sample_interval": 5})
    for bad in ({"sample_interval": 1}, {"graph_step": 5}, {"graphs": ["ether1"]}, {"graphs": ["a b=x"]},
                {"graphs": ["a=x", "a=y"]}, {"graphs": [f"a{i}=x" for i in range(9)]},
                {"graphs": ["wan=x"], "profiles": ["ups"]}):
        with pytest.raises(Exception):
            validate_options(SnmpPlugin, {**base, **bad})


def _count(agent, octets_in, octets_out):
    agent.mib[HC_IN + (1,)] = S.Counter64(octets_in)
    agent.mib[HC_OUT + (1,)] = S.Counter64(octets_out)


async def test_snmp_series_between_polls(agents):  # noqa: F811
    a = await agents()
    clock = Clock()
    clock.t = T
    h = mk(a, clock, graphs=["wan=uplink*", "none=Te9/*"])
    assert (await h.plugin.poll(h.ctx)).series == ()
    clock.t += 60
    _count(a, 7_500_000, 750_000)
    snap = await h.plugin.poll(h.ctx)
    assert [s.name for s in snap.series] == ["wan.rx", "wan.rx_max", "wan.tx", "wan.tx_max"]
    assert points(snap, "wan.rx") == {T: 1_000_000} and points(snap, "wan.tx") == {T: 100_000}
    clock.t += 60
    a.mib[O("1.3.6.1.2.1.1.3.0")] = S.TimeTicks(100)                  # the switch restarted
    _count(a, 99_000_000, 99_000_000)
    snap = await h.plugin.poll(h.ctx)
    assert list(points(snap, "wan.rx")) == [T]
    clock.t += 5
    _count(a, 99_625_000, 99_000_000)
    part = await h.plugin._sample(h.ctx)
    assert part.partial and part.items == () and points(part, "wan.rx")[T + 120] == 1_000_000
    view = replace(view_of(part, now=clock.t), series={x.name: x for x in part.series})
    grid = Grid(80, 24)
    w = GraphWidget()
    assert w.has_data(view)
    w.render(view, Canvas(grid, 0, 0, 80, 24, XTERM.glyphs), XTERM)
    assert w.data(view).step == 120                                   # two points around the gap
    await h.sessions.close()


async def test_snmp_fast_sampling_and_lost_sample(agents, monkeypatch):  # noqa: F811
    a = await agents()
    clock = Clock()
    clock.t = T
    h = mk(a, clock, graphs=["wan=Gi1/0/1"], sample_interval=5)
    h.ctx.interval = 60.0
    real_sleep, slept = asyncio.sleep, []

    async def sleep(seconds, *args):
        if seconds >= 1:
            slept.append(seconds)
            clock.t += seconds
            _count(a, int((clock.t - T) * 125_000), 0)                # 1 Mbit/s
            a.drop = len(slept) == 3                                  # one sample gets no answer
            seconds = 0
        await real_sleep(seconds, *args)

    monkeypatch.setattr(R.asyncio, "sleep", sleep)
    h.start()
    await h.until(lambda: len(h.snaps) > 14)
    await h.stop()
    assert slept[:12] == [5.0] * 12
    assert not h.snaps[0].partial and h.snaps[1].partial
    rx = points(h.snaps[-1], "wan.rx")
    assert set(rx.values()) == {1_000_000}


ROUTER = [{"name": "ether1", "running": "true", "rx-byte": "0", "tx-byte": "0"}]


def test_mikrotik_series():
    clock = Clock()
    clock.t = T
    p = MikrotikPlugin(now=clock)
    h = Harness(p, {"url": "https://192.0.2.1", "username": "u", "graphs": ["wan=ether1"]}, {"password": "x"}, interval=30.0)
    assert p._graph_feed(h.ctx, T, ROUTER) == ()
    series = p._graph_feed(h.ctx, T + 30, [{**ROUTER[0], "rx-byte": "3750000", "tx-byte": "375000"}])
    assert [(s.name, s.points) for s in series if not s.name.endswith("max")] == [
        ("wan.rx", ((T, 1_000_000.0),)), ("wan.tx", ((T, 100_000.0),))]
    off = [{**ROUTER[0], "disabled": "true"}, {"name": "ether2", "rx-byte": "900000000000", "tx-byte": "0"}]
    p2 = MikrotikPlugin(now=clock)
    h2 = Harness(p2, {"url": "https://192.0.2.1", "username": "u", "graphs": ["wan=ether*"]}, {"password": "x"}, interval=30.0)
    p2._graph_feed(h2.ctx, T, ROUTER)
    assert p2._graph_feed(h2.ctx, T + 30, off) == ()                  # ether1 switched off: the next match takes over


def test_nothing_is_drawn_across_a_gap():
    pts = [(0, 1.0), (60, 1.0), (120, 1.0), (600, 1.0), (660, 1.0), (1200, 1.0)]
    assert [len(p) for p in G.segments(pts)] == [3, 2, 1]
    d = G.GraphData(down=tuple((t, 1e6) for t, _ in pts), step=60)
    img = G.draw(1920, 1080, d)
    cyan = lambda x: any(img.getpixel((x, y))[2] > 180 for y in range(400, 800))
    px0, px1 = 48 + 110, 1920 - 48 - 30
    at = lambda t: round(px0 + t / 1200 * (px1 - px0))
    assert cyan(at(60)) and cyan(at(630)) and not cyan(at(360)) and not cyan(at(930))


@pytest.mark.parametrize("plugin", [SnmpPlugin, MikrotikPlugin], ids=["snmp", "mikrotik"])
def test_graph_widget_golden_with_a_gap(plugin):
    g = R.RateGraphs(["wan=ether1"], 60)
    totals = {"rx": 0, "tx": 0}
    for i in range(121):
        for direction, scale in (("rx", 750_000), ("tx", 150_000)):
            totals[direction] += scale * (20 + i % 17)
            if not 60 <= i < 80:                                  # twenty minutes without an answer
                g.add("wan", direction, T - 7200 + 60 * i, totals[direction], 90)
    series = {s.name: s for s in g.series()}
    view = SourceView("t1", (), {}, SourceStatus(state=SourceState.FRESH, last_ok=NOW), NOW, "UTC", series)
    widget = plugin.widgets["graph"]({"hours": 2, "strip": False})
    grid = Grid(160, 45)
    widget.render(view, Canvas(grid, 0, 0, 160, 45, XTERM.glyphs), XTERM)
    text = "\n".join(grid.text_lines())
    assert "not measured" in text and "0.0%" not in text              # no latency series: no invented zeros
    check_golden(f"{plugin.name}_graph", widget, view)
