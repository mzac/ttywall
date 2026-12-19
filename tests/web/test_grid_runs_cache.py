from ttywall.render.cells import Grid
from ttywall.web import api_write


def _grid():
    g = Grid(10, 3)
    g.set_run(0, 0, "hello", 2, 0, False)
    return g


def test_same_cells_share_the_result():
    a, b = _grid(), _grid()  # two renders of the same cells
    assert api_write.grid_runs(a) is api_write.grid_runs(b)
    assert api_write.grid_runs(a) == api_write._grid_runs(a)


def test_changed_grid_is_not_stale():
    g = _grid()
    first = api_write.grid_runs(g)
    g.set(0, 0, "J", 1, 0)
    second = api_write.grid_runs(g)
    assert second != first and second == api_write._grid_runs(g)


def test_cache_is_bounded():
    for i in range(30):
        g = Grid(4, 1)
        g.cp[0] = 65 + i
        api_write.grid_runs(g)
    assert len(api_write._RUNS_CACHE) <= api_write._RUNS_CACHE_MAX
