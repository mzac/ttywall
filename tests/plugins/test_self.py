"""self plugin: collector table, summary, items, redaction."""

from __future__ import annotations

import jsonschema
import pytest

from tests.plugins.harness import check_golden, view_of
from ttywall.plugin_api import Severity
from ttywall.plugins import self_health as S
from ttywall.plugins.base import validate_options

NOW = 1_800_000_000.0


def data():
    return {
        "sources": [
            {"id": "self", "type": "self", "state": "fresh", "last_ok": NOW - 2, "last_error": None, "interval": 10, "duration": 0.001},
            {"id": "nas", "type": "glances", "state": "fresh", "last_ok": NOW - 12, "last_error": None, "interval": 30, "duration": 0.42},
            {"id": "router", "type": "unifi", "state": "failed", "last_ok": NOW - 900, "interval": 60, "duration": None,
             "last_error": "ClientError: cannot reach https://user:hunter2@router.example.net/api?token=abc123&x=1"},
            {"id": "ups", "type": "nut", "state": "stale", "last_ok": NOW - 400, "last_error": None, "interval": 30, "duration": 2.5},
        ],
        "viewers": 2, "started": NOW - 3 * 86400, "version": "1.2.3",
        "mqtt": {"configured": True, "connected": False, "last_error": "connection refused"},
    }


def snap(cfg=None):
    return S.build_snapshot(data(), cfg or {}, NOW, "self")


def test_schema():
    jsonschema.Draft202012Validator.check_schema(S.SelfPlugin.config_schema)
    validate_options(S.SelfPlugin, {"id": "s", "type": "self", "slow_after": 5})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(S.SelfPlugin, {"id": "s", "type": "self", "bogus": 1})


def test_items_and_facts():
    s = snap()
    items = {i.key: i for i in s.items}
    assert set(items) == {"nas", "router", "ups", "viewers", "mqtt"}  # not itself
    assert items["router"].severity is Severity.OK  # its own unknown problem already exists
    assert items["mqtt"].severity is Severity.WARN and "connection refused" in items["mqtt"].detail
    assert items["viewers"].detail == "2 attached"
    f = s.facts
    assert (f["count"], f["fresh"], f["stale"], f["failed"], f["mqtt"]) == (3, 1, 1, 1, "down")
    assert f["uptime"] == 3 * 86400


def test_error_is_redacted():
    blob = repr(snap())
    for secret in ("hunter2", "abc123"):
        assert secret not in blob
    assert S.clean_error("x" * 500).endswith("…") and len(S.clean_error("x" * 500)) == S.MAX_ERROR


def test_slow_poll_warns():
    items = {i.key: i for i in snap({"slow_after": 0.4}).items}
    assert items["nas"].severity is Severity.WARN and items["ups"].severity is Severity.OK  # stale is not "slow"


def test_mqtt_off_makes_no_item():
    d = data()
    d["mqtt"] = {"configured": False}
    assert "mqtt" not in {i.key for i in S.build_snapshot(d, {}, NOW, "self").items}


async def test_poll_without_provider():
    from tests.plugins.harness import Harness
    S.set_provider(None)
    h = Harness(S.SelfPlugin(now=lambda: NOW), {})
    try:
        assert (await h.plugin.poll(h.ctx)).facts["count"] == 0
        S.set_provider(data)
        assert (await h.plugin.poll(h.ctx)).facts["count"] == 4  # the harness id is not "self"
    finally:
        S.set_provider(None)
        await h.sessions.close()


def test_golden():
    v = view_of(snap(), NOW)
    check_golden("self_collectors", S.CollectorsWidget(), v)
    check_golden("self_summary", S.SummaryWidget(), v)
    check_golden("self_problems", S.ProblemsWidget(), v)
    check_golden("self_empty", S.CollectorsWidget(), view_of(S.build_snapshot({}, {}, NOW), NOW))


async def test_scheduler_collector_rows():
    import asyncio
    from ttywall.config import PluginConfig
    from ttywall.core.scheduler import Scheduler
    from ttywall.core.state import Store
    from ttywall.plugins.base import PluginRegistry

    store = Store()
    from ttywall.core.rules import RuleSet
    from ttywall.plugins.clock import ClockPlugin

    reg = PluginRegistry()
    reg.register(ClockPlugin)
    sched = Scheduler(store, reg, RuleSet([]))
    sched.start([PluginConfig(id="c1", type="clock", raw={"id": "c1", "type": "clock"})])
    await asyncio.sleep(0.2)
    try:
        rows = sched.collector_rows()
        assert [r["id"] for r in rows] == ["c1"] and rows[0]["type"] == "clock" and rows[0]["state"] == "fresh"
        assert "raw" not in rows[0]
    finally:
        await sched.stop()
