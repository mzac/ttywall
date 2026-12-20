"""logql plugin against the fake Loki (synthetic data only)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.loki import FakeLoki
from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.logql import LogqlPlugin, parse_tails

TOKEN = "synthetic-loki-token-0001"
NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc).timestamp()
NS = int(NOW * 1e9)
QUERIES = ['errors | title=Errors warn=5 crit=20 rows=app | sum by (app) (count_over_time({level="error"}[5m]))',
           "total | unit=/s | sum(rate({job=~\".+\"}[1m]))"]
TAILS = ['app | lines=3 label=app | {namespace="prod"} |= "error"']


@pytest.fixture
async def loki():
    f = FakeLoki(TOKEN)
    f.set(QUERIES[0].split("| ", 2)[2], ({"app": "web"}, 2), ({"app": "api"}, 8), ({"app": "db"}, 31))
    f.set(QUERIES[1].split("| ", 2)[2], ("scalar", 4.5))
    f.tail('{namespace="prod"} |= "error"',
           ({"app": "web"}, [(NS - 3_000_000_000, "GET /x 500 \x1b[31mboom\x1b[0m"), (NS - 1_000_000_000, "timeout")]),
           ({"app": "api"}, [(NS - 2_000_000_000, "upstream refused"), (NS - 9_000_000_000, "old line")]))
    f.alerts = [{"labels": {"alertname": "HighErrors", "severity": "critical", "app": "db"},
                 "annotations": {"summary": "db errors"}, "state": "firing"},
                {"labels": {"alertname": "SlowLogs", "severity": "warning"}, "annotations": {}, "state": "firing"},
                {"labels": {"alertname": "Maybe"}, "annotations": {}, "state": "pending"},
                {"labels": {"alertname": "Quiet"}, "annotations": {}, "state": "inactive"}]
    await f.start()
    yield f
    await f.stop()


async def poll(loki, queries=QUERIES, tails=TAILS, token: str = TOKEN, secrets=None, **config):
    cfg = {"url": loki.url, "queries": queries, "tails": tails, "alerts": True, **config}
    h = Harness(LogqlPlugin(lambda: NOW), cfg, secrets if secrets is not None else {"token": token})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(LogqlPlugin.config_schema)
    validate_options(LogqlPlugin, {"id": "l", "type": "logql", "url": "http://loki.example.net:3100", "tenant": "t1",
                                   "token_env": "LOKI_TOKEN", "queries": QUERIES, "tails": TAILS, "alerts": True})
    for bad in ({"id": "l", "type": "logql"}, {"id": "l", "type": "logql", "url": "http://x", "tails": ["no seps"]},
                {"id": "l", "type": "logql", "url": "http://x", "token": "clear"},
                {"id": "l", "type": "logql", "url": "http://x", "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(LogqlPlugin, bad)


def test_tail_lines_parse_and_errors_name_the_line():
    t = parse_tails(['a | lines=5 since=15 label=app title="Two words" | {a="b"} | json | x="y|z"'])
    assert t[0]["selector"] == '{a="b"} | json | x="y|z"' and t[0]["lines"] == 5 and t[0]["since"] == 15
    for bad, why in (("a | lines=0 | {a=\"b\"}", "lines"), ("a | since=0 | {a=\"b\"}", "since"),
                     ("a | bogus=1 | {a=\"b\"}", "unknown option"), ("A | | {a=\"b\"}", "name"), ("a | |", "line 1")):
        with pytest.raises(ValueError, match=why):
            parse_tails([bad])
    with pytest.raises(ValueError, match="used twice"):
        parse_tails(['a | | {a="b"}', 'a | | {a="c"}'])


async def test_metric_queries_map_to_severity_and_facts(loki):
    snap = await poll(loki, tails=[], alerts=False)
    k = by_key(snap)
    assert k["q/errors/web"].severity is Severity.OK and k["q/errors/api"].severity is Severity.WARN
    assert k["q/errors/db"].severity is Severity.CRIT and k["q/errors/db"].detail == "31"
    assert k["q/total/total"].detail == "4.5 /s"
    assert snap.facts["errors"] == 31 and snap.facts["errors_count"] == 3 and snap.facts["queries_failed"] == 0
    assert loki.violations == []


async def test_a_rejected_query_is_unknown_and_the_others_still_work(loki):
    bad = QUERIES[0].split("| ", 2)[2]
    loki.rejected.add(bad)
    snap = await poll(loki, tails=[], alerts=False)
    k = by_key(snap)
    assert k["q/errors/error"].severity is Severity.UNKNOWN and "syntax" not in json.dumps([i.detail for i in snap.items])
    assert k["q/total/total"].detail == "4.5 /s" and snap.facts["queries_failed"] == 1


async def test_a_log_selector_under_queries_is_unknown_not_a_failed_source(loki):
    snap = await poll(loki, queries=QUERIES + ['logs | | {namespace="prod"} |= "error"'], tails=[], alerts=False)
    k = by_key(snap)
    assert k["q/logs/error"].severity is Severity.UNKNOWN and k["q/logs/error"].detail == "not a metric query"
    assert k["q/total/total"].detail == "4.5 /s" and snap.facts["queries_failed"] == 1


def test_clean_drops_escape_sequences_and_cuts():
    from ttywall.plugins.logql import clean
    assert clean("a\x1b[1;31mred\x1b[0m b\x1b]0;title\x07c\x9b2Jd\tz") == "ared bcd z"
    assert clean("x" * 5000) == "x" * 400


async def test_tail_gives_the_newest_lines_oldest_first_and_cleans_text(loki):
    snap = await poll(loki, queries=[], alerts=False)
    lines = [(i.labels["tag"], i.detail) for i in snap.items if i.labels["kind"] == "log"]
    assert lines == [("web", "GET /x 500 boom"), ("api", "upstream refused"), ("web", "timeout")]
    assert all("\x1b" not in d for _, d in lines) and snap.facts["log_app"] == 3
    assert "old line" not in json.dumps(lines)
    assert all(i.severity is Severity.OK for i in snap.items)  # a log line is never a problem by itself


async def test_tail_query_range_is_asked_backward_with_limit_and_window(loki):
    await poll(loki, queries=[], alerts=False)
    path = [p for _, p in loki.requests if "query_range" in p][0]
    assert "direction=backward" in path and "limit=3" in path and f"end={NS}" in path
    assert f"start={NS - 3600 * 10**9}" in path


async def test_ruler_alerts(loki):
    snap = await poll(loki, queries=[], tails=[])
    k = by_key(snap)
    assert k["alert/HighErrors/app=db,severity=critical"].severity is Severity.CRIT and k["alert/HighErrors/app=db,severity=critical"].detail == "db errors"
    assert k["alert/SlowLogs/severity=warning"].severity is Severity.WARN and k["alert/Maybe/"].severity is Severity.INFO
    assert not any("Quiet" in key for key in k)
    assert snap.facts["alerts_crit"] == 1 and snap.facts["alerts_warn"] == 1
    loki.alerts = []
    snap = await poll(loki, queries=[], tails=[])
    assert not snap.items and snap.facts["alerts_crit"] == 0  # the alerts clear


async def test_tenant_header_and_basic_auth(loki):
    t = FakeLoki("unused", tenant="tenant-1")
    await t.start()
    try:
        t.token = "x"
        with pytest.raises(AuthError):
            await poll(t, queries=QUERIES[1:], tails=[], alerts=False, tenant="wrong")
        t.token = TOKEN
        snap = await poll(t, queries=QUERIES[1:], tails=[], alerts=False, tenant="tenant-1")
        assert t.headers_seen[-1]["X-Scope-OrgID"] == "tenant-1" and snap.facts["queries"] == 1
    finally:
        await t.stop()
    h = Harness(LogqlPlugin(), {"url": loki.url, "queries": QUERIES[1:], "username": "reader"}, {"password": "pw-marker"})
    try:
        with pytest.raises(AuthError):
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert loki.headers_seen[-1]["Authorization"].startswith("Basic ")


async def test_nothing_configured_is_an_error(loki):
    with pytest.raises(ValueError, match="nothing to read"):
        await poll(loki, queries=[], tails=[], alerts=False)


async def test_wrong_token_is_an_auth_error_without_the_secret(loki, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(loki, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(loki):
    cfg = {"id": "lk", "type": "logql", "url": loki.url, "queries": QUERIES, "token_env": "LOGQL_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"LOGQL_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "lk", SourceState.AUTH_FAILED)


async def test_unreachable_is_failed(loki):
    url = loki.url
    await loki.stop()
    cfg = {"id": "lk", "type": "logql", "url": url, "queries": QUERIES, "token_env": "LOGQL_TEST_TOKEN2"}
    async with scheduled(Clock(), cfg, {"LOGQL_TEST_TOKEN2": TOKEN}) as store:
        await wait_state(store, "lk", SourceState.FAILED)
        assert not store.view("lk").items


async def test_malformed_answer_raises_nothing_invented(loki):
    for raw in ("<html>oops</html>", "[1, 2]", '{"status": "error"}', '{"status": "success"}'):
        loki.raw = raw
        with pytest.raises(ValueError):
            await poll(loki, tails=[], alerts=False)
    for raw in ('{"status": "success", "data": {"resultType": "vector", "result": []}}',
                '{"status": "success", "data": {"resultType": "streams", "result": [{"values": [["x", "y"]]}]}}',
                '{"status": "success", "data": {"alerts": [5]}}'):
        loki.raw = raw
        with pytest.raises(ValueError):
            await poll(loki, queries=[], alerts=raw.count("alerts") > 0, tails=[] if "alerts" in raw else TAILS)
    loki.raw = None
    loki.status_override = 503
    with pytest.raises(ConnectionError, match="503"):
        await poll(loki)


async def test_only_reads_and_secret_never_leaks(loki, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-loki-4242"
    loki.token = marker
    snap = await poll(loki, token=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert loki.violations == [] and {m for m, _ in loki.requests} == {"GET"}
    assert len(loki.requests) == 4  # two queries, one tail, one alerts call


async def test_test_method(loki):
    h = Harness(LogqlPlugin(), {"url": loki.url, "queries": QUERIES}, {"token": TOKEN})
    try:
        assert await h.plugin.test(h.ctx) == "connected"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(loki):
    view = view_of(await poll(loki), now=NOW)
    for name, opts in (("table", {}), ("meters", {"query": "errors"}), ("tiles", {}), ("kpi", {"query": "errors"}),
                       ("lines", {}), ("alerts", {}), ("problems", {})):
        check_golden(f"logql_{name}", LogqlPlugin.widgets[name](opts), view)


async def test_widgets_survive_tiny_empty_and_stale_views(loki):
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    healthy = view_of(await poll(loki), now=NOW)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), healthy):
        for w in LogqlPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
