"""The studio clock scene (#164): options, the state of the ring per second, fluid sub-second steps, the sweep at the top of
the minute, digit layout at three sizes, the per-frame cost (bytes and time), colours, lamps, the square face, analog."""
from __future__ import annotations

import time
from datetime import datetime, timezone

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from ttywall.core import clockopts as CO  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx.studioclock import COLON_STEPS, LEVELS, ClockScene  # noqa: E402
from ttywall.render.gfx.truecolour import TrueColourEncoder  # noqa: E402

BASE = 1_799_971_200.0                                  # 2027-01-15 00:00:00 UTC
SIZES = [(1920, 1080), (1280, 720), (800, 480)]


def scene(w=1280, h=720, tz="UTC", **g) -> ClockScene:
    return make_scene("clock", w, h, fmt="rgb565", **CO.normalise({"scene": "clock", **g}, tz))


def lit(s: ClockScene) -> list[int]:
    return list(s._tick_levels)


# ---- options -----------------------------------------------------------------------------------------------------

def test_presets_and_individual_colours():
    o = CO.normalise({"colour": "amber"})
    assert o["digits"] == o["seconds_ring"] == o["hour_markers"] == o["seconds_digits"] == CO.NAMED["amber"]
    assert o["background"] == (0, 0, 0) and max(o["unlit"]) < 80
    o = CO.normalise({"colour": "blue", "seconds_ring": "red", "seconds_digits": "#ff0000", "background": "#101010", "unlit": "#303030"})
    assert o["digits"] == CO.NAMED["blue"] and o["seconds_ring"] == CO.NAMED["red"] and o["seconds_digits"] == (255, 0, 0)
    assert o["background"] == (16, 16, 16) and o["unlit"] == (48, 48, 48)
    assert CO.normalise({"seconds_digits": "off"})["seconds_digits"] is None and CO.normalise({"seconds_digits": False})["seconds_digits"] is None
    assert CO.normalise({"seconds_ring": "#f00"})["unlit"] != CO.normalise({})["unlit"]   # the dim tick follows the ring colour
    assert CO.normalise({"seconds": False})["seconds"] == "off"                          # an unquoted YAML off


@pytest.mark.parametrize("bad", [{"colour": "pink"}, {"digits": "nope"}, {"digits": "#12"}, {"style": "round"}, {"face": "oval"},
                                  {"seconds": "tick"}, {"tz": "Mars/Base"}, {"hour_format": "9h"},
                                  {"zones": [{"label": "a", "tz": "UTC"}] * 5}, {"zones": [{"label": "x"}]},
                                  {"lamps": [{"label": "a", "source": "s", "fact": "f"}] * 5}, {"lamps": [{"source": "s"}]},
                                  {"lamps": [{"source": "s", "fact": "f", "item": "i"}]}, {"lamps": [{"source": "s", "item": "i", "on": "loud"}]},
                                  {"lamps": [{"source": "s", "fact": "f", "mood": 1}]}, {"countdown": {"to": "someday"}},
                                  {"countdown": {"label": "x"}}])
def test_bad_options_are_refused_with_a_path(bad):
    with pytest.raises(ValueError, match="graphics"):
        CO.normalise(bad)


def test_zones_lamps_countdown_are_resolved():
    o = CO.normalise({"zones": [{"label": "NYC", "tz": "America/New_York"}, {"tz": "Asia/Tokyo"}],
                      "lamps": [{"label": "ON AIR", "source": "ha", "fact": "mic", "colour": "red"},
                                {"source": "n", "item": "target/gps", "on": "crit"}],
                      "countdown": {"to": "2031-01-01T12:00:00", "label": "NYE"}}, "Europe/Berlin")
    assert o["zones"] == (("NYC", "America/New_York"), ("Tokyo", "Asia/Tokyo"))
    assert o["lamps"][0][4] == "true" and o["lamps"][0][5] == CO.NAMED["red"] and o["lamps"][1][4] == "crit"
    label, to, at = o["countdown"]
    assert (label, to) == ("NYE", "at") and at == datetime(2031, 1, 1, 11, tzinfo=timezone.utc).timestamp()             # 12:00 Berlin = 11:00 UTC
    hash(tuple(sorted(o.items())))                                                         # the pump's key needs it


def test_unquoted_yaml_on_key_is_understood():
    import yaml

    g = yaml.safe_load("lamps:\n  - {label: LOCK, source: n, fact: lock, on: locked}\n  - {source: n, item: x, on: crit}")
    assert True in g["lamps"][0]                                  # PyYAML (YAML 1.1) turns `on` into true
    o = CO.normalise(g)
    assert [lp[4] for lp in o["lamps"]] == ["locked", "crit"]


