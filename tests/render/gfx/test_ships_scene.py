"""The ships page (#789): the model (``render/shipsmodel.py``), the chart, the side panel, the box and the options.
Synthetic data only (``ships_data``)."""
from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("PIL")

from PIL import Image, ImageChops  # noqa: E402

from tests.render.gfx import ships_data as D  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core import pagescenes, shipsopts  # noqa: E402
from ttywall.core.state import SourceState, SourceStatus, SourceView  # noqa: E402
from ttywall.plugins import _adsb  # noqa: E402
from ttywall.plugins._ais_chart import ChartWidget  # noqa: E402
from ttywall.plugins.base import PixelEnv  # noqa: E402
from ttywall.render import shipsmodel as M  # noqa: E402
from ttywall.render.gfx import make_scene, osmmap  # noqa: E402
from ttywall.render.gfx import ships as G  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402

GOLDEN = Path(__file__).with_name("golden")


def build(which="busy", view=None, **o):
    now = {"quiet": D.NIGHT, "down": D.DOWN}.get(which, D.NOW)
    return M.build(view or D.view(which), now, D.options(**o))


def words(monkeypatch) -> list[str]:
    seen: list[str] = []
    for name, at in (("text", 3), ("caps", 3), ("mono", 3)):
        fn = getattr(wx.C, name)
        monkeypatch.setattr(wx.C, name, lambda c, x, y, s, *a, _f=fn, **k: (seen.append(s), _f(c, x, y, s, *a, **k))[1])
    text = G._text
    monkeypatch.setattr(G, "_text", lambda c, x, y, s, *a, **k: (seen.append(s), text(c, x, y, s, *a, **k))[1])
    return seen


def test_the_approved_afternoon():
    m = build()
    assert m.live and m.range == 1.0 and m.vector_min == 1.0 and m.trail_min == 5 and m.unit == "nm"
    assert m.strip.startswith("VESSELS 24   UNDER WAY 11   MOORED 11   AT ANCHOR 2   NEAREST SAND MARTIN 0.5 nm SSW")
    assert m.vessels[m.focus.index].label == "SAND MARTIN" and m.focus.word == "closest under way"
    assert m.vessels[m.under[0]].label == "SAND MARTIN" and not m.pills
    assert m.movements[0] == ("14:02", "ARR", "HAZEL", "") and m.movements[1][3] == "Oil Jetty"
    assert max(len(v.trail) for v in m.vessels) == 12
    assert "range 1 nm" in m.info and "every 10 s" in m.info
    hash(m)


def test_watched_and_distress():
    m = build("alert")
    assert m.focus.watched and m.vessels[m.focus.index].label == "AURORA STAR"
    assert m.focus.word == "watched vessel arriving" and m.vessels[m.under[0]].label == "AURORA STAR"
    assert [p[0] for p in m.pills] == ["warn", "info"]
    d = m.distress[0]
    assert (d.device, d.mmsi, d.level, d.heard, d.text) == ("AIS-SART", "970000001", "warn", "14:02", "SART TEST")
    assert d.index not in m.under + m.rest
    assert build("alert", view=D.view("alert", severity={"distress": "crit"})).distress[0].level == "crit"


def test_clock_units_and_eta_follow_the_page():
    m = build("alert", hour_format="12h", tz="America/Halifax")
    assert m.clock == "11:06 AM" and m.movements[0][0] == "11:04 AM"
    assert M.eta_text("18 Jun 14:30", D.NOW, D.UTC, "12h") == "2:30 PM"
    assert M.eta_text("19 Jun 06:00", D.NOW, D.UTC, "24h") == "19 Jun 06:00"
    metric = build(view=D.view(units="metric"))
    assert metric.unit == "km" and metric.unit_km == 1.0 and "km/h" in metric.strip


def test_identity_commercial_shows_no_name_of_an_anonymised_vessel(monkeypatch):
    seen = words(monkeypatch)
    view = D.view("alert", identity="commercial", watch=["WHIMBREL"])
    m = build("alert", view=view)
    hidden = [v for v in m.vessels if v.hidden]
    assert hidden and all(not (v.mmsi or v.callsign or v.destination or v.eta) for v in hidden)
    sc = make_scene("ships", 1920, 1080, fmt="xrgb8888", **D.options(map="none"))
    sc.set_data(view)
    sc.render(D.NOW)
    blob = " ".join(seen) + repr(sc.model(view, D.NOW)) + repr(view.facts["names"]) + view.facts["movements"]
    for secret in ("WHIMBREL", "KITTIWAKE", "SEA THRIFT", "MOONRAKER", "100000030", "100000031"):
        assert secret not in blob
    assert "AURORA STAR" in blob


