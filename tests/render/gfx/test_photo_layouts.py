"""The layouts of the photo page (#905 step 3): which layout a photo gets, pairs, the frame with its clock panel, the
night and the dithering, on wide and upright screens."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from ttywall.core import photoopts  # noqa: E402
from ttywall.core.photos import PhotoFrame, PhotoState, is_panorama, pairable  # noqa: E402
from ttywall.core.state import SourceState, SourceStatus, SourceView  # noqa: E402
from ttywall.plugins._weather import daylight  # noqa: E402
from ttywall.plugins.base import Photo  # noqa: E402
from ttywall.render import gfx  # noqa: E402
from ttywall.render.gfx.photos import (MATS, NIGHT, _symbol, compose, compose_frame, dither, fills, frame_areas,  # noqa: E402
                                       night_now)
from ttywall.render.gfx.truecolour import to_native  # noqa: E402

RED, GREEN = (200, 40, 40), (40, 200, 40)
T = datetime(2026, 12, 30, 9, 24, 10, tzinfo=timezone.utc).timestamp()


def card(w, h, colour=RED):
    return Image.new("RGB", (w, h), colour)


@pytest.mark.parametrize("size,filled", [((3000, 2000), True), ((1600, 900), True), ((2100, 1000), True),
                                         ((1600, 1200), False), ((2000, 3000), False), ((4800, 1000), False),
                                         ((320, 180), False), ((900, 600), False)])
def test_only_up_to_18_percent_is_cut_and_small_or_long_photos_never_fill(size, filled):
    assert fills(card(*size), 1920, 1080) is filled


def test_which_photos_make_a_pair():
    wide, upright_screen = 16 / 9, 9 / 16
    assert pairable(1080, 1440, wide) and pairable(1000, 1500, wide) and pairable(1000, 1000, wide)
    assert not pairable(1440, 960, wide) and not pairable(400, 500, wide) and not pairable(500, 1440, wide)
    assert pairable(1440, 960, upright_screen) and pairable(1440, 1080, upright_screen)
    assert not pairable(1080, 1440, upright_screen)
    assert is_panorama(2400, 1000) and is_panorama(1000, 2400) and not is_panorama(2000, 1000)


def test_a_very_small_photo_is_enlarged_at_most_one_and_a_half_times():
    rects = []
    compose(card(320, 480), 1920, 1080, "auto", "blur", rects=rects)
    assert rects == [(720, 180, 480, 720)]


def test_a_panorama_is_whole_and_full_width():
    rects = []
    compose(card(1440, 400), 1920, 1080, "auto", "blur", rects=rects)
    assert rects[0][0] == 0 and rects[0][2] == 1920 and rects[0][3] < 600


def test_pair_halves_when_little_is_cut():
    rects = []
    out = compose(card(1080, 1440), 1920, 1080, "auto", "blur", card(1080, 1440, GREEN), rects)     # 3:4: 16 %
    assert rects == [(0, 0, 956, 1080), (964, 0, 956, 1080)]
    assert out.getpixel((5, 5)) == RED and out.getpixel((1915, 1075)) == GREEN and out.getpixel((960, 500)) == (0, 0, 0)


def test_pair_whole_when_halves_would_cut_too_much():
    rects = []
    out = compose(card(1000, 1500), 1920, 1080, "pair", "black", card(1000, 1500, GREEN), rects)     # 2:3
    (ax, ay, aw, ah), (bx, by, bw, bh) = rects
    assert (ay, ah, aw) == (by, bh, bw) == (60, 960, 640) and bx - (ax + aw) == 60
    assert out.getpixel((5, 5)) == (0, 0, 0) and out.getpixel((ax + 5, ay + 5)) == RED
    blur = compose(card(1000, 1500), 1920, 1080, "pair", "blur", card(1000, 1500, GREEN))
    left, right = blur.getpixel((20, 540)), blur.getpixel((1900, 540))
    assert left[0] > left[1] and right[1] > right[0]                      # one blurred copy running into the other


@pytest.mark.parametrize("background", ["blur", "black", "mat", "mat-dark"])
def test_an_upright_screen_stacks_two_wide_photos(background):
    rects = []
    out = compose(card(1440, 960), 1080, 1920, "auto", background, card(1440, 960, GREEN), rects)
    (ax, ay, aw, ah), (bx, by, bw, bh) = rects
    assert out.size == (1080, 1920) and aw == bw and ax == bx and by > ay + ah
    assert out.getpixel((540, ay + ah // 2)) == RED and out.getpixel((540, by + bh // 2)) == GREEN


@pytest.mark.parametrize("w,h", [(1920, 1080), (1080, 1920), (1280, 720), (1440, 1080), (640, 360), (360, 640)])
def test_frame_keeps_the_photo_clear_of_the_panel(w, h):
    (ax, ay, aw, ah), (px, py, pw, ph) = frame_areas(w, h)
    assert aw * ah + pw * ph == w * h
    for size in ((1500, 1000), (1000, 1500), (4000, 900), (200, 200)):
        rects = []
        out = compose_frame(card(*size), w, h, "blur", rects)
        x, y, rw, rh = rects[0]
        assert out.size == (w, h) and x >= ax and y >= ay and x + rw <= ax + aw and y + rh <= ay + ah
        assert out.getpixel((px + pw // 2, py + ph // 2))[0] < 90          # the photo's blur, at 30 %


def test_frame_on_1920x1080_is_as_drawn():
    assert frame_areas(1920, 1080) == ((0, 0, 1440, 1080), (1440, 0, 480, 1080))
    assert frame_areas(1080, 1920) == ((0, 0, 1080, 1620), (0, 1620, 1080, 300))


def view(facts=None, state=SourceState.FRESH):
    return SourceView("wx", (), facts or {}, SourceStatus(state=state, last_ok=T - 60, since=T), T)


def frame(seq=1, size=(1500, 1000)):
    return PhotoFrame(card(*size), Photo(f"p{seq}", taken=1718000000.0), seq)


def scene(w=1920, h=1080, fmt="xrgb8888", **kw):
    sc = gfx.make_scene("photos", w, h, fmt=fmt, source="album", tz="UTC", **kw)
    sc.set_data(view())
    sc.set_photos(PhotoState(frame(), 3, 1))
    return sc


def changed(a, b):
    from PIL import ImageChops

    return ImageChops.difference(a, b).getbbox()


@pytest.mark.parametrize("w,h", [(1920, 1080), (1080, 1920)])
@pytest.mark.parametrize("hf", ["24h", "12h"])
@pytest.mark.parametrize("fmt", ["xrgb8888", "rgb565"])
def test_a_new_minute_changes_only_the_panel(w, h, hf, fmt):
    sc = scene(w, h, fmt, layout="frame", hour_format=hf)
    a = sc.render(T)
    assert sc.render(T + 20) is a                                   # the same minute: nothing
    b = sc.render(T + 60)
    box = changed(a, b)
    px, py, pw, ph = frame_areas(w, h)[1]
    assert box and box[0] >= px and box[1] >= py and box[2] <= px + pw and box[3] <= py + ph
    assert sc.composed == 1
    assert (box[2] - box[0]) * (box[3] - box[1]) < pw * ph / 2


def test_the_clock_in_12_and_24_hours_and_the_weather():
    sc = scene(layout="frame", hour_format="12h", weather="wx")
    sc.set_companions({"weather": view({"temperature": -3.2, "temp_unit": "C", "condition_code": "partly_cloudy"})})
    sc.render(T)
    assert sc._model[6] == ("9", "24", "AM", "Wednesday", "30 December", "\u22123°", "partly")
    plain = scene(layout="frame", hour_format="24h")
    a = plain.render(T)
    assert plain._model[6] == ("09", "24", "", "Wednesday", "30 December", "", None)
    assert changed(a, sc.render(T))
    sc.set_companions({"weather": view({"temperature": 5}, SourceState.STALE)})
    sc.render(T + 1)
    assert sc._model[6][5:] == ("", None)                            # no old weather
    later = scene(layout="frame", hour_format="12h")
    later.render(T + 3 * 3600)
    assert later._model[6][:3] == ("12", "24", "PM")


# T is 09:24 UTC; the facts of the two sources as they publish them
_DAYLIGHT = {
    "weatherflow-day": ({"sun_up": True, "sunrise_ts": T - 7200, "sunset_ts": T + 20000}, True),
    "weatherflow-night": ({"sun_up": False, "sunrise_ts": T + 7200, "sunset_ts": T + 30000}, False),
    "weather-day": ({"is_day": True, "sunrise_ts": T - 7200, "sunset_ts": T + 20000}, True),
    "weather-night": ({"is_day": False}, False),
    "before-sunrise": ({"sunrise_ts": T + 60, "sunset_ts": T + 30000}, False),
    "after-sunset": ({"sunrise_ts": T - 30000, "sunset_ts": T}, False),
    "between": ({"sunrise_ts": T, "sunset_ts": T + 60}, True),
    "unknown": ({}, None),
    "sunset-only": ({"sunset_ts": T - 60}, None),
    "old-times": ({"sunrise_ts": T - 9 * 86400, "sunset_ts": T - 9 * 86400 + 30000}, None),
    "not-a-flag": ({"is_day": 0, "sun_up": "no"}, None),
}


@pytest.mark.parametrize("facts,day", list(_DAYLIGHT.values()), ids=list(_DAYLIGHT))
def test_the_weather_symbol_of_the_panel_follows_day_and_night(facts, day):
    assert daylight(facts, T) is day
    for code, sunny, dark in (("clear", "sun", "moon"), ("partly_cloudy", "partly", "partly_night"),
                              ("rain", "rain", "rain")):
        sc = scene(layout="frame", weather="wx")
        sc.set_companions({"weather": view({"temperature": 5, "condition_code": code, **facts})})
        sc.render(T)
        assert sc._model[6][6] == (dark if day is False else sunny)


@pytest.mark.parametrize("night", [False, True])
def test_the_moon_symbols_are_drawn_and_are_not_the_sun(night):
    bg = (20, 16, 14)
    pictures = {k: _symbol(k, 136, bg, night) for k in ("sun", "moon", "partly", "partly_night")}
    assert all(p.getchannel("A").getbbox() for p in pictures.values())
    assert pictures["sun"].tobytes() != pictures["moon"].tobytes()
    assert pictures["partly"].tobytes() != pictures["partly_night"].tobytes()


@pytest.mark.parametrize("w,h", [(1920, 1080), (1080, 1920), (640, 360), (480, 800)])
def test_the_longest_texts_stay_inside_the_panel(w, h):
    sc = scene(w, h, layout="frame", hour_format="12h")
    sc.set_companions({"weather": view({"temperature": -40, "condition_code": "thunderstorm"})})
    t = datetime(2026, 9, 30, 12, 48, tzinfo=timezone.utc).timestamp()           # Wednesday 30 September, 12:48 PM
    a = sc.render(t).copy()
    empty = compose_frame(card(1500, 1000), w, h)
    px, py, pw, ph = frame_areas(w, h)[1]
    edge = changed(a.crop((px, py, px + pw, py + ph)), empty.crop((px, py, px + pw, py + ph)))
    assert edge and edge[0] > 0 and edge[2] < pw


def test_night_window():
    at = lambda h, m: datetime(2026, 1, 1, h, m)
    assert night_now(at(23, 0), "22:00", "07:00") and night_now(at(6, 59), "22:00", "07:00")
    assert not night_now(at(7, 0), "22:00", "07:00") and not night_now(at(21, 59), "22:00", "07:00")
    assert night_now(at(13, 0), "13:00", "14:00") and not night_now(at(14, 0), "13:00", "14:00")
    assert not night_now(at(3, 0), "", "")


def test_the_night_dims_the_picture_and_the_light_mat_turns_dark():
    day = scene(layout="fit", background="mat").render(T)
    night = scene(layout="fit", background="mat", night_from="09:00", night_to="10:00").render(T)
    assert day.getpixel((0, 0)) == MATS["mat"][0]
    assert night.getpixel((0, 0)) == tuple(round(v * k) for v, k in zip(MATS["mat-dark"][0], NIGHT))
    centre = night.getpixel((960, 540))
    assert centre == tuple(round(v * k) for v, k in zip(RED, NIGHT))
    sc = scene(layout="frame", night_from="09:25", night_to="10:00")
    a = sc.render(T).copy()
    b = sc.render(T + 60)                                              # the night begins with the minute
    assert sum(b.getpixel((200, 200))) < sum(a.getpixel((200, 200))) / 2 and sc.composed == 2
    px, py, pw, ph = frame_areas(1920, 1080)[1]
    brightest = max(b.crop((px, py, px + pw, py + ph)).getdata(), key=sum)
    assert brightest == (150, 128, 98)                                 # the time stays readable


def test_dithering_only_for_16_bit_and_not_on_the_photo():
    ramp = Image.linear_gradient("L").rotate(90).resize((640, 64)).point(lambda v: v // 4).convert("RGB")
    smooth = dither(ramp)

    def means(img):
        data = to_native(img, "rgb565")
        lum = Image.frombytes("RGB", img.size, bytes(
            x for i in range(0, len(data), 2) for x in ((data[i + 1] & 0xF8), 0, 0)))
        return [round(v[0]) for v in (lum.crop((x, 0, x + 8, 64)).resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
                                      for x in range(0, 640, 8))]

    steps = lambda m: max(abs(a - b) for a, b in zip(m, m[1:]))
    assert steps(means(ramp)) >= 8 > steps(means(smooth)) + 3          # no bands of a whole step
    for fmt, want in (("xrgb8888", False), ("rgb565", True)):
        sc = scene(fmt=fmt, layout="fit", background="black")
        sc.set_photos(PhotoState(PhotoFrame(card(1000, 1500, (201, 41, 41)), Photo("p"), 1), 1, 1))
        pic = sc.render(T)
        assert pic.getpixel((960, 540)) == (201, 41, 41)               # the photo is never dithered by day
        flat = scene(fmt=fmt, layout="fit", background="mat-dark").render(T)
        assert (len(flat.crop((0, 0, 8, 8)).getcolors()) > 1) is want


def test_the_caption_of_a_pair_names_both_months_once():
    sc = scene(caption="date")
    pair = PhotoFrame(card(1080, 1440), Photo("a", taken=1718000000.0), 5, partner=card(1080, 1440),
                      partner_photo=Photo("b", taken=1735000000.0))
    sc.set_photos(PhotoState(pair, 3, 1))
    sc.render(T)
    assert sc._model[3] == "June 2024 \u00b7 December 2024"
    pair = PhotoFrame(pair.image, pair.photo, 6, partner=pair.partner, partner_photo=pair.photo)
    sc.set_photos(PhotoState(pair, 3, 1))
    sc.render(T + 1)
    assert sc._model[3] == "June 2024"


def test_options_of_the_frame_and_the_night():
    o = photoopts.normalise({"source": "album", "layout": "frame", "weather": "wx", "hour_format": "12h",
                             "night_from": "22:00", "night_to": "07:00", "background": "mat-dark"})
    assert (o["weather"], o["hour_format"], o["night_from"], o["night_to"]) == ("wx", "12h", "22:00", "07:00")
    for bad in ({"night_from": "22:00"}, {"night_from": 1320, "night_to": "07:00"}, {"night_to": "24:00"},
                {"night_from": "07:00", "night_to": "07:00"}, {"hour_format": "ampm"}, {"weather": 3}):
        with pytest.raises(ValueError):
            photoopts.normalise({"source": "album", **bad})
