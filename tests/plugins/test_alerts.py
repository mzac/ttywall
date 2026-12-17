"""alerts plugin against the fake Alertmanager / Prometheus (synthetic data only)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.alerts import FakeAlerts
from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.alerts import AlertsPlugin
from ttywall.plugins.base import validate_options

TOKEN = "synthetic-alerts-token-0001"
NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture
async def am():
    f = FakeAlerts(TOKEN)
    await f.start()
    yield f
    await f.stop()


async def poll(am, token: str | None = TOKEN, plugin=None, **config):
    secrets = {"token": token} if token else {}
    h = Harness(plugin or AlertsPlugin(now=lambda: NOW), {"url": am.url, **config}, secrets)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def alerts_of(snap):
    return [i for i in snap.items if i.labels.get("kind") == "alert"]


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(AlertsPlugin.config_schema)
    validate_options(AlertsPlugin, {"id": "a", "type": "alerts", "url": "http://am.example.net:9093",
                                    "token_env": "AM_TOKEN", "group_by": ["alertname"], "severity": {"other": "info"}})
    for bad in ({"id": "a", "type": "alerts"}, {"id": "a", "type": "alerts", "url": "http://x", "token": "clear"},
                {"id": "a", "type": "alerts", "url": "http://x", "flavor": "nagios"},
                {"id": "a", "type": "alerts", "url": "http://x", "severity": {"critical": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(AlertsPlugin, bad)
    assert AlertsPlugin.api == 1 and set(AlertsPlugin.secrets) == {"token", "password"}


async def test_healthy_has_only_the_status_item(am):
    snap = await poll(am)
    assert [i.key for i in snap.items] == ["status"] and snap.items[0].severity is Severity.OK
    assert snap.facts["alerts"] == 0 and am.violations == []


async def test_alert_appears_with_label_severity_and_clears(am):
    crit = am.fire("HostDown", "critical", summary="node1 is down")
    warn = am.fire("DiskFilling", "warning", instance="node2.example.net:9100")
    other = am.fire("Odd", "page")  # unmapped value -> 'other'
    none = am.fire("NoLabel", "")
    k = by_key(await poll(am))
    a = k[f"alert/HostDown/{crit}"]
    assert a.severity is Severity.CRIT and a.title == "HostDown @ node1.example.net:9100" and a.detail == "node1 is down"
    assert a.since == datetime(2026, 12, 17, 11, 30, 0, 123456, tzinfo=timezone.utc).timestamp()
    assert k[f"alert/DiskFilling/{warn}"].severity is Severity.WARN and not a.upstream_ack
    assert k[f"alert/Odd/{other}"].severity is Severity.WARN and k[f"alert/NoLabel/{none}"].severity is Severity.WARN
    k = by_key(await poll(am, severity={"critical": "warn", "other": "info"}))
    assert k[f"alert/HostDown/{crit}"].severity is Severity.WARN and k[f"alert/Odd/{other}"].severity is Severity.INFO
    k = by_key(await poll(am, severity_label="tier"))  # no such label: everything is 'other'
    assert k[f"alert/HostDown/{crit}"].severity is Severity.WARN
    am.resolve(crit)
    snap = await poll(am)
    assert f"alert/HostDown/{crit}" not in by_key(snap) and snap.facts["alerts"] == 3


async def test_silenced_and_inhibited_are_acknowledged(am):
    s = am.fire("A", silenced=True)
    i = am.fire("B", inhibited=True)
    f = am.fire("C")
    snap = await poll(am)
    k = by_key(snap)
    assert k[f"alert/A/{s}"].upstream_ack and k[f"alert/B/{i}"].upstream_ack and not k[f"alert/C/{f}"].upstream_ack
    assert snap.facts["alerts_acked"] == 2 and snap.facts["alerts_crit"] == 1


async def test_watchdog_and_infoinhibitor_are_dropped_and_names_can_be_ignored(am):
    am.fire("Watchdog", "none")
    am.fire("InfoInhibitor", "none")
    x = am.fire("Noisy", "warning")
    assert [i.key for i in alerts_of(await poll(am))] == [f"alert/Noisy/{x}"]
    assert alerts_of(await poll(am, ignore_alerts=["Noi*", "Watchdog", "InfoInhibitor"])) == []
    snap = await poll(am, ignore_alerts=["Noi*"])
    assert not any(i.title.startswith("Noisy") for i in snap.items) and len(alerts_of(snap)) == 2


async def test_match_filters_by_label_glob(am):
    a = am.fire("A", namespace="prod-eu")
    am.fire("B", namespace="dev")
    snap = await poll(am, match=["namespace=prod*"])
    assert [i.key for i in alerts_of(snap)] == [f"alert/A/{a}"]


async def test_grouping_counts_and_follows_the_worst_and_the_unacked(am):
    am.fire("HighLatency", "warning", instance="a:1", starts="2026-12-17T11:00:00Z")
    am.fire("HighLatency", "critical", instance="b:1", silenced=True)
    am.fire("HostDown", "critical")
    k = by_key(await poll(am, group_by=["alertname"]))
    g = k["group/HighLatency"]
    # one is not silenced: the group is open, with the severity of its open member (the silenced crit does not count)
    assert g.title == "HighLatency (2)" and g.severity is Severity.WARN and not g.upstream_ack
    assert g.since == datetime(2026, 12, 17, 11, 0, tzinfo=timezone.utc).timestamp() and g.labels["count"] == "2"
    assert k["group/HostDown"].title == "HostDown"
    am.alerts[0]["status"]["silencedBy"] = ["x"]
    g = by_key(await poll(am, group_by=["alertname"]))["group/HighLatency"]
    assert g.upstream_ack and g.severity is Severity.CRIT  # all silenced: the worst of them, shown as silenced


async def test_watchdog_absent_is_a_pipeline_warning_and_recovers(am):
    t = [NOW]
    plugin = AlertsPlugin(now=lambda: t[0])
    k = by_key(await poll(am, plugin=plugin, watchdog=True))
    assert k["pipeline"].severity is Severity.OK  # never seen yet, but the clock only starts now
    t[0] += 11 * 60
    k = by_key(await poll(am, plugin=plugin, watchdog=True))
    assert k["pipeline"].severity is Severity.WARN and "11m" in k["pipeline"].detail
    am.fire("Watchdog", "none")
    snap = await poll(am, plugin=plugin, watchdog=True)
    assert by_key(snap)["pipeline"].severity is Severity.OK and snap.facts["watchdog_ok"] is True
    assert not any(i.title.startswith("Watchdog") for i in snap.items)  # never shown as an alert
    t[0] += 5 * 60
    assert by_key(await poll(am, plugin=plugin, watchdog=True))["pipeline"].severity is Severity.OK  # 5 min is fine
    assert "pipeline" not in by_key(await poll(am))  # off by default


async def test_pending_is_counted_not_firing_and_severity_none_is_info(am):
    am.fire("HostDown", "critical")
    am.fire("Slow", "warning", state="pending")
    am.fire("Quiet", "none")
    snap = await poll(am, flavor="prometheus")
    assert snap.facts["alerts"] == 2 and snap.facts["alerts_pending"] == 1 and snap.facts["alerts_crit"] == 1
    assert next(i for i in snap.items if i.title.startswith("Quiet")).severity is Severity.INFO
    snap = await poll(am, flavor="prometheus", include_pending=True)
    assert snap.facts["alerts"] == 2 and by_key(snap)["status"].detail == "2 firing"


async def test_prometheus_flavor_reads_firing_and_pending(am):
    f = am.fire("HostDown", "critical")
    p = am.fire("Slow", "warning", state="pending")
    k = by_key(await poll(am, flavor="prometheus"))
    assert k[f"alert/HostDown/{k_ident(k, 'HostDown')}"].severity is Severity.CRIT
    assert not any("Slow" in i for i in k)
    k = by_key(await poll(am, flavor="vmalert", include_pending=True))
    pend = next(i for i in k.values() if i.title.startswith("Slow"))
    assert pend.severity is Severity.INFO and f and p
    assert any(path.startswith("/api/v1/alerts") for _, path in am.requests)


def k_ident(k, name):
    return next(key.split("/")[2] for key in k if key.startswith(f"alert/{name}/"))


async def test_basic_auth(am):
    am.token, am.user, am.password = None, "reader", "synthetic-pw-1"
    h = Harness(AlertsPlugin(now=lambda: NOW), {"url": am.url, "username": "reader"}, {"password": "synthetic-pw-1"})
    try:
        assert (await h.plugin.poll(h.ctx)).facts["alerts"] == 0
    finally:
        await h.sessions.close()
    h = Harness(AlertsPlugin(now=lambda: NOW), {"url": am.url, "username": "reader"}, {"password": "wrong-marker-pw"})
    try:
        with pytest.raises(AuthError):
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_wrong_token_is_an_auth_error_without_the_secret(am, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(am, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(am, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "am", "type": "alerts", "url": am.url, "token_env": "ALERTS_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"ALERTS_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "am", SourceState.AUTH_FAILED)
        st = store.view("am").status
    assert "wrong-marker-token-9999" not in (st.last_error or "") + caplog.text


async def test_unreachable_is_failed(am):
    url = am.url
    await am.stop()
    cfg = {"id": "am", "type": "alerts", "url": url, "token_env": "ALERTS_TEST_TOKEN2"}
    async with scheduled(Clock(), cfg, {"ALERTS_TEST_TOKEN2": TOKEN}) as store:
        await wait_state(store, "am", SourceState.FAILED)
        assert store.view("am").status.last_error and not store.view("am").items


async def test_malformed_answer_raises_nothing_invented(am):
    for raw in ("<html>oops</html>", '{"a": 1}', "[1, 2]", '[{"labels": 5}]'):
        am.raw = raw
        with pytest.raises((ValueError, TypeError, AttributeError)):
            await poll(am)
    for raw in ('{"status": "error"}', '{"status": "success", "data": {}}', "[]"):
        am.raw = raw
        with pytest.raises(ValueError):
            await poll(am, flavor="prometheus")
    am.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(am)


async def test_only_reads_and_secret_never_leaks(am, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-alerts-4242"
    am.token = marker
    am.fire("HostDown", "critical")
    snap = await poll(am, token=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert am.violations == [] and {m for m, _ in am.requests} == {"GET"}


async def test_test_method(am):
    am.fire("A")
    h = Harness(AlertsPlugin(), {"url": am.url}, {"token": TOKEN})
    try:
        assert await h.plugin.test(h.ctx) == "connected; alertmanager, 1 alerts"
    finally:
        await h.sessions.close()


# ---- widgets -----------------------------------------------------------------------------------------------------


async def _problem_view(am):
    am.fire("HostDown", "critical", summary="node1 is down")
    am.fire("HighLatencyOnTheCheckoutService", "warning", instance="node2.example.net:9100", summary="p99 above 2s")
    am.fire("DiskFilling", "warning", silenced=True, summary="/var 91%")
    return view_of(await poll(am, watchdog=True), now=NOW)


async def test_widget_golden_frames(am):
    view = await _problem_view(am)
    for name in ("summary", "alerts", "problems"):
        check_golden(f"alerts_{name}", AlertsPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(am):
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    healthy = view_of(await poll(am), now=NOW)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), healthy):
        for w in AlertsPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