def test_no_latitude_or_longitude_anywhere():
    o = D.options()
    assert not {"latitude", "longitude", "lat", "lon"} & set(o)
    text = repr(build()) + repr(o)
    assert "lat=" not in text and "lon=" not in text


def test_hull_to_scale_and_the_fixed_mark():
    base = next(v for v in build().vessels if v.label == "ALBA SPIRIT")
    ppm = 422 / 1852
    import dataclasses

    long = G.Mark(0, dataclasses.replace(base, length=40), 0, 0, 0, ppm)
    short = G.Mark(0, dataclasses.replace(base, length=30), 0, 0, 0, ppm)
    assert long.hull and long.length >= 8 and not short.hull and short.length == 16
    no_heading = G.Mark(0, dataclasses.replace(base, heading=-1), 0, 0, 0, ppm)
    assert no_heading.angle == base.course                                          # heading missing: the course
    resting = G.Mark(0, dataclasses.replace(base, heading=-1, under_way=False), 0, 0, 0, ppm)
    assert resting.angle == -1 and not resting.hull                                 # at rest: no direction
    assert G.Mark(0, dataclasses.replace(base, old_min=4), 0, 0, 1, ppm).vector_end(1, 1) is None


def overlapping(boxes):
    return [(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1:]
            if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]]


@pytest.mark.parametrize("which", ["busy", "quiet", "alert"])
def test_labels_do_not_overlap_and_do_not_hop(which, tmp_path):
    sc = make_scene("ships", 1920, 1080, fmt="xrgb8888", **D.options(map_file=D.write_map(tmp_path)))
    sc.set_home((0.0, 0.0))
    sc.set_data(D.view(which))
    now = D.NIGHT if which == "quiet" else D.NOW
    D.settle(sc, now)
    first = sc.render(now)
    boxes = list(sc.chart.labels)
    x, y, w, h = sc.chart_rect()
    assert len(boxes) >= (4 if which == "quiet" else 15) and not overlapping(boxes)
    assert all(b[0] >= x and b[2] <= x + w and b[1] >= y and b[3] <= y + h for b in boxes)
    assert sc.area.store is not None and sc.area.requests == 0            # map_file: no download
    drawn = dict(sc.drawn)
    sc.set_data(D.view(which))                                            # the same traffic again
    again = sc.render(now)
    assert sc.chart.labels == boxes and sc.drawn == drawn
    assert ImageChops.difference(first, again).getbbox() is None


def test_nothing_is_redrawn_while_nothing_changes():
    sc = make_scene("ships", 1280, 720, **D.options(map="none"))
    sc.set_data(D.view())
    sc.render(D.NOW)
    drawn = dict(sc.drawn)
    sc.render(D.NOW + 5)
    assert sc.drawn == drawn and sc.chart.bases == 1


def test_the_distress_pulse_redraws_only_its_rectangle():
    sc = make_scene("ships", 1920, 1080, **D.options(map="none"))
    sc.set_data(D.view("alert"))
    first = sc.render(D.NOW)
    drawn = dict(sc.drawn)
    second = sc.render(D.NOW + 1)
    assert {k for k, n in sc.drawn.items() if n != drawn.get(k)} == {"pulse.0"}
    box = ImageChops.difference(first, second).getbbox()
    assert box and box[2] - box[0] <= 66 and box[3] - box[1] <= 66


@pytest.mark.parametrize("state,words_", [
    (None, "source not found"), ("stale", "The receiver has not answered since"), ("wrong", "not an ais source"),
    ("waiting", "waiting for data")])
def test_what_cannot_be_drawn_is_reported(state, words_):
    view = D.view()
    if state is None:
        view = None
    elif state == "stale":
        view = D.view(state=SourceState.STALE)
    elif state == "wrong":
        view = SourceView("ups", (), {"count": 1}, SourceStatus(SourceState.FRESH, last_ok=D.NOW), D.NOW, "UTC")
    else:
        view = SourceView("ais", (), {}, SourceStatus(), D.NOW, "UTC")
    m = M.build(view, D.NOW, D.options())
    assert not m.live and not m.vessels and (words_ in m.reason) and m.pills


