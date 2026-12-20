"""displays plugin: health items and table from the status frames the display clients push."""

from __future__ import annotations

import jsonschema
import pytest

from tests.plugins.harness import check_golden, view_of
from ttywall.plugin_api import Severity
from ttywall.plugins import displays as D
from ttywall.plugins.base import validate_options
from ttywall.transport.displayws import _clean_status

NOW = 1_800_000_000.0


def rows():
    return [
        {"id": "desk-1", "name": "desk-1", "enabled": True, "last_seen": NOW - 3,
         "status": {"cpu_pct": 12.5, "mem_pct": 41.0, "disk_pct": 33.0, "temp_c": 48.2, "load1": 0.31,
                    "host_uptime": 3 * 86400 + 5, "throttled": 0}},
        {"id": "hall", "name": "hall-pi", "enabled": True, "last_seen": NOW - 20,
         "status": {"cpu_pct": 91.0, "mem_pct": 93.0, "disk_pct": 97.0, "temp_c": 83.0, "load1": 9.9, "cores": 4,
                    "host_uptime": 7200, "throttled": 0x50005}},
        {"id": "garage", "name": "garage", "enabled": True, "last_seen": NOW - 4000, "status": {"temp_c": 90}},
        {"id": "off", "name": "disabled-one", "enabled": False, "last_seen": NOW, "status": {"temp_c": 95}},
        {"id": "new", "name": "new-one", "enabled": True, "last_seen": NOW - 1, "status": {}},
    ]


def snap():
    return D.build_snapshot(rows(), {}, NOW)


def test_schema_and_registry():
    jsonschema.Draft202012Validator.check_schema(D.DisplaysPlugin.config_schema)
    validate_options(D.DisplaysPlugin, {"id": "d", "type": "displays", "temp_warn": 60})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(D.DisplaysPlugin, {"id": "d", "type": "displays", "bogus": 1})
    assert D.DisplaysPlugin.api == 1


def test_items_follow_thresholds():
    items = {i.key: i for i in snap().items}
    assert set(items) == {"desk-1", "hall", "new"}  # disabled and offline displays make no health items
    assert items["desk-1"].severity is Severity.OK and items["desk-1"].detail == "healthy"
    hall = items["hall"]
    assert hall.severity is Severity.CRIT
    assert "temp 83C" in hall.detail and "disk 97%" in hall.detail and "memory 93%" in hall.detail
    assert "under-voltage" in hall.detail and "load 9.9" in hall.detail
    assert items["new"].detail == "no health data yet"


def test_thresholds_and_throttled_severity_are_configurable():
    s = D.build_snapshot(rows(), {"temp_warn": 40, "temp_crit": 50, "throttled": "crit"}, NOW)
    assert {i.key: i.severity for i in s.items}["desk-1"] is Severity.WARN
    s = D.build_snapshot(rows()[1:2], {"temp_warn": 99, "temp_crit": 99, "disk_warn": 99, "disk_crit": 99,
                                       "mem_warn": 99, "mem_crit": 99, "throttled": "ok", "load_factor": 3}, NOW)
    assert s.items[0].severity is Severity.OK  # 9.9 < 4 cores x 3
    s = D.build_snapshot(rows()[1:2], {"temp_warn": 99, "temp_crit": 99, "disk_warn": 99, "disk_crit": 99,
                                       "mem_warn": 99, "mem_crit": 99, "throttled": "ok", "load_factor": 2}, NOW)
    assert s.items[0].severity is Severity.WARN and s.items[0].detail == "load 9.9"
    s = D.build_snapshot(rows()[1:2], {"temp_warn": 99, "temp_crit": 99, "disk_warn": 99, "disk_crit": 99,
                                       "mem_warn": 99, "mem_crit": 99, "throttled": "info", "load_factor": 0}, NOW)
    assert s.items[0].severity is Severity.INFO


def test_facts_list_every_enabled_display():
    f = snap().facts
    assert [d["name"] for d in f["displays"]] == ["disabled-one"][:0] + ["desk-1", "garage", "hall-pi", "new-one"]
    assert [d["online"] for d in f["displays"]] == [True, False, True, True]


async def test_poll_without_provider_is_empty():
    D.set_provider(None)
    from tests.plugins.harness import Harness
    h = Harness(D.DisplaysPlugin(now=lambda: NOW), {})
    try:
        assert (await h.plugin.poll(h.ctx)).items == ()
        D.set_provider(rows)
        assert len((await h.plugin.poll(h.ctx)).items) == 3
    finally:
        D.set_provider(None)
        await h.sessions.close()


def test_golden_table_and_problems():
    s = snap()
    check_golden("displays_table", D.TableWidget(), view_of(s, NOW))
    check_golden("displays_problems", D.ProblemsWidget(), view_of(s, NOW))
    check_golden("displays_empty", D.TableWidget(), view_of(D.build_snapshot([], {}, NOW), NOW))


def test_status_health_fields_are_whitelisted_strictly():
    st = _clean_status({"screen": "on", "cpu_pct": 55.55555, "mem_pct": 101, "disk_pct": "x", "load1": float("nan"),
                        "host_uptime": 99.9, "temp_c": True, "throttled": -1, "extra": "kept-out-later"})
    assert st["cpu_pct"] == 55.56 and st["host_uptime"] == 99
    for k in ("mem_pct", "disk_pct", "load1", "temp_c", "throttled"):
        assert k not in st
    assert _clean_status({"temp_c": 51.5, "throttled": 0x50005})["throttled"] == 0x50005


