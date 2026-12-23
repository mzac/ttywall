"""Flight selection and follow on a graphics radar page (docs/INTERFACES.md 16): keys, state, the scene it drives."""
from __future__ import annotations

import copy
import math

import pytest

pytest.importorskip("PIL")

from tests.render.gfx.synth import facts  # noqa: E402
from tests.transport.test_gfx_pages import _kb_rig, _press, _scene  # noqa: E402
from ttywall.core.state import Snapshot  # noqa: E402
from ttywall.plugins._adsb import NM_KM, STRIDE  # noqa: E402


def _publish(r, fx):
    r.store.publish("sky", Snapshot(items=[], facts=fx))


def _rig(clock, n=12):
    r = _kb_rig(clock)
    clock.advance(1.0)                            # the source's "last ok" must differ from the empty one of the rig
    _publish(r, facts(n))
    r.reg.render_pass()
    _scene(r).render(clock())
    _press(r, clock, "enter", "tab")              # radar control, focus on the flight list: Up/Down select
    return r


def _order(r):
    return _scene(r).flight_order()


def _move(fx, index, e=None, n=None):
    """A copy of the facts with aircraft ``index`` moved to (e, n) km."""
    fx = copy.deepcopy(fx)
    t = list(fx["tracks"])
    if e is not None:
        t[index * STRIDE], t[index * STRIDE + 1] = e, n
    fx["tracks"] = t
    return fx


def _refresh(r, clock, fx):
    clock.advance(1.0)
    _publish(r, fx)
    r.reg.render_pass()
    _scene(r).render(clock())


def test_up_down_select_from_the_top_and_stop_at_the_ends(clock):
    r = _rig(clock)
    order = _order(r)
    assert len(order) == 12
    _press(r, clock, "down")                      # the first press: the top row, whichever key
    assert r.v.keys.gfx.sel == order[0][0] and _scene(r).sel == order[0][0]
    _press(r, clock, "down", "down")
    assert r.v.keys.gfx.sel == order[2][0]
    _press(r, clock, "up")
    assert r.v.keys.gfx.sel == order[1][0]
    _press(r, clock, *["up"] * 5)
    assert r.v.keys.gfx.sel == order[0][0]
    _press(r, clock, *["down"] * 20)
    assert r.v.keys.gfx.sel == order[-1][0]
    r.v.keys.gfx.sel = ""
    _press(r, clock, "up")
    assert r.v.keys.gfx.sel == order[0][0]
    assert r.v.page == "radar"                    # the arrows do not change the page


def test_selection_is_keyed_by_hex_and_survives_a_re_sort(clock):
    r = _rig(clock)
    fx = facts(12)
    _press(r, clock, "down", "down", "down")
    hex_ = r.v.keys.gfx.sel
    before = [k for k, _ in _order(r)].index(hex_)
    assert before == 2
    idx = next(i for i, name in enumerate(fx["names"].split("\n")) if name.startswith(hex_))
    _refresh(r, clock, _move(fx, idx, 0.5, 0.5))   # now the nearest flight: the list order changes
    after = [k for k, _ in _order(r)].index(hex_)
    assert after < before                         # (the emergency flight stays on top)
    assert r.v.keys.gfx.sel == hex_ and _scene(r).sel == hex_
    _press(r, clock, "down")                      # the next move starts from where the flight is now
    assert r.v.keys.gfx.sel == _order(r)[after + 1][0]


def test_pan_keys_shift_arrows_and_the_linux_fallback(clock):
    r = _rig(clock)
    _press(r, clock, "tab")                       # back to the map
    sc = _scene(r)
    step = sc.range_km / 4
    pos = [0.0, 0.0]
    for key, (de, dn) in (("right", (1, 0)), ("sright", (1, 0)), ("sleft", (-1, 0)), ("left", (-1, 0)),
                          ("sup", (0, 1)), ("sdown", (0, -1)), ("pgup", (0, 1)), ("pgdn", (0, -1))):
        _press(r, clock, key)
        pos[0] += de * step
        pos[1] += dn * step
        assert (sc.view_de, sc.view_dn) == pytest.approx(pos), key
    assert r.v.keys.gfx.sel == ""                 # none of them selected anything


