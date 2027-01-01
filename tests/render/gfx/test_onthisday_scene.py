"""The "on this day" page (#807) from synthetic data: what it shows, its states and what it redraws."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import onthisday_data as D  # noqa: E402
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


def scene(view, size=(1920, 1080)):
    sc = gfx.make_scene("onthisday", *size, fmt="xrgb8888", source="onthisday")
    sc.set_data(view)
    return sc


def test_options_and_text_version():
    o = normalise({"scene": "onthisday", "source": "otd"})
    assert o["source"] == "otd" and o["alerts"] is True
    assert [b["widget"] for b in text_boxes({"scene": "onthisday", "source": "otd"})] == ["otd.one", "otd.today"]
    with pytest.raises(ValueError):
        normalise({"scene": "onthisday"})


def test_shows_the_entry_that_is_up_with_credit(monkeypatch):
    seen = words(monkeypatch)
    scene(D.view()).render(D.NOW)
    text = " | ".join(seen)
    assert "1957" in text and "69" in seen and "TODAY'S SET" in text.upper()
    assert "Town Library Day" in text and "Wikipedia contributors, CC BY-SA 4.0" in text
    assert "shortened to fit" in text


@pytest.mark.parametrize("view,expect", [
    (D.view(day="2026-10-03"), "set of 3 October"),
    (D.view(state=SourceState.FAILED), "feed not read lately"),
    (None, "source not found"),
    (D.view(rows=[], filtered=""), "no entries today"),
])
def test_states_are_said(monkeypatch, view, expect):
    seen = words(monkeypatch)
    scene(view).render(D.NOW)
    assert expect.lower() in " | ".join(seen).lower()
    assert "today's set" not in " | ".join(seen).lower()


def test_filtered_out_and_few_are_said_calmly(monkeypatch):
    seen = words(monkeypatch)
    empty = D.view(rows=[])
    empty.facts.update(few=True)
    scene(empty).render(D.NOW)
    text = " | ".join(seen).lower()
    assert "no entries pass the filter" in text and "today's set" in text and "filter: calm" in text
    seen.clear()
    few = D.view(rows=D.entries([(1883, "A library opens.")]))
    few.facts.update(few=True)
    scene(few).render(D.NOW)
    assert "only 1 entry today after the filter" in " | ".join(seen)


def test_extremes_draw(monkeypatch):
    rows = D.entries([(-4000, "word " * 80), (1, "x" * 400), (2026, "Now.")])
    for i in range(3):
        scene(D.view(rows=rows)).render(D.NOW + 120 * i)
    scene(D.view(rows=[{"year": None, "kind": "holiday", "text": "Town Library Day"}])).render(D.NOW)
    for size in ((1280, 720), (3840, 2160), (720, 1280), (320, 200)):
        assert scene(D.view(), size).render(D.NOW).size == size


def test_only_what_changes_is_redrawn():
    sc = scene(D.view())
    sc.render(D.NOW)
    before = dict(sc.drawn)
    sc.render(D.NOW + 2)
    changed = {k for k, v in sc.drawn.items() if v != before.get(k)}
    assert changed <= {"turn"}, changed


def test_the_bar_fills_over_the_whole_turn():
    v = D.view()
    sc = scene(v)
    start = D.NOW - D.NOW % 120
    assert [sc.model(v, start + s)[4] for s in (0, 30, 60, 119)] == [0, 15, 30, 59]


@pytest.mark.parametrize("year", [1957, None])
def test_text_stays_above_the_dots(monkeypatch, year):
    """#956: four lines must not reach the row of dots (its top is at 723)."""
    from ttywall.render.gfx import onthisday

    drawn: list[tuple[float, float]] = []
    old = onthisday.para
    monkeypatch.setattr(onthisday, "para", lambda c, x, y, s, size, col, room, lines: (
        drawn.extend((y + i * size * 1.3, size) for i in range(min(lines, len(onthisday.wrap(c, s, size, room))))) if x == 64
        else None, old(c, x, y, s, size, col, room, lines)))
    for n in range(20, 80, 3):
        scene(D.view(rows=[{"year": year, "kind": "event", "text": "signal " * n}])).render(D.NOW)
    assert drawn and max(base + size * 0.25 for base, size in drawn) < 723
