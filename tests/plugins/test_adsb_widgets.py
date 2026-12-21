"""adsb widgets: list, stats (and the radar, below) rendered from the fake decoder's synthetic traffic."""

from __future__ import annotations

import pytest

from tests.plugins.fakes.adsb import NOW0, FakeAdsb, Plane
from tests.plugins.harness import ALL_SIZES as ALL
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


async def test_list_watch_accent_and_only():
    snap, now = await make_view(watch=["tst5*"])
    v = view_of(snap, now=now)
    text, fg = render(AdsbPlugin.widgets["list"]({}), v, 80, 24, LINUX).split("--- fg\n")
    row = next(i for i, l in enumerate(text.splitlines()) if l.startswith("TST505"))
    assert fg.splitlines()[row][0] == format(A.C_ACCENT, "x")  # the accent role
    other = next(i for i, l in enumerate(text.splitlines()) if l.startswith("TST101"))
    assert fg.splitlines()[other][0] != format(A.C_ACCENT, "x")
    only = [l for l in render(AdsbPlugin.widgets["list"]({"only": "watch"}), v, 80, 24, LINUX_BLOCKS)
            .split("--- fg")[0].splitlines()[1:] if l.strip()]
    assert [l.split()[0] for l in only] == ["TST505"]
    none = render(AdsbPlugin.widgets["list"]({"only": "military"}), v, 80, 24, LINUX_BLOCKS)
    assert "no aircraft" in none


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


# ---- the radar -----------------------------------------------------------------------------------------------

from ttywall.plugins import _adsb_scope as S  # noqa: E402
from ttywall.render.cells import Canvas, Grid  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_sticky():
    S.clear_sticky()
    yield
    S.clear_sticky()


def grid_of(view, w, h, prof, **opts):
    g = Grid(w, h)
    AdsbPlugin.widgets["radar"](opts).render(view, Canvas(g, 0, 0, w, h, prof.glyphs), prof)
    return g


def test_plan_scope():
    assert S.plan_scope(10, 8, True) is None
    s = S.plan_scope(80, 24, True)
    assert (s.cx, s.vpc, s.yscale) == (40, 2, 1.0) and s.radius == 21
    assert s.project(0, 0, 100) == (s.cx, s.cy) and s.project(100, 0, 100) == (s.cx + 21, s.cy)
    assert s.project(0, 100, 100) == (s.cx, s.cy - 21)  # north is up
    t = S.plan_scope(80, 24, False)
    assert t.yscale == 0.5 and t.project(0, 100, 100)[1] == t.cy - round(t.radius * 0.5)
    # the whole circle fits in the area, with room for the letters
    for w, h in ((80, 24), (160, 45), (193, 67), (40, 40), (30, 12)):
        for half in (True, False):
            s = S.plan_scope(w, h, half)
            if s:
                assert s.cx - s.radius - 2 >= 0 and s.cx + s.radius + 2 < w
                assert s.cell(0, s.cy - round(s.radius * s.yscale))[1] >= 1
                assert s.cell(0, s.cy + round(s.radius * s.yscale))[1] <= h - 2


def test_ring_values_are_round():
    assert S.ring_values(100, None) == [25, 50, 75, 100]
    assert S.ring_values(10, None) == [2, 4, 6, 8, 10]
    assert S.ring_values(150, None) == [50, 100, 150] and S.ring_values(400, None) == [100, 200, 300, 400]
    assert S.ring_values(75, None) == [25, 50, 75] and S.ring_values(60, 3) == [20, 40, 60]
    assert S.ring_values(130, None)[-1] == 130


def test_eight_leader_directions():
    got = {t: S.leader_cell(t) for t in range(0, 360, 45)}
    assert got[0] == (0, -1, "v") and got[90] == (1, 0, "h") and got[180] == (0, 1, "v") and got[270] == (-1, 0, "h")
    assert got[45] == (1, -1, "/") and got[135] == (1, 1, "\\") and got[225] == (-1, 1, "/") and got[315] == (-1, -1, "\\")
    assert S.leader_cell(359.0)[:2] == (0, -1) and S.leader_cell(22.4)[:2] == (0, -1) and S.leader_cell(22.6)[:2] == (1, -1)


