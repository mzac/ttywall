"""homeassistant plugin against the fake WebSocket API (synthetic data only)."""

from __future__ import annotations

import asyncio
import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.ha import FakeHA
from tests.plugins.harness import T0, Harness, check_golden, view_of
from ttywall.plugins.base import validate_options
from ttywall.config import PluginConfig
from ttywall.core.rules import RuleSet
from ttywall.core.scheduler import Scheduler
from ttywall.core.severity import Severity
from ttywall.core.state import SourceState, Store
from ttywall.plugin_api import AuthError
from ttywall.plugins.base import load_registry
from ttywall.plugins.homeassistant import (HomeAssistantPlugin, parse_threshold, ws_url)

TOKEN = "synthetic-token-1234"
CFG = {"thresholds": ["sensor.rack_temperature > 30 crit", "sensor.rack_temperature > 25 warn"],
       "weather_entity": "weather.home", "presence": True,
       "energy": {"power": "sensor.house_power", "today": "sensor.energy_today", "battery": "sensor.battery_level"}}


class Clock:
    def __init__(self, t: float = T0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
async def ha():
    f = FakeHA()
    f.clock = Clock()
    url = await f.start()
    f.url = url
    yield f
    await f.stop()


def mk(ha: FakeHA, clock: Clock | None = None, config: dict | None = None, **kw) -> Harness:
    p = HomeAssistantPlugin(now=clock or ha.clock)
    h = Harness(p, {"url": ha.url, **(config if config is not None else CFG)}, {"token": TOKEN}, **kw)
    return h


def test_ws_url():
    assert ws_url("http://ha.example.com:8123") == "ws://ha.example.com:8123/api/websocket"
    assert ws_url("https://ha.example.com/") == "wss://ha.example.com/api/websocket"
    assert ws_url("ws://supervisor/core/websocket") == "ws://supervisor/core/websocket"
    with pytest.raises(ValueError):
        ws_url("ftp://x")
    with pytest.raises(ValueError):
        ws_url("not a url")


def test_threshold_parser():
    t = parse_threshold("sensor.*_temp >= 35.5 crit")
    assert (t.pattern, t.op, t.value, t.severity) == ("sensor.*_temp", ">=", 35.5, Severity.CRIT)
    assert t.violated(35.5) and not t.violated(35.4)
    for bad in ("sensor.x > hot crit", "sensor.x ! 3 warn", "sensor.x > 3 info", ""):
        with pytest.raises(ValueError):
            parse_threshold(bad)


def test_registered_and_schema():
    assert "homeassistant" in load_registry().names()
    s = HomeAssistantPlugin.config_schema
    jsonschema.Draft202012Validator.check_schema(s)
    validate_options(HomeAssistantPlugin, {"id": "ha", "type": "homeassistant", "url": "http://ha.example.com:8123",
                                           "interval": 30, "verify": True, "token_file": "/run/secrets/ha"})
    for bad in ({"id": "ha", "type": "homeassistant"},
                {"id": "ha", "type": "homeassistant", "url": "http://x", "token": "clear"},
                {"id": "ha", "type": "homeassistant", "url": "http://x", "severity": {"battery": "bogus"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(HomeAssistantPlugin, bad)
    assert set(HomeAssistantPlugin.secrets) == {"token"}
    assert set(HomeAssistantPlugin.widgets) == {"entities", "tiles", "climate", "weather", "energy", "presence",
                                                "updates", "problems", "camera", "station_plot", "metar_line", "wind_components"}


async def test_healthy_display_and_selection(ha):
    h = mk(ha)
    h.start()
    try:
        await h.until(lambda: h.snaps and "energy/power" in h.last.facts and "weather/weather.home/daily/0/dt" in h.last.facts)
        f = h.last.facts
        # labels, areas (entity area and device area), precision from the registry, binary words
        assert f["entity/sensor.office_temperature/state"] == "21.5"
        assert f["entity/sensor.office_temperature/area"] == "Office"
        assert f["entity/sensor.office_humidity/area"] == "Office"  # from the device
        assert f["entity/binary_sensor.garage_door/state"] == "closed"
        assert f["entity/sensor.office_temperature/unit"] == "°C"
        assert f["entity/sensor.office_temperature/role"] == "display"
        assert f["entity/sensor.office_temperature/labels"] == "rack,ttywall"
        # sparkline pre-filled from history
        assert len(f["entity/sensor.office_temperature/spark"]) >= 7
        # only selected entities are subscribed; nothing else is ever in the facts
        sub = ha.sent("subscribe_entities")
        assert len(sub) == 1 and "light.hidden_lamp" not in sub[0]["entity_ids"]
        assert not any("hidden_lamp" in k for k in f)
        dumped = json.dumps(dict(f))
        assert "never-kept" not in dumped and "latitude" not in dumped
        # climate/weather/update/presence facts
        assert f["entity/climate.office/action"] == "heating" and f["entity/climate.office/setpoint"] == 22.0
        assert f["entity/person.alex/state"] == "home"
        assert f["weather/weather.home/daily/1/cond"] == "rainy"
        assert f["energy/today"] == 7.4 and f["energy/today_unit"] == "kWh"
        assert h.item("update/update.core").severity is Severity.INFO
        assert h.item("update/update.core").detail == "2099.1.0 -> 2099.2.0"
        assert ha.violations == []
    finally:
        await h.stop()


async def test_induced_problems_appear_and_clear(ha):
    clock = ha.clock
    h = mk(ha)
    h.start()
    try:
        await h.until(lambda: h.snaps and h.item("entity/sensor.rack_temperature"))
        sev = lambda k: h.item(k).severity  # noqa: E731
        assert sev("entity/sensor.rack_temperature") is Severity.WARN  # 27.9 > 25
        assert sev("entity/binary_sensor.basement_leak") is Severity.OK
        # a problem-class binary sensor turns on -> crit, off -> clears
        await ha.set_state("binary_sensor.basement_leak", "on")
        await h.until(lambda: sev("entity/binary_sensor.basement_leak") is Severity.CRIT)
        assert h.item("entity/binary_sensor.basement_leak").detail == "wet"
        await ha.set_state("binary_sensor.basement_leak", "off")
        await h.until(lambda: sev("entity/binary_sensor.basement_leak") is Severity.OK)
        # threshold: crit wins over warn, and clears
        await ha.set_state("sensor.rack_temperature", "31.2")
        await h.until(lambda: sev("entity/sensor.rack_temperature") is Severity.CRIT)
        assert "> 30" in h.item("entity/sensor.rack_temperature").detail
        await ha.set_state("sensor.rack_temperature", "20")
        await h.until(lambda: sev("entity/sensor.rack_temperature") is Severity.OK)
        # low battery is info, not a problem
        await ha.set_state("sensor.nas_battery", "9")
        await h.until(lambda: sev("entity/sensor.nas_battery") is Severity.INFO)
        # unavailable: ok until the grace period is over, then warn, then clears
        await ha.set_state("sensor.zigbee_probe", "unavailable")
        await h.until(lambda: h.item("entity/sensor.zigbee_probe").detail.startswith("unavailable for"))
        assert sev("entity/sensor.zigbee_probe") is Severity.OK
        clock.t += 130
        await ha.set_state("sensor.house_power", "650")  # any event wakes the loop; the clock is what matters
        await h.until(lambda: sev("entity/sensor.zigbee_probe") is Severity.WARN)
        await ha.set_state("sensor.zigbee_probe", "13.0")
        await h.until(lambda: sev("entity/sensor.zigbee_probe") is Severity.OK)
        assert ha.violations == []
    finally:
        await h.stop()


async def test_registry_change_resubscribes(ha, monkeypatch):
    monkeypatch.setattr(HomeAssistantPlugin, "REG_DEBOUNCE", 0.05)
    h = mk(ha, config={})
    h.start()
    try:
        await h.until(lambda: h.snaps and "entity/sensor.office_temperature/state" in h.last.facts)
        assert "entity/sensor.energy_today/state" not in h.last.facts
        await ha.registry_changed("sensor.energy_today", ["ttywall"])
        await h.until(lambda: "entity/sensor.energy_today/state" in h.last.facts)
        assert len(ha.sent("subscribe_entities")) == 2 and len(ha.sent("unsubscribe_events")) == 1
        assert ha.violations == []
    finally:
        await h.stop()


async def test_registry_unauthorized_falls_back_to_listed_entities():
    f = FakeHA(registry_unauthorized=True)
    f.clock = Clock()
    f.url = await f.start()
    h = mk(f, config={"entities": ["sensor.house_power"]})
    h.start()
    try:
        await h.until(lambda: h.snaps and "entity/sensor.house_power/state" in h.last.facts)
        assert "entity/sensor.office_temperature/state" not in h.last.facts
    finally:
        await h.stop()
        await f.stop()


async def test_glob_entities(ha):
    h = mk(ha, config={"entities": ["sensor.office_*"], "updates": False})
    h.start()
    try:
        await h.until(lambda: h.snaps and "entity/sensor.office_humidity/state" in h.last.facts)
        names = {k.split("/")[1] for k in h.last.facts if k.startswith("entity/")}
        assert "sensor.office_temperature" in names and "update.core" not in names
    finally:
        await h.stop()


async def test_wrong_token_is_auth_error_without_the_secret(ha, caplog):
    caplog.set_level(logging.DEBUG)
    h = Harness(HomeAssistantPlugin(now=ha.clock), {"url": ha.url}, {"token": "wrong-token-marker-9876"})
    with pytest.raises(AuthError) as e:
        await h.plugin.run(h.ctx)
    await h.sessions.close()
    assert "wrong-token-marker-9876" not in str(e.value)
    assert "wrong-token-marker-9876" not in caplog.text and not h.snaps


async def test_scheduler_auth_failed_and_secret_hygiene(ha, clock, caplog, monkeypatch):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setenv("HA_TEST_TOKEN", "wrong-token-marker-9876")
    store = Store(clock=clock)
    park = asyncio.Event()

    async def sleep(_):
        await park.wait()

    from ttywall.core.httpclient import HttpSessions
    sessions = HttpSessions()
    sched = Scheduler(store, load_registry(), RuleSet([], clock=clock), http_factory=sessions, sleep=sleep, clock=clock)
    sched.start([PluginConfig("ha", "homeassistant", {"id": "ha", "type": "homeassistant", "url": ha.url,
                                                       "token_env": "HA_TEST_TOKEN"})])
    for _ in range(200):
        if store.view("ha").status.state is SourceState.AUTH_FAILED:
            break
        await asyncio.sleep(0.02)
    st = store.view("ha").status
    park.set()
    await sched.stop()
    await sessions.close()
    assert st.state is SourceState.AUTH_FAILED
    assert "wrong-token-marker-9876" not in (st.last_error or "") and "wrong-token-marker-9876" not in caplog.text


async def test_unreachable_after_healthy_is_failed_with_age(ha, clock):
    store = Store(clock=clock)
    park = asyncio.Event()

    async def sleep(_):
        await park.wait()

    from ttywall.core.httpclient import HttpSessions
    sessions = HttpSessions()
    import os
    os.environ["HA_TEST_TOKEN2"] = TOKEN
    sched = Scheduler(store, load_registry(), RuleSet([], clock=clock), http_factory=sessions, sleep=sleep, clock=clock)
    sched.start([PluginConfig("ha", "homeassistant", {"id": "ha", "type": "homeassistant", "url": ha.url,
                                                       "token_env": "HA_TEST_TOKEN2", "interval": 3, **CFG})])
    try:
        for _ in range(300):
            if store.view("ha").facts:
                break
            await asyncio.sleep(0.02)
        assert store.view("ha").status.state is SourceState.FRESH
        await ha.stop()  # the server goes away
        for _ in range(300):
            if store.view("ha").status.state is SourceState.FAILED:
                break
            await asyncio.sleep(0.02)
        v = store.view("ha")
        assert v.status.state is SourceState.FAILED and v.facts  # old data stays, marked failed
        clock.advance(75)
        assert v.status.last_ok is not None and store.view("ha").age == 75
    finally:
        park.set()
        await sched.stop()
        await sessions.close()
        os.environ.pop("HA_TEST_TOKEN2", None)


async def test_hung_connection_is_detected(ha):
    h = mk(ha, interval=0.3)
    h.start()
    await h.until(lambda: h.snaps)
    ha.silent = True
    with pytest.raises(ConnectionError, match="no data"):
        await asyncio.wait_for(h.task, 5)
    await h.stop()


async def test_malformed_answer_raises(ha):
    ha.garbage = True
    h = mk(ha)
    with pytest.raises(ConnectionError, match="bad data"):
        await asyncio.wait_for(h.plugin.run(h.ctx), 5)
    await h.stop()
    assert not h.snaps


async def test_dropped_connection_raises(ha):
    h = mk(ha)
    h.start()
    await h.until(lambda: h.snaps)
    await ha.drop()
    with pytest.raises(ConnectionError):
        await asyncio.wait_for(h.task, 5)
    await h.stop()


async def test_keepalive_status(ha):
    h = mk(ha, interval=0.3)
    h.start()
    try:
        await h.until(lambda: any(s is SourceState.FRESH for s, _ in h.statuses), timeout=3)
    finally:
        await h.stop()


async def test_bad_threshold_fails_clearly(ha):
    h = mk(ha, config={"thresholds": ["nonsense"]})
    with pytest.raises(ValueError, match="bad threshold"):
        await h.plugin.run(h.ctx)
    await h.stop()


async def test_test_method(ha):
    h = mk(ha, config={})
    assert "authenticated" in await h.plugin.test(h.ctx) and "2099.1.0" in await h.plugin.test(h.ctx)
    await h.stop()
    bad = Harness(HomeAssistantPlugin(), {"url": ha.url}, {"token": "nope"})
    with pytest.raises(AuthError):
        await bad.plugin.test(bad.ctx)
    await bad.stop()


async def test_secret_never_leaks(ha, caplog):
    caplog.set_level(logging.DEBUG)
    h = mk(ha)
    h.start()
    try:
        await h.until(lambda: h.snaps and "energy/power" in h.last.facts)
        await ha.set_state("binary_sensor.basement_leak", "on")
        await h.until(lambda: h.item("entity/binary_sensor.basement_leak").severity is Severity.CRIT)
    finally:
        await h.stop()
    blob = json.dumps([[i.__dict__ for i in s.items] + [dict(s.facts)] for s in h.snaps], default=str)
    blob += caplog.text + json.dumps([str(x) for x in h.statuses])
    assert TOKEN not in blob


# ---- golden frames -----------------------------------------------------------------------------------


@pytest.fixture
async def golden_view():
    f = FakeHA()
    f.clock = lambda: T0 - 600
    f.states["sensor.zigbee_probe"]["s"] = "unavailable"
    f.states["sensor.rack_temperature"]["s"] = "33.2"
    f.states["binary_sensor.basement_leak"]["s"] = "on"
    f.states["sensor.nas_battery"]["s"] = "9"
    f.states["binary_sensor.garage_door"]["s"] = "on"
    f.url = await f.start()
    clock = Clock(T0)
    h = mk(f, clock, config={**CFG, "entities": ["sensor.zigbee_probe"], "unavailable_after": 120})
    h.start()
    await h.until(lambda: h.snaps and "energy/power" in h.last.facts
                  and "weather/weather.home/hourly/0/dt" in h.last.facts)
    await asyncio.sleep(0.4)
    snap = h.last
    await h.stop()
    await f.stop()
    return view_of(snap)


@pytest.mark.parametrize("widget", sorted(HomeAssistantPlugin.widgets))
def test_widget_golden_frames(golden_view, widget):
    opts = {"camera": "camera.driveway"} if widget == "camera" else {"axis": 240, "label": "RWY 24"} if widget == "wind_components" else {}
    check_golden(f"homeassistant_{widget}", HomeAssistantPlugin.widgets[widget](opts), golden_view)


def test_widgets_survive_empty_and_stale_views():
    from ttywall.core.state import Snapshot
    for name, factory in HomeAssistantPlugin.widgets.items():
        for w, h in ((40, 8), (1, 1), (0, 0), (10, 2)):
            from tests.plugins.harness import render
            from ttywall.render.term import LINUX
            render(factory({}), view_of(Snapshot(), state=SourceState.STALE, age=500), w, h, LINUX)


async def test_source_text_with_escape_sequences_is_shown_literally(ha):
    # entity names and states are untrusted text: no ESC, BEL or other control byte may reach a grid cell
    await ha.set_state("sensor.rack_temperature", "\x1b[2J\x07", {"friendly_name": "Rack\x1b]0;pwned\x07 \x1b[31m"})
    h = mk(ha)
    h.start()
    try:
        await h.until(lambda: h.snaps and "\x1b" in str(h.last.facts.get("entity/sensor.rack_temperature/name", "")))
        snap = h.last
    finally:
        await h.stop()
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX
    from ttywall.render.term import LINUX, XTERM
    for name, factory in HomeAssistantPlugin.widgets.items():
        for prof in (LINUX, XTERM):
            out = render(factory({}), view_of(snap), 80, 24, prof)
            assert not any(ord(c) < 32 and c != "\n" or 0x7f <= ord(c) < 0xa0 for c in out), name


async def test_supervisor_proxy_needs_the_app_option(ha, monkeypatch):
    from ttywall.plugins import homeassistant as mod

    monkeypatch.setenv("SUPERVISOR_TOKEN", TOKEN)
    monkeypatch.delenv("TTYWALL_HA_SUPERVISOR_PROXY", raising=False)
    h = Harness(HomeAssistantPlugin(now=ha.clock), {"url": ha.url, "supervisor": True}, {})
    with pytest.raises(AuthError, match="homeassistant_via_supervisor"):
        await h.plugin.run(h.ctx)
    await h.sessions.close()
    # option on (the entrypoint sets the flag): the Supervisor token authenticates, no token of the source's own
    monkeypatch.setenv("TTYWALL_HA_SUPERVISOR_PROXY", "1")
    monkeypatch.setenv("TTYWALL_HA_SUPERVISOR_URL", "http://supervisor")
    seen = []
    monkeypatch.setattr(mod, "ws_url", lambda u: seen.append(u) or ws_url(ha.url))
    h = Harness(HomeAssistantPlugin(now=ha.clock), {"url": "http://ignored.example.com", "supervisor": True}, {})
    assert "authenticated" in await h.plugin.test(h.ctx)
    await h.sessions.close()
    assert seen == ["http://supervisor/core/websocket"]


# ---- camera pictures (plugin API 1.4) ----------------------------------------------------------------------

async def _pic(h, camera):
    gen = h.plugin.frames(h.ctx, camera, interval=1.0)
    try:
        return await asyncio.wait_for(gen.__anext__(), 10)
    finally:
        await gen.aclose()
        await h.sessions.close()


async def test_camera_proxy_path_and_token(ha):
    from ttywall.core.cameras import decode

    h = mk(ha)
    img = decode(await _pic(h, "camera.driveway"))
    assert img.size == (160, 90)
    assert ha.camera_requests == [("GET", "/api/camera_proxy/camera.driveway", f"Bearer {TOKEN}")]
    assert ha.violations == []


async def test_camera_entity_id_is_checked_and_errors_are_typed(ha):
    h = mk(ha)
    for bad in ("sensor.x", "camera.", "camera.a/b", "camera.UP", "camera.a?x=1", "../camera.x"):
        with pytest.raises(ValueError, match="not a camera"):
            await _pic(h, bad)
    assert ha.camera_requests == []
    with pytest.raises(ConnectionError, match="no such camera"):
        await _pic(h, "camera.missing")
    h2 = Harness(HomeAssistantPlugin(now=ha.clock), {"url": ha.url}, {"token": "wrong-token-0000"})
    with pytest.raises(AuthError):
        await _pic(h2, "camera.driveway")


async def test_camera_choices_list_only_cameras(ha):
    h = mk(ha)
    out = await h.plugin.choices(h.ctx, "cameras")
    assert all(x["group"] == "camera" for x in out)


async def test_areas_choices_and_widget_lists_are_offered(ha):
    """#284: the area names for the page editor's dropdown; the widget options name their lists."""
    h = mk(ha)
    out = await h.plugin.choices(h.ctx, "areas")
    assert {x["value"] for x in out} == {str(a.get("name") or a["area_id"]) for a in ha.data["areas"]} and out
    from ttywall.web.api_write import _choice_names
    assert {"areas", "entities", "labels", "weather"} <= _choice_names(HomeAssistantPlugin)


async def test_camera_captions_come_from_the_entity_registry(ha):
    """Camera pages and boxes caption a camera with its registry name (user name, else original name),
    published as camera/<id>/name; get_states is not asked."""
    ha.states["camera.driveway"] = {"s": "idle", "a": {"friendly_name": "State name"}}
    ha.states["camera.porch"] = {"s": "idle", "a": {}}
    ha.data["entities"] += [
        {"entity_id": "camera.driveway", "name": "Driveway", "original_name": "Cam 1"},
        {"entity_id": "camera.porch", "name": None, "original_name": "Porch cam"},
        {"entity_id": "camera.off", "name": "Off", "disabled_by": "user"},
        # has_entity_name: "<device> <entity name>", or the device name alone (user device name wins)
        {"entity_id": "camera.door_fluent", "name": None, "original_name": "Fluent", "has_entity_name": True,
         "device_id": "dev_door"},
        {"entity_id": "camera.door", "name": None, "original_name": None, "has_entity_name": True,
         "device_id": "dev_door"},
        {"entity_id": "camera.nameless", "name": None, "original_name": None},
    ]
    ha.data["devices"] = ha.data["devices"] + [{"id": "dev_door", "area_id": None, "name": "Cam 7",
                                                "name_by_user": "Front door"}]
    h = mk(ha)
    h.start()
    try:
        await h.until(lambda: h.snaps and "camera/camera.driveway/name" in h.last.facts)
        assert h.last.facts["camera/camera.driveway/name"] == "Driveway"
        assert h.last.facts["camera/camera.porch/name"] == "Porch cam"
        assert "camera/camera.off/name" not in h.last.facts
        assert h.last.facts["camera/camera.door_fluent/name"] == "Front door Fluent"
        assert h.last.facts["camera/camera.door/name"] == "Front door"
        assert "camera/camera.nameless/name" not in h.last.facts
        assert ha.sent("get_states") == []
    finally:
        await h.stop()


async def test_camera_captions_fall_back_to_states_without_registry_access():
    f = FakeHA(registry_unauthorized=True)
    f.clock = Clock()
    f.url = await f.start()
    f.states["camera.driveway"] = {"s": "idle", "a": {"friendly_name": "Driveway"}}
    h = mk(f, config={"entities": ["sensor.house_power"]})
    h.start()
    try:
        await h.until(lambda: h.snaps and "camera/camera.driveway/name" in h.last.facts)
        assert h.last.facts["camera/camera.driveway/name"] == "Driveway"
    finally:
        await h.stop()
        await f.stop()


async def test_camera_without_registry_entry_gets_its_friendly_name(ha):
    """A camera shown by a page, with no registry entry and not selected, is captioned from its own state
    (one targeted read, no get_states)."""
    ha.states["camera.yaml_cam"] = {"s": "idle", "a": {"friendly_name": "Yard cam"}}
    h = mk(ha)
    h.start()
    try:
        await h.until(lambda: h.snaps)
        assert "camera/camera.yaml_cam/name" not in h.last.facts
        gen = h.plugin.frames(h.ctx, "camera.yaml_cam", interval=1.0)
        await gen.__anext__()
        await h.until(lambda: h.last.facts.get("camera/camera.yaml_cam/name") == "Yard cam")
        await gen.aclose()
        assert ha.sent("get_states") == []
    finally:
        await h.stop()


async def test_camera_first_picture_does_not_wait_for_the_name_lookup(ha):
    """The state lookup runs in the background: a slow state answer does not delay the first picture."""
    ha.states["camera.yaml_cam"] = {"s": "idle", "a": {"friendly_name": "Yard cam"}}
    h = mk(ha)
    release = ha.state_gate = asyncio.Event()
    gen = h.plugin.frames(h.ctx, "camera.yaml_cam", interval=1.0)
    try:
        assert await asyncio.wait_for(gen.__anext__(), 10)
        await gen.aclose()  # closed before the state answered: the cancelled lookup must not count as done
        assert "camera.yaml_cam" not in h.plugin._camera_looked
    finally:
        release.set()
        await gen.aclose()
        await h.sessions.close()


async def test_camera_name_lookup_body_is_capped(ha, monkeypatch):
    import ttywall.plugins.homeassistant as mod

    monkeypatch.setattr(mod, "STATE_BODY_LIMIT", 200)
    ha.states["camera.yaml_cam"] = {"s": "idle", "a": {"friendly_name": "Yard cam", "pad": "x" * 1000}}
    h = mk(ha)
    gen = h.plugin.frames(h.ctx, "camera.yaml_cam", interval=1.0)
    try:
        assert await asyncio.wait_for(gen.__anext__(), 10)
        await asyncio.sleep(0.3)
        assert "camera.yaml_cam" not in h.plugin._camera_extra
    finally:
        await gen.aclose()
        await h.sessions.close()


async def test_camera_friendly_name_is_refreshed_after_a_rename(ha, monkeypatch):
    import ttywall.plugins.homeassistant as mod

    monkeypatch.setattr(mod, "CAMERA_NAME_REFRESH", 0.1)
    ha.states["camera.yaml_cam"] = {"s": "idle", "a": {"friendly_name": "Yard cam"}}
    h = mk(ha)
    h.start()
    gen = h.plugin.frames(h.ctx, "camera.yaml_cam", interval=1.0)
    try:
        await h.until(lambda: h.snaps)
        await gen.__anext__()
        await h.until(lambda: h.last.facts.get("camera/camera.yaml_cam/name") == "Yard cam")
        ha.states["camera.yaml_cam"] = {"s": "idle", "a": {"friendly_name": "Garden cam"}}
        await h.until(lambda: h.last.facts.get("camera/camera.yaml_cam/name") == "Garden cam")
    finally:
        await gen.aclose()
        await h.stop()


async def test_camera_name_refresh_is_taken_over_by_a_second_display(ha, monkeypatch):
    import ttywall.plugins.homeassistant as mod

    monkeypatch.setattr(mod, "CAMERA_NAME_REFRESH", 0.1)
    ha.states["camera.yaml_cam"] = {"s": "idle", "a": {"friendly_name": "Yard cam"}}
    h = mk(ha)
    h.start()
    first = h.plugin.frames(h.ctx, "camera.yaml_cam", interval=1.0)
    second = h.plugin.frames(h.ctx, "camera.yaml_cam", interval=1.0)
    try:
        await h.until(lambda: h.snaps)
        await first.__anext__()
        await second.__anext__()
        await h.until(lambda: h.last.facts.get("camera/camera.yaml_cam/name") == "Yard cam")
        await first.aclose()  # the reader's display goes away: the other one keeps the name fresh
        ha.states["camera.yaml_cam"] = {"s": "idle", "a": {"friendly_name": "Garden cam"}}
        await h.until(lambda: h.last.facts.get("camera/camera.yaml_cam/name") == "Garden cam")
    finally:
        await first.aclose()
        await second.aclose()
        await h.stop()


def test_dropping_unselected_entities_also_drops_their_history(ha):
    p = HomeAssistantPlugin(now=ha.clock)
    p._states["sensor.a"], p._states["sensor.b"] = object(), object()
    for k in ("sensor.a", "sensor.b"):
        p._series[k], p._series_at[k], p._since[k] = [1.0], 1.0, (None, 1.0)
    p.state_drop_unselected((frozenset({"sensor.a"}),))
    assert set(p._states) == set(p._series) == set(p._series_at) == set(p._since) == {"sensor.a"}


async def test_threshold_start_time_survives_a_restart(ha):
    h = mk(ha)
    h.start()
    try:
        await h.until(lambda: h.snaps and h.item("entity/sensor.rack_temperature"))
        first = h.item("entity/sensor.rack_temperature")
        assert first.severity is Severity.WARN and first.since == ha.clock.t
        saved = h.ctx.load_state()
    finally:
        await h.stop()
    assert set(saved["since"]) == {"sensor.rack_temperature"}
    ha.clock.t += 600  # ttywall restarted ten minutes later; a stale key for an entity no longer watched is dropped
    saved["since"]["sensor.gone"] = ["crit", 1.0]
    h2 = mk(ha)
    h2.ctx.save_state(saved)
    h2.start()
    try:
        await h2.until(lambda: h2.snaps and h2.item("entity/sensor.rack_temperature"))
        assert h2.item("entity/sensor.rack_temperature").since == first.since
        await h2.until(lambda: set((h2.ctx.load_state() or {}).get("since", {})) == {"sensor.rack_temperature"})
    finally:
        await h2.stop()


async def test_strip_fact_from_strip_entities(ha):
    h = mk(ha, config={"strip_entities": ["sensor.battery_level", "sensor.house_power"], "updates": False})
    h.start()
    try:
        await h.until(lambda: h.snaps and "strip" in h.last.facts)
        assert h.last.facts["strip"] == "64% 640 W"
    finally:
        await h.stop()


def test_strip_text_formats_runtime_and_skips_missing():
    from types import SimpleNamespace

    from ttywall.plugins.homeassistant import _State

    p = HomeAssistantPlugin()
    p._states = {"sensor.ups_charge": _State("100", {"unit_of_measurement": "%"}),
                 "sensor.ups_runtime": _State("3720", {"unit_of_measurement": "s"}),
                 "sensor.ups_minutes": _State("25.5", {"unit_of_measurement": "min"}),
                 "sensor.gone": _State("unavailable", {"unit_of_measurement": "%"})}
    ctx = SimpleNamespace(config={"strip_entities": ["sensor.ups_charge", "sensor.ups_runtime", "sensor.nothing"]})
    assert p._strip_text(ctx) == "100% 1h"
    ctx.config["strip_entities"] = ["sensor.ups_minutes", "sensor.gone"]
    assert p._strip_text(ctx) == "25m --"
    ctx.config["strip_entities"] = []
    assert p._strip_text(ctx) == ""


def test_strip_entities_globs_sorted_and_capped():
    from types import SimpleNamespace

    from ttywall.plugins.homeassistant import _State

    p = HomeAssistantPlugin()
    p._states = {f"sensor.ups_{k}": _State(v, {"unit_of_measurement": "%"})
                 for k, v in (("b", "2"), ("a", "1"), ("c", "3"), ("d", "4"), ("e", "5"))}
    p._states["sensor.other"] = _State("9", {"unit_of_measurement": "%"})
    ctx = SimpleNamespace(config={"strip_entities": ["sensor.other", "sensor.ups_*", "sensor.ups_a"]})
    assert p._strip_ids(ctx) == ["sensor.other", "sensor.ups_a", "sensor.ups_b", "sensor.ups_c"]
    assert p._strip_text(ctx) == "9% 1% 2% 3%"
    # with a registry loaded, globs match the registry (the ids _select fetched): an id without a state is skipped
    p._reg.entities = {e: {} for e in ["sensor.other", "sensor.ups_0", "sensor.ups_a", "sensor.ups_b"]}
    assert p._strip_ids(ctx) == ["sensor.other", "sensor.ups_0", "sensor.ups_a", "sensor.ups_b"]
    assert p._strip_text(ctx) == "9% 1% 2%"


def _timer_bell_plugin(on: bool, rung: list):
    import ttywall.plugins.homeassistant as mod

    p = HomeAssistantPlugin(now=lambda: 1000.0)
    p._timer_bell, p._source_id = on, "ha"
    mod.TIMER_BELL_HOOK = rung.append
    return p, mod


def test_timer_bell_rings_when_a_timer_runs_out_not_when_cancelled():
    """#442: timer_bell: active -> idle at the end rings; before the end (cancel) and without the option it does not."""
    rung: list = []
    p, mod = _timer_bell_plugin(True, rung)
    try:
        end = "1970-01-01T00:16:40+00:00"  # epoch 1000
        p._on_entities({"a": {"timer.tea": {"s": "active", "a": {"friendly_name": "Tea", "finishes_at": end}}}})
        p._on_entities({"c": {"timer.tea": {"+": {"s": "idle"}, "-": {"a": ["finishes_at"]}}}})
        assert len(rung) == 1 and rung[0].bell and rung[0].label == "Tea" and rung[0].id == "timer.tea"
        early = "1970-01-01T00:20:00+00:00"  # 1200: a cancel at 1000 is before the end
        p._on_entities({"c": {"timer.tea": {"+": {"s": "active", "a": {"finishes_at": early}}}}})
        p._on_entities({"c": {"timer.tea": {"+": {"s": "idle"}}}})
        assert len(rung) == 1
        p._timer_bell = False
        p._on_entities({"c": {"timer.tea": {"+": {"s": "active", "a": {"finishes_at": end}}}}})
        p._on_entities({"c": {"timer.tea": {"+": {"s": "idle"}}}})
        assert len(rung) == 1
    finally:
        mod.TIMER_BELL_HOOK = None


def test_timer_bell_list_only_rings_the_listed_timers():
    """#464: timer_bell_entities limits the ringing timers to a list of entity ids."""
    rung: list = []
    p, mod = _timer_bell_plugin(HomeAssistantPlugin._bell_option(True, ["timer.tea"]), rung)
    try:
        end = "1970-01-01T00:16:40+00:00"
        for eid in ("timer.tea", "timer.oven"):
            p._on_entities({"a": {eid: {"s": "active", "a": {"finishes_at": end}}}})
            p._on_entities({"c": {eid: {"+": {"s": "idle"}}}})
        assert [r.id for r in rung] == ["timer.tea"]
        assert HomeAssistantPlugin._bell_option(True, []) is True
        assert HomeAssistantPlugin._bell_option(False, ["timer.tea"]) is False
    finally:
        mod.TIMER_BELL_HOOK = None


def test_timer_finished_event_rings_once_even_with_skewed_clocks():
    """#464: the timer.finished event rings with no regard to finishes_at; the later state change does not ring twice."""
    rung: list = []
    p, mod = _timer_bell_plugin(True, rung)
    try:
        far = "1970-01-01T01:00:00+00:00"  # Home Assistant's clock is an hour ahead of ours
        p._on_entities({"a": {"timer.tea": {"s": "active", "a": {"finishes_at": far}}}})
        p._on_timer_finished({"event_type": "timer.finished", "data": {"entity_id": "timer.tea"}})
        p._on_entities({"c": {"timer.tea": {"+": {"s": "idle"}}}})
        assert len(rung) == 1
        p._on_timer_finished({"data": {"entity_id": "light.x"}})
        p._timer_bell = False
        p._on_timer_finished({"data": {"entity_id": "timer.tea"}})
        assert len(rung) == 1
    finally:
        mod.TIMER_BELL_HOOK = None


async def test_timer_finished_subscription_rings_and_non_admin_falls_back():
    """#464: with timer_bell the plugin subscribes to timer.finished and rings on it; a user that may not subscribe
    to it (not on Home Assistant's allow-list for non-administrators) keeps the source running."""
    import ttywall.plugins.homeassistant as mod

    rung: list = []
    mod.TIMER_BELL_HOOK = rung.append
    try:
        for non_admin in (False, True):
            f = FakeHA(non_admin=non_admin)
            f.clock = Clock()
            f.url = await f.start()
            h = mk(f, config={**CFG, "timer_bell": True, "timer_bell_entities": ["timer.tea"]})
            h.start()
            try:
                await h.until(lambda: h.snaps)
                assert [c["event_type"] for c in f.sent("subscribe_events")].count("timer.finished") == 1
                await f.fire("timer.finished", {"entity_id": "timer.oven"})
                await f.fire("timer.finished", {"entity_id": "timer.tea"})
                if not non_admin:
                    await h.until(lambda: len(rung) == 1)
                    assert rung[0].id == "timer.tea"
                else:
                    await asyncio.sleep(0.2)
                assert not h.task.done() and f.connections == 1  # the refused subscription did not end the session
            finally:
                await h.stop()
                await f.stop()
        assert len(rung) == 1
    finally:
        mod.TIMER_BELL_HOOK = None


def test_timer_restarted_soon_after_its_end_rings_again():
    """#464: the dedupe of one end does not swallow the next end of a short timer started again."""
    rung: list = []
    p, mod = _timer_bell_plugin(True, rung)
    try:
        end = "1970-01-01T00:16:40+00:00"
        p._on_entities({"a": {"timer.tea": {"s": "active", "a": {"finishes_at": end}}}})
        p._on_timer_finished({"data": {"entity_id": "timer.tea"}})
        p._on_entities({"c": {"timer.tea": {"+": {"s": "idle"}}}})
        p._on_entities({"c": {"timer.tea": {"+": {"s": "active", "a": {"finishes_at": end}}}}})
        p._on_timer_finished({"data": {"entity_id": "timer.tea"}})
        assert len(rung) == 2
    finally:
        mod.TIMER_BELL_HOOK = None


def test_weather_widget_display_units(golden_view):
    """#587: the box options convert the entity's values; without them nothing changes."""
    from tests.plugins.harness import render
    from ttywall.render.term import LINUX

    factory = HomeAssistantPlugin.widgets["weather"]
    plain = render(factory({}), golden_view, 60, 20, LINUX)
    assert render(factory({"units": "metric", "wind_unit": "kmh"}), golden_view, 60, 20, LINUX) == plain
    imperial = render(factory({"units": "imperial"}), golden_view, 60, 20, LINUX)
    assert "°C" in plain and "°F" in imperial and "°C" not in imperial and "mph" in imperial
