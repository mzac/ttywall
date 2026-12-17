"""adsb widgets: list, stats (and the radar, below) rendered from the fake decoder's synthetic traffic."""

from __future__ import annotations

import pytest

from tests.plugins.fakes.adsb import NOW0, FakeAdsb, Plane
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import Item, Severity
from ttywall.plugins import _adsb as A
from ttywall.plugins.adsb import AdsbPlugin
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM, XTERM_ASCII


async def make_view(ticks: int = 6, mutate=None, **config):
    f = FakeAdsb()
    await f.start()
    t = [NOW0]
    h = Harness(AdsbPlugin(now=lambda: t[0]), {"url": f.url, "fr24feed_url": f.url, "trail_step": 4, **config}, {})
    try:
        if mutate:
            mutate(f)
        snap = await h.plugin.poll(h.ctx)
        for _ in range(ticks):
            f.advance(2)
            t[0] += 2
            snap = await h.plugin.poll(h.ctx)
        return snap, t[0]
    finally:
        await h.sessions.close()
        await f.stop()


def emergency(f: FakeAdsb) -> None:
    f.planes[3].squawk = "7700"


def many(f: FakeAdsb) -> None:
    f.planes += [Plane(f"a01{i:03d}", f"TST{900 + i}", -70 + 9 * i, 80 - 7 * i, (40 * i) % 360, 300 + 10 * i,
                       10000 + 1500 * i, 0, "1200", "A21N") for i in range(20)]


@pytest.fixture
async def view():
    snap, now = await make_view()
    return view_of(snap, now=now)


async def test_list_golden_and_content(view):
    w = AdsbPlugin.widgets["list"]({})
    check_golden("adsb_list", w, view)
    from tests.plugins.harness import render as r
    from ttywall.render.term import LINUX_BLOCKS as P

    text = r(w, view, 80, 24, P).split("--- fg")[0]
    rows = [l.split() for l in text.splitlines()[1:9]]
    assert text.splitlines()[0].split()[:3] == ["FLIGHT", "ALT", "DIST"]
    dists = [float(x[2]) for x in rows]
    assert dists == sorted(dists) and rows[0][0] == "TST707"  # nearest first
    assert any(x[0] == "TST707" and x[1] == "GND" for x in rows)
    assert "FL" in text and "A320" in text and "1200" in text


async def test_list_options(view):
    w = lambda **o: AdsbPlugin.widgets["list"](o)  # noqa: E731
    rows = lambda wd: render(wd, view, 80, 24, LINUX_BLOCKS).split("--- fg")[0].splitlines()[1:]  # noqa: E731
    assert not any("TST707" in l for l in rows(w(hide_ground=True)))
    assert len([l for l in rows(w(max=3)) if l.strip()]) == 3
    assert rows(w(sort="callsign"))[0].split()[0] == "TST101"
    assert rows(w(sort="altitude"))[0].split()[0] == "TST404"  # FL390
    only = [l for l in rows(w(max_range=40)) if l.strip()]  # nm: 74 km
    assert only and len(only) < 8 and all(float(l.split()[2]) <= 40 for l in only)
    hi = [l for l in rows(w(min_altitude=30000)) if l.strip()]
    assert {l.split()[0] for l in hi} == {"TST101", "TST404", "TST505", "TST606"}


async def test_list_flags_emergency_and_stale():
    snap, now = await make_view(mutate=emergency)
    out = render(AdsbPlugin.widgets["list"]({}), view_of(snap, now=now), 80, 24, LINUX)
    text, fg = out.split("--- fg\n")
    row = next(i for i, l in enumerate(text.splitlines()) if l.startswith("TST404"))
    assert "7700" in text.splitlines()[row] and fg.splitlines()[row][0] == "1"  # red


async def test_stats_golden_and_content(view):
    w = AdsbPlugin.widgets["stats"]({})
    check_golden("adsb_stats", w, view)
    text = render(w, view, 80, 24, LINUX_BLOCKS)
    for s in ("aircraft", "8", "8 with position", "farthest", "messages/s", "150", "strongest", "FR24 feeder", "connected"):
        assert s in text, s


async def test_stats_metric_units():
    snap, now = await make_view(units="metric")
    text = render(AdsbPlugin.widgets["stats"]({}), view_of(snap, now=now), 80, 24, LINUX)
    assert " km" in text and " nm" not in text


async def test_list_metric_units():
    snap, now = await make_view(units="metric")
    text = render(AdsbPlugin.widgets["list"]({}), view_of(snap, now=now), 80, 24, LINUX)
    assert "FL3" not in text and "10973" in text


async def test_widgets_survive_tiny_empty_and_stale_views(view):
    empty, _ = await make_view(mutate=lambda f: f.planes.clear())
    views = [view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
             view_of(empty, now=NOW0), view_of(empty, state=SourceState.STALE, age=300), view,
             view_of(view_snapshot := Snapshot(facts={"kind": "adsb", "tracks": "junk", "names": 5, "count": "x"}))]
    del view_snapshot
    for v in views:
        for w in AdsbPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67), (3, 40), (200, 2)):
                for prof in (LINUX, LINUX_BLOCKS, XTERM, XTERM_ASCII):
                    try:
                        render(w({}), v, *size, prof)
                    except Exception as e:  # noqa: BLE001
                        if v.facts.get("tracks") == "junk" and type(e) is ValueError:
                            continue  # a view with nonsense facts may raise a plain error: the layout shows 'widget error'
                        raise


async def test_stale_stats_shows_state(view):
    v = view_of(Snapshot(items=view.items, facts=dict(view.facts)), state=SourceState.STALE, age=300)
    assert "STALE" in render(AdsbPlugin.widgets["stats"]({}), v, 80, 24, LINUX)
    assert Item and Severity
