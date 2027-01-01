"""The Bike share page (#821): what it says, its states and what it redraws. Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import bikeshare_data as D  # noqa: E402
from tests.render.gfx.test_prayer_scene import words  # noqa: E402
from ttywall.core.bikeshareopts import normalise  # noqa: E402
from ttywall.core.pagescenes import text_boxes  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render import bikesharemodel as M  # noqa: E402
from ttywall.render import gfx  # noqa: E402
from ttywall.render.gfx.bikeshare import kinds_of, plan  # noqa: E402


def scene(view, size=(1920, 1080), **kw):
    sc = gfx.make_scene("bikeshare", *size, fmt="xrgb8888", source="bikes", **kw)
    sc.set_data(view)
    return sc


def test_options_and_text_version():
    assert normalise({"scene": "bikeshare", "source": "b"})["alerts"] is True
    assert [b["widget"] for b in text_boxes({"scene": "bikeshare", "source": "b"})] == ["b.stations"]
    for bad in ({"scene": "bikeshare"}, {"scene": "bikeshare", "source": "b", "hour_format": "13h"}):
        with pytest.raises(ValueError):
            normalise(bad)


def test_says_the_stations_as_in_the_mockup(monkeypatch):
    seen = words(monkeypatch)
    scene(D.view()).render(D.NOW)
    text = " | ".join(seen)
    for want in ("Bikes nearby", "Market Square", "2 min walk  ·  140 m", "2 electric", "free docks",
                 "9 fewer bikes than at 08:00", "NO BIKES", "empty since 08:21", "FULL", "full since 08:26",
                 "Example Bikes  ·  40 s ago", "Example Bikes, CC0-1.0", "out of order"):
        assert want in text, want
    assert "no alarms" not in text.lower()


@pytest.mark.parametrize("view,expect", [
    (D.view(SourceState.FAILED), "not updated lately"),
    (D.view(data=D.facts(updated=int(D.NOW) - 3600)), "not updated lately"),
    (D.view(data={}), "waiting for data"),
    (None, "source not found"),
    (D.view(data=D.facts([])), "no stations"),
])
def test_states_are_said_and_no_old_count_is_shown(monkeypatch, view, expect):
    seen = words(monkeypatch)
    scene(view).render(D.NOW)
    said = " | ".join(seen).lower()
    assert expect in said and "2 electric" not in said and "no bikes" not in said


def test_racks_fit_any_station():
    big = M.Row("x", bikes=40, ebikes=10, docks=50, broken=2)
    assert len(kinds_of(big)) == 92
    for room in (1400, 980, 500):
        for r in (M.Row("s", bikes=1, docks=2), M.Row("m", bikes=20, docks=25), big,
                  M.Row("huge", bikes=400, docks=600)):
            dots, rows, d, pitch, per = plan(r, room, 30, 36)
            assert -(-len(dots) // rows) * pitch <= room + pitch and rows <= 2
    assert kinds_of(M.Row("n", bikes=None, docks=None)) == []


def test_extremes_draw():
    many = [D.station(f"Example station number {i} with a long name", None, None, None, i, None) for i in range(8)]
    huge = [D.station("Big", 90, 2, 100, 300, 500, mark="closed")]
    for data in (D.facts(), D.facts(many), D.facts(huge), D.facts(many[:1])):
        for size in ((1920, 1080), (1280, 720), (720, 1280), (320, 200)):
            assert scene(D.view(data=data), size, hour_format="12h").render(D.NOW).size == size


def test_only_what_changes_is_redrawn():
    sc = scene(D.view())
    sc.render(D.NOW)
    before = dict(sc.drawn)
    sc.render(D.NOW + 10)                   # only the age in the header
    assert {k for k, v in sc.drawn.items() if v != before.get(k)} == {"head"}


def test_large_counts_marks_and_notes_do_not_overlap(monkeypatch):
    from ttywall.render.gfx import wxcanvas as wx

    spans = []
    real = wx.C.text

    def text(self, x, y, s, size, *a, **kw):
        w = self.tw(s, size, bool(kw.get("bold", False)))
        left = x - w if kw.get("anchor") == "rs" else x
        spans.append((str(s), left, left + w, y))
        return real(self, x, y, s, size, *a, **kw)

    monkeypatch.setattr(wx.C, "text", text)
    rows = [D.station("Market Square", 1240, 16, 2, 130, 888, mark="few_docks"),
            D.station("Canal Bridge", 1300, 17, 2, 130, 888)]
    scene(D.view(data=D.facts(rows))).render(D.NOW)
    got = {(s, int(y)): (a, b) for s, a, b, y in spans}
    for word in ("132", "888"):
        assert sum(s == word for s, _ in got) == 2
    for y in {y for s, y in got if s == "888"}:
        bikes = next(v for (s, yy), v in got.items() if s == "bikes" and yy == y)
        docks = next(v for (s, yy), v in got.items() if s == "888" and yy == y)
        assert bikes[1] + 8 < docks[0]
    walk = next(v for (s, _), v in got.items() if "min walk" in s)
    mark = next(v for (s, _), v in got.items() if s.upper() == "FEW DOCKS")
    assert walk[1] < mark[0]
    notes = [(b, y) for s, _, b, y in spans if s.startswith("one dot")]
    assert len(notes) == 2 and all(b < 1860 for b, _ in notes) and notes[0][1] < 124 + 234


def test_a_long_name_gets_smaller_before_it_is_cut(monkeypatch):
    rows = D.stations()
    rows[1]["name"], rows[2]["name"] = "Place du Marché Nord", "A station with a name far too long for any size here"
    seen = words(monkeypatch)
    scene(D.view(data=D.facts(rows))).render(D.NOW)
    assert "Place du Marché Nord" in seen and not any("for any size here" in str(w) for w in seen)
