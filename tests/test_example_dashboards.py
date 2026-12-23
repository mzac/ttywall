"""Issue #83: the importable example dashboards in examples/dashboards/ stay valid, fit the grid and render at
240x67 and 160x45 (goldens) and at 40x8 without a widget error. The goldens hold the layout: plugin boxes show their
empty state here (each widget's look with data is in tests/plugins/golden)."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml

from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.plugins.base import load_registry
from ttywall.plugins.clock import clock_facts
from ttywall.render.layout import box_rects, parse_page, render_page
from ttywall.render.term import LINUX
from tests.conftest import FakeClock
from tests.render.test_layout import T0, check_golden, info

DIR = Path(__file__).resolve().parents[1] / "examples" / "dashboards"
SOURCES = yaml.safe_load((DIR / "sources.yaml").read_text())["plugins"]
TYPES = {p["id"]: p["type"] for p in SOURCES}
CORE_WIDGETS = {"problems", "value", "note", "strip", "qr", "messages",
                "wind", "trend", "suntimes", "forecast", "history",   # the last five read the weather data contract
                "wind_compass", "thermometer", "wind_sock", "barometer", "humidity", "rain_gauge", "uv_meter", "anemometer",
                "wind_rose", "wind_trace", "lightning", "sun_arc", "forecast_strip", "light_gauge", "sky_strip", "precip", "today",
                "comfort", "air_quality"}   # the pixel weather widgets (#564)
FILES = sorted(p for p in DIR.glob("*.yaml") if p.name != "sources.yaml")
PAGES = {name: page for f in FILES for name, page in yaml.safe_load(f.read_text())["pages"].items()}


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def _open(tmp_path):
    from ttywall.settings.process import ProcessSettings
    from ttywall.settings.store import SettingsStore

    return SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)), env={})


def test_all_examples_exist():
    assert {p.stem for p in FILES} >= {"overview", "kubernetes", "network", "quiet", "power", "backups", "home", "syncthing", "weather"}


def test_every_page_grid_is_one_the_page_editor_can_save():
    """The web page editor refuses a grid over pagelayout.MAX_GRID: an example page must still be editable after
    import (example-weather-wall once had 192x54)."""
    from ttywall.core.pagelayout import grid_of

    for f in FILES:
        for pid, page in (yaml.safe_load(f.read_text()).get("pages") or {}).items():
            grid_of(page)       # raises LayoutError


def test_dashboard_files_declare_no_sources():
    # importing a page file must never replace the options of a source the user already has
    for f in FILES:
        assert set(_load(f)) <= {"pages", "dashboards"}, f.name


def _placeholder_host(host: str) -> bool:
    try:
        return ipaddress.ip_address(host) in ipaddress.ip_network("192.0.2.0/24")
    except ValueError:
        # healthchecks.io: the public service, the plugin's default
        return host.endswith((".example.com", ".example.net")) or host in ("example.com", "example.net", "healthchecks.io")


def test_sources_are_placeholders_and_disabled():
    for p in SOURCES:
        assert p["type"] == "clock" or p.get("enabled") is False, p["id"]
        assert not any(k in p for k in ("token", "password", "api_key", "client_secret")), p["id"]
        hosts = [urlsplit(p["url"]).hostname or ""] if "url" in p else []
        hosts += [p["host"]] if "host" in p else []
        hosts += [t.rpartition("=")[2] for t in p.get("targets", ())]
        assert all(_placeholder_host(h) for h in hosts), (p["id"], hosts)


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_imports_alone_and_with_sources(path, tmp_path):
    st = _open(tmp_path)
    rep = st.import_document(_load(path), dry_run=True)  # boxes of missing sources are allowed
    assert not rep.skipped and any(a.startswith("pages/example-") for a in rep.added)
    assert any(a.startswith("dashboards/example-") for a in rep.added)
    st.import_document(_load(DIR / "sources.yaml"))
    rep = st.import_document(_load(path))
    assert not rep.skipped
    disabled = {o.id for o in st.list_objects("plugins") if not o.enabled}
    assert disabled == set(TYPES) - {"clock"}


@pytest.mark.parametrize("name", sorted(PAGES))
def test_widgets_exist_fit_and_meet_min_size(name):
    reg = load_registry(())
    page = PAGES[name]
    cols, rows = page["grid"]["cols"], page["grid"]["rows"]
    taken: set = set()
    for b in page["boxes"]:
        w = b["widget"]
        if w not in CORE_WIDGETS:
            inst, _, wn = w.partition(".")
            assert inst in TYPES, f"{name}: {w} has no source in sources.yaml"
            assert wn in reg.get(TYPES[inst]).widgets, f"{name}: {w}"
        x, y, bw, bh = b["at"]
        assert x + bw <= cols and y + bh <= rows, f"{name}: {w} outside the grid"
        cells = {(i, j) for i in range(x, x + bw) for j in range(y, y + bh)}
        assert not cells & taken, f"{name}: {w} overlaps"
        taken |= cells
    # laid out for 240x67: every plugin box gets at least the widget's smallest size (border excluded)
    for box, _x, _y, bw, bh in box_rects(parse_page(name, page), 240, 65):
        if box.widget in CORE_WIDGETS:
            continue
        inst, _, wn = box.widget.partition(".")
        hints = getattr(reg.get(TYPES[inst]).widgets[wn], "size_hints", None)
        if hints is not None:
            assert bw - 2 >= hints.min[0] and bh - 2 >= hints.min[1], f"{name}: {box.widget} {bw}x{bh} < {hints.min}"


def _store(clock) -> Store:
    s = Store(clock=clock)
    s.pages = PAGES
    reg = load_registry(())
    for sid, typ in TYPES.items():
        s.register_source(sid, 60, widgets=reg.get(typ).widgets)
        s.publish(sid, Snapshot(items=()))
    s.publish("clock", Snapshot(facts=clock_facts(clock())))
    s.publish("k8s", Snapshot(items=(Item("pvc/data-0", "pvc data-0", Severity.WARN, "degraded: 2/3 replicas"),)))
    s.publish("icinga", Snapshot(items=(Item("svc/node1!disk", "node1 disk", Severity.CRIT, "92% used"),)))
    s.tick()
    return s


@pytest.mark.parametrize("cols,rows", [(240, 67), (160, 45), (40, 8), (135, 120), (67, 60)])   # the last two: a console turned to portrait (#147)
@pytest.mark.parametrize("name", sorted(PAGES))
def test_renders(name, cols, rows):
    s = _store(FakeClock(T0))
    g = render_page(s, name, cols, rows, LINUX, 0, info(page_name=name, page_count=1, now=s.clock()))
    text = "\n".join(g.text_lines())
    for bad in ("render error", "widget error", "does not exist", "no widget"):
        assert bad not in text, f"{name} {cols}x{rows}: {bad}"
    if cols >= 160 or (name == "example-overview" and rows >= 60):
        check_golden(f"example_{name.removeprefix('example-')}_{cols}x{rows}", g)


async def test_weather_pages_with_data():
    """Issue #144: the weather pages with synthetic data from all three sources (the goldens above hold empty
    states): every box shows its content, none breaks, from 240x67 down to 40x8."""
    from tests.plugins import test_hazards as th, test_weather as tw, test_weatherflow as twf
    from tests.plugins.fakes.hazards import FakeHazards
    from tests.plugins.fakes.weather import FakeWeather, alert

    w, h = FakeWeather(), FakeHazards()
    await w.start()
    await h.start()
    try:
        w.alerts = [alert(1, "Severe")]
        snaps = {"wx": await tw.poll(w, alerts="nws"), "hz": await th.poll(h, warn_kp=5, warn_scale=1)}
    finally:
        await w.stop()
        await h.stop()
    wf = twf._full_view()     # the weatherflow golden's station: 6 h of history, wind, lightning
    # the sun times wf publishes when it has a latitude and longitude (the Around page's Sun box)
    snaps["wf"] = Snapshot(items=tuple(wf.items), facts=dict(wf.facts) | {"sunrise": "07:51", "sunset": "16:22"})
    s = _store(FakeClock(T0))
    for sid, snap in snaps.items():
        s.publish(sid, snap)
    s.tick()
    expect = {"example-weather-now": ("Null Island", "Garden", "gust 32.8", "Kp", "Synthetic Warning 1"),
              "example-weather-hours": ("14:00", "Overcast", "pressure 1016", "Synthetic Warning 1"),
              "example-weather-days": ("Thu 17", "Example Ridge", "Geomagnetic storm", "Synthetic Warning 1"),
              "example-weather-charts": ("Temperature", "Rain chance", "Wind", "Synthetic Warning 1"),
              "example-weather-around": ("07:51", "16:22", "falling", "Example Ridge", "Geomagnetic storm", "Synthetic Warning 1")}
    for name, words in expect.items():
        for cols, rows in ((240, 67), (160, 45), (80, 24), (40, 8)):
            g = render_page(s, name, cols, rows, LINUX, 0, info(page_name=name, page_count=1, now=s.clock()))
            text = "\n".join(g.text_lines())
            for bad in ("render error", "widget error", "no data", "waiting for packets", "no forecast", "no sun times"):
                assert bad not in text, f"{name} {cols}x{rows}: {bad}"
            if cols == 80:
                check_golden(f"example_{name.removeprefix('example-')}_data_80x24", g)
            elif cols >= 160 and name in ("example-weather-charts", "example-weather-around"):
                check_golden(f"example_{name.removeprefix('example-')}_data_{cols}x{rows}", g)
            if cols >= 160:
                assert all(w_ in text for w_ in words), (name, cols, [w_ for w_ in words if w_ not in text])


def test_weather_pro_page_with_data():
    """Issue #568: the Weather (pro) page with the weatherflow golden's station at four sizes: every panel has its
    content and none breaks."""
    from tests.plugins import test_weatherflow as twf

    wf = twf._full_view()
    s = _store(FakeClock(T0))
    facts = dict(wf.facts) | {"wind_limit_level": 1, "wind_limit_label": "10-min max gust", "wind_limit_value": 38.0,
                              "wind_limit_warn": 30.0, "wind_limit_alarm": 50.0, "wind_limit_since": "07:40"}
    s.publish("wf", Snapshot(items=tuple(wf.items), facts=facts))
    s.tick()
    for cols, rows in ((240, 67), (160, 45), (80, 24), (40, 8)):
        g = render_page(s, "example-weather-pro", cols, rows, LINUX, 0, info(page_name="example-weather-pro", page_count=1, now=s.clock()))
        text = "\n".join(g.text_lines())
        for bad in ("render error", "widget error", "does not exist", "no widget", "waiting for"):
            assert bad not in text, f"{cols}x{rows}: {bad}"
        if cols >= 160:
            for word in ("OBS GARD", "T/Td", "OBSERVATIONS", "RWY 24", "WIND LIMITS"):
                assert word in text, (cols, word)


async def test_weather_template_pages_with_optional_sources():
    """Issue #144: the Around page with every optional part (indoor and outdoor sensors, air quality, moon) and the text
    version of the graphics template from a weather source alone."""
    from tests.plugins import test_weather as tw
    from tests.plugins.fakes.weather import FakeWeather
    from ttywall.core import templates as T

    w = FakeWeather()
    await w.start()
    try:
        snap = await tw.poll(w, air_quality=True, air_url=w.url)
    finally:
        await w.stop()
    out = T.instantiate(T.get("weather"), {"weather": "wx", "indoor": "ha/sensor.hall", "outdoor": "ha/sensor.porch"}, "t",
                        {"wx": {"air_quality": True}})
    gfx = T.instantiate(T.get("weather-graphics"), {"weather": "wx"}, "g")
    s = _store(FakeClock(T0))
    s.pages = {**out["pages"], **gfx["pages"]}
    s.register_source("ha", 60)
    facts = {}
    for eid, v in (("sensor.hall", 21.5), ("sensor.porch", 4.5)):
        facts |= {f"entity/{eid}/value": v, f"entity/{eid}/unit": "°C"}
    s.publish("ha", Snapshot(facts=facts))
    s.publish("wx", snap)
    s.tick()
    for name, words in (("t-around", ("Indoor", "Outdoor", "AQI", "moon")), ("g-dashboard", ("TEMPERATURE",))):
        for cols, rows in ((240, 67), (160, 45), (80, 24), (40, 8)):
            g = render_page(s, name, cols, rows, LINUX, 0, info(page_name=name, page_count=1, now=s.clock()))
            text = "\n".join(g.text_lines())
            for bad in ("render error", "widget error", "does not exist", "no widget"):
                assert bad not in text, f"{name} {cols}x{rows}: {bad}"
            if cols >= 80:
                check_golden(f"template_{name}_{cols}x{rows}", g)
            if cols >= 160:
                assert all(x.lower() in text.lower() for x in words), (name, cols, text)