def test_issue_defaults_and_code_defaults_agree():
    props = D.DisplaysPlugin.config_schema["properties"]
    assert {k: props[k]["default"] for k in ("temp_warn", "temp_crit", "disk_warn", "disk_crit", "mem_warn",
                                              "mem_crit", "load_factor", "offline_unknown")} == {
        "temp_warn": 80, "temp_crit": 85, "disk_warn": 90, "disk_crit": 97, "mem_warn": 90, "mem_crit": 97,
        "load_factor": 2, "offline_unknown": 0}
    w = D.TableWidget()
    assert (w.t, w.d, w.m) == ((80, 85), (90, 97), (90, 97))
    # just below / at the defaults
    def sev(st):
        return D.build_snapshot([{"id": "x", "name": "x", "last_seen": NOW, "status": st}], {}, NOW).items[0].severity
    assert sev({"temp_c": 79.9}) is Severity.OK and sev({"temp_c": 80}) is Severity.WARN
    assert sev({"temp_c": 85}) is Severity.CRIT and sev({"disk_pct": 96.9}) is Severity.WARN
    assert sev({"disk_pct": 97}) is Severity.CRIT and sev({"mem_pct": 90}) is Severity.WARN
    assert sev({"load1": 8.0, "cores": 4}) is Severity.OK and sev({"load1": 8.1, "cores": 4}) is Severity.WARN


def test_offline_unknown_is_off_by_default_and_configurable():
    assert "garage" not in {i.key for i in snap().items}
    s = D.build_snapshot(rows(), {"offline_unknown": 600}, NOW)
    g = {i.key: i for i in s.items}["garage"]
    assert g.severity is Severity.UNKNOWN and g.detail == "offline (no status for over 10m)"
    s = D.build_snapshot(rows(), {"offline_unknown": 5000}, NOW)  # garage silent 4000 s: not yet
    assert "garage" not in {i.key for i in s.items}


def test_cores_is_validated():
    assert _clean_status({"cores": 4})["cores"] == 4
    for bad in (-1, 5000, "4", True):
        assert "cores" not in _clean_status({"cores": bad})


def test_clock_skew_thresholds():
    def one(skew, cfg=None):
        it = D.build_snapshot([{"id": "x", "name": "x", "last_seen": NOW, "status": {"clock_skew": skew}}],
                              cfg or {}, NOW).items[0]
        return it.severity, it.detail
    assert one(2.0)[0] is Severity.OK
    assert one(59.9)[0] is Severity.OK
    assert one(60)[0] is Severity.WARN and "ahead" in one(60)[1]
    assert one(-120)[0] is Severity.WARN and "behind" in one(-120)[1]
    assert one(-3600)[0] is Severity.CRIT
    assert one(-3600, {"clock_warn": 0, "clock_crit": 0})[0] is Severity.OK
    assert one(90, {"clock_warn": 120})[0] is Severity.OK


def test_status_time_becomes_skew_only_when_plausible():
    assert _clean_status({"time": 1_800_000_000.5})["time"] == 1_800_000_000.5
    assert _clean_status({"time": 30.0})["time"] == 30.0  # a Pi without a real-time clock, before NTP
    for bad in ("now", True, -1, float("nan"), float("inf"), 1e12, None):
        assert "time" not in _clean_status({"time": bad})
    assert "clock_skew" not in _clean_status({"clock_skew": 5})


def test_clean_status_keeps_only_the_fixed_health_object():
    st = _clean_status({"health": {"load5": 1.5, "mem_total_mb": 2000, "wifi_dbm": -60, "ip": "192.0.2.5\x1b[31m",
                                   "model": "x" * 200, "evil": 1, "arm_mhz": "fast", "disk_total_mb": -1,
                                   "under_voltage_seen": True}})
    h = st["health"]
    assert h["load5"] == 1.5 and h["wifi_dbm"] == -60 and h["under_voltage_seen"] is True
    assert h["ip"] == "192.0.2.5[31m" and len(h["model"]) == 60
    assert "evil" not in h and "arm_mhz" not in h and "disk_total_mb" not in h
    assert "health" not in _clean_status({"health": {"evil": 1}}) and "health" not in _clean_status({"health": 5})


def test_extra_health_reaches_facts_and_widgets():
    r = rows()
    r[0]["status"]["health"] = {"iface": "wlan0", "wifi_dbm": -58, "version": "1.0.0", "mem_used_mb": 300}
    s = D.build_snapshot(r, {}, NOW)
    e = {x["id"]: x for x in s.facts["displays"]}
    assert e["desk-1"]["wifi_dbm"] == -58 and e["desk-1"]["severity"] == "ok" and e["hall"]["severity"] == "crit"
    assert s.facts["online"] == 3 and s.facts["crit"] == 1
    assert "health" in D.DisplaysPlugin.widgets and "summary" in D.DisplaysPlugin.widgets


def test_golden_health_and_summary():
    r = rows()
    r[0]["status"]["health"] = {"iface": "wlan0", "wifi_dbm": -58, "version": "1.0.0"}
    s = D.build_snapshot(r, {}, NOW)
    check_golden("displays_health", D.HealthWidget(), view_of(s, NOW))
    check_golden("displays_summary", D.SummaryWidget(), view_of(s, NOW))
