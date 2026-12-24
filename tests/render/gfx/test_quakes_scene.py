"""The earthquake map page (#540): options, model, picture, and that nothing of it depends on the location."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx.quakes_data import NOW, view  # noqa: E402

from ttywall.core import quakeopts as QO  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render import quakemodel as QM  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx.worldmap import WorldMap  # noqa: E402


def _picture(v, region="world", w=960, h=540):
    s = make_scene("quakes", w, h, fmt="rgb565", source="quakes", region=region)
    s.set_data(v)
    return s.render(NOW)


def test_options():
    o = QO.normalise({"scene": "quakes", "source": " hz ", "region": "europe"}, "UTC")
    assert o["source"] == "hz" and o["region"] == "europe" and QO.widget_options("region", o) == {"region": "europe"}
    assert QO.normalise({"source": "hz"})["region"] == "world"
    for bad in ({}, {"source": "hz", "region": "here"}, {"source": "hz", "hour_format": "13h"}):
        with pytest.raises(ValueError):
            QO.normalise(bad)


def test_regions():
    assert QO.in_region(48, 10, "europe") and not QO.in_region(35, 139, "europe")
    assert QO.in_region(52, 175, "alaska") and QO.in_region(52, -170, "alaska")   # across the date line
    for name in QO.REGIONS:
        top, bot, lon0, span = QO.bounds(name)
        assert -90 < bot < top < 90 and -180 <= lon0 <= 180 and 0 < span <= 360


def test_model_lists_the_region_and_bad_entries_are_left_out():
    m = QM.model(view(), "world")
    assert m.reason == "" and m.total == len(m.quakes) == 70 and m.period == "day" and m.min_mag == 4.0
    assert [q.at for q in m.quakes] == sorted((q.at for q in m.quakes), reverse=True)
    europe = QM.model(view(), "europe")
    assert 0 < len(europe.quakes) < 70 and all(QO.in_region(q.lat, q.lon, "europe") for q in europe.quakes)
    assert QM.points({"map_quakes": [[1], "x", [999, 0, 5, 1, "ok", ""], [1, 2, 5, 1, "boom", "a\x1bb"]]}) == [
        QM.Quake(1.0, 2.0, 5.0, 1.0, "ok", "a b")]


def test_model_reasons():
    assert QM.model(None, "world").reason == "source not found"
    assert QM.model(view(state=SourceState.STALE), "world").reason == "data is stale"
    assert QM.model(view(feats=[]), "world") == QM.Model("", period="day", min_mag=4.0)


def test_picture_and_region_change():
    world, europe = _picture(view()), _picture(view(), "europe")
    assert world.size == (960, 540) and world.tobytes() != europe.tobytes()
    assert _picture(view(state=SourceState.FAILED)).tobytes() != world.tobytes()
    assert _picture(None).size == (960, 540) and _picture(view(feats=[]), "alaska").size == (960, 540)


def test_span_360_is_the_old_map():
    class C:
        pass

    a = WorldMap(C(), 0, 0, 360, 180, lat_top=90, lat_bot=-90)
    assert a.xy(0, 0) == (180, 90) and a.lat_lon(180, 90) == (0, 0)
    b = WorldMap(C(), 0, 0, 100, 50, lon0=180, lat_top=50, lat_bot=0, span=100)
    assert b.xy(25, 180) == (50, 25) and b.xy(25, -170) == (60, 25)
