"""The River levels page (#810): the model (``render/riversmodel.py``) and the scene in every state. Synthetic data
only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import rivers_data as D  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render import riversmodel as M  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx import wxcanvas as wx  # noqa: E402


def build(view=None, now=D.NOW, **o):
    return M.build(D.view(now) if view is None else view, now, {**D.OPTIONS, **o})


def words(monkeypatch) -> list[str]:
    seen: list[str] = []
    for name in ("text", "caps", "mono"):
        real = getattr(wx.C, name)
        monkeypatch.setattr(wx.C, name, lambda c, x, y, s, *a, _real=real, _up=name == "caps", **k:
                            (seen.append(s.upper() if _up else s), _real(c, x, y, s, *a, **k))[1])
    return seen


def draw(view, w=1280, h=720, **o):
    s = make_scene("rivers", w, h, fmt="rgb565", **{**D.OPTIONS, **o})
    s.set_data(view)
    assert s.render(D.NOW).size == (w, h)
    return s


def test_the_approved_page(monkeypatch):
    m = build()
    g = m.focal
    assert (g.name, g.text, g.word, g.rate, g.sentence, g.flow) == (
        "Greyholm Bridge", "1.78", "RISING", "+4 cm per hour", "within the typical range", "26")
    assert (g.board.lo, g.board.hi, g.board.major) == (0, 4, 1) and g.change_24h == "+55 cm in 24 hours"
    assert [o.name for o in m.others] == ["Upper Weir", "Mill Lane", "Town Quay"] and m.more == 0
    assert [(o.word, o.old, o.when) for o in m.others] == [("FALLING", False, "09:15"), ("RISING", False, "09:15"),
                                                           ("", True, "00:30")]
    assert m.info == "Saltmarsh River  ·  4 gauges  ·  latest reading 09:15" and m.live and not m.pills
    assert "TOWN QUAY 2.35 m OLD" in m.strip
    hash(m)
    seen = words(monkeypatch)
    draw(D.view())
    for word in ("RISING", "1.78", "FLOW", "26", "not the level now", "+55 cm in 24 hours", "typical high  2.10 m",
                 "highest on record  3.62 m  ·  2019"):
        assert word in seen, word
    footer = next(s for s in seen if "not a flood warning" in s)
    assert footer.startswith("this uses Environment Agency flood and river level data from the real-time data API")
    assert not any("warning" in s.lower() and "not a flood warning" not in s for s in seen)


def test_a_stale_source_shows_nothing_as_current(monkeypatch):
    m = build(D.stale())
    assert not m.live and m.live_word == "Failed" and m.pills == (("unknown", "data is old"),)
    assert all(g.old and not g.word and not g.rate and not g.flow for g in (m.focal, *m.others))
    seen = words(monkeypatch)
    draw(D.stale())
    assert "OLD READING" in seen and "RISING" not in seen and "old data" in seen


def test_the_chosen_gauge_and_12h():
    m = build(gauge="town quay", hour_format="12h")
    assert m.focal.name == "Town Quay" and m.focal.when == "12:30 AM" and len(m.others) == 3
    assert build(gauge="nobody").focal.name == "Greyholm Bridge"


def test_more_gauges_than_cards(monkeypatch):
    rows = D.gauges() + [D.gauge("extra", "Extra", "Alder Brook", 1.0, 0.0, (0.5, 1.5))]
    m = build(D.view(gauge_list=rows))
    assert len(m.others) == 3 and m.more == 1
    seen = words(monkeypatch)
    draw(D.view(gauge_list=rows))
    assert any("1 more gauge not shown" in s for s in seen)


def test_a_long_name_stays_inside_its_room():
    """Letter-spaced capitals are wider than the plain words: a long name ran into the word beside it."""
    from ttywall.render.gfx.rivers import fit_caps

    c = wx.C(size=(600, 40))
    for name in ("Greyholm", "Neustädt am langen Fluss Unterwasser", "W" * 40):
        for size, room in ((17, 354), (15, 200), (13, 60)):
            assert c.caps(0, 20, fit_caps(c, name, size, room), size) <= room
    assert fit_caps(c, "Greyholm", 17, 354) == "GREYHOLM" and fit_caps(c, "Greyholm", 17, 5) == ""


def test_the_board_follows_the_gauge():
    assert M.board_of([1.78, 0.9, 2.1, 3.62], "m") == M.Board(0, 4, 1)
    high = M.board_of([58.49], "m")                          # a level above a survey datum
    assert 57 <= high.lo < 58.49 < high.hi <= 60
    assert M.board_of([-0.2, 0.4], "m").lo < -0.2
    cm = M.board_of([280, 1069], "cm")
    assert cm.lo == 0 and cm.hi >= 1069 and cm.hi / cm.major <= 8


def test_marks_records_and_missing_values(monkeypatch):
    rows = [D.gauge("a", "Gauge A", "Salzbach", 2.8, None, (1, 2), datum=False, record=10.69,
                    marks=[{"level": 6.2, "name": "WSV flood mark I", "provider": True}])]
    for key in ("typical_low", "typical_high"):
        del rows[0][key]
    seen = words(monkeypatch)
    draw(D.view(gauge_list=rows))
    assert "WSV flood mark I  6.20 m" in seen and "RISING" not in seen
    empty = {"key": "b", "name": "Gauge B", "level": None, "at": None, "error": "no such station", "marks": []}
    seen.clear()
    draw(D.view(gauge_list=[D.gauges()[0], empty]))
    assert "NO READING" in seen and "no such station" in seen


@pytest.mark.parametrize("view", [D.view(), D.stale(), D.marked(), D.view(gauge_list=[]),
                                  D.view(gauge_list=D.gauges()[:1]), D.view(state=SourceState.STALE)])
@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (720, 1280)])
def test_every_state_draws(view, size):
    draw(view, *size)


def test_only_what_changed_is_drawn_again():
    s = draw(D.view())
    before = dict(s.drawn)
    s.render(D.NOW + 1)
    assert s.drawn == before
