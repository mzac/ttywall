"""Page layout rules (issue #15): validation, first free space, auto-arrange."""

import pytest

from ttywall.core import pagelayout as PL


def page(*boxes, cols=12, rows=12):
    return {"grid": {"cols": cols, "rows": rows}, "boxes": [{"widget": w, "at": list(a)} for w, a in boxes]}


def test_problems_found():
    assert PL.problems(page(("problems", (0, 0, 12, 12)))) == []
    assert PL.problems(page(("problems", (0, 0, 13, 1))))[0].startswith("box 1")
    assert "overlaps" in PL.problems(page(("a", (0, 0, 6, 6)), ("b", (5, 5, 3, 3))))[0]
    assert PL.problems(page(("a", (0, 0, 6, 6)), ("b", (6, 0, 6, 6)))) == []  # touching is fine
    assert PL.problems({"grid": {"cols": 0, "rows": 3}})
    assert PL.problems({"grid": 5}) and PL.problems({"boxes": "x"}) and PL.problems({"boxes": [{"at": [1]}]})


def test_first_free_space_and_sizes():
    d = page()
    assert PL.first_free(d, "problems")[:2] == [0, 0]
    d = page(("problems", (0, 0, 8, 7)))
    at = PL.first_free(d, "clock")
    assert not PL._overlap(at, [0, 0, 8, 7]) and at[0] == 8 and at[1] == 0  # beside, top first
    d = page(("problems", (0, 0, 12, 12)))
    with pytest.raises(PL.LayoutError):
        PL.first_free(d, "clock")
    # a gap too small for the default is filled with a smaller box, never below the minimum
    d = page(("a", (0, 0, 12, 10)))
    at = PL.first_free(d, "clock")
    assert at[1] == 10 and at[3] == 2 and at[2] >= PL.min_size("clock", 12, 12)[0]
    # sizes follow the grid: more cells on a finer grid
    assert PL.min_size("problems", 24, 24)[0] > PL.min_size("problems", 12, 12)[0]


@pytest.mark.parametrize("n", [1, 2, 3, 4, 5, 6, 7])
def test_arrange_fills_the_grid_without_overlap(n):
    ws = ["problems", "k.summary", "k.clock", "x.alerts", "y.other", "z.other", "w.other"][:n]
    d = page(*[(w, (0, 0, 1, 1)) for w in ws], cols=24, rows=20)
    d["boxes"] = d["boxes"][::-1]  # order kept in the answer, problems laid out first
    at = PL.arrange(d)
    for b, a in zip(d["boxes"], at, strict=True):
        b["at"] = a
        mw, mh = PL.min_size(b["widget"], 24, 20)
        assert a[2] >= mw and a[3] >= mh
    assert PL.problems(d) == []
    assert sum(a[2] * a[3] for a in at) == 24 * 20  # no gap


def test_arrange_problems_first_and_too_many():
    d = page(("a.clock", (0, 0, 1, 1)), ("problems", (3, 3, 1, 1)))
    at = PL.arrange(d)
    assert at[1][:2] == [0, 0] and at[1][2] * at[1][3] >= at[0][2] * at[0][3]
    assert PL.arrange(page()) == []
    with pytest.raises(PL.LayoutError):
        PL.arrange(page(*[("problems", (0, 0, 1, 1))] * 20, cols=4, rows=4))


def test_fill_gaps_grows_neighbours_without_overlap():
    d = page(("problems", (0, 0, 4, 12)), ("clock", (8, 0, 4, 6)), ("clock", (8, 6, 4, 6)))
    at = PL.fill_gaps(d)
    assert PL.problems(page(*zip(["problems", "clock", "clock"], at, strict=True))) == []
    assert sum(w * h for _, _, w, h in at) == 144  # the whole grid is used
    # boxes that already overlap or leave the grid stay where they are
    bad = page(("a", (0, 0, 6, 6)), ("b", (5, 5, 3, 3)), ("c", (0, 10, 2, 2)))
    got = PL.fill_gaps(bad)
    assert got[0] == [0, 0, 6, 6] and got[1] == [5, 5, 3, 3] and got[2] != [0, 10, 2, 2]
    assert PL.fill_gaps(page()) == []


