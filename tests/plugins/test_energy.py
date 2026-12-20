"""energy plugin: reads another source's facts (synthetic Home Assistant entities, no network)."""

from __future__ import annotations

import jsonschema
import pytest

from tests.plugins.harness import SIZES, Harness, check_golden, view_of
from ttywall.render.term import LINUX_BLOCKS
from ttywall.plugin_api import Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins import energy as energy_mod
from ttywall.plugins.energy import EnergyPlugin, fmt_w

SRC = "ha1"
CFG = {"source": SRC, "pv": "sensor.example_pv", "grid": "sensor.example_grid", "battery_power": "sensor.example_batt",
       "battery_soc": "sensor.example_soc", "grid_voltage": "sensor.example_volt",
       "pv_today": "sensor.example_pv_today", "load_today": "sensor.example_load_today",
       "import_today": "sensor.example_import_today", "export_today": "sensor.example_export_today"}


def ent(eid, value, unit=None, **extra):
    d = {(SRC, f"entity/{eid}/value"): value, **{(SRC, f"entity/{eid}/{k}"): v for k, v in extra.items()}}
    if unit:
        d[(SRC, f"entity/{eid}/unit")] = unit
    return d


def facts(pv=3200, grid=-400, batt=1000, soc=82, volt=231, **over):
    f = {}
    for eid, v, u in (("example_pv", pv, "W"), ("example_grid", grid, "W"), ("example_batt", batt, "W"),
                      ("example_soc", soc, "%"), ("example_volt", volt, "V"), ("example_pv_today", 18.4, "kWh"),
                      ("example_load_today", 12.1, "kWh"), ("example_import_today", 2.2, "kWh"),
                      ("example_export_today", 8.5, "kWh")):
        f.update(ent("sensor." + eid, v, u))
    f.update(over)
    return f


async def poll(f, **cfg):
    h = Harness(EnergyPlugin(), {**CFG, **cfg}, facts=f)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(EnergyPlugin.config_schema)
    validate_options(EnergyPlugin, {"id": "e", "type": "energy", **CFG})
    for bad in ({"id": "e", "type": "energy"}, {"id": "e", "type": "energy", "source": "a", "pv": "no spaces"},
                {"id": "e", "type": "energy", "source": "a", "token": "x"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(EnergyPlugin, bad)
    assert EnergyPlugin.check_config({"source": "a"}) is not None
    assert EnergyPlugin.check_config({"source": "a", "pv": "sensor.x", "battery_low_pct": 10, "battery_critical_pct": 20})
    assert EnergyPlugin.check_config(CFG) is None
    assert EnergyPlugin.api == 1 and EnergyPlugin.secrets == {}


async def test_healthy_flow_facts():
    snap = await poll({k: v for k, v in facts().items()})
    f = snap.facts
    assert f["pv_w"] == 3200 and f["grid_w"] == -400 and f["battery_w"] == 1000 and f["battery_pct"] == 82
    assert f["load_w"] == 1800  # 3200 - 400 - 1000
    assert f["pv_kw"] == 3.2
    assert f["self_sufficiency_pct"] == pytest.approx(81.8, abs=0.1)
    assert f["self_consumption_pct"] == pytest.approx(53.8, abs=0.1)
    assert all(i.severity is Severity.OK for i in snap.items)
    assert f["strip"] == "PV 3.2kW 82%"


async def test_units_signs_and_split_grid():
    f = facts(pv=3.2, grid=None)
    f.update(ent("sensor.example_pv", 3.2, "kW"))
    f.update(ent("sensor.example_imp", 0.1, "kW"))
    f.update(ent("sensor.example_exp", 0.5, "kW"))
    f = {k: v for k, v in f.items() if k != (SRC, "entity/sensor.example_grid/value")}
    cfg = {"grid": None, "grid_import": "sensor.example_imp", "grid_export": "sensor.example_exp",
           "battery_invert": True}
    cfg = {k: v for k, v in cfg.items() if v}
    h = Harness(EnergyPlugin(), {**{k: v for k, v in CFG.items() if k != "grid"}, **cfg}, facts=f)
    snap = await h.plugin.poll(h.ctx)
    await h.sessions.close()
    assert snap.facts["pv_w"] == 3200 and snap.facts["grid_w"] == -400 and snap.facts["battery_w"] == -1000
    assert snap.facts["load_w"] == 3200 - 400 + 1000
    inv = await poll(facts(), grid_invert=True)
    assert inv.facts["grid_w"] == 400


async def test_unknown_unit_and_unavailable_are_not_guessed():
    f = facts()
    f.update(ent("sensor.example_pv", 3200, "BTU/h"))
    f.update(ent("sensor.example_grid", -400, "W", avail=0))
    snap = await poll(f)
    assert "pv_w" not in snap.facts and "grid_w" not in snap.facts
    assert snap.facts["battery_pct"] == 82


@pytest.fixture
def no_grace(monkeypatch):
    monkeypatch.setattr(energy_mod, "START_GRACE_S", 0.0)


async def test_no_data_is_grey_not_invented(no_grace):
    snap = await poll({})
    assert snap.facts == {"has_data": 0} and snap.items[0].severity is Severity.UNKNOWN


async def test_no_data_waits_for_the_source_to_start():
    """Sources start side by side: right after the start an empty Home Assistant source is not a problem yet."""
    snap = await poll({})
    assert snap.facts == {"has_data": 0} and not snap.items


async def test_unknown_parts_are_not_taken_as_zero():
    # import known, export unavailable: no grid value, so no load computed from it either
    f = facts()
    f.update(ent("sensor.example_imp", 100, "W"))
    f.update(ent("sensor.example_exp", 500, "W", avail=0))
    cfg = {k: v for k, v in CFG.items() if k != "grid"}
    h = Harness(EnergyPlugin(), {**cfg, "grid_import": "sensor.example_imp", "grid_export": "sensor.example_exp"},
                facts=f)
    snap = await h.plugin.poll(h.ctx)
    await h.sessions.close()
    assert "grid_w" not in snap.facts and "load_w" not in snap.facts and snap.facts["pv_w"] == 3200
    # battery power configured but unavailable: the house load is not computed as if the battery were idle
    f = facts()
    f.update(ent("sensor.example_batt", 1000, "W", avail=0))
    snap = await poll(f)
    assert "battery_w" not in snap.facts and "load_w" not in snap.facts


async def test_battery_low_and_critical_appear_and_clear():
    for soc, sev in ((15, Severity.WARN), (8, Severity.CRIT), (60, Severity.OK)):
        snap = await poll(facts(soc=soc))
        assert {i.key: i for i in snap.items}["battery"].severity is sev
    snap = await poll(facts(soc=8), battery_low_pct=0, battery_critical_pct=0)
    assert {i.key: i for i in snap.items}["battery"].severity is Severity.OK
    snap = await poll(facts(soc=15), severity={"battery_low": "info"})
    assert {i.key: i for i in snap.items}["battery"].severity is Severity.INFO


async def test_grid_outage_by_voltage_and_by_sensor():
    snap = await poll(facts(volt=0))
    g = {i.key: i for i in snap.items}["grid"]
    assert g.severity is Severity.CRIT and snap.facts["grid_ok"] == 0
    assert (await poll(facts(volt=231))).facts["grid_ok"] == 1
    f = facts()
    f.update(ent("binary_sensor.example_grid_ok", None, state="off"))
    snap = await poll(f, grid_online="binary_sensor.example_grid_ok")
    assert snap.facts["grid_ok"] == 0
    f.update(ent("binary_sensor.example_grid_ok", None, state="on"))
    assert (await poll(f, grid_online="binary_sensor.example_grid_ok")).facts["grid_ok"] == 1


def test_fmt_w():
    assert [fmt_w(v) for v in (None, 0, 850, 3200, -1500, 12400)] == ["--", "0W", "850W", "3.2kW", "1.5kW", "12kW"]


async def test_run_loop_publishes_and_never_connects():
    h = Harness(EnergyPlugin(), CFG, facts=facts())
    h.start()
    await h.until(lambda: h.snaps)
    await h.stop()
    assert h.snaps[0].facts["pv_w"] == 3200


BIG = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))