def test_config_loader_keeps_on_as_a_key_but_values_are_unchanged():
    from ttywall.core import yamlload

    g = yamlload.load("lamps:\n  - {label: LOCK, on: locked}\nflag: off\non: yes\nnested: {no: 1, yes: no}")
    assert g["lamps"][0] == {"label": "LOCK", "on": "locked"} and g["flag"] is False
    assert g["on"] is True and g["nested"] == {"no": 1, "yes": False}


def test_countdown_maths():
    cd = ("TOP", "top-of-hour", None)
    assert CO.countdown_remaining(cd, BASE + 3600 * 5 + 59 * 60 + 30, "UTC") == ("TOP", pytest.approx(30.0))
    assert CO.fmt_countdown(30.0) == "-00:30" and CO.fmt_countdown(3661.0) == "-1:01:01" and CO.fmt_countdown(-5.0) == "+00:05"
    assert CO.clock_texts(BASE + 3600 * 13 + 5 * 60 + 9, "UTC", "12h") == (" 1:05", "09", "PM")
    assert CO.clock_texts(BASE + 5, "UTC", "12h")[0] == "12:00"


# ---- the ring ------------------------------------------------------------------------------------------------------

def test_ring_state_per_second():
    s = scene()
    for sec in (0.7, 1, 7, 30, 59):                              # (0.7: after the sweep of the new minute)
        sec = float(sec)
        s.render(BASE + sec)
        sec = int(sec)
        lv = lit(s)
        assert lv[:sec] == [LEVELS] * sec and lv[sec + 1:] == [0] * (59 - sec), sec      # elapsed lit, the rest dark
        assert lv[sec] == (0 if sec else lv[0])                                          # the leading tick has not started
    s.render(BASE + 30.99)
    assert lit(s)[30] == LEVELS                                                          # ... and is full by the end of its second


def test_leading_tick_fades_in_smoothly():
    s = scene()
    levels = []
    for k in range(0, 10):
        s.render(BASE + 20 + k / 10)
        levels.append(lit(s)[20])
    assert levels == sorted(levels) and levels[0] == 0 and levels[-1] == LEVELS and len(set(levels)) >= 6   # steps, never back
    assert all(v == LEVELS for v in lit(s)[:20]) and all(v == 0 for v in lit(s)[21:])


def test_ring_sweeps_clear_at_the_top_of_the_minute():
    s = scene()
    s.render(BASE - 0.05)                                         # second 59, almost done
    assert sum(1 for v in lit(s) if v == LEVELS) >= 58
    seen = []
    for k in range(0, 9):
        s.render(BASE + k * 0.07)
        seen.append(sum(lit(s)[1:]))
    assert seen[0] > seen[3] > seen[-1] == 0 or seen[-1] <= LEVELS * 2                    # it empties in a short sweep
    assert seen == sorted(seen, reverse=True)
    s.render(BASE + 0.9)
    assert lit(s)[0] > 0 and sum(lit(s)[1:]) == 0                 # and the new minute starts with its first tick


def test_seconds_off_and_hand_keep_the_ring_dark():
    for mode in ("off", "hand"):
        s = scene(seconds=mode)
        s.render(BASE + 40.5)
        assert lit(s) == [0] * 60
    assert "s0" not in scene(seconds="off").slots and "s0" in scene(seconds="hand").slots and "hand" in scene(seconds="hand").slots
    assert "s0" not in scene(seconds_digits="off").slots


def test_hand_glides_between_ticks():
    s = scene(seconds="hand")
    keys = []
    for k in range(0, 10):
        s.render(BASE + 10 + k / 10)
        keys.append(s.slots["hand"].key)
    assert keys == sorted(keys) and len(set(keys)) == 10 and keys[-1] - keys[0] <= 12      # 6 degrees a second in half degrees


def test_hand_mode_leaves_the_digits_alone():
    s = scene(1280, 720, seconds="hand")
    plain = scene(1280, 720, seconds="hand")
    for t in (BASE + 3600 * 9 + 20.4, BASE + 3600 * 9 + 20.9, BASE + 3600 * 9 + 21.2):
        a = s.render(t)
    b = plain.render(BASE + 3600 * 9 + 21.2)
    x0, y0, x1, y1 = s.slots["d1"].rect
    assert a.crop((x0, y0, x1, y1)).tobytes() == b.crop((x0, y0, x1, y1)).tobytes()    # the glide never erases a digit
    assert a.crop((x0, y0, x1, y1)).getbbox() is not None and a.tobytes() == b.tobytes()


