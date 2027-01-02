"""The rooms page (#811) from synthetic data: what it shows, its states, paging and what it redraws."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import rooms_data as D  # noqa: E402
from ttywall.core.pagescenes import normalise, text_boxes  # noqa: E402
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


def scene(view, **kw):
    sc = gfx.make_scene("rooms", 1920, 1080, fmt="xrgb8888", source="rooms", title="Riverside Centre", **kw)
    sc.set_data(view)
    return sc


def test_options_and_text_version():
    o = normalise({"scene": "rooms", "source": "centre"})
    assert o["source"] == "centre" and o["turn"] == 10 and o["tz"] == ""
    assert [b["widget"] for b in text_boxes({"scene": "rooms", "source": "centre"})] == ["centre.rooms"]
    for bad in ({"scene": "rooms"}, {"scene": "rooms", "source": "c", "turn": 1}):
        with pytest.raises(ValueError):
            normalise(bad)


def test_board(monkeypatch):
    seen = words(monkeypatch)
    scene(D.view()).render(D.NOW)
    text = " | ".join(seen)
    assert "4 rooms in use  ·  2 free  ·  next to start: Pilates, Studio 1, 15:15" in seen
    assert "Toddler music group" in text and "until 14:45" in text and "Free" in seen and "NOW" in seen
    assert "13:00" in seen and "20:00" in seen and "NO ALARMS" not in text.upper()


def test_twelve_hour_clock_notices_and_old_rooms(monkeypatch):
    seen = words(monkeypatch)
    scene(D.view(stale=(1,), unread=(5,), notices=[(0, "Lift out of order")]), hour_format="12h").render(D.NOW)
    text = " | ".join(seen)
    assert "2:20 PM" in text and "until 2:45 PM" in text and "All day: Lift out of order (Main Hall)" in text
    assert "read 26 min ago" in text and "Not read" in seen and "2 ROOMS NOT CURRENT" in text


def test_failed_and_missing_source(monkeypatch):
    seen = words(monkeypatch)
    scene(D.view(state=SourceState.FAILED)).render(D.NOW)
    assert any("Old data (source failed)" in s for s in seen) and any(s.startswith("nothing known") for s in seen)
    seen.clear()
    scene(None).render(D.NOW)
    assert "Source not found" in seen


def test_more_rooms_than_fit_turn_in_pages(monkeypatch):
    rooms = [(f"Room {n}", D.ROOMS[0][1]) for n in range(1, 21)]
    seen = words(monkeypatch)
    sc = scene(D.view(rooms=rooms), turn=10)
    t = D.NOW - D.NOW % 30
    for k, first in enumerate(("Room 1", "Room 8", "Room 15")):
        seen.clear()
        sc.render(t + 10 * k)
        assert first in seen and any(f"page {k + 1} of 3" in s for s in seen)


def test_drawn_again_only_when_something_changes():
    sc = scene(D.view())
    start = D.NOW - D.NOW % 60
    for s in range(0, 60, 5):
        sc.render(start + s)
    assert sc.builds == 1
    sc.render(start + 60)
    assert sc.builds == 2


def test_instruments_and_out_of_order(monkeypatch):
    seen = words(monkeypatch)
    view = D.view(kind="instruments")
    view.facts["rooms"][2]["out"] = "laser"
    sc = gfx.make_scene("rooms", 1920, 1080, fmt="xrgb8888", source="rooms")
    sc.set_data(view)
    sc.render(D.NOW)
    text = " | ".join(seen)
    assert "Instruments" in seen and "Out of order" in seen and "laser" in text and "1 out of order" in text
    assert "6 instruments" in text
