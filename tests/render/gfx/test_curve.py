"""The curve card of the source pages (#806): the modes, holes in the data, days of 23 and 25 hours, the parts that
are drawn again, and golden pictures (``UPDATE_GOLDEN=1`` writes them). Synthetic data only."""
from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("PIL")

from PIL import Image, ImageChops  # noqa: E402

from tests.render.gfx import curve_data as D  # noqa: E402
from ttywall.render.gfx import pagekit as P  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402

GOLDEN = Path(__file__).with_name("golden")


def differing(a: Image.Image, b: Image.Image, by: int = 32) -> float:
    """The share of pixels that differ by more than ``by`` (FreeType versions differ a little at the edges)."""
    hist = ImageChops.difference(a.convert("RGB"), b.convert("RGB")).convert("L").histogram()
    return sum(hist[by + 1:]) / (a.width * a.height)


def ops(curve: P.Curve, **kw: object) -> list[tuple]:
    return P._curve_ops(0, 0, 900, 400, "x", curve, None, "ok", bool(kw.get("night")))


def words(curve: P.Curve) -> list[str]:
    return [op[3] for op in ops(curve) if op[0] == "text"]


@pytest.mark.parametrize("w,h", [(1920, 1080), (1280, 720)])
def test_golden(w, h):
    img = D.CurvesScene(w, h, fmt="xrgb8888").render(0.0)
    path = GOLDEN / f"curve-{w}x{h}.webp"
    if os.environ.get("UPDATE_GOLDEN"):
        img.save(path, "WEBP", lossless=True, quality=100, method=6)
    with Image.open(path) as want:
        assert differing(img, want) < 0.002


def test_nothing_is_under_the_smallest_size():
    for make in (D.stacked, D.banded, D.forecast, D.dense):
        for op in ops(make()):
            if op[0] == "text":
                assert op[4] >= P.CURVE_TEXT


def test_holes_and_missing_values_are_gaps():
    pts = ((0, 1.0), (10, 1.0), (20, None), (30, 2.0), (40, 2.0), (200, 3.0), (210, 3.0))
    assert [[t for t, _ in r] for r in P._runs(pts, None)] == [[0, 10], [30, 40], [200, 210]]
    assert len(P._runs(pts, 1000)) == 2


def test_a_stack_has_a_gap_where_a_lower_series_is_missing():
    (_, low), (base, high) = P._stack([((0, 1.0), (1, None), (2, 1.0)), ((0, 2.0), (1, 2.0), (2, -5.0))])
    assert low == ((0, 1.0), (1, None), (2, 1.0))
    assert high == ((0, 3.0), (1, None), (2, 1.0)) and base[1][1] is None       # never counted as zero


def test_series_of_a_different_step_still_stack():
    fine = tuple((float(t), 1.0) for t in range(0, 7201, 300))
    hourly = ((0.0, 2.0), (3600.0, 4.0), (7200.0, 2.0))
    _, (_, top) = P._stack([fine, hourly])
    assert len(top) == len(fine) and dict(top)[1800.0] == 4.0 and dict(top)[3600.0] == 5.0


def test_a_value_that_is_no_number_is_a_gap_too():
    nan = float("nan")
    pts = tuple((D.NOW - 3600 + i * 600, nan if i in (3, 6) else 2.0) for i in range(7))
    for stacked in (True, False):
        curve = P.Curve((P.Series(pts, wx.COLD),), D.NOW - 3600, D.NOW, now=D.NOW, stacked=stacked, peak=True)
        assert "now" in words(curve) and not any("nan" in w for w in words(curve))
        assert len([op for op in ops(curve) if op[0] == ("poly" if stacked else "line")
                    and (stacked or op[2] == wx.COLD)]) == 2


@pytest.mark.parametrize("limits", [{"vmin": 5.0}, {"vmax": -5.0}, {"vmin": 0.0, "vmax": 0.0}])
def test_a_fixed_limit_beyond_every_value_still_draws(limits):
    pts = tuple((D.NOW - 600 + i * 60, -0.3 + i / 100) for i in range(11))
    assert words(P.Curve((P.Series(pts, wx.COLD),), D.NOW - 600, D.NOW, now=D.NOW, **limits))