def test_the_down_state_names_no_address():
    status = SourceStatus(SourceState.FAILED, last_ok=D.DOWN - 60, last_error="http://192.0.2.10:8100/x: timed out")
    m = M.build(SourceView("ais", (), {}, status, D.DOWN, "UTC"), D.DOWN, D.options())
    assert "192.0.2" not in repr(m) and "no answer in time" in m.reason


def test_auto_range_changes_only_after_two_minutes():
    sc = make_scene("ships", 1920, 1080, **D.options(range="auto", map="none"))
    wide = sc._range(D.view("busy"), 0)
    assert sc._range(D.view("quiet"), 10) == wide
    narrow = M.auto_range(M.vessels_of(D.view("quiet")), 1.852, (0.0, 0.0))
    if narrow != wide:
        assert sc._range(D.view("quiet"), 100) == wide and sc._range(D.view("quiet"), 131) == narrow


def test_auto_range_is_round_the_chart_centre_also_in_the_box():
    view = D.view()
    far = {"range": "auto", "offset": "90 30", "map": "none"}
    want = M.wanted_range(view, {"offset": (90.0, 30.0)})
    assert want > M.wanted_range(view, {})
    w = ChartWidget(far)
    w.pixel_state(view, PixelEnv(source="ais"), D.NOW)
    assert w._model.range == want


def test_the_legend_promises_no_more_trail_than_the_source_keeps():
    from dataclasses import replace

    view = D.view()
    view = replace(view, facts={**view.facts, "trail_step": 30.0, "trail_points": 20})
    assert M.build(view, D.NOW, {"range": 1.0}).trail_min == 5
    assert M.build(view, D.NOW, {"range": 20.0}).trail_min == 10
    view = replace(view, facts={**view.facts, "trail_points": 0})
    assert M.build(view, D.NOW, {"range": 1.0}).trail_min == 0


def test_the_extract_covers_the_widest_chart():
    from ttywall.render.gfx import shipsmap

    for rng in (0.5, 1, 2, 5, 10, 20, 40):
        for aspect in (1298 / 842, 1854 / 842):
            half = rng * 1.852 * aspect * 1.05 + 2.8          # the centre is rounded to 0.05 degrees
            assert shipsmap.reach_for(rng * 1.852, aspect) * 0.98 >= half


@pytest.mark.parametrize("w,h,cards", [(1920, 1080, 3), (1280, 720, 3), (800, 480, 2), (640, 360, 0)])
def test_sizes_keep_the_footer(w, h, cards, monkeypatch):
    seen = words(monkeypatch)
    sc = make_scene("ships", w, h, **D.options(map="coarse"))
    sc.set_home((0.0, 0.0))
    sc.set_data(D.view())
    assert sc.layout()[0] == cards
    assert sc.render(D.NOW).size == (w, h)
    foot = [s for s in seen if s.startswith(G.NOT_FOR_NAVIGATION)]
    assert foot and "your own receiver" in foot[0] and "Natural Earth" in foot[0]
    assert "OpenStreetMap contributors" in G.footer_text(D.options())


def test_map_none_needs_no_home_and_asks_nobody(monkeypatch):
    monkeypatch.setattr(osmmap.OsmArea, "_start", lambda self: pytest.fail("no download"))
    sc = make_scene("ships", 800, 480, **D.options(map="none"))
    assert not sc.wants_home
    sc.set_home((0.0, 0.0))
    sc.set_data(D.view())
    sc.render(D.NOW)
    assert sc.area is None


def test_the_download_is_a_marine_one_round_the_rounded_centre():
    queries = " ".join(q for _, sts, tile in osmmap.marine_plan((0.0, 0.0), 8.0)
                       if (q := osmmap._query(sts, tile)))
    assert "coastline" in queries and "breakwater" in queries and "highway" not in queries and "rail" not in queries
    assert "breakwater" not in " ".join(q for _, q in osmmap.queries((0.0, 0.0), "normal"))
    assert osmmap._round_centre((0.012, -0.021)) == (0.0, -0.0)


@pytest.mark.parametrize("key,value", [
    ("range", 3), ("offset", "90"), ("offset", "north 2"), ("map", "tiles"), ("labels", "some"), ("max_labels", -1),
    ("vector_minutes", "soon"), ("panel", "left"), ("hour_format", "13h")])
def test_bad_options(key, value):
    with pytest.raises(ValueError, match=f"graphics.{key}"):
        shipsopts.normalise({"source": "ais", key: value})