def test_labels_never_overlap_and_are_sticky():
    occ = S.Occupancy(60, 20)
    rects = []
    targets = [(10 + 3 * i, 5 + (i % 3)) for i in range(12)]
    for tx, ty in targets:
        occ.mark(tx, ty)
    for tx, ty in targets:
        c = S.place_label(occ, tx, ty, 6, 2)
        if c is not None:
            rects.append(S.label_rect(tx, ty, 6, 2, c))
    assert rects
    cells = [(x + i, y + j) for x, y, w, h in rects for i in range(w) for j in range(h)]
    assert len(cells) == len(set(cells))  # no two labels share a cell
    assert not set(cells) & set(targets)
    # sticky: the corner chosen last time is chosen again while it is free
    o2 = S.Occupancy(60, 20)
    assert S.place_label(o2, 30, 10, 6, 2, sticky=3) == 3
    o3 = S.Occupancy(60, 20)
    o3.mark(*S.label_rect(30, 10, 6, 2, 3)[:2], 6, 2)
    assert S.place_label(o3, 30, 10, 6, 2, sticky=3) == 0  # taken: the first free one
    assert S.place_label(S.Occupancy(10, 4), 5, 1, 9, 2) is None  # no room at all


async def test_radar_golden_every_profile(view):
    w = AdsbPlugin.widgets["radar"]({})
    S.clear_sticky()
    check_golden("adsb_radar", w, view, sizes=ALL)


async def test_radar_golden_crowded_and_emergency():
    snap, now = await make_view(mutate=lambda f: (many(f), emergency(f)))
    S.clear_sticky()
    check_golden("adsb_radar_busy", AdsbPlugin.widgets["radar"]({}), view_of(snap, now=now), sizes=ALL)


async def test_radar_stock_font_targets_and_leaders(view):
    g = grid_of(view, 100, 34, LINUX)
    text = "\n".join(g.text_lines())
    assert text.count("o") >= 7 and "TST101" in text and "360-45" in text
    # TST404 flies west (270): its leader sits left of the target
    assert "─o" in text  # TST404 flies west: its leader is the cell to the left of the target
    for ch in "NESW":
        assert ch in text
    assert "75 nm" in text and "N-UP" in text and "8 ac" in text


async def test_radar_half_blocks_draw_rings_as_pixels(view):
    g = grid_of(view, 100, 34, LINUX_BLOCKS)
    text = "\n".join(g.text_lines())
    assert "▀" in text and "▄" in text and "█" in text and "·" not in text


async def test_radar_ascii_profile_uses_plain_dots(view):
    g = grid_of(view, 100, 34, XTERM_ASCII)
    text = "\n".join(g.text_lines())
    assert "." in text and all(ord(c) < 127 for c in text)


async def test_radar_range_option_and_beyond_count(view):
    g = grid_of(view, 100, 34, LINUX, range=20)
    text = "\n".join(g.text_lines())
    assert "20 nm" in text and "out" in text and "TST606" not in text
    assert "TST707" in text
    km = grid_of(view, 100, 34, LINUX, range=50)
    assert "50 nm" in "\n".join(km.text_lines())


async def test_radar_option_labels_off_and_hide_ground(view):
    text = "\n".join(grid_of(view, 100, 34, LINUX, labels="off", list="off").text_lines())
    assert "TST101" not in text and "o" in text
    cs = "\n".join(grid_of(view, 100, 34, LINUX, labels="callsign").text_lines())
    assert "TST101" in cs and "360-45" not in cs
    assert "TST707" not in "\n".join(grid_of(view, 100, 34, LINUX, hide_ground=True).text_lines())


async def test_radar_list_on_the_right_when_wide(view):
    wide = grid_of(view, 160, 45, LINUX_BLOCKS)
    assert "FLIGHT" in wide.row_text(0)[114:] and "│" in wide.row_text(10)
    assert "FLIGHT" not in grid_of(view, 160, 45, LINUX_BLOCKS, list="off").row_text(0)
    assert "FLIGHT" not in grid_of(view, 100, 34, LINUX_BLOCKS).row_text(0)  # too narrow for auto
    assert "FLIGHT" in grid_of(view, 100, 34, LINUX_BLOCKS, list="right").row_text(0)


async def test_radar_compact_list_below_30x12(view):
    small = render(AdsbPlugin.widgets["radar"]({}), view, 29, 11, LINUX_BLOCKS)
    assert small == render(AdsbPlugin.widgets["list"]({}), view, 29, 11, LINUX_BLOCKS)
    assert "FLIGHT" in render(AdsbPlugin.widgets["radar"]({}), view, 40, 8, LINUX)


async def test_radar_emergency_is_red_and_announced():
    snap, now = await make_view(mutate=emergency)
    g = grid_of(view_of(snap, now=now), 100, 34, LINUX)
    text = g.text_lines()
    assert any("! 7700 TST404" in l for l in text)
    y = next(i for i, l in enumerate(text) if "! 7700" in l)
    assert g.get(2, y)[1] == 1
    red = [(x, yy) for yy in range(34) for x in range(100) if g.get(x, yy)[1] == 1 and chr(g.get(x, yy)[0]) in "o"]
    assert red  # the target itself


