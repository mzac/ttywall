"""Display units of the weather scene (#587): the options, the conversions, both styles and the text version, and that the
default draws what it drew before. Synthetic data only."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from PIL import ImageChops  # noqa: E402

from tests.render.gfx.weather_data import T, full  # noqa: E402
from ttywall.config import ConfigError, build_config  # noqa: E402
from ttywall.core import weatheropts as WO  # noqa: E402
from ttywall.core import wxunits as U  # noqa: E402
from ttywall.render import weathertext  # noqa: E402
from ttywall.render.gfx import make_scene  # noqa: E402
from ttywall.render.gfx import weatherdata as WD  # noqa: E402
from ttywall.render.gfx import wxcanvas as K  # noqa: E402

IMPERIAL = WO.normalise({"source": "wf", "units": "imperial"})["units"]
STYLES = ("dashboard", "pro")


def scene(style, facts=None, w=1280, h=720, **kw):
    o = WO.normalise({"scene": "weather", "source": "wf", "style": style, "title": "Northfield", **kw})
    o.pop("source"), o.pop("forecast")
    s = make_scene("weather", w, h, fmt="rgb565", **o)
    s.set_data(full() if facts is None else facts, None)
    return s


def written(monkeypatch, style, facts=None, **kw) -> str:
    """Every text the picture writes, joined with |."""
    seen: list[str] = []
    for name in ("text", "mono", "caps", "halo_text", "value"):
        real = getattr(K.C, name)

        def spy(self, *a, _real=real, _name=name, **k):
            seen.extend(str(x) for x in (a[2:4] if _name == "value" else a[2:3]) if x is not None)
            return _real(self, *a, **k)

        monkeypatch.setattr(K.C, name, spy)
    scene(style, facts, **kw).render(T)
    monkeypatch.undo()
    return "|" + "|".join(seen) + "|"


def test_options():
    assert WO.normalise({"source": "wf"})["units"] == ("", "", "", "", "")
    assert IMPERIAL == ("f", "mph", "inhg", "in", "mi")
    assert WO.normalise({"source": "wf", "units": "imperial", "wind_unit": "kn"})["units"] == ("f", "kn", "inhg", "in", "mi")
    assert WO.normalise({"source": "wf", "pressure_unit": "mmhg"})["units"] == ("", "", "mmhg", "", "")
    hash(tuple(WO.normalise({"source": "wf", "units": "metric"}).items()))
    for key in ("units", *U.OPTION_KEYS):
        with pytest.raises(ValueError, match=key):
            WO.normalise({"source": "wf", key: "furlong"})


def test_configuration_checks_the_units():
    def cfg(**g):
        return build_config({"plugins": [{"id": "wf", "type": "weatherflow"}],
                             "pages": {"w": {"graphics": {"scene": "weather", "source": "wf", **g}}}})

    cfg(units="imperial", wind_unit="ms")
    with pytest.raises(ConfigError):
        cfg(wind_unit="furlong")


@pytest.mark.parametrize("option,value,design,shown,label", [
    ("temperature_unit", "f", -40.0, "-40.0", "°F"), ("temperature_unit", "f", 21.5, "70.7", "°F"),
    ("wind_unit", "mph", 100.0, "62", "mph"), ("wind_unit", "kn", 18.52, "10", "kn"), ("wind_unit", "ms", 36.0, "10.0", "m/s"),
    ("pressure_unit", "inhg", 1013.25, "29.92", "inHg"), ("pressure_unit", "mmhg", 1013.25, "760.0", "mmHg"),
    ("rain_unit", "in", 25.4, "1.00", "in"), ("distance_unit", "mi", 16.09344, "10", "mi"),
])
def test_conversions(option, value, design, shown, label):
    g = {"source": "wf", option: value}
    u = U.make(WO.normalise(g)["units"])
    unit = {"temperature_unit": u.temp, "wind_unit": u.wind, "pressure_unit": u.press, "rain_unit": u.rain,
            "distance_unit": u.dist}[option]
    assert (unit.f(design), unit.label, unit.v(None)) == (shown, label, None)
    assert unit.design(unit.v(design)) == pytest.approx(design)


def test_differences_have_no_offset_and_the_default_is_untouched():
    u = U.make(IMPERIAL)
    assert u.temp.diff(10.0) == pytest.approx(18.0)
    for unit in (U.METRIC.temp, U.METRIC.wind, U.METRIC.press, U.METRIC.rain, U.METRIC.dist):
        x = -0.0
        assert unit.v(x) is x and unit.diff(x) is x and unit.design(x) is x and unit.limit(50.0) == "50"


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("storm", (False, True))
def test_metric_named_draws_the_default_picture(style, storm):
    a = scene(style, full(storm)).render(T)
    b = scene(style, full(storm), units="metric").render(T)
    assert ImageChops.difference(a, b).getbbox() is None


def test_dashboard_in_imperial(monkeypatch):
    text = written(monkeypatch, "dashboard", full(True), units="imperial")
    for want in ("|°F|", "|70.5|", "|mph|", "|32|", "|50|", "|inHg|", "|30.01|", "|in today|", "|in/h|", "|1.50|", "|mi|", "25 mi"):
        assert want in text, want
    for unwanted in ("km", "hPa", "°C", "mm"):
        assert unwanted not in text, unwanted
    assert "LIGHTNING 4 MI" in text


def test_pro_in_imperial(monkeypatch):
    text = written(monkeypatch, "pro", full(True), units="imperial")
    for want in ("°F · 2 m", "mph · true · limits on gust 31 / 47", "ALARM gust 50 ≥ 47", "ALARM lightning 4 mi",
                 "WARN rain 1.50 in/h", "inHg · MSL", "A3001", "|64.4|", "|30.00|", "T, Td °F", "in/h · LTG ticks"):
        assert want in text, want
    for unwanted in ("km/h", "Q1016", "mm/h", " km"):
        assert unwanted not in text, unwanted


def test_pro_single_choices_and_limits(monkeypatch):
    text = written(monkeypatch, "pro", full(True), wind_unit="ms", wind_warn=36, wind_alarm=72)
    assert "limits on gust 10.0 / 20.0" in text and "22504G22MPS" in text and "ALARM gust 22.5 ≥ 20.0" in text
    assert "Q1016" in text and "°C · 2 m" in text        # the others stay metric


@pytest.mark.parametrize("style", STYLES)
def test_a_fahrenheit_source_reads_back_as_it_sends(monkeypatch, style):
    f = {"temp_unit": "°F", "temperature": 104.0, "dew_point": 50.0, "observed_ts": T}
    text = written(monkeypatch, style, f, units="imperial")
    assert "|104.0|" in text
    if style == "pro":
        assert "|104|" in text and "|50|" in text       # the station plot follows the page's unit
    assert "|40.0|" in written(monkeypatch, style, f)


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("units", ({"units": "imperial"}, {"wind_unit": "ms", "pressure_unit": "mmhg"}, {"wind_unit": "kn"}))
@pytest.mark.parametrize("facts", (full(), full(True), {}, {"temp_unit": "C", "temperature": -60.0}))
def test_every_unit_draws_without_a_failed_card(caplog, style, units, facts):
    scene(style, facts, w=640, h=360, **units).render(T)
    assert "failed" not in caplog.text


def test_storm_alert_distance():
    d = WD.dash_data(full(True), None, T, {"units": IMPERIAL})
    assert d["alert"] == "GALE GUSTS  ·  LIGHTNING 4 MI"
    assert d["gust"] == 81 and d["last_km"] == 6            # the data stays in the design units


def test_text_version():
    text = "\n".join(t for t, _ in weathertext.lines_of(full(), "Northfield", IMPERIAL))
    for want in ("70.5 °F", "9 mph", "gust 14 ", "30.01 inHg", "0.02 in"):
        assert want in text, want
    text = "\n".join(t for t, _ in weathertext.lines_of(full(), "Northfield"))
    assert "21.4 °C" in text and "14 km/h" in text and "1016.4 hPa" in text and "0.4 mm" in text
    assert "---" in weathertext.lines_of({}, "x", IMPERIAL)[1][0]


def placed(monkeypatch, style, facts, fc=None, **kw) -> list[tuple[str, float]]:
    """Every plain text the picture writes from its left end, with the x where it ends (design units)."""
    seen: list[tuple[str, float]] = []
    real = K.C.text

    def spy(self, x, y, s, size, fill, anchor="ls", bold=False):
        w = real(self, x, y, s, size, fill, anchor, bold)
        if anchor == "ls":
            seen.append((s, x + w))
        return w

    monkeypatch.setattr(K.C, "text", spy)
    s = scene(style, facts, w=1920, h=1080, **kw)
    s.set_data(facts, fc)
    s.render(T)
    monkeypatch.undo()
    return seen


def test_a_storm_in_ms_stays_inside_its_cards(monkeypatch):
    f = full(True)
    f["obs_history"] = [{**r, "wind": 95.0, "wind_gust": 128.0} for r in f["obs_history"]]
    f.update(wind=112, wind_2min=112, wind_gust=131, wind_10min_max=131, wind_now=118)
    seen = placed(monkeypatch, "pro", f, wind_unit="ms")
    (cell,) = [x for s, x in seen if s.startswith("35.6 @")]
    assert cell <= 1163                                          # the right edge of the wind card
    (line,) = [x for s, x in seen if s.startswith("max G 35.6 @")]
    assert line <= 1888                                          # and of the meteogram
    text = written(monkeypatch, "pro", f, wind_unit="ms")
    assert "|1.5|" in text and "|4.6|" in text                   # the windsock's stripes, not "2" and "5"


def test_three_digit_highs_stay_in_their_day(monkeypatch):
    fc = full()
    fc["daily"] = [{**r, "high": 41 + i, "low": 30} for i, r in enumerate(fc["daily"])]
    seen = placed(monkeypatch, "dashboard", full(), fc, units="imperial")
    days = [(s, x) for s, x in seen if s in ("108°", "109°", "111°", "113°", "115°")]
    assert len(days) == 5
    left, width = 32 + 20, (860 - 40) / 5
    for i, (_, x) in enumerate(days):
        assert x < left + (i + 1) * width


def test_the_configuration_schema_has_the_same_choices():
    from ttywall.config import CONFIG_SCHEMA

    def find(node, key):
        if isinstance(node, dict):
            if key in node and isinstance(node[key], dict) and "enum" in node[key]:
                yield node[key]["enum"]
            for v in node.values():
                yield from find(v, key)
        elif isinstance(node, list):
            for v in node:
                yield from find(v, key)

    for option, table in U.CHOICES.items():
        assert list(table) in list(find(CONFIG_SCHEMA, option)), option
    # "inherit" is the tide page's (#786); the weather scene refuses it
    assert list(U.PRESETS) in [[v for v in e if v != "inherit"] for e in find(CONFIG_SCHEMA, "units")]
