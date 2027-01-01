"""The seismograph page (#826): options, text version, marks and pictures."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import seismo_data as D  # noqa: E402
from ttywall.core import pagescenes, seismoopts  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402


def test_options():
    o = seismoopts.normalise({"source": "s1"}, "Europe/Berlin")
    assert (o["hours"], o["gain"], o["hazards"], o["tz"]) == (12, 0.0, "", "Europe/Berlin")
    assert seismoopts.normalise({"source": "s1", "gain": 50, "hours": 24})["gain"] == 50.0
    for bad in ({}, {"source": "s1", "hours": 7}, {"source": "s1", "gain": -1}, {"source": "s1", "gain": "x"}):
        with pytest.raises(ValueError):
            seismoopts.normalise(bad)


def test_text_version_and_sources():
    g = {"scene": "seismo", "source": "shake", "hazards": "haz"}
    assert [b["widget"] for b in pagescenes.text_boxes(g)] == ["shake.trace", "shake.activity"]
    assert pagescenes.sources_of(g) == {"shake", "haz"}


def picture(size=(1280, 720), view=None, hazards=True, now=D.NOW, **options):
    sc = make_scene("seismo", *size, fmt="xrgb8888", source="seismo", tz="UTC",
                    hazards="hazards" if hazards else "", **options)
    sc.set_data(D.view() if view is None else view)
    sc.set_companions({"hazards": D.hazards_view()} if hazards else {})
    return sc, sc.render(now)


def words(monkeypatch, **kw) -> str:
    seen: list[str] = []
    real, caps = wx.C.text, wx.C.mono
    monkeypatch.setattr(wx.C, "text", lambda c, x, y, s, *a, **k: (seen.append(s), real(c, x, y, s, *a, **k))[1])
    monkeypatch.setattr(wx.C, "mono", lambda c, x, y, s, *a, **k: (seen.append(s), caps(c, x, y, s, *a, **k))[1])
    picture(**kw)
    return "\n".join(seen)


def test_says_due_never_detected_and_no_alarm_words(monkeypatch):
    said = words(monkeypatch)
    assert "M 6.3  ·  Meridian Ridge  ·  4 100 km away" in said and "waves due here 06:09, 7 min later" in said
    assert "EARTHQUAKES ON THE DRUM 2" in said and "NOW" in said
    for never in ("detected", "no alarms", "NO ALARMS"):
        assert never not in said


def test_12h_silent_sensor_and_no_list(monkeypatch):
    said = words(monkeypatch, view=D.view(SourceState.STALE), hour_format="12h", hazards=False, now=D.NOW + 900)
    assert "no data since 2:07 PM" in said and "sensor silent".upper() in said.upper()
    assert "No earthquake list" in said and "\nNOW\n" not in said and "GROUND NOW –" in said
    assert "Waiting for the sensor" in words(monkeypatch, view=D.view(SourceState.STALE, data={}))


@pytest.mark.parametrize("hours", [6, 12, 24])
def test_draws_and_only_the_live_strip_changes(hours):
    sc, img = picture(hours=hours, now=D.NOW)
    assert img.size == (1280, 720) and not sc.too_small
    before = dict(sc.drawn)
    sc.render(D.NOW + 1)
    assert sc.drawn["drum.top"] == before["drum.top"] and sc.drawn["foot"] == before["foot"]


def test_gain_fixed_or_automatic():
    sc, _ = picture()
    assert 0 < sc.model(D.view(), D.NOW)[2] < 1
    fixed, _ = picture(gain=100.0)
    assert fixed.model(D.view(), D.NOW)[2] == pytest.approx((1006 - 220) / 47 / 100)