def test_box_limit_only_for_web_writes():
    many = page(*[("clock", (0, 0, 1, 1))] * (PL.MAX_BOXES + 1))
    assert PL.problems(many, limit=True) == [f"boxes: at most {PL.MAX_BOXES}"]
    assert PL.problems(many)  # still overlapping, without the limit


# ---- push, gravity, natural sizes (issues #91, #88) -------------------------------------------------------


def no_overlap(doc, at):
    d = {**doc, "boxes": [{**b, "at": a} for b, a in zip(doc["boxes"], at, strict=True)]}
    return PL.problems(d) == []


def test_push_down_cascades():
    d = page(("a", (0, 0, 6, 3)), ("b", (0, 3, 6, 3)), ("c", (0, 6, 6, 3)), cols=12, rows=12)
    got = PL.push(d, 0, [0, 2, 6, 3], gravity=False)
    assert got[0] == [0, 2, 6, 3] and got[1] == [0, 5, 6, 3] and got[2] == [0, 8, 6, 3]
    assert no_overlap(d, got)


def test_push_gravity_floats_up_and_keep_mode_does_not():
    d = page(("a", (0, 0, 6, 3)), ("b", (0, 3, 6, 3)), ("c", (6, 0, 6, 6)))
    got = PL.push(d, 0, [6, 6, 6, 3], gravity=True)  # a moves away: b floats up
    assert got[1] == [0, 0, 6, 3] and got[0] == [6, 6, 6, 3]
    keep = PL.push(d, 0, [6, 6, 6, 3], gravity=False)
    assert keep[1] == [0, 3, 6, 3]


def test_push_sideways_when_the_move_is_horizontal():
    d = page(("a", (0, 0, 3, 4)), ("b", (4, 0, 3, 4)), ("c", (7, 0, 3, 4)))
    got = PL.push(d, 0, [2, 0, 3, 4], gravity=False)  # mostly horizontal: b moves right, c is pushed too
    assert got == [[2, 0, 3, 4], [5, 0, 3, 4], [8, 0, 3, 4]]
    assert no_overlap(d, got)


def test_dragging_a_box_past_its_neighbour_swaps_them():
    d = page(("a", (0, 0, 6, 4)), ("b", (0, 4, 6, 3)), cols=12, rows=12)
    # moved less than b's height: b is pushed down (there is no room above a)
    assert PL.push(d, 0, [0, 2, 6, 4], gravity=False) == [[0, 2, 6, 4], [0, 6, 6, 3]]
    # moved by b's height: b takes the space a left (above it) instead of being pushed to the bottom
    assert PL.push(d, 0, [0, 3, 6, 4], gravity=False) == [[0, 3, 6, 4], [0, 0, 6, 3]]
    # sideways too
    s = page(("a", (0, 0, 4, 4)), ("b", (4, 0, 4, 4)), cols=12, rows=12)
    assert PL.push(s, 0, [4, 0, 4, 4], gravity=False) == [[4, 0, 4, 4], [0, 0, 4, 4]]
    # a resize never swaps: growing a pushes b down
    assert PL.push(d, 0, [0, 0, 6, 7], gravity=False)[1] == [0, 7, 6, 3]


def test_push_leftwards():
    d = page(("a", (9, 0, 3, 4)), ("b", (5, 0, 3, 4)))
    got = PL.push(d, 0, [7, 0, 3, 4], gravity=False, direction="left")
    assert got[1] == [4, 0, 3, 4] and no_overlap(d, got)


def test_push_refused_at_the_grid_edge():
    d = page(("a", (0, 0, 12, 6)), ("b", (0, 6, 12, 6)))
    with pytest.raises(PL.LayoutError):
        PL.push(d, 0, [0, 3, 12, 7])  # b would have to leave the grid in every direction, and it is no trade
    with pytest.raises(PL.LayoutError):
        PL.push(d, 0, [0, 8, 12, 6])  # the dragged box itself leaves it