def test_the_server_asks_for_the_new_names():
    from ttywall.core import keyboard as K
    names = K.keys_for(K.NAVIGATE)
    assert {"sleft", "sright", "sup", "sdown", "pgup", "pgdn", "enter", "esc"} <= set(names)
    assert {"sleft", "sright", "sup", "sdown"} <= K.NAMES


def test_enter_follows_at_a_close_range_and_keeps_the_aircraft_centred(clock):
    r = _rig(clock)
    sc = _scene(r)
    fx = facts(12)
    _press(r, clock, "down", "down")
    hex_, cs = r.v.keys.gfx.sel, r.v.keys.gfx.sel_cs
    _press(r, clock, "enter")
    g = r.v.keys.gfx
    assert g.follow and sc.follow and sc.view_range == pytest.approx(10 * NM_KM)
    sc.render(clock())
    tr = next(t for t in sc.tracks if t.key == hex_)
    assert (sc.view_de, sc.view_dn) == pytest.approx(tr.pos(clock()))
    assert sc.view_text() == f"following {cs}"
    # the aircraft moves far: the view follows (sweep on: dead-reckoned position of the latest fix)
    idx = next(i for i, name in enumerate(fx["names"].split("\n")) if name.startswith(hex_))
    _refresh(r, clock, _move(fx, idx, 33.0, -21.0))
    tr = next(t for t in sc.tracks if t.key == hex_)
    assert (sc.view_de, sc.view_dn) == pytest.approx(tr.pos(clock()))
    assert math.hypot(sc.view_de - 33.0, sc.view_dn + 21.0) < 10
    assert r.reg.keyboard.footer(r.v, clock(), graphics=True)[2] == f"FOLLOW {cs}"


def test_follow_keeps_a_range_that_is_already_closer(clock):
    r = _rig(clock)
    _press(r, clock, "+", "+", "+", "down", "enter")   # 80 -> 50 -> 25 -> 10 NM, then follow
    assert r.v.keys.gfx.range_km == pytest.approx(10 * NM_KM)
    _press(r, clock, "esc", "+", "down", "enter")      # 5 NM: closer than the follow range, kept
    assert r.v.keys.gfx.range_km == pytest.approx(5 * NM_KM) and r.v.keys.gfx.follow


def test_follow_with_the_sweep_off_moves_at_the_data_rate(clock):
    r = _rig(clock)
    sc = _scene(r)
    fx = facts(12)
    _press(r, clock, "s", "down", "enter")
    assert not sc.sweeping and sc.follow
    pic = sc.render(clock())
    hex_ = r.v.keys.gfx.sel
    tr = next(t for t in sc.tracks if t.key == hex_)
    assert (sc.view_de, sc.view_dn) == pytest.approx((tr.ac.e, tr.ac.n))
    assert sc.render(clock()) is pic              # nothing changed: the very same picture object
    idx = next(i for i, name in enumerate(fx["names"].split("\n")) if name.startswith(hex_))
    _refresh(r, clock, _move(fx, idx, 40.0, 40.0))
    assert (sc.view_de, sc.view_dn) == pytest.approx((40.0, 40.0))
    assert sc.render(clock()) is not pic


def test_esc_clears_selection_and_follow_and_returns_the_view(clock):
    r = _rig(clock)
    sc = _scene(r)
    _press(r, clock, "+", "right", "down", "enter")
    pre = r.v.keys.gfx.pre
    assert pre is not None and r.v.keys.gfx.follow
    hex_ = r.v.keys.gfx.sel
    _press(r, clock, "esc")                       # first level: the follow ends, the view returns, the selection stays
    g = r.v.keys.gfx
    assert (g.sel, g.follow) == (hex_, False) and (g.range_km, g.de, g.dn) == pre
    assert sc.sel == hex_ and not sc.follow and sc.view_range == pytest.approx(pre[0])
    assert (sc.view_de, sc.view_dn) == pytest.approx(pre[1:])
    _press(r, clock, "esc")                       # second level: the selection
    assert r.v.keys.gfx.sel == "" and r.v.keys.gfx.control
    _press(r, clock, "esc")                       # third level: radar control ends, the zoom/pan stay until idle
    assert not r.v.keys.gfx.control and r.v.page == "radar"


