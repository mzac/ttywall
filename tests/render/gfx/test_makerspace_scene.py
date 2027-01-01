"""The makerspace page (#823): its model, options, text version and pictures."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.render.gfx import makerspace_data as D  # noqa: E402
from ttywall.core import makerspaceopts, pagescenes  # noqa: E402
from ttywall.core.state import SourceState  # noqa: E402
from ttywall.render import makerspacemodel as M  # noqa: E402
from ttywall.settings.refs import box_sources  # noqa: E402


def model(view=None, companions=None, now=D.NOW, **more):
    return M.build(D.space() if view is None else view, now, makerspaceopts.normalise(D.options(**more)),
                   D.companions() if companions is None else companions)


def test_open_page_says_what_the_mockup_says():
    m = model()
    assert (m.sign, m.since, m.line2) == ("open", "since 17:30", "Open evening until 22:00")
    assert m.strip.startswith("Open since 17:30  ·  4 free  ·  3 in use  ·  1 out of order  ·  next: Soldering")
    assert [(e.day, e.time) for e in m.events][::3] == [("Thu 19", "18:30"), ("Sat 28", "14:00")]
    assert (m.job.percent, m.job.word, m.job.when) == (64, "printing", "ready about 20:40")
    assert m.job.title == "Plant pot, part 2 of 3"


def test_closed_tells_the_next_entry_and_12h():
    now = D.at(19, 9, 15)
    m = model(D.space(False, since=D.at(18, 22, 10), message="", now=now), D.companions(now), now,
              hour_format="12h")
    assert (m.sign, m.since, m.line2, m.line3) == ("closed", "since 10:10 PM yesterday",
                                                   "Next: today at 6:30 PM", "Soldering for beginners")


def test_an_entry_that_is_on_now_is_listed_but_is_not_next():
    now = D.at(19, 19, 0)
    m = model(D.space(False, message="", now=now), D.companions(now), now)
    assert m.events[0].title == "Soldering for beginners" and m.events[0].day == "Today"
    assert (m.line2, m.line3) == ("Next: Sat 21 at 10:00", "Repair café") and "next: Repair" in m.strip


@pytest.mark.parametrize("view", [D.space(None), D.space(state=SourceState.STALE), D.space(False, state=SourceState.FAILED)])
def test_unknown_is_never_shown_as_closed(view):
    m = model(view)
    assert m.sign == "unknown" and "Closed" not in m.strip


def test_without_source_companions_and_machines():
    m = M.build(None, D.NOW, makerspaceopts.normalise({"source": "space"}), {})
    assert (m.sign, m.line2, m.machines, m.job, m.events_label) == ("unknown", "source not found", (), None, None)
    m = model(companions={})
    assert {x.state for x in m.machines} == {"unknown"} and m.job.word == "unknown"
    assert m.events_note == "source not found"


def test_sources_and_text_version():
    g = {"scene": "makerspace", **D.options()}
    assert pagescenes.sources_of(g) == {"space", "cal", "p1", "shed"}
    boxes = pagescenes.text_boxes(g)
    assert [b["widget"] for b in boxes] == ["space.state", "machines", "cal.agenda", "p1.job"]
    assert box_sources(boxes[1]) == {"shed"}
    assert [b["widget"] for b in pagescenes.text_boxes({"scene": "makerspace", "source": "space"})] == \
        ["space.state", "space.events"]


@pytest.mark.parametrize("w,h", [(1920, 1080), (1280, 720), (480, 270)])
def test_pictures(w, h):
    assert D.picture(w, h).size == (w, h)
    assert D.picture(w, h, data=D.space(None), machines=D.rows(24), hour_format="12h").size == (w, h)
    assert D.picture(w, h, machines=[], calendar="", printer="").size == (w, h)
