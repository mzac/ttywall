"""The satellites page (#744): the model read from the source's view, the page scene and the box picture at several
sizes, the states (quiet, stale, no location, not current) and the shared world map. Synthetic data only."""
from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("PIL")
pytest.importorskip("sgp4")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx.satellites_data import NOW, view  # noqa: E402
from ttywall.core import pagescenes  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render import satmodel as SM  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx import pagekit as P  # noqa: E402
from ttywall.render.gfx import satellites as S  # noqa: E402
from ttywall.render.gfx.worldmap import WorldMap, land_rings, sun_point  # noqa: E402


def scene(v, w=1280, h=720, t=None, **kw):
    s = make_scene("satellites", w, h, fmt="rgb565", **kw)
    s.set_data(v)
    return s


def test_model_reads_the_pass_in_progress_and_the_track():
    v = view()
    m = SM.model(v, v.now)
    assert m.cur.name == "ISS (ZARYA)" and m.cur.live and 0 < m.left < 1200 and 0 < m.progress < len(m.cur.arc) - 1
    assert m.nxt is not None and not m.nxt.live and m.nxt.mins >= 0 and m.hero == 25544
    assert m.above >= 1 and m.tracked == 6 and m.track.norad == 25544
    assert m.track.back[-1] == m.track.ahead[0] == (m.sat(25544).lat, m.sat(25544).lon)
    assert 80 <= len(m.track.ahead) <= 100 and 0 < len(m.track.back) <= 30 and m.track.marks
    hash(m)
    later = SM.model(v, v.now + 40 * 60)                 # the pass is over: the next one is the subject
    assert later.cur is None or later.cur.norad != 25544
    assert SM.model(v, v.now, hour_format="12h", tz="Europe/Berlin").cur.rise != m.cur.rise


@pytest.mark.parametrize("state,word", [(SourceState.STALE, "data is stale"), (SourceState.FAILED, "element sets cannot be read"),
                                        (SourceState.AUTH_FAILED, "sign-in failed")])
def test_nothing_current_is_shown_from_a_source_that_is_not_fresh(state, word, caplog):
    v = view(state=state)
    m = SM.model(v, v.now)
    assert m.state == word and not m.sats and not m.passes and m.track is None
    assert S._alarms(m) == [("unknown", word)] and S._strip(m) == word.upper()
    scene(v).render(v.now)
    S.box_picture(SM.boxed(m), 640, 360)
    assert "failed:" not in caplog.text and "part failed" not in caplog.text


def test_stale_times_on_the_plot_and_strip_are_marked_as_estimates():
    m = SM.model(view(quiet=True), view(quiet=True).now)
    assert f"NEXT {m.nxt.name} ~{m.nxt.rise}" in S._strip(m)


@pytest.mark.parametrize("motion", [1.0027, 2.005])
def test_few_arrows_on_a_slow_orbit(motion):
    from tests.plugins.fakes.celestrak import omm
    from ttywall.plugins import _orbit as orb

    q = orb.sat_from_omm(omm("EXAMPLE SLOW", 70001, 55.0, 30.0, 40.0, motion))
    t0, step, pts = orb.ground_track(q, NOW, 600)
    f = orb.fix(q, NOW, None)
    v = view(n=1)
    facts = dict(v.facts, passes=[], sats=[{"norad": 70001, "name": q.name, "lat": f.lat, "lon": f.lon, "alt": 20000}],
                 tracks=[{"norad": 70001, "period": orb.period_s(q), "t0": t0, "step": step, "points": pts}])
    assert 4 <= len(SM.model(replace(v, facts=facts), v.now).track.marks) <= 8


def test_wrong_source_says_so():
    assert SM.model(None, NOW).state == "source not found"
    v = replace(view(), facts={"departures": 3})
    assert SM.model(v, v.now).state == "not a satellites source"


def test_stale_element_sets_and_failed_refresh(caplog):
    v = view(quiet=True)
    m = SM.model(v, v.now)
    assert m.stale == 9.4 and m.stale_limit == 7 and m.above == 0 and m.cur is None and m.nxt is not None
    head, detail = S._stale_lines(m)
    assert "9.4 days old (limit 7)" in head and "HTTP 503" in detail and "Next try in 22 min" in detail
    assert S._alarms(m) == [("warn", "Elements 9.4 d old")]
    fresh = view(error=True)
    assert S._alarms(SM.model(fresh, fresh.now))[0] == ("info", "Element refresh failed")
    scene(v).render(v.now)
    assert "part failed" not in caplog.text


