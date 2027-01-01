"""The "Birds heard today" page (#819)."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import birds_data as D  # noqa: E402
from ttywall.core import pagescenes  # noqa: E402
from ttywall.core.state import SourceState, SourceStatus, SourceView  # noqa: E402
from ttywall.render import birdsmodel as M  # noqa: E402
from ttywall.render import gfx  # noqa: E402
from ttywall.render.gfx import birds as B  # noqa: E402


def scene(view, now=D.NOW, w=1920, h=1080, **options):
    s = gfx.make_scene("birds", w, h, source="birds", **options)
    s.set_data(view)
    return s, s.render(now)


def test_options_and_text_boxes():
    g = {"scene": "birds", "source": "garden"}
    assert pagescenes.normalise(g) == {"source": "garden", "title": "", "hour_format": "inherit", "alerts": True}
    assert [b["widget"] for b in pagescenes.text_boxes(g)] == ["garden.latest", "garden.today", "garden.chorus"]
    for bad in ({"scene": "birds"}, {**g, "hour_format": "25h"}, {**g, "title": "x" * 41}):
        with pytest.raises(ValueError):
            pagescenes.normalise(bad)


@pytest.mark.parametrize("size", [(1920, 1080), (1280, 720), (1080, 1920), (3840, 2160), (320, 200)])
def test_sizes(size):
    assert scene(D.view(), w=size[0], h=size[1])[1].size == size


def test_states_are_drawn():
    failed = SourceView("birds", (), {}, SourceStatus(state=SourceState.FAILED, last_ok=None), D.NOW)
    pictures = [scene(v, now)[1].tobytes() for v, now in (
        (D.view(), D.NOW), (D.view(state=SourceState.FAILED), D.NOW), (D.view(empty=True), D.NOW),
        (D.view(sun=False), D.NOW), (failed, D.NOW), (None, D.NOW), (D.view(), D.NOW + 86400))]
    assert len(set(pictures)) == len(pictures)
    assert M.model(failed, D.NOW).reason == "the broker cannot be reached"


def test_only_what_changes_is_drawn_again():
    s, _ = scene(D.view())
    before = dict(s.drawn)
    s.render(D.NOW + 1)
    assert s.drawn == before


def test_the_chorus_and_the_span():
    m = M.model(D.view(), D.NOW)
    title, a, b, count = M.chorus(m)
    assert (title, a, b) == ("Dawn chorus", 4.5, 6.5) and count > 0
    assert M.span(m) == (3, 22)
    assert M.chorus(M.model(D.view(sun=False), D.NOW))[0] == "Busiest two hours"


def test_names_wrap_and_never_overflow():
    c = B.P.canvas(1920, 1080, 1.0)
    assert B.wrap_name(c, "Robin", (58, 40), 294) == (["Robin"], 58)
    for name in ("Northern Rough-winged Swallow", "Black-throated Blue Warbler of the Example Woodland", "X" * 60):
        lines, size = B.wrap_name(c, name, (58, 40), 294)
        assert all(c.tw(t, size, True) <= 295 for t in lines) and 1 <= len(lines) <= 2


def _texts(monkeypatch, view, now=D.NOW):
    """(text, box) of everything the band card writes."""
    out, text = [], B.wx.C.text

    def spy(self, x, y, s, size, *a, **k):
        w = self.tw(s, size, k.get("bold", False))
        x0 = x - {"l": 0, "m": w / 2, "r": w}[k.get("anchor", "ls")[0]]
        out.append((s, (x0, y - size * 0.74, x0 + w, y)))
        return text(self, x, y, s, size, *a, **k)

    monkeypatch.setattr(B.wx.C, "text", spy)
    scene(view, now)
    monkeypatch.undo()
    x, y, w, h = B.BAND
    return [(s, b) for s, b in out if b[0] >= x and y < b[3] <= y + h]


@pytest.mark.parametrize("rise, sset", [(5.1, 20.9), (8.0, 16.0), (9.5, 15.0), (11.0, 13.0)])
@pytest.mark.parametrize("hour_format", ["24h", "12h"])
def test_short_days_keep_the_words_apart(monkeypatch, rise, sset, hour_format):
    from dataclasses import replace
    v = D.view(hour_format=hour_format)
    sun = {k: int(D.MIDNIGHT + h * 3600) for k, h in (("dawn", rise - 0.7), ("rise", rise), ("set", sset), ("dusk", sset + 0.7))}
    got = _texts(monkeypatch, replace(v, facts={**v.facts, "sun": sun}))
    assert {"sunrise", "sunset", "Dawn chorus"} <= {s for s, _ in got}
    for i, (s, a) in enumerate(got):
        assert a[2] <= B.BAND[0] + B.BAND[2], s
        for t, b in got[i + 1:]:
            assert a[2] <= b[0] or b[2] <= a[0] or a[3] <= b[1] or b[3] <= a[1], (s, t)
