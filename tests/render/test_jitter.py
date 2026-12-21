from ttywall.render.cells import Grid
from ttywall.render.jitter import jitter_offset, shift_grid


def test_cycle_changes_each_hour():
    seen = [jitter_offset(h * 3600 + 5) for h in range(4)]
    assert seen == [(0, 0), (1, 0), (1, 1), (0, 1)]
    assert jitter_offset(4 * 3600) == (0, 0)


def test_shift_moves_one_cell():
    g = Grid(4, 3)
    g.set(0, 0, "A", 2, 3, True)
    g.set(3, 2, "Z")
    o = shift_grid(g, 1, 1)
    assert o.get(1, 1) == g.get(0, 0)
    assert o.get(0, 0)[0] == ord(" ")
    assert o.get(3, 2)[0] == ord(" ") or o.get(3, 2) != g.get(3, 2)
    assert g.get(0, 0)[0] == ord("A")  # the original is untouched


def test_shift_zero_is_copy():
    g = Grid(3, 2)
    g.set(2, 1, "x")
    assert shift_grid(g, 0, 0) == g

