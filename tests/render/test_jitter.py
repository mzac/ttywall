from ttywall.render.cells import SPACE, Grid
from ttywall.render.jitter import jitter_offset, shift_grid


def test_cycle_changes_each_hour():
    seen = [jitter_offset(h * 3600 + 5) for h in range(4)]
    assert seen == [(0, 0), (1, 0), (1, 1), (0, 1)]
    assert jitter_offset(4 * 3600) == (0, 0)


def _grid(cols, rows):
    g = Grid(cols, rows)
    for y in range(rows):
        for x in range(cols):
            g.set(x, y, chr(ord("a") + (x + y * cols) % 26), fg=1 + y % 7, bg=4 if y == 0 else 8)
    return g


def test_shift_right_and_down_moves_every_cell():
    g = _grid(5, 4)
    o = shift_grid(g, 1, 1)
    for y in range(1, 4):
        for x in range(1, 5):
            assert o.get(x, y) == g.get(x - 1, y - 1)
    # vacated cells: blank, in the colours of their moved neighbour (a header bar carries on)
    assert all(o.get(x, 0)[0] == SPACE for x in range(5))
    assert all(o.get(0, y)[0] == SPACE for y in range(4))
    assert o.get(0, 1)[2] == g.get(0, 0)[2] == 4  # row 1 is the old header now
    assert o.get(3, 0)[2] == 4
    assert g.get(0, 0)[0] == ord("a")  # the original is untouched


def test_shift_right_only_and_down_only():
    g = _grid(4, 3)
    r = shift_grid(g, 1, 0)
    assert [r.get(x, 2) for x in range(1, 4)] == [g.get(x, 2) for x in range(3)]
    assert r.get(0, 2)[0] == SPACE and r.get(0, 2)[2] == g.get(0, 2)[2]
    d = shift_grid(g, 0, 1)
    assert [d.get(x, 2) for x in range(4)] == [g.get(x, 1) for x in range(4)]
    assert d.get(2, 0)[0] == SPACE and d.get(2, 0)[2] == g.get(2, 0)[2]


def test_shift_zero_is_copy_and_tiny_grids_survive():
    g = _grid(3, 2)
    assert shift_grid(g, 0, 0) == g
    for c, r in ((1, 1), (1, 3), (3, 1), (0, 0)):
        o = shift_grid(Grid(c, r), 1, 1)
        assert (o.cols, o.rows) == (c, r)