def test_without_a_location_there_are_positions_but_no_passes(caplog):
    v = view(location=False)
    m = SM.model(v, v.now)
    assert m.no_location and not m.passes and m.above == 0 and m.hero is not None and m.track is not None
    assert "NO LOCATION" in S._strip(m)
    scene(v).render(v.now)
    S.box_picture(SM.boxed(m), 960, 540)
    assert "part failed" not in caplog.text


def test_only_what_changes_is_drawn_again():
    v = view()
    s = scene(v)
    a = s.render(v.now)
    first = dict(s.drawn)
    assert set(first) == {"head", "sky", "number", "table", "map", "foot"}
    assert s.render(v.now + 0.4) is a
    b = s.render(v.now + 1)                              # the countdown ticks: only the number
    changed = {k for k in s.drawn if s.drawn[k] != first[k]}
    assert changed == {"number"} and ImageChops.difference(a, b).getbbox()
    x0, y0, x1, y1 = ImageChops.difference(a, b).getbbox()
    k = 1280 / 1920
    nx, ny, nw, nh = S.NUMBER
    assert x0 >= int(nx * k) and y0 >= int(ny * k) and x1 <= round((nx + nw) * k) + 1 and y1 <= round((ny + nh) * k) + 1


def test_overlays_key_bar_and_alert_border():
    v = view()
    s = scene(v)
    plain = s.render(v.now)
    s.set_hints((("n", "next page", 0),), "", "")
    s.set_alert(1, 0, flash=False)
    s.set_banner(("warn", "MSG", "synthetic message", False, 1))
    s.set_help((("n", "next page"),))
    assert ImageChops.difference(plain, s.render(v.now)).getbbox()


@pytest.mark.parametrize("kw", [{}, {"quiet": True}, {"many": 60}, {"n": 0}])
@pytest.mark.parametrize("size", [(1920, 1080), (640, 360), (800, 600), (320, 200)])
def test_page_at_any_size(kw, size, caplog):
    v = view(**kw)
    s = scene(v, *size, title="T" * 40, hours=48)
    assert s.render(v.now).size == size and "failed" not in caplog.text


@pytest.mark.parametrize("size", [(960, 540), (320, 128), (256, 80), (1900, 340), (400, 900), (8, 8)])
def test_box_at_any_size(size):
    for kw in ({}, {"quiet": True}, {"many": 20}):
        v = view(**kw)
        assert S.box_picture(SM.boxed(SM.model(v, v.now)), *size).size == size


@pytest.mark.parametrize("many,least", [(8, 4), (60, 1)])
def test_labels_never_cover_one_another(many, least, monkeypatch):
    """With many satellites up, the names drawn on the sky plot and the map do not overlap, and the pass in progress
    keeps its name."""
    v = view(many=many)
    f = dict(v.facts)
    f["sats"] = [dict(r, az=(i * 23) % 360, el=5 + (i * 7) % 80, above=True) for i, r in enumerate(f["sats"])]
    m = SM.model(replace(v, facts=f), v.now)
    names = {s.name for s in m.sats}
    from ttywall.render.gfx import wxcanvas as wx

    boxes: list = []
    real = wx.C.__init__

    def init(self, *a, **k):
        real(self, *a, **k)
        inner = self.d.text

        def text(xy, s, *aa, **kk):
            if str(s) in names:
                boxes.append(self.d.textbbox(xy, s, font=kk["font"], anchor=kk.get("anchor")))
            inner(xy, s, *aa, **kk)
        self.d.text = text

    monkeypatch.setattr(wx.C, "__init__", init)
    for draw in (lambda c: S.sky(c, 400, 400, 320, m), lambda c: S.map_card(c, m, 540, 500)):
        boxes.clear()
        draw(P.canvas(1920, 1080, 1.0))
        assert len(boxes) >= least, boxes
        for i, a in enumerate(boxes):
            for b in boxes[i + 1:]:
                assert not (a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]), (a, b)


def test_page_options():
    o = pagescenes.normalise({"scene": "satellites", "source": " sky "}, "Europe/Berlin")
    assert o == {"source": "sky", "title": "", "hours": 12, "tz": "Europe/Berlin", "hour_format": "inherit",
                 "alerts": True, "show_position": False}
    for bad in ({}, {"source": "a", "title": "x" * 41}, {"source": "a", "hours": 7}, {"source": "a", "hours": True},
                {"source": "a", "hour_format": "9h"}):
        with pytest.raises(ValueError):
            pagescenes.normalise({"scene": "satellites", **bad})


