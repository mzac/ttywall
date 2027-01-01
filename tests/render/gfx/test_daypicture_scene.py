"""The day as a picture (#827): golden pictures (``UPDATE_GOLDEN=1`` writes them), the same data gives the same
picture, what is drawn again, and its abnormal states. An invented week at an invented place."""
from __future__ import annotations

import os
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("PIL")

from PIL import Image, ImageChops  # noqa: E402

from tests.render.gfx import daypicture_data as D  # noqa: E402
from ttywall.core import daypictureopts, pagescenes  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402

GOLDEN = Path(__file__).with_name("golden")
UTC = timezone.utc


def golden(img: Image.Image, name: str) -> None:
    path = GOLDEN / f"{name}.webp"
    small = img.convert("RGB")
    if os.environ.get("UPDATE_GOLDEN"):
        small.save(path, "WEBP", lossless=True, quality=100, method=6)
    with Image.open(path) as want:
        hist = ImageChops.difference(small, want.convert("RGB")).convert("L").histogram()
    assert sum(hist[33:]) / (small.width * small.height) < 0.002, name


def words(monkeypatch, **kw) -> str:
    seen: list[str] = []
    real = wx.C.text

    def text(self, x, y, s, *a, **k):
        seen.append(str(s))
        return real(self, x, y, s, *a, **k)

    monkeypatch.setattr(wx.C, "text", text)
    D.picture(**kw)
    return " | ".join(seen)


def test_golden_of_a_day_with_problems():
    golden(D.picture(w=1280, h=720), "daypicture-today-1280x720")
    kept, rows = D.storm()
    golden(D.picture(w=1280, h=720, kept=kept, rows=rows, day=1), "daypicture-storm-1280x720")


def test_golden_of_a_clock_change_day():
    """29 March 2026 in Berlin has no 02:00 to 03:00: nothing is drawn there, not even a grey stub."""
    tz = "Europe/Berlin"
    d = D.day(date(2026, 3, 29), 8.0, 4.0, 0.3, 10)
    for i in range(24, 36):                         # what was never there
        d.ran[i] = 0
        for v in d.values.values():
            v[i] = -32768
    now = datetime(2026, 3, 30, 9, 0, tzinfo=UTC).timestamp()
    golden(D.picture(now, 1280, 720, kept={"2026-03-29": d}, rows=(), home=(50.0, 10.0), day=1, tz=tz),
           "daypicture-clockchange-1280x720")


def test_the_same_data_gives_the_same_picture():
    assert D.picture(w=640, h=360).tobytes() == D.picture(w=640, h=360).tobytes()


def test_the_page(monkeypatch):
    out = words(monkeypatch)
    for s in ("Today as a picture", "Tuesday", "22 December", "now", "Mon 21", "1 warning", "0 to 5 °C", "Sun 20"):
        assert s in out, s
    assert "NO ALARMS" not in out.upper()


def test_one_kept_day(monkeypatch):
    kept, rows = D.storm()
    out = words(monkeypatch, kept=kept, rows=rows, day=1)
    for s in ("A day as a picture", "Monday 21 December", "ups-rack", "17:40 to 19:05", "messages on the wall at 3 times"):
        assert s in out, s
    assert "nothing kept for that day" in words(monkeypatch, kept={}, day=3)


def test_stale_failed_and_no_place(monkeypatch):
    for state in (SourceState.STALE, SourceState.FAILED):
        assert "no current data from weather" in words(monkeypatch, state=state)
    assert "the source gives no place" in words(monkeypatch, home=None)


def test_only_what_changed_is_drawn_again():
    sc = D.gfx.make_scene("daypicture", 640, 360, fmt="xrgb8888", source="weather", tz="UTC")
    sc.set_data(D.view())
    sc.set_home(D.HOME)
    sc.set_record(D.record())
    sc.render(D.NOW)
    first = dict(sc.drawn)
    sc.set_record(D.record())
    sc.render(D.NOW + 60)                        # a minute later: the clock, nothing else
    assert {k: v - first[k] for k, v in sc.drawn.items() if v != first[k]} == {"head": 1}
    sc.set_record(D.record(D.NOW + 300))
    sc.render(D.NOW + 300)                       # the next stroke: today
    assert sc.drawn["today"] == 2 and sc.drawn["week"] == sc.drawn["yesterday"] == 1


@pytest.mark.parametrize("size", [(1280, 720), (480, 270), (1080, 1920), (3840, 2160)])
def test_sizes_and_twelve_hours(size):
    assert D.picture(w=size[0], h=size[1], hour_format="12h", day=0).size == size


def test_the_hours_of_the_ring_follow_the_clock_format(monkeypatch):
    assert "12 PM | 6 PM" in words(monkeypatch, hour_format="12h")


def test_without_anything_recorded():
    assert D.picture(w=640, h=360, kept={}).size == (640, 360)
    assert D.picture(w=640, h=360, kept={}, keep_days=1).size == (640, 360)


def test_options_and_text_version():
    o = daypictureopts.normalise({"source": "wx", "inputs": {"solar": "roof.pv_w", "load": "roof.load_w"}})
    assert (o["keep_days"], o["day"], o["temp_min"], o["temp_max"], o["power_max"]) == (6, 0, -10, 35, 7)
    assert o["inputs"] == (("load", "roof.load_w"), ("solar", "roof.pv_w"))
    for bad in ({}, {"source": "a", "inputs": {"colour": "a.b"}}, {"source": "a", "inputs": {"solar": "a"}},
                {"source": "a", "keep_days": 8}, {"source": "a", "temp_min": 20, "temp_max": 21},
                {"source": "a", "tz": "Moon/Base"}):
        with pytest.raises(ValueError):
            daypictureopts.normalise(bad)
    g = {"scene": "daypicture", "source": "wx", "inputs": {"solar": "roof.pv_w"}}
    assert pagescenes.sources_of(g) == {"wx", "roof"}
    boxes = pagescenes.text_boxes(g)
    assert [b["widget"] for b in boxes] == ["timeline", "value"]
    assert [(v["source"], v["fact"]) for v in boxes[1]["options"]["values"]] == \
        [("wx", "temperature"), ("wx", "wind"), ("wx", "rain_today"), ("roof", "pv_w")]
