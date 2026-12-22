"""KPI header strip (#11): a dashboard's ``kpi`` cells under the header, fed by facts."""

from ttywall.render.cells import Canvas, Grid
from ttywall.render.kpistrip import draw_kpi_strip


class _View:
    def __init__(self, facts):
        from ttywall.core.state import SourceState

        class St:
            state = SourceState.FRESH
        self.facts, self.status = facts, St()

    def item(self, key):
        return None


class _Store:
    def __init__(self):
        self.v = {"edge": _View({"load": 42.0, "wan/ms": 12.5})}

    def source_ids(self):
        return list(self.v)

    def view(self, s):
        return self.v[s]


def _row(specs, w=60):
    g = Grid(w, 1)
    draw_kpi_strip(Canvas(g), _Store(), specs, 0.0)
    return "".join(chr(c) for c in g.cp[:w]), g


def test_cells_share_width_and_show_values():
    text, _ = _row([{"source": "edge", "fact": "load", "label": "load", "unit": "%"},
                    {"source": "edge", "fact": "wan/ms", "label": "wan", "unit": "ms"}])
    assert "LOAD" in text and "42 %" in text and "WAN" in text and "12.5 ms" in text and "|" in text


def test_missing_source_shows_placeholder_and_threshold_colours():
    text, _ = _row([{"source": "nope", "fact": "x", "label": "x"}], 30)
    assert "--" in text
    from ttywall.render import widgets as W
    _, g = _row([{"source": "edge", "fact": "load", "label": "l", "thresholds": {"crit": 40}}], 30)
    assert W.C_RED in bytes(g.fg)


def test_config_accepts_kpi():
    from ttywall.config import CONFIG_SCHEMA
    import jsonschema
    doc = {"dashboards": {"d": {"pages": ["p"], "kpi": [{"source": "edge", "fact": "load"}]}}}
    jsonschema.validate(doc, CONFIG_SCHEMA)
    bad = {"dashboards": {"d": {"pages": ["p"], "kpi": [{"source": "edge"}]}}}
    try:
        jsonschema.validate(bad, CONFIG_SCHEMA)
    except jsonschema.ValidationError:
        return
    raise AssertionError("kpi without fact/item accepted")


def _cfg():
    from ttywall.config import build_config

    return build_config({
        "plugins": [{"id": "edge", "type": "clock"}],
        "pages": {"p1": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}},
        "dashboards": {"main": {"pages": ["p1"], "kpi": [
            {"source": "edge", "fact": "load", "label": "load", "unit": "%", "thresholds": {"warn": 50, "crit": 90}},
            {"source": "edge", "fact": "wan/ms", "label": "wan"}]}},
        "displays": {"d1": {"dashboard": "main"}},
    })


def test_dashboard_kpi_is_hashable_in_header_info():
    """The viewer's render cache key holds ``HeaderInfo``: the cells must hash (a dict would raise TypeError)."""
    from ttywall.render.info import HeaderInfo

    dash = _cfg().dashboards["main"]
    assert len(dash.kpi) == 2 and dash.kpi[0]["thresholds"]["crit"] == 90
    info = HeaderInfo("d1", "p1", 0, 1, 0.0, kpi=dash.kpi)
    assert hash(info) == hash(HeaderInfo("d1", "p1", 0, 1, 0.0, kpi=_cfg().dashboards["main"].kpi))


def test_viewer_renders_a_dashboard_with_kpi():
    """End to end through the viewer registry with the real renderer: the strip is on row 1 at 160x45 and 240x67,
    and is left out at 40x8 (the body keeps its six rows)."""
    from ttywall.core.state import Snapshot, Store
    from ttywall.render.term import LINUX
    from ttywall.transport.viewers import Viewer, ViewerRegistry

    c = _cfg()
    store = Store(clock=lambda: 1_000_000.0)
    store.publish("edge", Snapshot(items=[], facts={"load": 42.0, "wan/ms": 12.5}))
    reg = ViewerRegistry(store, c, clock=lambda: 1_000_000.0, attach=lambda p: b"")
    for cols, rows, shown in ((160, 45, True), (240, 67, True), (40, 8, False)):
        v = Viewer("d1", cols, rows, LINUX, "", lambda b: None, lambda b: None)
        reg.add(v)
        reg.render_pass()
        g = v.last_grid
        assert g is not None
        row1 = "".join(chr(ch) for ch in g.cp[cols:2 * cols])
        assert ("LOAD" in row1 and "42 %" in row1) is shown, (cols, rows, row1)
        reg.remove(v)


def test_narrow_screen_shows_only_cells_that_fit():
    specs = [{"source": "edge", "fact": "load", "label": f"c{i}"} for i in range(8)]
    text, _ = _row(specs, 40)
    assert text.count("|") == 3 and "C0" in text and "C3" in text and "C4" not in text