def test_push_resize_pushes_and_shrinking_lets_neighbours_float_back():
    d = page(("a", (0, 0, 12, 3)), ("b", (0, 3, 12, 3)))
    grown = PL.push(d, 0, [0, 0, 12, 5])
    assert grown[1] == [0, 5, 12, 3]
    d2 = {**d, "boxes": [{**b, "at": a} for b, a in zip(d["boxes"], grown, strict=True)]}
    back = PL.push(d2, 0, [0, 0, 12, 3], gravity=True)
    assert back[1] == [0, 3, 12, 3]


def test_push_keeps_minimum_sizes():
    d = page(("problems", (0, 0, 12, 6)), ("b", (0, 6, 12, 6)))
    mw, mh = PL.min_size("problems", 12, 12)
    with pytest.raises(PL.LayoutError):
        PL.push(d, 0, [0, 0, mw - 1, 6])
    assert PL.push(d, 0, [0, 0, mw, mh])  # exactly the minimum is fine
    small = page(("problems", (0, 0, 2, 2)))  # already below it: may not shrink further, may move
    assert PL.push(small, 0, [1, 1, 2, 2])
    with pytest.raises(PL.LayoutError):
        PL.push(small, 0, [1, 1, 1, 2])


def test_compact_leaves_fixed_boxes():
    got = PL.compact([[0, 5, 3, 3], [0, 8, 3, 2]], fixed=(0,))
    assert got == [[0, 5, 3, 3], [0, 8, 3, 2]]
    assert PL.compact([[0, 5, 3, 3], [0, 8, 3, 2]]) == [[0, 0, 3, 3], [0, 3, 3, 2]]


H = {"s.big": PL.Spec((20, 5), (100, 20), (160, 30), "both"), "s.strip": PL.Spec((10, 2), (60, 3), (240, 3), "width")}


@pytest.mark.parametrize("cols,rows", [(160, 45), (240, 67), (320, 90)])
def test_natural_sizes_follow_hints_at_each_target(cols, rows):
    d = page(("problems", (0, 0, 1, 1)), ("s.big", (0, 0, 1, 1)), ("s.strip", (0, 0, 1, 1)), ("x.other", (0, 0, 1, 1)),
             cols=24, rows=24)
    ref = (cols, rows - 2)
    at, left = PL.natural(d, H, ref)
    assert no_overlap(d, at) and PL.problems({**d, "boxes": [{**b, "at": a} for b, a in zip(d["boxes"], at, strict=True)]}) == []
    assert at[0][:2] == [0, 0]  # the problems box first
    for b, a in zip(d["boxes"], at, strict=True):
        mn = PL.min_size(b["widget"], 24, 24, H, ref)
        assert a[2] >= mn[0] and a[3] >= mn[1]
    assert left == 24 * 24 - sum(a[2] * a[3] for a in at)


def test_natural_preferred_scales_with_target_resolution():
    d = page(("s.big", (0, 0, 1, 1)), cols=24, rows=24)
    small = PL.natural(d, H, (160, 43))[0][0]
    large = PL.natural(d, H, (320, 88))[0][0]
    assert small[2] > large[2]  # the same characters are fewer cells on a bigger screen


def test_natural_fill_respects_max_and_grow():
    d = page(("s.strip", (0, 0, 1, 1)), cols=24, rows=24)
    at, left = PL.natural_fill(d, H, (160, 43))
    assert at[0][2] == 24 and at[0][3] == PL.default_size("s.strip", 24, 24, H, (160, 43))[1]  # width only
    d = page(("s.big", (0, 0, 1, 1)), cols=24, rows=24)
    at, _ = PL.natural_fill(d, H, (160, 43))
    mw, mh = PL.max_size("s.big", 24, 24, H, (160, 43))
    assert at[0][2] <= mw and at[0][3] <= mh


