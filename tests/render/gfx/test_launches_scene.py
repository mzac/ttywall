"""The "Rocket launches" page (#820) from synthetic data: what it shows, its states and what it redraws."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import launches_data as D  # noqa: E402
from ttywall.core.pagescenes import normalise, text_boxes  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render import gfx  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402
from ttywall.render.gfx.launches import rail_points  # noqa: E402
from ttywall.render import launchesmodel as M  # noqa: E402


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
    sc = gfx.make_scene("launches", *size, fmt="xrgb8888", source="launches")
    sc.set_data(view)
    return sc


def shown(monkeypatch, view, t=D.NOW) -> str:
    seen = words(monkeypatch)
    scene(view).render(t)
    return " | ".join(seen)


def test_options_and_text_version():
    o = normalise({"scene": "launches", "source": "ll"})
    assert o["source"] == "ll" and o["tz"] == "" and o["alerts"] is True
    assert [b["widget"] for b in text_boxes({"scene": "launches", "source": "ll"})] == ["ll.next", "ll.list"]
    with pytest.raises(ValueError):
        normalise({"scene": "launches"})


def test_the_next_launch_with_credit(monkeypatch):
    text = shown(monkeypatch, D.view())
    assert "T−00:42:17" in text and "Kestrel 9" in text and "LAUNCH IN 42 MIN" in text and "14:00" in text
    assert "Launch data: The Space Devs, Launch Library 2" in text and "NOW" in text
    assert "no alarms" not in text.lower()


def test_through_zero(monkeypatch):
    go = D.at(23, 14, 0)
    assert "T−00:00:01" in shown(monkeypatch, D.view(now=go - 1), go - 1)
    text = shown(monkeypatch, D.view(now=go + 5), go + 5)
    assert "T+00:00:05" in text and "NO REPORT YET" in text and "launched" not in text.lower()
    assert "TIME PASSED" not in shown(monkeypatch, D.view(now=go - 1), go - 1)
    assert "LAUNCHED" in shown(monkeypatch, D.view(now=go + 60, status="success"), go + 60)


def test_a_moved_time_is_struck_through(monkeypatch):
    struck: list = []
    from ttywall.render.gfx import pagekit
    real = pagekit.strike
    monkeypatch.setattr(pagekit, "strike", lambda *a: (struck.append(a), real(*a))[1])
    text = shown(monkeypatch, D.view(was=D.at(23, 13, 30)))
    assert "13:30" in text and len(struck) == 2          # the next launch and the fourth of the list


@pytest.mark.parametrize("view,expect", [
    (D.view(state=SourceState.FAILED), "feed not read lately"),
    (D.view(status="hold"), "HOLD"),
    (D.view(launches=[], filtered="crewed only"), "No launch passes the filter"),
    (None, "Source not found"),
])
def test_states_are_said(monkeypatch, view, expect):
    assert expect.lower() in shown(monkeypatch, view).lower()


def test_old_data_has_no_countdown(monkeypatch):
    text = shown(monkeypatch, D.view(state=SourceState.FAILED))
    assert "T−--:--:--" in text and "00:42" not in text and "LAUNCH IN" not in text


def test_rail_points():
    x = M.model(D.view(), D.NOW).launches[0]
    at = lambda t: 352 + 1504 * (t + 3600) / 4320  # noqa: E731
    assert [w for _, w, _ in rail_points(x, at)] == ["Fuelling", "Go / no-go poll", "LIFTOFF", "Orbit"]
    bare = M.Launch("a", "R", net=D.NOW, window_end=D.NOW + 600)
    assert [w for _, w, _ in rail_points(bare, at)] == ["LIFTOFF", "Window closes"]


def test_extremes_draw():
    long = D.rows(rocket="R" * 60, mission="m" * 90, about="word " * 40, status="tbc")
    for v in (D.view(launches=long), D.view(launches=long[:1]), D.view(hour_format="12h"),
              D.view(precision="month", status="tbd"), D.view(precision="hour", net=D.at(23, 20, 0)),
              D.view(net=D.at(29, 14, 0), lat=None)):
        scene(v).render(D.NOW)
    for size in ((1280, 720), (3840, 2160), (720, 1280), (320, 200)):
        assert scene(D.view(), size).render(D.NOW).size == size


def test_only_what_changes_is_redrawn():
    sc = scene(D.view())
    sc.render(D.NOW)
    before = dict(sc.drawn)
    sc.render(D.NOW + 1)
    changed = {k for k, v in sc.drawn.items() if v != before.get(k)}
    assert changed == {"count"}, changed


def test_a_long_rocket_name_shrinks_before_it_is_cut(monkeypatch):
    rows = D.rows()
    rows[1]["rocket"], rows[1]["site"] = "Long March 6A", "A launch site with a name far too long for its line"
    text = shown(monkeypatch, D.view(launches=rows, hour_format="12h"))
    assert "Long March 6A" in text and "far too long for its line" not in text        # not under the status pill


def test_the_end_of_the_window_is_not_cut_with_the_12_hour_clock(monkeypatch):
    text = shown(monkeypatch, D.view(net=D.at(23, 18, 59), window_end=D.at(23, 23, 10), hour_format="12h"))
    assert "window to 11:10 PM" in text
