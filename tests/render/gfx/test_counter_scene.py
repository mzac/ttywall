"""The counter scene (#818): every state draws, only what changed is redrawn, a new number flashes once."""
from __future__ import annotations

import pytest

from tests.render.gfx import counter_data as D
from ttywall.render import countermodel as M
from ttywall.render import gfx

pytest.importorskip("PIL")


def scene(**options):
    return gfx.make_scene("counter", 960, 540, fmt="xrgb8888", **{"tz": "UTC", **options})


def test_a_new_number_flashes_once_and_is_just_ready_for_two_minutes():
    eng, t = D.bakery()
    row = D.view_of(eng).facts["boards"][0]
    since = row["counter"]["since"]
    for age, flash, just in ((0.5, True, True), (2.5, False, True), (119, False, True), (121, False, False)):
        m = M.counter_of(row, since + age)
        assert (m.flash, m.just) == (flash, just), age
    assert m.ready == ("47", "45", "44") and m.preparing == ("48", "49", "50", "51")


def test_a_collected_newest_number_leaves_no_just_ready():
    eng, _ = D.bakery()
    D.do(eng, "collect", 47)
    m = M.counter_of(D.view_of(eng).facts["boards"][0], D.NOW)
    assert m.ready == ("45", "44") and not m.just and not m.flash


def test_only_what_changed_is_drawn_again():
    eng, _ = D.bakery()
    sc = scene()
    sc.set_data(D.view_of(eng))
    sc.render(D.NOW)
    D.do(eng, "order")
    sc.set_data(D.view_of(eng))
    sc.render(D.NOW + 1)
    assert sc.drawn["preparing"] == 2 and sc.drawn["ready"] == 1 and sc.drawn["specials"] == 1


def test_every_state_draws_without_a_failed_part(caplog):
    for name in ("bakery", "flash", "later", "busy", "long", "empty", "nospecials", "nohours", "closed", "crit",
                 "stale"):
        view, now, alert = D.case(name)
        sc = scene(title=D.TITLE)
        sc.set_data(view)
        sc.set_alert(*alert)
        sc.render(now)
    for view in (None, D.view_of(D.engine()[0])):
        sc = scene(board="nope")
        sc.set_data(view)
        sc.render(D.NOW)
    assert "failed" not in caplog.text