def test_colon_steps_and_same_object_when_nothing_changed():
    s = scene()
    a = s.render(BASE + 12.0)
    assert s.render(BASE + 12.0) is a and s.render(BASE + 12.001) is a                   # nothing changed: the very same picture
    levels = []
    for k in range(10):
        s.render(BASE + 12 + k / 10)
        levels.append(s.slots["colon"].key)
    assert levels[0] == COLON_STEPS and min(levels) <= 1 and len(set(levels)) >= 3        # bright, then a soft fall and rise


def test_time_date_digits_and_12h():
    s = scene(tz="UTC")
    s.render(BASE + 3600 * 14 + 5 * 60 + 9)
    assert [s.slots[f"d{k}"].key for k in range(4)] == ["1", "4", "0", "5"]
    assert [s.slots["s0"].key, s.slots["s1"].key] == ["0", "9"] and s.slots["date"].key.endswith("2027")
    h = scene(hour_format="12h")
    h.render(BASE + 3600 * 14 + 5 * 60)
    assert [h.slots[f"d{k}"].key for k in range(4)] == [" ", "2", "0", "5"] and h.slots["ampm"].key == "PM"


def test_zones_lamps_countdown_slots():
    s = scene(zones=[{"label": "NYC", "tz": "America/New_York"}], lamps=[{"label": "LOCK", "source": "n", "fact": "lock"}],
              countdown={"to": "top-of-hour", "label": "HOUR"})
    s.set_lamps([True])
    s.render(BASE + 3600 * 15 + 59 * 60 + 50)
    assert s.slots["z0"].key == ("NYC", "10:59") and s.slots["l0"].key == (0, True)
    assert s.slots["cd"].key == ("HOUR", "-00:10")
    s.set_lamps([False])
    s.render(BASE + 3600 * 15 + 59 * 60 + 51)
    assert s.slots["l0"].key == (0, False)


def test_analog_hands_point_where_the_time_says():
    """Each hand's tip lands at its angle: seconds 15 -> 3 o'clock, minutes 30 -> 6, hours 9 -> 9 (pixels, not keys)."""
    import math
    s = scene(800, 800, style="analog", colour="blue", seconds_ring="red", glow=False)
    im = s.render(BASE + 3600 * 9 + 30 * 60 + 15.0)       # 09:30:15 (the hour hand halfway between 9 and 10)

    def colour_at(deg, frac):
        a = math.radians(deg)
        return im.getpixel((round(s.cx + math.sin(a) * frac * s.R), round(s.cy - math.cos(a) * frac * s.R)))

    assert colour_at(90, 0.70) == CO.NAMED["red"]           # second hand at 15 s
    assert colour_at(180 + 1.5, 0.66) == CO.NAMED["blue"]   # minute hand at 30 min (+15 s)
    assert colour_at(285, 0.42) == CO.NAMED["blue"]         # hour hand at 9.5 h
    assert colour_at(0, 0.70) == (0, 0, 0) and colour_at(270, 0.70) == (0, 0, 0)


# ---- layout ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("w,h", SIZES)
@pytest.mark.parametrize("style", ["studio", "analog"])
@pytest.mark.parametrize("face", ["round", "square"])
def test_layout_fits_the_picture_at_every_size(w, h, style, face):
    s = scene(w, h, style=style, face=face, zones=[{"label": f"Z{i}", "tz": "UTC"} for i in range(4)],
              lamps=[{"label": f"LAMP {i}", "source": "n", "fact": "f"} for i in range(4)],
              countdown={"to": "top-of-hour"}, ghost=True)
    im = s.render(BASE + 3600 * 9 + 20.4)
    assert im.size == (w, h) and im.mode == "RGB"
    for name, sl in s.slots.items():
        x0, y0, x1, y1 = sl.rect
        assert 0 <= x0 < x1 <= w and 0 <= y0 < y1 <= h, (name, sl.rect)
    # the face is centred and the digits sit inside the ring, not over it
    if style == "studio":
        main = [s.slots[n].rect for n in ("d0", "d1", "d2", "d3")]
        x0, x1 = min(r[0] for r in main), max(r[2] for r in main)
        assert x0 > s.cx - s.R * 0.85 and x1 < s.cx + s.R * 0.85
        assert abs((x0 + x1) / 2 - s.cx) < s.R * 0.12
        assert main[0][3] < s.cy + s.R * 0.2
    assert s.R >= min(w, h) * 0.38


