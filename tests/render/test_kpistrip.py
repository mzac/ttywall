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
