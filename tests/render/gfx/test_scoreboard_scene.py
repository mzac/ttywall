"""The scoreboard scene (#813): redrawn only when something shows differently, and the one pulse of a new score."""
from __future__ import annotations

import pytest

from tests.render.gfx import scoreboard_data as D
from ttywall.render import gfx

pytest.importorskip("PIL")


def scene(**options):
    return gfx.make_scene("scoreboard", 960, 540, fmt="xrgb8888", **{"tz": "UTC", **options})


def test_running_clock_redraws_once_a_second_and_a_score_pulses_once():
    eng, now = D.basketball()
    sc = scene()
    sc.set_data(D.view_of(eng, now))
    sc.render(now + 0.1)
    built = sc.builds
    sc.render(now + 0.4)
    assert sc.builds == built
    centre = sc.drawn["centre"]
    sc.render(now + 1.1)
    assert sc.drawn["centre"] == centre + 1 and sc.drawn["home"] == 1
    D.do(eng, "inc", "home_score", 2)
    sc.set_data(D.view_of(eng, now + 1.2))
    sc.render(now + 1.2)
    assert sc.model(D.view_of(eng, now + 1.5), now + 1.5)[2] == ("home",)
    assert sc.model(D.view_of(eng, now + 2.5), now + 2.5)[2] == ()


def test_every_state_draws_without_a_failed_part(caplog):
    for name in ("basketball", "volleyball", "football", "generic", "paused_crit", "stale", "nooper"):
        options, view, now, alert, keys = D.case(name)
        sc = scene(**options)
        sc.set_data(view)
        sc.set_operable(keys)
        sc.set_alert(*alert)
        sc.render(now)
    for view in (None, D.view_of(D.engine()[0], D.NOW)):
        sc = scene(board="nope")
        sc.set_data(view)
        sc.render(D.NOW)
    assert "failed" not in caplog.text
