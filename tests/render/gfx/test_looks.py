"""The looks of the radar scene (radar overhaul, step 4): atc (default), tracker, phosphor."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx.synth import facts  # noqa: E402
from ttywall.render.gfx import looks  # noqa: E402
from ttywall.render.gfx.encoder import PictureEncoder  # noqa: E402
from ttywall.render.gfx.palette import PixelFormat, canon_lut  # noqa: E402
from ttywall.render.gfx.radar import RadarScene, atc_data, tracker_data  # noqa: E402

T = 1_800_000_000.0


def scene(look="atc", w=1280, h=720, n=30, **kw):
    kw.setdefault("fmt", None)
    sc = RadarScene(w, h, look=look, **kw)
    sc.update(facts(n), T)
    return sc


def rgb_of(sc, im):
    pal = sc.palette()
    return {tuple(pal[3 * i:3 * i + 3]) for i in set(im.tobytes())}


def test_the_default_look_is_atc_and_has_no_sweep(monkeypatch):
    monkeypatch.undo()                       # the autouse fixture gives the older radar tests phosphor; not this one
    sc = RadarScene(640, 360, fmt=None)
    assert sc.look == "atc" and not sc.sweeping and not sc.sweep_opt and sc.data_style == "atc"
    assert looks.get(None).name == "atc"


def test_an_unknown_look_falls_back_to_atc():
    assert scene("nonsense").look == "atc"


@pytest.mark.parametrize("name", ["atc", "tracker"])
def test_flat_look_palette_layout(name):
    pal = looks.palette(looks.get(name))
    assert len(pal) == 768
    ramp = [tuple(pal[3 * i:3 * i + 3]) for i in range(looks.RAMP_FLAT)]
    lum = [sum(c) for c in ramp]
    assert lum == sorted(lum) and lum[0] < 90 and lum[-1] > 700          # monotonic, dark to white
    assert len({tuple(pal[3 * i:3 * i + 3]) for i in range(256)}) >= 230   # (almost) no wasted entries
    for b, (_, col) in enumerate(looks.ALT_BANDS):                         # 8 bands x 4 levels, bright = the colour
        top = pal[3 * (looks.BAND0 + 4 * b + 3):3 * (looks.BAND0 + 4 * b + 4)]
        assert tuple(top) == col


def test_phosphor_keeps_the_original_palette():
    from ttywall.render.gfx.palette import palette
    for kind in ("p7", "green", "amber"):
        assert RadarScene(640, 360, look="phosphor", kind=kind).palette() == palette(kind)


def test_sweep_exists_only_on_phosphor():
    assert not scene("atc", sweep=True).sweeping
    assert not scene("tracker", sweep=True).sweeping
    sc = scene("atc", sweep=True)
    sc.set_view(sweep=True)
    assert not sc.sweeping
    assert scene("phosphor", sweep=True).sweeping


@pytest.mark.parametrize("name", ["atc", "tracker"])
def test_flat_looks_are_steady_pictures(name):
    sc = RadarScene(1280, 720, look=name, fmt=None)
    sc.update(facts(30, emergency=None), T)
    a = sc.render(T + 1)
    assert sc.render(T + 2) is a          # the same image: nothing to encode or send until the data changes
    assert a.mode == "L" and a.size == (1280, 720)


def test_every_look_is_one_index_channel_for_idx8z():
    for name in looks.NAMES:
        sc = scene(name, fmt="rgb565")
        enc = PictureEncoder()
        assert enc.key(sc.render(T + 1))


def test_atc_symbol_is_an_open_square_with_a_centre_dot():
    sc = scene("atc", n=3)
    im = sc.render(T + 1)
    tr = sc.tracks[0]
    x, y = (round(v) for v in sc._px(tr.ac.e, tr.ac.n))
    h = sc.sq_h
    top = im.getpixel((x, y - h))
    inside = im.getpixel((x + 3, y + 3))
    dot = im.getpixel((x, y))
    assert top > 150 and dot > 150 and inside < 40     # bright outline and dot, dark inside


def test_tracker_colours_follow_the_altitude_band():
    sc = scene("tracker", n=12)
    im = sc.render(T + 1)
    seen = set()
    for tr in sc.tracks:
        a = tr.ac
        if a.ground or a.emergency or a.alt < 0:
            continue
        x, y = (round(v) for v in sc._px(a.e, a.n))
        px = {im.getpixel((x + dx, y + dy)) for dx in range(-4, 5) for dy in range(-4, 5)}
        b = looks.band_of(a.alt)
        assert looks.BAND0 + 4 * b + 3 in px
        seen.add(b)
    assert len(seen) >= 3


def test_atc_colour_by_altitude_is_optional():
    plain = scene("atc").render(T + 1)
    sc = scene("atc", colour_by="altitude")
    assert sc.bands and not scene("atc").bands
    banded = sc.render(T + 1)
    used = set(banded.tobytes())
    assert any(looks.BAND0 <= i < looks.BAND0 + 32 for i in used)
    assert not any(looks.BAND0 <= i < looks.BAND0 + 32 for i in set(plain.tobytes()))
    assert scene("tracker", colour_by="none").bands is False


def test_a_colour_key_and_row_chips_exist_with_bands():
    key = scene("tracker").render(T + 1)
    assert any(looks.BAND0 + 4 * b + 3 in set(key.crop((0, 600, 400, 720)).tobytes()) for b in range(8))
    chips = key.crop((1280 - 206, 100, 1280 - 190, 400))
    assert any(looks.BAND0 <= i < looks.BAND0 + 32 for i in set(chips.tobytes()))


def test_data_blocks_per_look():
    sc = scene("atc", n=6)
    ac = sc.tracks[0].ac
    assert sc._line2(ac).startswith(atc_data(ac, "aviation")) and sc._line2(ac).endswith(ac.type)
    sc2 = scene("tracker", n=6)
    assert sc2._line2(sc2.tracks[0].ac) == tracker_data(sc2.tracks[0].ac, "aviation")
    sc3 = scene("atc", n=6, data="plain")
    assert " kt" in sc3._line2(sc3.tracks[0].ac) or "ft" in sc3._line2(sc3.tracks[0].ac)
    sc4 = scene("phosphor", n=6, data="atc")
    assert sc4.data_style == "atc_old"


def test_data_line_formats():
    f = facts(40)
    sc = scene("atc", n=40)
    lines = {sc._line2(t.ac) for t in sc.tracks}
    assert any("\u2191" in ln for ln in lines) or any("\u2193" in ln for ln in lines)
    for t in sc.tracks:
        ac = t.ac
        if ac.alt >= 0 and ac.gs >= 0:
            s = atc_data(ac, "aviation")
            assert len(s) == 6 and s[:3].isdigit() and s[3] in "\u2191\u2193 " and s[4:].isdigit()
            tr = tracker_data(ac, "aviation")
            assert tr.split()[-1].endswith("kt")
            assert tr.startswith("FL") if ac.alt >= 18000 else tr[0].isdigit()
    assert f


def test_emergency_is_inverse_video_with_the_code():
    sc = scene("atc", n=10)
    im = sc.render(T + 1)
    em = next(t for t in sc.tracks if t.ac.emergency)
    key = em.key
    box = next(b for k, _l, b in sc.labels if k == key)
    x0, y0, x1, y1 = (int(v) for v in box)
    red = {sc.emc + i for i in range(4)}
    bar = im.crop((x0 + 1, y0, x0 + 6, y0 + 4))
    assert set(bar.tobytes()) <= red                    # a solid red bar behind the callsign (dark text is further in)


def test_selected_colours_per_look():
    for name, col in (("atc", looks.get("atc").accents[2]), ("tracker", (255, 255, 255))):
        sc = scene(name, n=12)
        key = sc.tracks[2].key
        sc.set_view(sel=key)
        im = sc.render(T + 1)
        top = {tuple(sc.palette()[3 * i:3 * i + 3]) for i in set(im.tobytes()) if i >= 240}
        assert col in top or any(max(abs(a - b) for a, b in zip(c, col)) < 4 for c in top)


@pytest.mark.parametrize("name", ["atc", "tracker"])
def test_flat_looks_fold_on_rgb565(name):
    sc = scene(name, fmt="rgb565")
    im = sc.render(T + 1)
    canon = canon_lut(sc.palette(), PixelFormat.parse("rgb565"))
    used = set(im.tobytes())
    assert all(canon[i] == i for i in used)             # only indices that stay distinct on the panel are in the picture


@pytest.mark.parametrize("name", ["atc", "tracker", "phosphor"])
@pytest.mark.parametrize("w,h", [(1920, 1080), (1280, 720), (480, 270), (800, 480)])
def test_every_look_renders_at_every_size_and_scope(name, w, h):
    for scope in ("square", "round"):
        sc = scene(name, w, h, scope=scope, map="vector")
        sc.set_home((52.31, 4.76))
        assert sc.render(T + 1).size == (w, h)


def test_metric_units_in_the_key_and_the_blocks():
    f = facts(10, units="metric")
    sc = RadarScene(1280, 720, look="tracker", fmt=None)
    sc.update(f, T)
    assert "km/h" in sc._line2(sc.tracks[0].ac)
    sc.render(T + 1)


def test_page_options_look_and_colour_by_are_checked():
    from ttywall.config import ConfigError, build_config
    base = {"plugins": [{"id": "sky", "type": "adsb", "url": "http://192.0.2.10/tar1090"}], "displays": {}}

    def page(**g):
        return {**base, "pages": {"radar": {"boxes": [], "graphics": {"scene": "radar", "source": "sky", **g}}}}

    cfg = build_config(page(look="tracker", colour_by="altitude"))
    assert cfg.pages["radar"]["graphics"]["look"] == "tracker"
    for bad in ({"look": "neon"}, {"colour_by": "speed"}):
        with pytest.raises(ConfigError):
            build_config(page(**bad))


def _overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


@pytest.mark.parametrize("w,h", [(1920, 1080), (1280, 720), (1024, 768)])
def test_the_colour_key_stays_clear_of_the_bearing_labels(w, h):
    sc = scene("tracker", w, h, map="vector")
    sc.set_home((52.31, 4.76))
    im = sc.render(T + 1)
    box = sc.key_box
    assert box is not None and 0 <= box[0] and box[2] <= sc.SW and box[3] <= sc.SH
    assert not any(_overlap(box, o) for o in sc.obst_static if o is not box)
    assert any(looks.BAND0 <= i < looks.BAND0 + 32 for i in set(im.crop(tuple(int(v) for v in box)).tobytes()))


def test_no_colour_key_on_a_small_scope_and_the_round_scope_has_it_in_the_panel():
    small = scene("tracker", 320, 240)
    small.render(T + 1)
    assert small.key_box is None
    rnd = scene("tracker", 1280, 720, scope="round")
    im = rnd.render(T + 1)
    x0 = rnd.layout.box[0]
    foot = im.crop((x0, 720 - 60, 1280, 720))
    assert {looks.BAND0 + 4 * b + 3 for b in range(8)} <= set(foot.tobytes())


def test_no_trend_arrow_on_the_ground():
    sc = RadarScene(640, 360, look="atc", fmt=None)
    sc.update(facts(6, ground=(0, 1, 2, 3, 4, 5)), T)
    for t in sc.tracks:
        assert atc_data(t.ac, "aviation").startswith("GND ")
        assert tracker_data(t.ac, "aviation").startswith("GND ")


def test_inverse_text_keeps_the_glyph_top_at_a_fractional_position():
    from PIL import Image
    sc = scene("atc", n=1)
    a, b = Image.new("L", (160, 40), sc.emc + 3), Image.new("L", (160, 40), sc.emc + 3)
    sc._inverse(a, (4, 6), "EXA7298", sc.f_cs, sc.emc)
    sc._inverse(b, (4.4, 5.6), "EXA7298", sc.f_cs, sc.emc)
    assert a.tobytes() == b.tobytes()

