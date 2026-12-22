"""The Starlink dish page (#746): the model read from the source's view, the page scene and the box picture at several
sizes, the states (searching, no current data, wrong source) and the shared time axis. Synthetic data only."""
from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx.starlink_data import NOW, view  # noqa: E402
from tests.render.gfx.transit_data import view as transit_view  # noqa: E402
from ttywall.core import pagescenes  # noqa: E402
from ttywall.core.severity import Severity  # noqa: E402
from ttywall.core.state import Item, SourceState, SourceView  # noqa: E402
from ttywall.render import starlinkmodel as SM  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx.starlink import box_picture  # noqa: E402


def scene(v, w=1280, h=720, **kw):
    s = make_scene("starlink", w, h, fmt="rgb565", **kw)
    s.set_data(v)
    return s


def test_model_of_the_healthy_and_the_obstructed_dish():
    d = SM.dish(view(), NOW)
    assert not d.reason and d.state == "connected" and d.link_level == "ok" and d.level == "ok" and not d.alerts
    assert d.outages[0].ago == 3 * 3600 + 720 and not d.outages[0].now and len(d.samples) == 120
    hash(d)
    d = SM.dish(view(True), NOW)
    assert d.state == "searching" and d.cause == "obstructed" and d.for_s == 480 and d.level == "crit"
    assert d.latency is None and d.outages[0].now and not d.outages[1].now
    assert d.alerts == (("warn", "thermal throttling"), ("info", "software update pending"))
    assert len(d.bands) == 3 and d.bands[-1][1] == 1.0


def test_one_time_axis_with_gaps():
    v = view(True)
    d = SM.dish(v, NOW)
    assert d.samples[-1].x == 1.0 and d.samples[-1].latency is None and d.samples[-1].down == 0.0
    at = list(v.facts["history_at"])
    del_from, del_to = 40, 60                 # polls that never happened: a hole, not a shorter hour
    facts = {f"history_{k}": [x for i, x in enumerate(v.facts[f"history_{k}"]) if not del_from <= i < del_to]
             for k in ("at", "down", "up", "latency", "loss")}
    d = SM.dish(view(True, **facts), NOW)
    assert len(d.samples) == 100 and not d.samples[40].joined and d.samples[41].joined
    assert d.samples[40].x == pytest.approx((at[60] - at[-1]) / 3600 + 1, abs=1e-4)
    # a source that stopped: its samples drift left and nothing is drawn as current
    d = SM.dish(view(state=SourceState.FAILED), NOW + 900)
    assert d.reason == "the dish cannot be reached" and 0.7 < d.samples[-1].x < 0.76
    assert d.down is None and d.outages is None and d.state == "unknown" and d.level == "unknown"


@pytest.mark.parametrize("state", [SourceState.STALE, SourceState.FAILED, SourceState.AUTH_FAILED])
def test_no_current_values_of_a_source_that_is_not_fresh(state, caplog):
    d = SM.dish(view(True, state=state), NOW)
    assert d.reason and d.obstruction is None and not d.alerts
    scene(view(state=state)).render(NOW)
    box_picture(d, 640, 360)
    assert "failed" not in caplog.text


def test_wrong_or_missing_source_is_not_a_healthy_dish():
    assert SM.dish(None, NOW).reason == "source not found"
    assert SM.dish(transit_view(), NOW).reason == "not a starlink source"
    assert SM.dish(transit_view(), NOW).level == "unknown"


def test_text_and_numbers_of_the_dish_are_untrusted(caplog):
    v = view(True, cause="a\nb\x1b[2J", hardware="h\r\nw", software="x" * 500, alerts=["new\nalert", "roaming"],
             down_mbps=float("nan"), up_mbps="fast", latency_ms=1e12, loss_pct=True,
             outages=[{"at": NOW - 60, "dur": 30, "cause": "no\nway"}, "junk", {"at": None}])
    d = SM.dish(v, NOW)
    assert d.cause == "a b [2J" and d.hardware == "h w" and d.down is None and d.up is None and d.loss is None
    assert [a[1] for a in d.alerts] == ["new alert", "roaming"] and d.outages[0].cause == "no way"
    for size in ((1920, 1080), (640, 360)):
        scene(v, *size).render(NOW)
    box_picture(d, 960, 540)
    assert "failed" not in caplog.text


@pytest.mark.parametrize("size", [(1920, 1080), (640, 360), (800, 600)])
def test_page_at_any_size(size, caplog):
    for v in (view(), view(True), view(down_mbps=900.0, loss_pct=60.0, obstruction_pct=55.0), None):
        assert scene(v, *size, title="T" * 40).render(NOW).size == size
    assert "failed" not in caplog.text


@pytest.mark.parametrize("size", [(960, 540), (320, 128), (256, 80), (1900, 340), (400, 900), (8, 8)])
def test_box_at_any_size(size):
    for v in (view(), view(True), None):
        assert box_picture(SM.dish(v, NOW, history=False), *size).size == size


@pytest.mark.parametrize("size", [(960, 540), (480, 270), (320, 128)])
def test_box_never_hides_a_problem_alert(size):
    """A small box has no row for the alerts: the alert replaces the uptime, and the border shows its level."""
    v = view(alerts=["thermal_shutdown"], uptime=None)
    v = SourceView("dish", (*v.items, Item("alert/thermal_shutdown", "", Severity.CRIT, "")), v.facts, v.status, NOW)
    d = SM.dish(v, NOW, history=False)
    assert d.state == "connected" and d.alerts == (("crit", "thermal shutdown"),)
    hot, calm, no_words = (box_picture(x, *size) for x in (d, replace(d, alerts=()), replace(d, alerts=(("crit", ""),))))
    box = ImageChops.difference(hot, calm).getbbox()
    assert box[0] < 10 and box[2] > size[0] - 10                            # the border
    assert ImageChops.difference(hot, no_words).getbbox()                   # and the words


def test_scene_draws_again_only_when_the_picture_changes():
    s = scene(view())
    a = s.render(NOW)
    assert s.render(NOW + 5) is a and s.builds == 1
    s.set_data(view())
    assert s.render(NOW + 6) is a
    s.set_data(view(True))
    assert ImageChops.difference(a, s.render(NOW + 7)).getbbox() and s.builds == 2


def test_page_options():
    o = pagescenes.normalise({"scene": "starlink", "source": " dish "}, "Europe/Berlin")
    assert o == {"source": "dish", "title": "", "tz": "Europe/Berlin", "hour_format": "inherit", "alerts": True}
    for bad in ({}, {"source": "a", "title": "x" * 41}, {"source": "a", "hour_format": "9h"}):
        with pytest.raises(ValueError):
            pagescenes.normalise({"scene": "starlink", **bad})
    boxes = pagescenes.text_boxes({"scene": "starlink", "source": "dish"})
    assert [b["widget"] for b in boxes] == ["dish.status", "dish.outages", "dish.problems"]