def test_value_labels_do_not_run_into_each_other_on_a_low_card():
    at = [op[2] for op in P._curve_ops(0, 0, 900, 200, "x", D.stacked(), None, "ok", False)
          if op[0] == "text" and op[6] == "rs" and op[3] != "GW"]
    assert len(at) >= 2 and all(a - b >= P.CURVE_TEXT for a, b in zip(at, at[1:]))


def test_the_now_line_does_not_strike_through_the_peak_and_the_day_is_named():
    for make in (D.banded, D.forecast):
        got = ops(make())
        now = next(op[1][0][0] for op in got if op[0] == "line" and op[2] == wx.TXT and op[3] == 2)
        for op in got:
            if op[0] == "text" and op[3].startswith(("peak", "low")):
                assert abs(op[1] - now) > P._text_width(op[3], op[4], True) / 2
    assert any(w.startswith("peak") and "Sat 13:15" in w for w in words(D.banded()))


@pytest.mark.parametrize("month,day,hours,twice", [(3, 29, 23, []), (10, 25, 25, ["02:00"])])
def test_days_of_a_clock_change(month, day, hours, twice):
    t0, t1 = D.clock_change(month, day)
    assert (t1 - t0) / 3600 == hours
    curve = P.Curve((), t0, t1, tz="Europe/Brussels")
    ticks = P._time_ticks(curve, ZoneInfo(curve.tz))
    labels = [s for _, s, _ in ticks]
    assert labels[0] == labels[-1] == "00:00" and "03:00" in labels
    two_hourly = P._time_ticks(P.Curve((), t0, t0 + 6 * 3600, tz="Europe/Brussels"), ZoneInfo("Europe/Brussels"))
    short = [s for _, s, _ in two_hourly]
    assert [s for s in set(short) if short.count(s) > 1] == twice
    assert ("02:00" in short) == bool(twice)          # the skipped hour is not on the axis


def test_time_labels():
    assert "1 PM" not in words(D.forecast()) and "12 PM" in words(D.forecast())
    assert "12:00" in words(D.stacked())
    assert "Today" in words(D.banded())


def test_value_at_the_head_only_when_it_is_current():
    pts = tuple((D.NOW - 3600 + i * 600, 2.0) for i in range(7))
    curve = P.Curve((P.Series(pts, wx.COLD),), D.NOW - 7200, D.NOW + 7200, unit="m", now=D.NOW)
    assert "2.00 m" in words(curve)
    old = P.Curve((P.Series(pts, wx.COLD),), D.NOW - 7200, D.NOW + 7200, unit="m", now=D.NOW + 3600)
    assert "2.00 m" not in words(old) and "now" in words(old)


def test_no_data_says_so_and_draws_no_zero():
    curve = P.Curve((P.Series(((D.NOW, None),), wx.COLD, "Level"),), D.NOW - 60, D.NOW, unit="m")
    assert words(curve) == [curve.empty]


def test_night_look_dashes_the_second_line():
    assert len([op for op in ops(D.stacked(), night=True) if op[0] == "line"]) > \
        len([op for op in ops(D.stacked()) if op[0] == "line"])


class Parts(P.PartsScene):
    bump = 0.0

    def model(self, view, t):
        return self.bump

    def parts(self, bump):
        return self.curve_parts("day", (32, 124, 1856, 600), "Today", D.stacked(bump=bump))


class Whole(P.PageScene):
    def model(self, view, t):
        return 0

    def draw(self, c, model):
        P.curve_card(c, 32, 124, 1856, 600, "Today", D.stacked())


@pytest.mark.parametrize("w,h", [(1920, 1080), (1280, 720), (1000, 563)])
def test_parts_meet_without_a_seam_and_only_the_head_is_drawn_again(w, h):
    sc = Parts(w, h, fmt="xrgb8888")
    first = sc.render(0.0)
    assert sc.drawn == {"day.0": 1, "day.1": 1, "day.2": 1}
    assert differing(first, Whole(w, h, fmt="xrgb8888").render(0.0), 24) < 0.001
    sc.bump = 1.0                                     # a new value at the head, the axes stay
    second = sc.render(1.0)
    assert sc.drawn == {"day.0": 1, "day.1": 2, "day.2": 1}
    assert ImageChops.difference(first, second).getbbox() is not None