def test_an_unquoted_off_is_off():
    o = shipsopts.normalise({"source": "ais", "panel": False, "labels": False})
    assert o["panel"] == o["labels"] == "off"
    build_config({"plugins": [{"id": "ais", "type": "ais", "url": "http://192.0.2.10:8100"}],
                  "pages": {"s": {"boxes": [], "graphics": {"scene": "ships", "source": "ais", "panel": False}}}})


def test_options_and_the_page_configuration():
    o = shipsopts.normalise({"source": "ais", "offset": "135 2.5", "labels": False, "tz": "inherit"}, "Europe/Berlin")
    assert o["offset"] == (135.0, 2.5) and o["labels"] == "off" and o["tz"] == "Europe/Berlin" and o["range"] == 1.0
    hash(tuple(sorted(o.items())))
    base = {"plugins": [{"id": "ais", "type": "ais", "url": "http://192.0.2.10:8100"}]}

    def page(**g):
        return {**base, "pages": {"p": {"graphics": {"scene": "ships", "source": "ais", **g}}}}

    build_config(page(map="coarse", labels="moving", offset="10 1", range="auto"))
    with pytest.raises(ConfigError):
        build_config({**base, "pages": {"p": {"graphics": {"scene": "radar", "labels": "moving"}}}})
    boxes = pagescenes.text_boxes({"scene": "ships", "source": "ais", "tz": "Europe/Berlin"})
    assert [b["widget"] for b in boxes] == ["ais.list", "ais.stats", "ais.movements"]
    assert boxes[2]["options"] == {"timezone": "Europe/Berlin"}


def test_the_box(tmp_path, monkeypatch):
    seen = words(monkeypatch)
    _adsb.remember_home("ais", (0.0, 0.0))
    try:
        w = ChartWidget({"map_file": D.write_map(tmp_path), "offset": D.CENTRE_OFFSET, "title": "Greyholm"})
        env = PixelEnv(source="ais")
        view = D.view()
        token = w.pixel_state(view, env, D.NOW)
        assert token is not None and hash(token)
        assert w.render_pixels(view, env, 640, 360, D.NOW).size == (640, 360)
        w._area.thread.join(30)
        assert w.pixel_state(view, env, D.NOW) != token               # the map is there: draw again
        assert w.pixel_state(view, env, D.NOW) == w.pixel_state(view, env, D.NOW + 120)
        w.render_pixels(view, env, 320, 200, D.NOW)
        assert G.NOT_FOR_NAVIGATION in seen and "map © OpenStreetMap contributors" in seen
        assert ChartWidget({"pixels": False}).pixel_state(view, env, D.NOW) is None
    finally:
        _adsb.remember_home("ais", None)


def differing(a: Image.Image, b: Image.Image, by: int = 32) -> float:
    """The share of pixels that differ by more than ``by`` (FreeType versions differ a little at the edges)."""
    hist = ImageChops.difference(a.convert("RGB"), b.convert("RGB")).convert("L").histogram()
    return sum(hist[by + 1:]) / (a.width * a.height)


@pytest.mark.parametrize("which,w,h", [("busy", 1920, 1080), ("alert", 1280, 720), ("busy", 800, 480)])
def test_golden(which, w, h, tmp_path):
    img = D.picture(which, tmp_path, w, h)
    path = GOLDEN / f"ships-{which}-{w}x{h}.webp"
    if os.environ.get("UPDATE_GOLDEN"):
        img.save(path, "WEBP", lossless=True, quality=100, method=6)
    with Image.open(path) as want:
        assert differing(img, want) < 0.002


def test_an_online_feed_is_named_and_credited(monkeypatch):
    from ttywall.plugins._ais_online import FEEDS
    for feed in FEEDS.values():
        seen = words(monkeypatch)
        view = D.view("busy")
        view = replace(view, facts={**view.facts, **feed.credit, "feed": feed.name})
        m = build(view=view)
        assert m.info.startswith(feed.name) and "own receiver" not in m.info and m.credit.startswith(feed.credit["credit"])
        sc = make_scene("ships", 1920, 1080, fmt="xrgb8888", **D.options(map="none"))
        sc.set_data(view)
        sc.render(D.NOW)
        foot = [s for s in seen if feed.credit["credit"] in s]
        assert foot and not any("own receiver" in s for s in seen)
        line = G.footer_text(D.options(map="detailed"), m.feed, m.credit)  # the longest; not cut at the edge
        assert G.P.fit(wx.C(size=(64, 64)), line, 14, 1856) == line
