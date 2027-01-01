"""The observatory page (#802): its model, its cards and its pictures. Synthetic data only."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

pytest.importorskip("PIL")

from PIL import Image, ImageChops  # noqa: E402

from tests.render.gfx import observatory_data as D  # noqa: E402
from ttywall.core import obsopts  # noqa: E402
from ttywall.core.severity import Severity  # noqa: E402
from ttywall.core.state import Item, SourceState  # noqa: E402
from ttywall.render import night  # noqa: E402
from ttywall.render import obsmodel as M  # noqa: E402
from ttywall.render import obssky as S  # noqa: E402
from ttywall.render.gfx.observatory import ObservatoryScene, layout  # noqa: E402


def scene(w=1920, h=1080, **kw):
    return ObservatoryScene(w, h, fmt="xrgb8888", **kw)


def draw(sc, view, t=D.NOW):
    sc.set_data(view)
    return sc.render(t)


def model(view, **kw):
    return M.build(view, D.NOW, **kw)


def overlaps(rects):
    r = list(rects)
    return [(a, b) for i, a in enumerate(r) for b in r[i + 1:]
            if a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]]


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720)])
@pytest.mark.parametrize("state", sorted(D.STATES))
def test_every_state_draws_without_a_failed_part(state, size, caplog):
    sc = scene(*size)
    img = draw(sc, D.STATES[state]())
    assert img.size == size and "failed" not in caplog.text


@pytest.mark.parametrize("state", sorted(D.STATES))
def test_cards_stay_on_the_page_and_apart(state):
    cards = layout(model(D.STATES[state]()))
    assert cards and not overlaps(cards.values())
    for x, y, w, h in cards.values():
        assert 32 <= x and x + w <= 1888 and 124 <= y and y + h <= 1040 and w >= 500 and h >= 100


def test_cards_follow_the_adapters():
    assert set(layout(model(D.view()))) == {"pointing", "guide", "equipment"}
    assert set(layout(model(D.view(full=True)))) == {"pointing", "guide", "sequence", "frame", "equipment"}
    assert set(layout(model(D.view(phd2=None)))) == {"pointing", "noguide", "equipment"}
    assert set(layout(model(D.view(alpaca=None)))) == {"guide"}
    only_frame = D.view(extra=D.FRAME)
    assert set(layout(model(only_frame))) == {"pointing", "guide", "frame", "equipment"}
    assert not overlaps(layout(model(only_frame)).values())
    only_sequence = D.view(extra=D.SEQUENCE)
    assert set(layout(model(only_sequence))) == {"pointing", "guide", "sequence", "equipment"}
    assert not overlaps(layout(model(only_sequence)).values())


def test_severity_is_only_the_sources():
    quiet = model(D.view(extra={"safe": False}, lost=True))     # no thresholds: no items
    assert quiet.alarms == () and quiet.guide.level == "ok"
    assert [t.level for t in quiet.tiles if t.kind == "safety"] == ["ok"]
    loud = model(D.unsafe())
    assert loud.alarms[0][0] == "crit" and [t.level for t in loud.tiles if t.kind == "safety"] == ["crit"]
    assert ("ok", "Safe to observe") not in loud.alarms
    assert model(D.view()).alarms == (("ok", "Safe to observe"),)
    assert model(D.not_guiding()).guide.level == "warn"


def test_values_age_with_the_picture():
    v = D.view(full=True)
    later = M.build(type(v)(v.source_id, v.items, v.facts, v.status, D.NOW + 60), D.NOW + 60)
    now = model(v)
    assert now.mount.meridian_min - later.mount.meridian_min == 1
    assert later.sequence.elapsed - now.sequence.elapsed == 60
    assert now.mount.meridian_at == later.mount.meridian_at == "01:57"
    assert M.build(v, D.NOW, hour_format="12h").mount.meridian_at == "1:57 AM"


@pytest.mark.parametrize("status", [SourceState.STALE, SourceState.FAILED, SourceState.AUTH_FAILED])
def test_a_source_that_is_not_fresh_shows_no_values(status):
    m = model(D.view(status=status))
    assert m.reason and m.mount is None and not m.tiles and set(layout(m)) == {"notice"}
    draw(scene(), D.view(status=status))
    assert model(None).reason and draw(scene(1280, 720), None)


def test_untrusted_values_do_not_break_the_page(caplog):
    junk = {"mount.alt": "up", "mount.az": float("nan"), "mount.ra": True, "mount.meridian_in_s": float("inf"),
            "guide.history_t": "x", "guide.rms_total": None, "camera.ccd_temperature": "cold",
            "switches.names": ["a\x1b[2J" * 50] * 40, "switches.values": [1.0] * 40, "switches.on_off": [0] * 40,
            "sequence.filters": ["L"], "sequence.planned": [0], "sequence.ends_at": 1e30,
            "frame.hfr_history": ["x", 2.0], "frame.stars": 3, "frame.at": -1e30, "target.name": "n" * 500}
    v = D.view(extra=junk, items=(Item("adapter/x", "x" * 300, Severity.WARN, "\x07" * 100),))
    draw(scene(), v)
    assert "failed" not in caplog.text


def test_a_guide_step_draws_the_guiding_parts_only():
    sc = scene()
    first = draw(sc, D.view())
    before = dict(sc.drawn)
    facts = D.guiding(seed=12)
    second = draw(sc, D.view(extra=facts), D.NOW + 1)
    assert {k for k in sc.drawn if sc.drawn[k] != before[k]} == {"graph"}
    box = ImageChops.difference(first, second).getbbox()
    assert box[0] >= 716 and box[1] >= 124 + 198 and box[3] <= 672


def test_a_tracking_mount_does_not_redraw_its_card_every_poll():
    sc = scene()
    start = D.NOW // 60 * 60
    draw(sc, D.view(now=start), start)
    for i in range(1, 12):                      # one minute of polls
        draw(sc, D.view(now=start + 5 * i), start + 5 * i)
    assert sc.drawn["pointing"] <= 9 and sc.drawn["equipment"] == 1


def test_a_mount_that_is_off_is_calm_and_odd_switch_facts_are_left_out(caplog):
    v = D.view(extra={"mount.connected": False, "switches.names": 3, "switches.values": "x", "switches.on_off": True})
    m = model(v)
    assert m.mount.state == "disconnected" and m.mount.level == "ok" and not [t for t in m.tiles if t.kind == "switch"]
    draw(scene(), v)
    assert "failed" not in caplog.text


def test_the_sky_is_worked_out_from_the_pointing_and_kept():
    h = (D.lst(D.NOW) - D.RA + 12) % 24 - 12
    alt, az = S.altaz(h, D.DEC, D.LAT)
    assert round(alt) == 41 and round(az) == 109                    # the mockup's sky
    assert S.tilt(h, D.DEC, alt, az) == pytest.approx(D.LAT, abs=0.01)
    assert S.tilt(6.0, 0.0, 0.0, 270.0) is None                     # the equator on the horizon tells nothing
    sc = scene()
    sc.set_data(D.view("parked"))
    assert sc.model(sc._view, D.NOW)[1] is None                     # nothing known yet: no stars
    sc.set_data(D.view("tracking"))
    tilt, turn = sc.model(sc._view, D.NOW)[1]
    assert tilt == pytest.approx(D.LAT, abs=0.2) and turn == pytest.approx(D.lst(D.NOW // 60 * 60), abs=0.05)
    sc.set_data(D.view("parked", D.NOW + 3600))
    assert sc.model(sc._view, D.NOW + 3600)[1][1] == pytest.approx(D.lst((D.NOW + 3600) // 60 * 60), abs=0.05)


def test_stars_can_be_left_out_and_east_turned():
    pictures = [draw(scene(**kw), D.view()) for kw in ({}, {"stars": False}, {"east": "right"})]
    assert ImageChops.difference(pictures[0], pictures[1]).getbbox()
    assert ImageChops.difference(pictures[0], pictures[2]).getbbox()


def test_no_position_on_the_page():
    m = model(D.view(full=True, extra={"mount.site_latitude": 40.0, "mount.sidereal_time": 7.0}))
    assert "latitude" not in repr(m) and "sidereal_time" not in repr(m)


def test_every_name_of_a_line_and_a_label_is_a_star():
    names = {s[0] for s in S.STARS}
    assert len(names) == len(S.STARS) and set(S.NAMED) <= names
    assert {n for pair in S.LINES for n in pair} <= names


def test_options():
    o = obsopts.normalise({"scene": "observatory", "source": "obs"}, "UTC")
    assert o["east"] == "left" and o["stars"] is True and o["alerts"] is True
    for bad in ({}, {"source": "obs", "east": "up"}, {"source": "obs", "stars": "yes"},
                {"source": "obs", "title": "x" * 41}, {"source": "obs", "sky": 5}):
        with pytest.raises(ValueError):
            obsopts.normalise(bad)


# ---- the sky source: planets, the Moon, the nearest object -----------------------------------------------------
def with_sky(view, sky, **kw):
    sc = scene(sky="sky1", **kw)
    sc.set_companions({"sky": sky})
    return sc, draw(sc, view)


def test_the_sky_source_names_the_target_and_adds_moon_and_planets():
    m = model(D.view(), sky_source="sky1", sky_view=D.sky_view())
    assert (m.mount.target, m.mount.target_note) == ("M 66", "Leo Triplet  ·  galaxy in Leo")
    assert [(b[0], b[1]) for b in m.sky] == [("Moon", "moon"), ("Jupiter", "planet"), ("Mars", "planet")]
    assert m.sky_note == ""
    plain = model(D.view())
    assert plain.mount.target == "" and plain.sky == () and plain.sky_note == ""
    # the sequence's own name wins; a mount that does not track points at nothing worth naming
    own = model(D.view(extra={"target.name": "Comet"}), sky_source="sky1", sky_view=D.sky_view())
    assert own.mount.target == "Comet"
    assert model(D.view("parked"), sky_source="sky1", sky_view=D.sky_view()).mount.target == ""


def test_the_nearest_object_has_to_be_within_a_degree():
    sky = D.sky_view()
    assert M.nearest(sky, D.RA, D.DEC + 0.9)[0] == "M 66"
    assert M.nearest(sky, D.RA, D.DEC + 1.2) == ("", "")
    assert M.nearest(sky, 10.2, 12.6) == ("Jupiter", "planet")
    assert M.nearest(sky, 5.9, 25.3) == ("Moon", "")          # the Moon is wide: a degree and a half
    assert M.nearest(None, D.RA, D.DEC) == ("", "")


@pytest.mark.parametrize("sky", [None, D.sky_view(status=SourceState.STALE)])
def test_a_named_sky_source_without_data_says_so_and_adds_nothing(sky):
    m = model(D.view(), sky_source="sky1", sky_view=sky)
    assert m.sky == () and m.mount.target == "" and "no data" in m.sky_note


def test_the_sky_source_draws_on_the_chart_only(caplog):
    plain = draw(scene(), D.view())
    sc, img = with_sky(D.view(), D.sky_view())
    box = ImageChops.difference(plain, img).getbbox()
    assert box and box[2] <= 700 and box[1] >= 124 and "failed" not in caplog.text
    sc.set_companions({"sky": None})
    draw(sc, D.view())
    assert "failed" not in caplog.text


# ---- the red night look ----------------------------------------------------------------------------------------
GOLDEN = Path(__file__).with_name("golden")


def test_golden_under_the_night_look():
    _, img = with_sky(D.view(full=True), D.sky_view())
    red = night.image(img, night.Look("red", 100)).resize((1280, 720), Image.Resampling.BOX)
    assert red.getchannel("G").getextrema() == (0, 0) and red.getchannel("B").getextrema() == (0, 0)
    path = GOLDEN / "observatory-night-1280x720.webp"
    if os.environ.get("UPDATE_GOLDEN"):
        red.save(path, "WEBP", lossless=True, quality=100, method=6)
    with Image.open(path) as want:
        diff = ImageChops.difference(red, want.convert("RGB")).getchannel("R")
    assert sum(diff.histogram()[25:]) / (1280 * 720) < 0.002
