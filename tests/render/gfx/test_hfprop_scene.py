"""The HF propagation page (#745): the model read from the source's view, the page scene and the box picture at several
sizes, and the states (blackout, not current, old feed, wrong source). Synthetic data only."""
from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx.hfprop_data import BLACKOUT, GOOD, NOW, view  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render import hfpropmodel as SM  # noqa: E402
from ttywall.render.gfx import hfprop as H  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx.worldmap import TONES_GREYLINE, WorldMap  # noqa: E402,F401


def scene(v, w=1280, h=720):
    s = make_scene("hfprop", w, h, fmt="rgb565")
    s.set_data(v)
    return s


def test_model_reads_the_feed():
    m = SM.model(view(), NOW)
    assert not m.reason and m.old_hours is None
    assert (m.sfi, m.ssn, m.a, m.k, m.k_night, m.xray, m.r_level) == (168, 142, 6, 2, 3, "C2.4", 0)
    assert m.fof2 is None and m.muf == 24.6 and (m.warn_kp, m.warn_xray, m.crit_xray) == (5, "M5", "X1")
    assert m.bands[0] == ("80m-40m", 1, 2) and m.bands[3] == ("12m-10m", 2, 0)
    assert [(v.name, v.location, v.open) for v in m.vhf][:2] == [("Aurora", "Northern Hemi", False),
                                                                 ("E-Skip", "Europe", True)]
    hash(m)
    bad = SM.model(view(BLACKOUT), NOW)
    assert (bad.k_level, bad.x_level, bad.r_level, bad.muf) == ("warn", "crit", 3, None)
    assert H._alarms(bad) == [("crit", "X-ray X1.8 · R3 blackout"), ("warn", "K 6 · G2 storm")]
    assert "BZ −11.4 nT" in H._strip(bad) and "warn K 5, warn M5, crit X1" in H.footer_text(bad)


def test_not_reported_is_said_only_about_a_current_feed(monkeypatch):
    said = []
    real = H.wx.C.text
    monkeypatch.setattr(H.wx.C, "text", lambda c, x, y, s, *a, **k: said.append(s) or real(c, x, y, s, *a, **k))
    scene(view()).render(NOW)
    assert "not reported" in said                       # foF2 is "No Report" in the feed
    said.clear()
    scene(view(state=SourceState.STALE)).render(NOW)
    assert "not reported" not in said and "data is stale" in said


def test_the_box_line_is_not_cut(monkeypatch):
    said = []
    real = H.wx.C.text
    monkeypatch.setattr(H.wx.C, "text", lambda c, x, y, s, *a, **k: said.append(s) or real(c, x, y, s, *a, **k))
    for size in ((960, 540), (640, 360)):
        said.clear()
        H.box_picture(SM.model(view(BLACKOUT), NOW), *size)
        assert any("noise S5-S6" in s for s in said), size


def test_without_limits_nothing_is_an_alarm():
    m = SM.model(view(BLACKOUT, limits=None), NOW)
    assert (m.k_level, m.x_level) == ("ok", "ok") and not H._alarms(m) and "no K or X-ray limit" in H.footer_text(m)


@pytest.mark.parametrize("state,word", [(SourceState.STALE, "data is stale"),
                                        (SourceState.FAILED, "the solar feed cannot be read"),
                                        (SourceState.AUTH_FAILED, "the feed refused the request")])
def test_nothing_current_is_shown_from_a_source_that_is_not_fresh(state, word, caplog):
    m = SM.model(view(state=state), NOW)
    assert m.reason == word and m.k is None and not m.bands and not m.vhf
    assert H._alarms(m) == [("unknown", word)] and H._strip(m) == word.upper()
    scene(view(state=state)).render(NOW)
    H.box_picture(m, 640, 360)
    assert "failed:" not in caplog.text and "part failed" not in caplog.text


