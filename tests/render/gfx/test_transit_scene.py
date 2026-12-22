"""The transit departure board (#742): the model read from the source's view, the page scene and the box picture at
several sizes, the states (late, cancelled, no current data) and the shared page kit. Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx.transit_data import ALERTS, DISRUPTED, NORMAL, NOW, view  # noqa: E402
from ttywall.core import pagescenes  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render import transitmodel as TM  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx import pagekit as P  # noqa: E402
from ttywall.render.gfx.transit import box_picture  # noqa: E402

FOUR = DISRUPTED + [("3300", "Old Market", [("N2", "Quarry Hill " * 6, 4, 7), ("A-very-long-route-name", "x", 11, 0)]),
                    ("4400", "4400", [])]


def scene(v, w=1280, h=720, **kw):
    s = make_scene("transit", w, h, fmt="rgb565", **kw)
    s.set_data(v)
    return s


def test_model_reads_late_cancelled_and_minutes():
    b = TM.board(view(DISRUPTED, ALERTS), NOW)
    mill, harbour = b.stops
    assert mill.name == "Mill Lane" and mill.rows[0].cancelled and mill.rows[0].level == "crit" and mill.next_running == 9
    assert mill.rows[1].late and mill.rows[1].time == "07:51" and mill.rows[1].scheduled == "07:45"
    assert not mill.rows[2].late and mill.rows[2].delay == 3
    assert harbour.rows[0].mins == 14 and harbour.rows[3].delay is None
    assert [a.level for a in b.alerts] == ["crit", "info"] and b.alerts[1].routes == ("T1", "T3")
    hash(b)
    later = TM.board(view(DISRUPTED), NOW + 10 * 60)          # past departures go, minutes count down
    assert [r.route for r in later.stops[0].rows] == ["4", "N2", "4"] and later.stops[0].rows[0].mins == 7
    assert TM.board(view(), NOW, hour_format="12h", tz="Europe/Berlin").stops[0].rows[0].time == "9:45"
    assert [s.id for s in TM.board(view(), NOW, stops=("2210", "nope")).stops] == ["2210"]


@pytest.mark.parametrize("state", [SourceState.STALE, SourceState.FAILED, SourceState.AUTH_FAILED])
def test_no_departures_of_a_feed_that_is_not_current(state):
    b = TM.board(view(DISRUPTED, ALERTS, state=state), NOW)
    assert b.state and b.departures == 0 and not b.alerts and [s.name for s in b.stops] == ["Mill Lane", "Harbour Square"]
    assert TM.board(None, NOW).state == "source not found"
    scene(view(state=state)).render(NOW)
    box_picture(b, 640, 360)


def test_scene_draws_again_only_when_the_picture_changes():
    s = scene(view())
    a = s.render(NOW - 20)                                   # 07:41: every departure is a whole minute and some
    assert a.size == (1280, 720) and a.mode == "RGB"
    assert s.render(NOW - 5) is a and s.builds == 1
    s.set_data(view())
    assert s.render(NOW - 5) is a
    b = s.render(NOW + 60)                                   # a minute on: other minutes and clock
    assert s.builds == 2 and ImageChops.difference(a, b).getbbox()


def test_overlays_key_bar_and_alert_border():
    s = scene(view())
    plain = s.render(NOW)
    s.set_hints((("n", "next page", 0),), "", "")
    s.set_alert(1, 0, flash=False)
    s.set_banner(("warn", "MSG", "synthetic message", False, 1))
    s.set_help((("n", "next page"),))
    assert ImageChops.difference(plain, s.render(NOW)).getbbox()


@pytest.mark.parametrize("stops", [NORMAL[:1], NORMAL, FOUR[:3], FOUR, FOUR + [(str(i), str(i), []) for i in range(9)], []])
@pytest.mark.parametrize("size", [(1920, 1080), (640, 360), (800, 600)])
def test_any_number_of_stops_at_any_size(stops, size, caplog):
    s = scene(view(stops, ALERTS * 3, static=False), *size, title="T" * 40)
    img = s.render(NOW)
    assert img.size == size and "failed" not in caplog.text


@pytest.mark.parametrize("size", [(960, 540), (320, 128), (256, 80), (1900, 340), (400, 900), (8, 8)])
def test_box_at_any_size(size):
    for stops in (NORMAL[:1], DISRUPTED, []):
        b = TM.board(view(stops, ALERTS), NOW)
        assert box_picture(b, *size).size == size
    assert box_picture(TM.board(view(), NOW), *size, max_rows=1).size == size


def test_too_small_and_page_options():
    assert scene(view(), 320, 200).render(NOW).size == (320, 200)
    o = pagescenes.normalise({"scene": "transit", "source": " tr ", "stops": ["1042", "1042"]}, "Europe/Berlin")
    assert o == {"source": "tr", "title": "", "stops": ("1042",), "tz": "Europe/Berlin", "hour_format": "inherit",
                 "alerts": True}
    for bad in ({}, {"source": "a", "title": "x" * 41}, {"source": "a", "stops": "1042"}, {"source": "a", "stops": [""]},
                {"source": "a", "hour_format": "9h"}):
        with pytest.raises(ValueError):
            pagescenes.normalise({"scene": "transit", **bad})


def test_kit_levels():
    assert P.worst(["ok", "warn", "info"]) == "warn" and P.worst([]) == "ok" and P.worst(["warn", "crit"]) == "crit"
    c = P.canvas(400, 100, 1.0)
    for i, level in enumerate(P.LEVELS):
        P.sev_glyph(c, 30 + i * 60, 30, 40, level)
        assert P.badge(c, 10, 70, level, level, 14) == P.badge(c, 10, 70, level, level, 14, solid=False) > 0
    assert P.fit(c, "a long text from a source " * 100, 20, 100).endswith("…") and P.fit(c, "abc", 20, 1) == ""


def test_text_of_the_feed_is_untrusted(caplog):
    s = scene(view([("a\nb", "Mill\nLane", [("4\n\x1b[2J", "North\r\nfield\x00", 3, 0)])],
                   [("warn", "no\nservice", "4\n5,6", "head\nline", "detail\nline")]))
    s.render(NOW)
    assert "failed" not in caplog.text
    b = TM.board(s._view, NOW)
    d = b.stops[0].rows[0]
    assert (b.stops[0].name, d.route, d.dest) == ("Mill Lane", "4 [2J", "North field") and b.alerts[0].head == "head line"


def test_wrong_source_or_stop_is_not_a_quiet_board():
    assert TM.board(view(), NOW, stops=("nope",)).state == "none of these stops in the source"
    assert TM.board(view([]), NOW).state == "source has no stops"
    assert TM.board(view(feed_age=0), NOW).feed_age is None


def test_model_is_read_once_a_second():
    s = scene(view())
    calls = []
    read = s.model
    s.model = lambda v, t: calls.append(t) or read(v, t)
    for i in range(10):
        s.render(NOW + i / 20)
    assert len(calls) == 1
    s.set_data(view())
    s.render(NOW + 0.6)
    s.render(NOW + 1)
    assert len(calls) == 3