def test_world_map_projects_shades_and_breaks_paths():
    assert len(land_rings()) > 100
    lat, lon = sun_point(1_782_000_000.0)                # 2026-06-21: the sun stands near the tropic of Cancer
    assert 23.0 < lat < 23.5 and -180 <= lon <= 180
    c = P.canvas(400, 200, 1.0)
    m = WorldMap(c, 0, 0, 400, 200, lat_top=90, lat_bot=-90)
    assert m.xy(0, 0) == (200, 100) and m.lat_lon(200, 100) == (0, 0)
    m.base(1_782_000_000.0 + 6 * 3600)
    assert m.sun is not None and m.sun_mark() is not None
    day, night = c.img.getpixel(c.pt(*m.xy(0, m.sun[1]))), c.img.getpixel(c.pt(*m.xy(-40, m.sun[1] + 180)))
    assert sum(day) > sum(night)
    runs = m.runs([(0, 170), (0, 175), (0, -175), (0, -170)])
    assert len(runs) == 2 and runs[0][-1][0] == 400 and runs[1][0][0] == 0


def test_drawn_pages_are_compared_exactly():
    """#774: the plot and the card differ by less than the camera tolerance, so blocks of the card stayed in the sky."""
    from ttywall.render.gfx.truecolour import TrueColourEncoder

    v = view(quiet=True)
    before = scene(replace(v, facts=dict(v.facts, no_location=True, passes=[]))).render(v.now)
    s = scene(v)
    after = s.render(v.now)
    assert s.exact and make_scene("weather", 1280, 720, fmt="rgb565").exact
    enc = TrueColourEncoder("rgb565", 0)
    enc.key(before)
    enc.delta(after)
    assert ImageChops.difference(enc.shown, after).getbbox() is None


def test_next_label_stays_clear_of_the_notice(monkeypatch):
    """#774: whatever way the next pass goes, its label is beside the notice or left out."""
    from ttywall.render.gfx import wxcanvas as wx

    v = view(quiet=True)
    m = SM.model(v, v.now)
    assert not m.above and m.nxt
    seen: list = []
    real = wx.C.halo_text
    monkeypatch.setattr(wx.C, "halo_text", lambda self, x, y, text, size, *a, **k: (
        seen.append((x, y, x + self.tw(text, size), y - size, text)), real(self, x, y, text, size, *a, **k))[1])
    placed = 0
    for turn in range(0, 360, 15):
        arc = tuple(((az + turn) % 360, el) for az, el in m.nxt.arc)
        seen.clear()
        S.sky(P.canvas(960, 960, 1.0), 480, 480, 302, replace(m, nxt=replace(m.nxt, arc=arc)))
        for x0, base, x1, top, text in seen:
            if text.startswith("next"):
                placed += 1
                assert x1 <= 480 - 160 or x0 >= 480 + 160 or base <= 480 - 52 or top >= 480 + 30, (turn, text)
    assert placed


@pytest.mark.parametrize("home", [(47.5, 8.2), (0.0, 179.9), (-54.0, -179.9), (89.0, 0.0)])
def test_the_observer_on_the_map(home, monkeypatch):
    """#775: a green mark with "You" where the observer is, clear of the satellites' names; off by default."""
    from ttywall.render.gfx import wxcanvas as wx

    v = view(many=60)
    m = SM.model(v, v.now)
    boxes: list = []
    real, names = wx.C.__init__, {s.name for s in m.sats} | {"You"}

    def init(self, *a, **k):
        real(self, *a, **k)
        inner = self.d.text

        def text(xy, s, *aa, **kk):
            if str(s) in names:
                boxes.append((str(s), self.d.textbbox(xy, s, font=kk["font"], anchor=kk.get("anchor"))))
            inner(xy, s, *aa, **kk)
        self.d.text = text

    monkeypatch.setattr(wx.C, "__init__", init)
    S.map_card(P.canvas(1920, 1080, 1.0), m, 540, 500, home)
    you = [b for n, b in boxes if n == "You"]
    assert len(you) == (0 if home[0] > 85 else 1)            # beyond the edge of the map: no mark
    for a in you:
        assert all(n == "You" or not (a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]) for n, b in boxes)


def test_the_page_keeps_the_position_only_when_it_shows_it():
    v = view()
    pics = []
    for show in (False, True):
        s = scene(v, show_position=show)
        s.render(v.now)                                      # already on screen when the position arrives
        s.set_home((47.5, 8.2))
        assert s._home == ((47.5, 8.2) if show else None)
        pics.append(s.render(v.now))
    assert ImageChops.difference(*pics).getbbox()


def test_the_observer_is_in_the_middle_of_the_map(monkeypatch):
    seen: list = []
    real = S.WorldMap
    monkeypatch.setattr(S, "WorldMap", lambda *a, **k: (seen.append(k["lon0"]), real(*a, **k))[1])
    m = SM.model(view(), view().now)
    for home in (None, (47.5, 8.2), (-20.0, -175.4)):
        S.map_card(P.canvas(1920, 1080, 1.0), m, 540, 500, home)
    assert seen == [0.0, 8, -175]