def test_natural_too_many_boxes_raises():
    d = page(*[("problems", (0, 0, 1, 1))] * 20)
    with pytest.raises(PL.LayoutError):
        PL.natural(d)


def test_fit_box_pushes_neighbours():
    d = page(("a.clock", (0, 0, 2, 2)), ("b", (0, 2, 12, 4)))
    got = PL.fit_box(d, 0)
    dw, dh = PL.default_size("a.clock", 12, 12)
    assert got[0][2:] == [dw, dh] and no_overlap(d, got)


@pytest.mark.parametrize("cols,rows", [(160, 45), (240, 67), (320, 90)])
def test_natural_fill_uses_the_page(cols, rows):
    ref = (cols, rows - 2)
    # widgets without a maximum use the whole page
    d = page(("problems", (0, 0, 1, 1)), ("x.other", (0, 0, 1, 1)), ("y.other", (0, 0, 1, 1)), cols=24, rows=24)
    at, left = PL.natural_fill(d, None, ref)
    assert left == 0 and no_overlap(d, at)
    # a widget with a maximum stops there; the others take the rest of their row and the free rows
    hd = {"c.clock": PL.Spec((16, 3), (30, 6), (80, 16), "both")}
    d = page(("problems", (0, 0, 1, 1)), ("c.clock", (0, 0, 1, 1)), cols=12, rows=12)
    at, left = PL.natural_fill(d, hd, ref)
    mw, mh = PL.max_size("c.clock", 12, 12, hd, ref)
    assert at[1][2] <= mw and at[1][3] <= mh and no_overlap(d, at)
    assert at[0][:2] == [0, 0] and at[0][3] == 12 and at[0][2] + at[1][2] == 12
    assert left == (12 - at[1][3]) * at[1][2]


# ---- the drag rules: full pages, edges, trading places, gravity for the dragged box (issue #15) -----------------


def grid3(w="clock"):
    return page(*[(w, (c * 4, r * 4, 4, 4)) for r in range(3) for c in range(3)])


def solve(d, i, a, **kw):
    gc, gr = PL.grid_of(d)
    at = [list(b["at"]) for b in d["boxes"]]
    mins = [list(PL.min_size(b["widget"], gc, gr)) for b in d["boxes"]]
    return PL.solve(at, mins, i, a, gc, gr, **kw)


def test_full_page_resize_takes_space_from_the_neighbour_on_that_edge():
    d = grid3()
    got = PL.push(d, 4, [4, 4, 5, 4], gravity=False, edge="e")  # centre grows east: the east box gives up a column
    assert got[4] == [4, 4, 5, 4] and got[5] == [9, 4, 3, 4] and no_overlap(d, got)
    got = PL.push(d, 4, [4, 4, 4, 5], gravity=False, edge="s")
    assert got[4] == [4, 4, 4, 5] and got[7] == [4, 9, 4, 3]
    got = PL.push(d, 4, [3, 4, 5, 4], gravity=False, edge="w")
    assert got[3] == [0, 4, 3, 4]
    got = PL.push(d, 4, [4, 3, 4, 5], gravity=False, edge="n")  # growing north: the box above shrinks, nothing leaves the grid
    assert got[1] == [4, 0, 4, 3] and no_overlap(d, got)


def test_full_page_corner_resize_takes_space_on_both_edges():
    d = grid3()
    got = PL.push(d, 4, [4, 4, 5, 5], gravity=False, edge="se")  # centre grows by its south-east corner
    assert got[4] == [4, 4, 5, 5] and got[5] == [9, 4, 3, 4] and got[7] == [4, 9, 4, 3] and no_overlap(d, got)
    assert got[8][2] * got[8][3] == 12  # the corner box gave up one column or one row
    got = PL.push(d, 4, [3, 3, 5, 5], gravity=False, edge="nw")
    assert got[4] == [3, 3, 5, 5] and got[1] == [4, 0, 4, 3] and got[3] == [0, 4, 3, 4] and no_overlap(d, got)