def test_full_flow_arrive_take_control_select_follow_and_step_back(clock):
    r = _rig(clock)
    _press(r, clock, "esc")                       # the rig took control: start from outside
    r.go("text")
    _press(r, clock, "right")                     # arrive on the radar with the arrow
    assert r.v.page == "radar" and not r.v.keys.gfx.control
    sc = r.v.gfx_pump.scene                       # a new picture for the page: let it draw its flight list
    clock.advance(1.0)
    _publish(r, facts(12))
    r.reg.render_pass()
    sc.render(clock())
    _press(r, clock, "enter")
    assert r.reg.keyboard.footer(r.v, clock(), graphics=True)[2] == "RADAR CONTROL"
    _press(r, clock, "tab", "down", "down")
    assert r.v.keys.gfx.sel == sc.flight_order()[1][0]
    _press(r, clock, "enter")
    assert r.v.keys.gfx.follow
    assert r.reg.keyboard.footer(r.v, clock(), graphics=True)[2] == f"FOLLOW {r.v.keys.gfx.sel_cs}"
    _press(r, clock, "esc")
    assert not r.v.keys.gfx.follow and r.v.keys.gfx.sel
    _press(r, clock, "esc")
    assert not r.v.keys.gfx.sel and r.v.keys.gfx.control
    _press(r, clock, "esc")
    assert not r.v.keys.gfx.control
    _press(r, clock, "right")                     # outside control the arrow changes the page again
    assert r.v.page == "text"


def test_any_key_in_control_keeps_it_alive(clock):
    r = _rig(clock)
    clock.advance(100)
    _press(r, clock, "space")                     # not a radar key, but a key in control
    clock.advance(100)
    r.reg.render_pass()
    assert r.v.keys.gfx.control
    assert r.reg.keyboard.footer(r.v, clock(), graphics=True)[2] == "RADAR CONTROL  PAUSED"


def test_enter_without_a_selection_says_how(clock):
    r = _rig(clock)
    _press(r, clock, "enter")
    assert r.reg.keyboard.footer(r.v, clock(), graphics=True)[1] == "up/down selects a flight"
    assert not r.v.keys.gfx.follow


def test_panning_leaves_the_follow_and_keeps_the_selection(clock):
    r = _rig(clock)
    sc = _scene(r)
    _press(r, clock, "down", "enter")
    sc.render(clock())
    c = (sc.view_de, sc.view_dn)
    _press(r, clock, "right")
    g = r.v.keys.gfx
    assert not g.follow and g.sel
    assert (sc.view_de, sc.view_dn) == pytest.approx((c[0] + sc.range_km / 4, c[1]))