def test_layout_switches_between_panels_and_strip():
    wide, tall = scene(1920, 1080, lamps=[{"label": "A", "source": "n", "fact": "f"}]), scene(1024, 768, lamps=[{"label": "A", "source": "n", "fact": "f"}])
    assert wide.panels and not tall.panels and tall.strip > 0
    assert wide.slots["l0"].rect[2] < wide.cx - wide.R                      # the lamp is left of the face
    assert tall.slots["l0"].rect[1] >= tall.size[1] - tall.strip            # in the strip under it


@pytest.mark.parametrize("w,h", [(16, 16), (40, 30), (160, 120), (200, 400), (3000, 500)])
def test_tiny_and_odd_sizes_never_fail(w, h):
    for style in ("studio", "analog"):
        s = scene(w, h, style=style, zones=[{"label": "A", "tz": "UTC"}], lamps=[{"label": "A", "source": "n", "fact": "f"}],
                  countdown={"to": "top-of-hour"})
        s.set_lamps([None])
        for t in (BASE + 59.99, BASE + 0.1, BASE + 61.5):
            assert s.render(t).size == s.size


def test_colours_reach_the_pixels():
    def px_at(s, slot_name):
        im = s.render(BASE + 3600 * 9 + 33.0)
        x0, y0, x1, y1 = s.slots[slot_name].rect
        return {c for c in im.crop((x0, y0, x1, y1)).getdata() if max(c) > 200}
    s = scene(colour="blue", digits="#00ff00", seconds_digits="#ff00ff", seconds_ring="#ffff00")
    assert (0, 255, 0) in px_at(s, "d1") and (255, 0, 255) in px_at(s, "s1") and (255, 255, 0) in px_at(s, "t10")
    bg = scene(background="#202020").render(BASE)
    assert bg.getpixel((2, 2)) == (32, 32, 32)
    ghost, plain = scene(ghost=True), scene(ghost=False)
    gi, pi = ghost.render(BASE + 3600 * 9 + 1), plain.render(BASE + 3600 * 9 + 1)
    x0, y0, x1, y1 = ghost.slots["d0"].rect                       # a "0": the middle bar is dark in plain, a faint ghost here
    assert gi.crop((x0, y0, x1, y1)).tobytes() != pi.crop((x0, y0, x1, y1)).tobytes()
    # the ghost is a dim shade of the digits' colour, not of the ring's (blue digits, red ring: a bluish ghost)
    bl = scene(colour="blue", seconds_ring="red", ghost=True, glow=False)
    im = bl.render(BASE + 3600 * 9 + 1)
    x0, y0, x1, y1 = bl.slots["d0"].rect
    faint = {c for c in im.crop((x0, y0, x1, y1)).getdata() if 0 < max(c) < 60}
    assert faint and all(c[2] >= c[0] for c in faint)


def test_square_face_ring_stays_inside_the_picture_and_differs():
    sq, rd = scene(face="square"), scene(face="round")
    a, b = sq.render(BASE + 45.0), rd.render(BASE + 45.0)
    assert a.tobytes() != b.tobytes()
    assert sq._ring_point(45, 1.0)[0] > rd._ring_point(45, 1.0)[0]          # the diagonal reaches further out on a square
    assert abs(sq._ring_point(0, 1.0)[1] - rd._ring_point(0, 1.0)[1]) < 1e-6


def test_alert_border_follows_the_counts():
    s = scene()
    s.render(BASE + 1.2)
    assert s.render(BASE + 1.2).getpixel((5, 5)) == (0, 0, 0)
    s.set_alert(1, 0, False, flash=False)
    assert s.render(BASE + 1.3).getpixel((5, 0)) == (235, 64, 52)
    s.set_alert(0, 2, False, flash=False)
    assert s.render(BASE + 1.4).getpixel((0, 300)) == (255, 176, 0)
    s.set_alert(0, 0)
    assert s.render(BASE + 1.5).getpixel((5, 0)) == (0, 0, 0)
    assert scene(alerts=False).slots.get("bt") is None


# ---- cost -------------------------------------------------------------------------------------------------------------