def test_full_page_resize_stops_at_the_neighbours_minimum():
    d = grid3("problems")
    mw = PL.min_size("problems", 12, 12)[0]
    most = 12 - 4 - mw  # the east box keeps its minimum width
    if most > 4:
        assert PL.push(d, 4, [4, 4, most, 4], gravity=False, edge="e")[5][2] == mw
        with pytest.raises(PL.LayoutError):
            PL.push(d, 4, [4, 4, most + 1, 4], gravity=False, edge="e")


def test_full_page_move_trades_places():
    d = grid3()
    got = PL.push(d, 4, [1, 4, 4, 4], gravity=False)  # the middle is over the west box: they trade
    assert got[4] == [0, 4, 4, 4] and got[3] == [4, 4, 4, 4]
    got = PL.push(d, 0, [4, 0, 4, 4])
    assert got[0] == [4, 0, 4, 4] and got[1] == [0, 0, 4, 4]
    with pytest.raises(PL.LayoutError):
        PL.push(d, 4, [2, 4, 4, 4], gravity=False)  # a trade needs the middle of the box over the other one


def test_gravity_floats_the_dragged_box_too():
    d = page(("a", (0, 0, 6, 6)), ("b", (6, 0, 6, 6)))
    assert PL.push(d, 1, [6, 6, 6, 6], gravity=True)[1] == [6, 0, 6, 6]
    assert PL.push(d, 1, [6, 6, 6, 6], gravity=False)[1] == [6, 6, 6, 6]


def test_push_up_and_resize_north_pushes_up():
    d = page(("a", (0, 0, 6, 3)), ("b", (0, 6, 6, 3)), ("c", (0, 9, 6, 3)))
    got = PL.push(d, 1, [0, 3, 6, 6], gravity=False, edge="n")  # grows north into free space: nothing else moves
    assert got[0] == [0, 0, 6, 3]
    got = solve(d, 2, [0, 4, 6, 8], edge="n", gravity=False)  # up into b: b is pushed up, a is not in its way
    assert got is None or no_overlap(d, got)


def test_gravity_is_off_by_default_and_pack_up_closes_gaps_once():
    d = {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "a", "at": [0, 0, 6, 3]}, {"widget": "b", "at": [6, 0, 6, 3]}]}
    got = PL.push(d, 1, [6, 5, 6, 3])
    assert got == [[0, 0, 6, 3], [6, 5, 6, 3]]  # a box moved down stays down, the gap is kept
    d["boxes"][1]["at"] = [6, 5, 6, 3]
    assert PL.pack_up(d) == [[0, 0, 6, 3], [6, 0, 6, 3]]
    d["boxes"][0]["at"] = [0, 2, 6, 3]
    d["boxes"][1]["at"] = [0, 6, 6, 3]
    assert PL.pack_up(d) == [[0, 0, 6, 3], [0, 3, 6, 3]]


@pytest.mark.parametrize("cols,rows", [(160, 45), (240, 67), (320, 90)])
def test_natural_uses_content_size_between_min_and_max(cols, rows):
    d = page(("s.big", (0, 0, 1, 1)), ("s.big", (0, 0, 1, 1)), ("s.strip", (0, 0, 1, 1)), cols=24, rows=24)
    ref = (cols, rows - 2)
    plain, _ = PL.natural(d, H, ref)
    got, _ = PL.natural(d, H, ref, {0: (30, 6), 1: (500, 500), 2: (1, 1)})
    assert got[0][2] <= plain[0][2] and got[0][3] < plain[0][3]  # small content: smaller box
    mx = PL.max_size("s.big", 24, 24, H, ref)
    assert got[1][2] <= mx[0] and got[1][3] <= mx[1]  # huge content: capped at the maximum
    mn = PL.min_size("s.strip", 24, 24, H, ref)
    assert got[2][2] >= mn[0] and got[2][3] >= mn[1]
    assert no_overlap(d, got)
    assert PL.natural(d, H, ref, None)[0] == plain and PL.natural(d, H, ref, {})[0] == plain
