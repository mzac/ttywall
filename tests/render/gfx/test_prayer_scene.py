"""The Prayer times page (#814): what it says, its states and what it redraws. Synthetic data only."""
from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import prayer_data as D  # noqa: E402
from ttywall.core.pagescenes import text_boxes  # noqa: E402
from ttywall.core.prayeropts import normalise  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render import gfx  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402


def words(monkeypatch) -> list[str]:
    seen: list[str] = []

    def wrap(fn):
        def inner(self, x, y, s, *a, **kw):
            seen.append(str(s))
            return fn(self, x, y, s, *a, **kw)
        return inner

    for name in ("text", "mono", "caps"):
        monkeypatch.setattr(wx.C, name, wrap(getattr(wx.C, name)))
    return seen


def scene(view, size=(1920, 1080), **kw):
    sc = gfx.make_scene("prayer", *size, fmt="xrgb8888", source="prayer", **kw)
    sc.set_data(view)
    return sc


def test_options_and_text_version():
    assert normalise({"scene": "prayer", "source": "p"})["alerts"] is True
    assert [b["widget"] for b in text_boxes({"scene": "prayer", "source": "p"})] == ["p.today", "p.next"]
    for bad in ({"scene": "prayer"}, {"scene": "prayer", "source": "p", "hour_format": "13h"}):
        with pytest.raises(ValueError):
            normalise(bad)


def test_says_the_next_prayer_the_method_and_both_dates(monkeypatch):
    seen = words(monkeypatch)
    scene(D.view()).render(D.NOW)
    text = " | ".join(seen)
    assert "asr in" in text.lower() or "Asr" in text
    assert "1 h 09" in text and "8 Jumada al-awwal 1448" in text and "Tuesday 20 October 2026" in text
    assert "Muslim World League method (Fajr 18°, Isha 17°)" in text and "Example Town" in text
    assert "° N" not in text and "45.0" not in text                          # no coordinates
    assert "no alarms" not in text.lower() and "NO ALARMS" not in "".join(seen)


@pytest.mark.parametrize("view,expect", [
    (D.view(SourceState.FAILED), "not updated lately"),
    (D.view(data=D.facts(date(2026, 10, 10))), "another day"),
    (D.view(data={}), "waiting for data"),
    (None, "source not found"),
    (D.view(data=D.facts(place=None, table={date(2026, 1, 1): {"fajr": 300}}, joins={})), "not in the timetable"),
])
def test_states_are_said(monkeypatch, view, expect):
    seen = words(monkeypatch)
    scene(view).render(D.NOW)
    said = " | ".join(seen).lower()
    assert expect in said and "1 h 09" not in said


def test_extremes_draw():
    polar = D.view(data=D.facts(place=(78.0, 15.0)))
    close = D.facts(place=None, table={D.DAY: {"fajr": 300, "sunrise": 305, "dhuhr": 780, "asr": 785,
                                                "maghrib": 790, "isha": 795}})
    for view in (D.view(), polar, D.view(data=close)):
        for size in ((1920, 1080), (1280, 720), (720, 1280), (320, 200)):
            assert scene(view, size, hour_format="12h").render(D.NOW).size == size
    at = lambda h, m: datetime(2026, 10, 20, h, m, tzinfo=timezone.utc).timestamp()  # noqa: E731
    for now in (at(0, 10), at(5, 0), at(23, 59)):
        scene(D.view(now=now)).render(now)


def test_only_what_changes_is_redrawn():
    sc = scene(D.view())
    sc.render(D.NOW)
    before = dict(sc.drawn)
    sc.render(D.NOW + 20)
    assert dict(sc.drawn) == before
    sc.render(D.NOW + 60)
    assert {k for k, v in sc.drawn.items() if v != before.get(k)} == {"head", "ring"}