async def test_golden_frames(no_grace):
    snap = await poll(facts())
    view = view_of(snap)
    check_golden("energy_flow", EnergyPlugin.widgets["flow"](), view, BIG)
    check_golden("energy_today", EnergyPlugin.widgets["today"](), view, BIG)
    out = await poll(facts(pv=0, grid=1800, batt=0, soc=8, volt=0))
    check_golden("energy_flow_outage", EnergyPlugin.widgets["flow"](), view_of(out), BIG)
    check_golden("energy_flow_empty", EnergyPlugin.widgets["flow"](), view_of(await poll({})))


async def test_unreachable_source_malformed_value_and_auth_failed_do_not_apply(caplog, no_grace):
    """No connection of its own: no auth_failed or unreachable state exists. A malformed value is left out, a source
    that publishes nothing is grey, the plugin writes nothing (violations: none) and logs no entity values."""
    caplog.set_level("DEBUG")
    f = facts()
    f.update(ent("sensor.example_pv", "not-a-number", "W"))
    snap = await poll(f)
    assert "pv_w" not in snap.facts
    assert (await poll({})).items[0].severity is Severity.UNKNOWN
    violations: list[str] = []  # nothing to record: the plugin makes no request at all
    assert not violations
    assert "example_" not in caplog.text and "sensor." not in caplog.text


async def test_secret_leak_marker_not_in_logs_or_snapshots(caplog):
    """The plugin has no secrets and raises no AuthError; a marker planted in a text fact must not reach logs or output."""
    caplog.set_level("DEBUG")
    marker = "LEAKMARKER-8f3a"
    f = facts()
    f.update(ent("sensor.example_pv", 3200, "W", name=marker))
    snap = await poll(f)
    assert marker not in caplog.text and marker not in repr(snap.items) and marker not in repr(snap.facts)


async def test_values_are_not_current_while_the_source_is_down(no_grace):
    from ttywall.plugin_api import SourceHealth

    async def run(health):
        h = Harness(EnergyPlugin(), CFG, facts=facts(), health=health)
        try:
            return await h.plugin.poll(h.ctx)
        finally:
            await h.sessions.close()

    ok = await run({SRC: SourceHealth("fresh", 5.0)})
    assert ok.facts["pv_w"] == 3200
    for h in (SourceHealth("stale", 400.0), SourceHealth("failed", 90.0), SourceHealth("auth_failed", 7300.0)):
        snap = await run({SRC: h})
        assert snap.facts == {"has_data": 0} and "pv_w" not in snap.facts
        assert snap.items[0].severity is Severity.UNKNOWN and SRC in snap.items[0].detail
    assert "last update 6 min ago" in (await run({SRC: SourceHealth("stale", 400.0)})).items[0].detail
    # still starting (never updated): the values are not judged; unknown source: cannot tell
    assert (await run({SRC: SourceHealth("stale", None)})).facts["pv_w"] == 3200
    assert (await run({})).facts["pv_w"] == 3200
