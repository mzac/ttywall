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
