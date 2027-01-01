"""The school day scene (#822): every state draws, only what changed is redrawn, the last five minutes tick."""
from __future__ import annotations

import pytest

from tests.render.gfx import schoolday_data as D
from ttywall.core import pagescenes
from ttywall.render import gfx

pytest.importorskip("PIL")


def scene(**options):
    return gfx.make_scene("schoolday", 960, 540, fmt="xrgb8888", **options)


def test_options_and_the_text_version():
    o = pagescenes.normalise({"scene": "schoolday", "source": "school", "title": " Hill  side "})
    assert o == {"source": "school", "title": "Hill side", "hour_format": "inherit", "alerts": True}
    for bad in ({}, {"source": "school", "hour_format": "13h"}, {"source": "school", "title": "x" * 41}):
        with pytest.raises(ValueError):
            pagescenes.normalise({"scene": "schoolday", **bad})
    boxes = pagescenes.text_boxes({"scene": "schoolday", "source": "school"})
    assert [b["widget"] for b in boxes] == ["school.now", "school.day"]


def test_only_what_changed_is_drawn_again():
    sc = scene()
    sc.set_data(D.view())
    sc.render(D.NOW)
    sc.render(D.NOW + 30)                                   # the same minute
    assert set(sc.drawn.values()) == {1}
    sc.render(D.NOW + 60)
    assert sc.drawn["hero"] == 2 and sc.drawn["bells"] == 2 and sc.drawn["next"] == 1 and sc.drawn["today"] == 1


def test_the_last_five_minutes_tick():
    view, now, _ = D.case("lastfive")
    sc = scene()
    sc.set_data(view)
    sc.render(now)
    sc.render(now + 1)
    assert sc.drawn["hero"] == 2 and sc.drawn["next"] == 1


def test_every_state_draws_without_a_failed_part(caplog):
    for name in ("", "break", "lastfive", "before", "justbefore", "after", "weekend", "holiday", "short", "stale",
                 "empty", "long", "crit"):
        view, now, alert = D.case(name)
        sc = scene(title=D.TITLE, hour_format="12h" if name == "long" else "24h")
        sc.set_data(view)
        sc.set_alert(*alert)
        sc.render(now)
    sc = scene()
    sc.set_data(None)
    sc.render(D.NOW)
    assert "failed" not in caplog.text