def test_wrong_source_and_old_feed_say_so():
    assert SM.model(None, NOW).reason == "source not found"
    v = view()
    other = replace(v, items=(replace(v.items[0], key="departure/1"),), facts={"departures": 3})
    assert SM.model(other, NOW).reason == "not an hfprop source"
    later = NOW + 3 * 86400
    m = SM.model(view(now=later), later)
    assert m.old_hours == 72 and ("unknown", "feed 3 d old") in H._alarms(m)
    assert SM.feed_age_hours("yesterday", NOW) is None


def test_text_from_the_feed_is_one_printable_line():
    v = view()
    v = replace(v, facts=dict(v.facts, geomag="A\x1b[2J\nB" + "x" * 500, noise="S1\tS2", updated="now\r\n"))
    m = SM.model(v, NOW)
    assert all(s.isprintable() and len(s) <= 24 for s in (m.geomag, m.noise, m.updated))
    scene(v).render(NOW)


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (1024, 600), (480, 270), (320, 200)])
def test_page_renders_at_every_size(size, caplog):
    for d in (GOOD, BLACKOUT):
        assert scene(view(d), *size).render(NOW).size == size
    assert "part failed" not in caplog.text and "picture failed" not in caplog.text


@pytest.mark.parametrize("size", [(960, 540), (640, 360), (480, 480), (560, 900), (400, 200), (1400, 400), (256, 96),
                                  (80, 48)])
def test_box_renders_at_every_size(size):
    for m in (SM.model(view(), NOW), SM.model(view(BLACKOUT), NOW), SM.model(None, NOW)):
        assert H.box_picture(m, *size).size == size


def test_only_what_changed_is_drawn_again():
    s = scene(view())
    a = s.render(NOW)
    assert s.render(NOW + 0.5) is a
    s.render(NOW + 60)                                  # the next minute: the header only
    assert s.drawn["head"] == 2 and s.drawn["map"] == 1 and s.drawn["bands"] == 1
    s.render(NOW + 300)                                 # the next step of the night shading
    assert s.drawn["map"] == 2 and s.drawn["bands"] == 1 and s.drawn["k"] == 1


def test_day_twilight_and_night_are_far_apart():
    def luma(c):
        return 0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]

    day, twilight, night = TONES_GREYLINE.day, TONES_GREYLINE.twilight, TONES_GREYLINE.night
    for i in (0, 1):                                    # sea, land
        assert luma(day[i]) - luma(twilight[i]) >= 10 and luma(twilight[i]) - luma(night[i]) >= 25
    img = scene(view(), 1920, 1080).render(NOW)
    later = scene(view(now=NOW + 6 * 3600), 1920, 1080).render(NOW + 6 * 3600)
    assert ImageChops.difference(img, later).crop((54, 684, 988, 1026)).getbbox()


EXTRAS = {"f107": 166, "f107_mean90": 151, "f107_forecast_1": 168, "f107_forecast_2": 170, "f107_forecast_3": 172,
          "goes_xray": "C2.6", "goes_xray_peak": "M1.3", "drap_mhz": 12.4}


@pytest.mark.parametrize("data", [GOOD, BLACKOUT, dict(GOOD, xray="")])
def test_the_noaa_swpc_extras_are_on_the_cards(monkeypatch, data):
    said = []
    real = H.wx.C.text
    monkeypatch.setattr(H.wx.C, "text", lambda c, x, y, s, *a, **k: said.append(s) or real(c, x, y, s, *a, **k))
    v = view(data)
    scene(v).render(NOW)
    assert not any("NOAA" in s or "D-RAP" in s or "GOES" in s for s in said)
    said.clear()
    scene(replace(v, facts={**v.facts, **EXTRAS}), 1920, 1080).render(NOW)
    for words in ("NOAA 166 (90 d 151) · next 3 d 168 170 172", "GOES C2.6", "D-RAP: absorption up to 12.4 MHz",
                  "D-RAP: NOAA SWPC"):
        assert any(words in s for s in said), words