def run_motion(w, h, fmt, secs=14, fps=10, **g):
    s = make_scene("clock", w, h, fmt=fmt, **CO.normalise({"scene": "clock", **g}, "UTC"))
    enc = TrueColourEncoder(fmt, 8, 1)
    t0 = BASE + 3600 * 9 + 20
    enc.key(s.render(t0))
    sizes, ms = [], []
    for k in range(1, secs * fps + 1):
        t = time.perf_counter()
        img = s.render(t0 + k / fps)
        msgs = enc.delta(img)
        ms.append((time.perf_counter() - t) * 1000)
        sizes.append(sum(len(m) for m in msgs))
    return sizes, ms


@pytest.mark.parametrize("w,h,fmt,per_sec", [(1920, 1080, "rgb565", 20_000), (1920, 1080, "xrgb8888", 50_000),
                                             (1280, 720, "rgb565", 14_000), (1280, 720, "xrgb8888", 36_000)])
def test_per_frame_cost_is_small(w, h, fmt, per_sec):
    sizes, ms = run_motion(w, h, fmt)
    assert sum(sizes) / 14 < per_sec, f"{sum(sizes) / 14:.0f} B/s"
    assert max(sizes) < 40_000 and sum(1 for x in sizes if x == 0) >= 1          # a frame is a few tiles; some frames send nothing
    assert sorted(ms)[len(ms) // 2] < 40                                             # median frame (render + encode) in ms, generous for CI


def test_minute_sweep_is_the_only_big_moment():
    sizes, _ = run_motion(1920, 1080, "rgb565", secs=3, fps=10)    # starts at :20, no minute change
    base = sum(sizes) / 3
    crossing = []
    s = make_scene("clock", 1920, 1080, fmt="rgb565", **CO.normalise({"scene": "clock"}, "UTC"))
    enc = TrueColourEncoder("rgb565", 8, 1)
    enc.key(s.render(BASE - 1))
    for k in range(1, 21):
        crossing.append(sum(len(m) for m in enc.delta(s.render(BASE - 1 + k / 10))))
    assert sum(crossing) < 100_000 and max(crossing) < 40_000 and base < 20_000


# ---- analog ---------------------------------------------------------------------------------------------------------------

def test_analog_hands_follow_the_time():
    s = scene(style="analog", seconds="ring")
    s.render(BASE + 3600 * 3 + 15 * 60 + 30)
    k1 = s.slots["analog"].key
    assert k1[:3] == (3, 15, 30.0) and k1[3] == "03:15"
    s.render(BASE + 3600 * 3 + 15 * 60 + 30.5)
    assert s.slots["analog"].key[2] == 30.5
    s.render(BASE + 3600 * 3 + 15 * 60 + 30.6)
    assert s.slots["analog"].key[2] == 30.6                                           # the sweep hand moves every frame (tenths)
    off = scene(style="analog", seconds="off")
    off.render(BASE + 33.3)
    assert off.slots["analog"].key[2] == 0 and lit(off) == [0] * 60
    img = s.render(BASE + 3600 * 3 + 15 * 60 + 30.5)
    assert img.getbbox() is not None


def test_message_banner_on_the_clock():
    """The message board's banner (#130) is drawn over the top of the clock; without one the picture is unchanged."""
    from ttywall.render.gfx.studioclock import ClockScene

    sc = ClockScene(1280, 720, fmt="rgb565", tz="UTC")
    t = 1_700_000_000.25
    plain = sc.render(t).copy()
    sc.set_banner(("crit", "Rack", "UPS on battery", False, 1, "m1"))
    with_banner = sc.render(t)
    assert with_banner.getpixel((40, 20)) == (235, 64, 52)
    assert plain.getpixel((40, 20)) != (235, 64, 52)
    assert sc.render(t) is with_banner  # nothing changed: the same picture
    sc.set_banner(())
    assert sc.render(t).getpixel((40, 20)) == plain.getpixel((40, 20))


def test_zone_text_is_short_with_the_offset():
    import datetime as _dt
    from zoneinfo import ZoneInfo

    from ttywall.core import clockopts as CO

    t = _dt.datetime(2026, 12, 18, 12, 0, tzinfo=_dt.timezone.utc)
    z = lambda n: CO.zone_text(t.astimezone(ZoneInfo(n)))  # noqa: E731
    assert z("America/Toronto") == "EST UTC-5"
    assert z("Asia/Kolkata") == "IST UTC+5:30"
    assert z("Asia/Dubai") == "UTC+4"          # tzdata has no letters for it
    assert z("UTC") == "UTC"
    assert CO.normalise({})["tz_label"] is True and CO.normalise({"tz_label": False})["tz_label"] is False