async def test_radar_labels_stay_put_between_updates(view):
    """Sticky placement: moving the traffic by a little does not move a label that still fits."""
    S.clear_sticky()
    g1 = grid_of(view, 100, 34, LINUX)
    pos = lambda g, name: next((x, y) for y, l in enumerate(g.text_lines()) if (x := l.find(name)) >= 0)  # noqa: E731
    p1 = {n: pos(g1, n) for n in ("TST101", "TST202", "TST505", "TST606")}
    snap, now = await make_view(ticks=7)  # a little later
    g2 = grid_of(view_of(snap, now=now), 100, 34, LINUX)
    p2 = {n: pos(g2, n) for n in p1}
    for n in p1:
        assert abs(p1[n][0] - p2[n][0]) <= 3 and abs(p1[n][1] - p2[n][1]) <= 2, (n, p1[n], p2[n])


def _facts_view(*planes):
    """A view straight from facts: each plane is (east km, north km, name), stationary (no leader)."""
    tracks, names = [], []
    for e, n, name in planes:
        tracks += [e, n, 20000, -1, -1, 0, 1200, 0.0, 0, 0]
        names.append(f"abc{len(names):03d} {name} - -")
    return view_of(Snapshot(items=(), facts={"kind": "adsb", "units": "aviation", "tracks": tracks,
                                              "names": "\n".join(names), "trails": []}))


@pytest.mark.parametrize("prof", [LINUX, LINUX_BLOCKS])
def test_radar_map_text_never_covers_a_target(prof):
    """The centre mark and the ring distances are map text: an aircraft right on them stays visible."""
    S.clear_sticky()
    sc = S.plan_scope(100, 34, prof.glyphs.half_blocks)
    rng_km = 20 * A.NM_KM
    ring_km = 5 * A.NM_KM  # the first ring of a 20 nm scope, labelled "5" one cell right of the vertical axis
    e = 1.2 * rng_km / sc.radius  # one pixel east: the label's first cell
    v = _facts_view((0.0, 0.0, "OVERHD"), (e, -ring_km, "ONRING"))
    g = grid_of(v, 100, 34, prof, range=20, list="off", labels="off")
    for e_, n_ in ((0.0, 0.0), (e, -ring_km)):
        x, y = sc.cell(*sc.project(e_, n_, rng_km))
        ch = chr(g.get(x, y)[0])
        assert ch not in "+5" and g.get(x, y)[1] == A.C_WHITE, (x, y, ch)


async def test_radar_shows_no_coordinates():
    f = FakeAdsb(lat=1.2345, lon=2.3456)
    await f.start()
    h = Harness(AdsbPlugin(), {"url": f.url}, {})
    try:
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
        await f.stop()
    v = view_of(snap)
    for prof in (LINUX, LINUX_BLOCKS, XTERM):
        for name in ("radar", "list", "stats"):
            out = render(AdsbPlugin.widgets[name]({}), v, 160, 45, prof)
            assert "1.23" not in out and "2.34" not in out and "1.2345" not in out


def test_example_page_validates():
    import yaml
    from pathlib import Path

    from ttywall.config import validate_dict

    doc = yaml.safe_load((Path(__file__).resolve().parents[2] / "examples" / "adsb-radar.yaml").read_text())
    validate_dict(doc)
    from ttywall.plugins.base import validate_options

    validate_options(AdsbPlugin, doc["plugins"][0])


async def test_bandwidth_budget_of_a_busy_radar_update():
    """40 aircraft at 240x67 through the real differ: one update stays under a stated budget (labels do not hop)."""
    from ttywall.render.diff import diff

    f = FakeAdsb()
    await f.start()
    f.planes += [Plane(f"a01{i:03d}", f"TST{900 + i}", -90 + 5 * i, 70 - 4 * i + (i % 5) * 9, (40 * i) % 360, 300 + 10 * i,
                       10000 + 900 * i, 0, "1200", "A21N") for i in range(32)]
    t = [NOW0]
    h = Harness(AdsbPlugin(now=lambda: t[0]), {"url": f.url, "trail_step": 4}, {})
    sizes = []
    prev = None
    try:
        S.clear_sticky()
        for i in range(14):
            f.advance(2)
            t[0] += 2
            snap = await h.plugin.poll(h.ctx)
            g = grid_of(view_of(snap, now=t[0]), 240, 67, LINUX_BLOCKS)
            if prev is not None:
                sizes.append(len(diff(prev, g, LINUX_BLOCKS)))
            prev = g
    finally:
        await h.sessions.close()
        await f.stop()
    assert max(sizes[2:]) < 3000 and sum(sizes[2:]) / len(sizes[2:]) < 2000, sizes