def test_a_lost_aircraft_ends_the_follow_with_a_note_and_back_to_the_receiver_view(clock):
    r = _rig(clock)
    sc = _scene(r)
    fx = facts(12)
    _press(r, clock, "down", "down", "enter")
    hex_, cs = r.v.keys.gfx.sel, r.v.keys.gfx.sel_cs
    assert cs
    idx = next(i for i, name in enumerate(fx["names"].split("\n")) if name.startswith(hex_))
    gone = copy.deepcopy(fx)
    gone["tracks"] = [v for i, v in enumerate(fx["tracks"]) if i // STRIDE != idx]
    gone["names"] = "\n".join(x for i, x in enumerate(fx["names"].split("\n")) if i != idx)
    gone["count"] = gone["with_position"] = 11
    _refresh(r, clock, gone)
    g = r.v.keys.gfx
    assert (g.sel, g.follow, g.range_km, g.de, g.dn) == ("", False, None, 0.0, 0.0)
    assert not sc.follow and sc.sel == "" and sc.view_range is None and (sc.view_de, sc.view_dn) == (0.0, 0.0)
    assert r.reg.keyboard.footer(r.v, clock(), graphics=True)[1] == f"lost {cs}"
    clock.advance(5)
    r.reg.render_pass()
    assert r.reg.keyboard.footer(r.v, clock(), graphics=True)[1] == ""


def test_a_lost_aircraft_that_was_only_selected_just_clears_the_selection(clock):
    r = _rig(clock)
    fx = facts(12)
    _press(r, clock, "+", "down")
    hex_ = r.v.keys.gfx.sel
    idx = next(i for i, name in enumerate(fx["names"].split("\n")) if name.startswith(hex_))
    gone = copy.deepcopy(fx)
    gone["tracks"] = [v for i, v in enumerate(fx["tracks"]) if i // STRIDE != idx]
    gone["names"] = "\n".join(x for i, x in enumerate(fx["names"].split("\n")) if i != idx)
    _refresh(r, clock, gone)
    assert r.v.keys.gfx.sel == "" and r.v.keys.gfx.range_km is not None   # the zoom stays


def test_moving_the_selection_while_following_ends_the_follow(clock):
    r = _rig(clock)
    _press(r, clock, "down", "enter")
    _press(r, clock, "down")
    g = r.v.keys.gfx
    assert not g.follow and g.sel == _order(r)[g.sel and 1][0] and g.range_km is None


def test_selection_and_follow_end_after_two_minutes_without_a_key_and_on_page_change(clock):
    r = _rig(clock)
    _press(r, clock, "down", "enter")
    clock.advance(119)
    r.reg.render_pass()
    assert r.v.keys.gfx.follow
    clock.advance(2)
    r.reg.render_pass()
    assert r.v.keys.gfx.is_default() and not _scene(r).follow and _scene(r).sel == ""
    _press(r, clock, "down")
    r.go("text")
    r.go("radar")
    assert r.v.keys.gfx.is_default()


def test_key_bar_with_a_selection(clock):
    r = _rig(clock)
    items = [h[:2] for h in _scene(r)._hints[0]]
    assert ("^v", "select") in items and ("Enter", "follow") not in items   # the rig is in list focus
    _press(r, clock, "down")
    items = [h[:2] for h in _scene(r)._hints[0]]
    assert items[:4] == [("Tab", "map"), ("^v", "select"), ("Enter", "follow"), ("Esc", "clear")]
    _press(r, clock, "enter")
    assert _scene(r)._hints[1].startswith("FOLLOW ")
    _press(r, clock, "esc", "esc")                # the follow, then the selection
    assert ("Enter", "follow") not in [h[:2] for h in _scene(r)._hints[0]]


def test_tab_switches_the_focus_and_the_arrows_follow_it(clock):
    r = _rig(clock)
    sc = _scene(r)
    g = r.v.keys.gfx
    assert g.focus == "list" and sc.focus == "list"
    _press(r, clock, "tab")                       # map: all four arrows pan, nothing is selected
    assert g.focus == "map" and sc.focus == "map"
    step = sc.range_km / 4
    _press(r, clock, "up", "up", "left")
    assert (sc.view_de, sc.view_dn) == pytest.approx((-step, 2 * step)) and g.sel == ""
    _press(r, clock, "down")
    assert sc.view_dn == pytest.approx(step)
    _press(r, clock, "btab")                      # Shift+Tab also switches
    assert g.focus == "list"
    _press(r, clock, "down", "down")              # list: Up/Down select and do not pan
    assert g.sel == _order(r)[1][0] and sc.view_dn == pytest.approx(step)
    _press(r, clock, "pgdn")
    assert g.sel == _order(r)[-1][0] or _order(r).index((g.sel, g.sel_cs)) > 1
    _press(r, clock, "pgup", "pgup", "pgup")
    assert g.sel == _order(r)[0][0]
    assert (sc.view_de, sc.view_dn) == pytest.approx((-step, step))   # PgUp/PgDn do not pan in list focus


def test_control_starts_on_the_map_and_esc_leaves_it(clock):
    r = _rig(clock)
    _press(r, clock, "esc", "esc")                # selection (none) then control: the focus is gone
    g = r.v.keys.gfx
    assert not g.control and _scene(r).focus == ""
    _press(r, clock, "enter")
    assert g.control and g.focus == "map" and _scene(r).focus == "map"


def test_hints_name_the_keys_of_each_focus():
    from ttywall.core import keyboard as K
    m = K.hints_for(K.PAGE, "navigate", graphics=True, control=True, focus="map")
    assert [h[1] for h in m][:4] == ["list", "pan", "zoom", "reset"]
    ls = K.hints_for(K.PAGE, "navigate", graphics=True, control=True, focus="list", flight=True)
    assert [(h[0], h[1]) for h in ls][:3] == [("Tab", "map"), ("^v", "select"), ("Enter", "follow")]
    assert K.resolve("up", K.PAGE, graphics=True, control=True) == "pan_up"
    assert K.resolve("up", K.PAGE, graphics=True, control=True, focus="list") == "gfx_sel_up"


# ---- F-keys follow a flight of the list (#443) ----------------------------------------------------------------------

def _plain_rig(clock, n=12, **kw):
    """The radar page as it opens: no radar control."""
    r = _kb_rig(clock, **kw)
    clock.advance(1.0)
    _publish(r, facts(n))
    r.reg.render_pass()
    _scene(r).render(clock())
    return r


def test_f_keys_follow_the_rows_of_the_list_and_esc_releases(clock):
    r = _plain_rig(clock)
    sc = _scene(r)
    rows = sc.list_order()
    assert rows == sc.flight_order()[:len(rows)] and len(rows) >= 3
    _press(r, clock, "+")                          # a zoom the release returns to
    zoomed = r.v.keys.gfx.range_km
    sc.render(clock())
    rows = sc.list_order()
    _press(r, clock, "f3")
    g = r.v.keys.gfx
    assert (g.sel, g.follow, g.control) == (rows[1][0], True, False) and sc.follow
    assert r.reg.keyboard.footer(r.v, clock(), graphics=True)[2] == f"FOLLOW {rows[1][1]}"
    assert ("Esc", "release") in [h[:2] for h in r.reg.keyboard.footer(r.v, clock(), graphics=True)[0]]
    _press(r, clock, "esc")
    g = r.v.keys.gfx
    assert not g.sel and not g.follow and g.range_km == pytest.approx(zoomed) and not sc.follow
    _press(r, clock, "esc")                        # nothing left to release: Esc resets the view as before
    assert r.v.keys.gfx.range_km is None


def test_f_key_again_releases_and_another_switches_the_target(clock):
    r = _plain_rig(clock)
    sc = _scene(r)
    _press(r, clock, "f2")
    first = r.v.keys.gfx.sel
    sc.render(clock())
    _press(r, clock, "f2")
    assert sc.list_order()[0][0] == first and not r.v.keys.gfx.follow and not r.v.keys.gfx.sel
    assert r.v.keys.gfx.range_km is None
    _press(r, clock, "f2")
    sc.render(clock())
    want = sc.list_order()
    if len(want) > 1:                              # (the followed view may hold one flight only)
        _press(r, clock, "f3")
        assert r.v.keys.gfx.sel == want[1][0] and r.v.keys.gfx.follow
    _press(r, clock, "esc")
    assert r.v.keys.gfx.range_km is None           # the view from before the first follow, not from between


@pytest.mark.parametrize("control", [False, True])
def test_the_same_f_key_releases_although_the_zoom_moved_the_list(clock, control):
    r = _plain_rig(clock)
    sc = _scene(r)
    if control:
        _press(r, clock, "enter")
    row = len(sc.list_order()[:9])
    key = ("f2", "f3", "f4", "f6", "f7", "f8", "f9", "f10", "f11")[row - 1]
    want = sc.list_order()[row - 1][0]
    _press(r, clock, key)
    sc.render(clock())
    g = r.v.keys.gfx
    assert g.follow and g.sel == want
    assert [k for k, _ in sc.list_order()].index(want) != row - 1      # the close range: fewer flights, another row
    _press(r, clock, key)
    g = r.v.keys.gfx
    assert not g.follow and g.range_km is None and g.control is control
    assert g.sel == (want if control else "")


def test_f_key_beyond_the_list_says_so(clock):
    r = _plain_rig(clock, n=2)
    _press(r, clock, "f9")
    assert not r.v.keys.gfx.sel
    assert r.reg.keyboard.footer(r.v, clock(), graphics=True)[1] == "no flight 7 in the list"


def test_custom_f_key_wins_over_the_radar_default(clock):
    r = _plain_rig(clock, keys={"f2": {"screen": "off"}})
    _press(r, clock, "f2")
    assert not r.v.keys.gfx.follow and not r.v.screen_on

