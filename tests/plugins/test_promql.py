"""promql plugin against the fake Prometheus (synthetic data only)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.prometheus import FakePrometheus
from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.promql import PromqlPlugin, parse_queries

TOKEN = "synthetic-prom-token-0001"
NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc).timestamp()
CPU = 'cpu'
QUERIES = [
    'cpu | title=CPU unit=% warn=70 crit=90 rows=instance | cpu',
    'free | title="Disk free" unit=% warn=20 crit=10 dir=below rows=instance,mountpoint group=instance | free',
    "up_count | | count(up)",
]
@pytest.fixture
async def prom():
    f = FakePrometheus(TOKEN)
    f.set("cpu", ({"instance": "node1"}, 12.5), ({"instance": "node2"}, 75), ({"instance": "node3"}, 95.1234))
    f.set("free", ({"instance": "node1", "mountpoint": "/"}, 55), ({"instance": "node1", "mountpoint": "/var"}, 8),
          ({"instance": "node2", "mountpoint": "/"}, 15))
    f.set("count(up)", ("scalar", 12))
    await f.start()
    yield f
    await f.stop()


async def poll(prom, queries=QUERIES, token: str = TOKEN, **config):
    h = Harness(PromqlPlugin(), {"url": prom.url, "queries": queries, **config}, {"token": token})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(PromqlPlugin.config_schema)
    validate_options(PromqlPlugin, {"id": "p", "type": "promql", "url": "http://prom.example.net:9090",
                                    "token_env": "PROM_TOKEN", "queries": QUERIES})
    base = {"id": "p", "type": "promql", "url": "http://x"}
    for bad in ({"id": "p", "type": "promql", "url": "http://x"}, {**base, "queries": []},
                {**base, "queries": ["Bad Name | | up"]}, {**base, "queries": ["no separators"]},
                {**base, "queries": [{"name": "a", "query": "up"}]},
                {**base, "queries": ["a | | up"], "token": "clear"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(PromqlPlugin, bad)
    assert PromqlPlugin.api == 1 and set(PromqlPlugin.secrets) == {"token", "password"}


def test_query_lines_parse_and_errors_name_the_line_not_a_value():
    q = parse_queries(['a | title="Two words" unit=% warn=1.5 rows=x,y | sum(rate(a{b=~"c | d"}[5m]))',
                       "b | dir=below empty=warn limit=3 | up == 0"])
    assert q[0]["query"] == 'sum(rate(a{b=~"c | d"}[5m]))' and q[0]["title"] == "Two words" and q[0]["warn"] == 1.5
    assert q[0]["row_label"] == ["x", "y"] and q[1]["direction"] == "below" and q[1]["on_empty"] == "warn"
    assert q[1]["max_series"] == 3
    for bad, why in (("a | warn=x | up", "line 1"), ("a | bogus=1 | up", "unknown option"), ("a | dir=up | up", "dir"),
                     ("a | 'x | up", "quotes"), ("a | limit=0 | up", "limit"), ("A | | up", "name")):
        with pytest.raises(ValueError, match=why):
            parse_queries([bad])
    with pytest.raises(ValueError, match="used twice"):
        parse_queries(["a | | up", "a | | down"])


async def test_rows_thresholds_and_facts(prom):
    snap = await poll(prom)
    k = by_key(snap)
    assert k["q/cpu/node1"].severity is Severity.OK and k["q/cpu/node1"].detail == "12.5%"
    assert k["q/cpu/node2"].severity is Severity.WARN and k["q/cpu/node3"].severity is Severity.CRIT
    assert k["q/cpu/node3"].detail == "95.12%"
    # direction below: free space, small is bad
    assert k["q/free/node1 /"].severity is Severity.OK and k["q/free/node1 /var"].severity is Severity.CRIT
    assert k["q/free/node2 /"].severity is Severity.WARN and k["q/free/node1 /"].labels["group"] == "node1"
    # a scalar is one row named after the query
    assert k["q/up_count/up_count"].detail == "12" and snap.facts["up_count"] == 12
    assert snap.facts["cpu_max"] == 95.1234 and snap.facts["cpu_min"] == 12.5 and snap.facts["cpu_count"] == 3
    assert snap.facts["cpu"] == 95.1234 and snap.facts["queries"] == 3 and snap.facts["queries_failed"] == 0
    assert prom.violations == []


async def test_problem_appears_and_clears(prom):
    prom.set("cpu", ({"instance": "node1"}, 99))
    assert by_key(await poll(prom))["q/cpu/node1"].severity is Severity.CRIT
    prom.set("cpu", ({"instance": "node1"}, 10))
    assert by_key(await poll(prom))["q/cpu/node1"].severity is Severity.OK
    prom.set("cpu", ({"instance": "node1"}, 10), ({"instance": "node4"}, 91))
    k = by_key(await poll(prom))
    assert k["q/cpu/node4"].severity is Severity.CRIT
    prom.set("cpu", ({"instance": "node1"}, 10))
    assert "q/cpu/node4" not in by_key(await poll(prom))  # the series is gone: its row is gone


async def test_empty_result_and_nan_follow_on_empty_inf_meets_thresholds(prom):
    q = ["gone | empty=warn | missing_metric", "ok_empty | | up == 0"]
    k = by_key(await poll(prom, q))
    assert k["q/gone/none"].severity is Severity.WARN and k["q/ok_empty/none"].severity is Severity.OK
    prom.set("nan", ({"instance": "a"}, "NaN"), ({"instance": "b"}, "+Inf"))
    snap = await poll(prom, ["n | crit=1 | nan"])
    k = by_key(snap)
    assert k["q/n/a"].severity is Severity.OK and k["q/n/a"].detail == "no value"
    assert k["q/n/b"].severity is Severity.CRIT and k["q/n/b"].detail == "+Inf"
    assert "n" not in snap.facts  # never a made-up number
    k = by_key(await poll(prom, ["n | crit=1 empty=warn | nan"]))
    assert k["q/n/a"].severity is Severity.WARN


async def test_reserved_names_and_worst_value_below(prom):
    from ttywall.plugins.promql import parse_queries

    for bad in (["queries | | up"], ["cpu | | up", "cpu_max | | up"], ["x_count | | up", "x | | up"]):
        with pytest.raises(ValueError, match="reserved"):
            parse_queries(bad)
    parse_queries(["up_count | | count(up)"])
    prom.set("free", ({"instance": "a"}, 50), ({"instance": "b"}, 5))
    snap = await poll(prom, ["free | warn=10 dir=below | free"])
    assert snap.facts["free"] == 5 and snap.facts["free_max"] == 50


async def test_duplicate_row_names_get_distinct_keys_and_series_are_limited(prom):
    prom.set("dup", ({"instance": "a", "cpu": "0"}, 1), ({"instance": "a", "cpu": "1"}, 2), ({"instance": "a", "cpu": "2"}, 3))
    q = ["dup | rows=instance limit=2 | dup"]
    snap = await poll(prom, q)
    assert sorted(by_key(snap)) == ["q/dup/a", "q/dup/a#2"] and snap.facts["dup_truncated"] == 1


async def test_a_rejected_query_is_unknown_and_the_others_still_work(prom):
    prom.rejected.add("broken(")
    snap = await poll(prom, ["bad | | broken(", QUERIES[0]])
    k = by_key(snap)
    assert k["q/bad/error"].severity is Severity.UNKNOWN and "bad_data" in k["q/bad/error"].detail
    assert "parse error" not in json.dumps([i.detail for i in snap.items])
    assert k["q/cpu/node3"].severity is Severity.CRIT and snap.facts["queries_failed"] == 1


async def test_wrong_token_is_an_auth_error_without_the_secret(prom, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(prom, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(prom, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "pq", "type": "promql", "url": prom.url, "queries": QUERIES, "token_env": "PROMQL_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"PROMQL_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "pq", SourceState.AUTH_FAILED)
        st = store.view("pq").status
    assert "wrong-marker-token-9999" not in (st.last_error or "") + caplog.text


async def test_unreachable_is_failed(prom):
    url = prom.url
    await prom.stop()
    cfg = {"id": "pq", "type": "promql", "url": url, "queries": QUERIES, "token_env": "PROMQL_TEST_TOKEN2"}
    async with scheduled(Clock(), cfg, {"PROMQL_TEST_TOKEN2": TOKEN}) as store:
        await wait_state(store, "pq", SourceState.FAILED)
        assert store.view("pq").status.last_error and not store.view("pq").items


async def test_malformed_answer_raises_nothing_invented(prom):
    for raw in ("<html>oops</html>", "[1, 2]", '{"status": "error", "errorType": "timeout"}', '{"status": "success"}',
                '{"status": "success", "data": {"resultType": "matrix", "result": []}}',
                '{"status": "success", "data": {"resultType": "vector", "result": [{"metric": {}, "value": [1]}]}}',
                '{"status": "success", "data": {"resultType": "vector", "result": [{"metric": {}, "value": [1, "x"]}]}}'):
        prom.raw = raw
        with pytest.raises(ValueError):
            await poll(prom)
    prom.raw = None
    prom.status_override = 503
    with pytest.raises(ConnectionError, match="503"):
        await poll(prom)


async def test_only_reads_and_secret_never_leaks(prom, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-prom-4242"
    prom.token = marker
    snap = await poll(prom, token=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert prom.violations == [] and {m for m, _ in prom.requests} == {"GET"}
    assert len(prom.requests) == 3  # one request per query


async def test_test_method(prom):
    h = Harness(PromqlPlugin(), {"url": prom.url, "queries": QUERIES}, {"token": TOKEN})
    try:
        assert await h.plugin.test(h.ctx) == "connected; 3 queries configured"
    finally:
        await h.sessions.close()


# ---- range queries (graphs, #319) --------------------------------------------------------------------------------

GRAPHS = ["wan.rx | unit=bit/s scale=8 | rx", "wan.tx | unit=bit/s warn=50 | tx"]


def graph_harness(prom, clock, graphs=GRAPHS, **config):
    return Harness(PromqlPlugin(now=lambda: clock[0]), {"url": prom.url, "graphs": graphs, **config}, {"token": TOKEN})


async def test_range_queries_become_series_and_are_refreshed_on_their_own_interval(prom):
    prom.set_range("rx", [(NOW - 600, 1), (NOW - 300, "NaN"), (NOW, 2)])
    prom.set_range("tx", [(NOW, 60)])
    clock = [NOW + 7]
    h = graph_harness(prom, clock)
    try:
        snap = await h.plugin.poll(h.ctx)
        s = {x.name: x for x in snap.series}
        assert s["wan.rx"].points == ((NOW - 600, 8.0), (NOW, 16.0)) and s["wan.tx"].unit == "bit/s"
        assert snap.facts["wan.rx"] == 16.0 and snap.facts["queries"] == 2 and snap.facts["queries_failed"] == 0
        (item,) = snap.items  # only the line with a threshold is a row
        assert item.key == "g/wan.tx" and item.severity is Severity.WARN
        assert prom.ranges[0] == {"query": "rx", "start": str(int(NOW) - 86400), "end": str(int(NOW)), "step": "300"}
        clock[0] += 30
        assert (await h.plugin.poll(h.ctx)).series == snap.series and len(prom.ranges) == 2  # cached
        clock[0] += 30
        await h.plugin.poll(h.ctx)
        assert len(prom.ranges) == 4 and {m for m, _ in prom.requests} == {"GET"} and not prom.violations
    finally:
        await h.sessions.close()


async def test_a_graph_with_several_series_or_a_bad_query_is_unknown(prom):
    prom.set_range("many", [(NOW, 1)], [(NOW, 2)])
    prom.rejected.add("broken(")
    h = graph_harness(prom, [NOW], ["a | | many", "b | | broken(", "c | empty=warn | nothing"])
    try:
        snap = await h.plugin.poll(h.ctx)
        k = {i.key: i for i in snap.items}
        assert "2 series" in k["g/a/error"].detail and k["g/b/error"].severity is Severity.UNKNOWN
        assert k["g/c"].severity is Severity.WARN and not snap.series and snap.facts["queries_failed"] == 2
        with pytest.raises(ValueError, match="2 of 3"):
            await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_the_range_ends_at_the_last_step_and_a_stopped_series_has_no_value(prom):
    prom.set_range("old", [(NOW - 7200, 1), (NOW - 6900, 1)])
    h = graph_harness(prom, [NOW], ["a | warn=1 | old"], range_hours=0.75, step=1200)
    try:
        snap = await h.plugin.poll(h.ctx)
        r = prom.ranges[0]
        assert int(r["end"]) - int(r["start"]) == 2400
        assert snap.items[0].detail == "no recent data" and snap.items[0].severity is Severity.OK
        assert "a" not in snap.facts and snap.series
    finally:
        await h.sessions.close()


def test_graph_options_are_checked_when_saved():
    base = {"id": "p", "type": "promql", "url": "http://prom.example.net:9090"}
    validate_options(PromqlPlugin, {**base, "graphs": ["wan.rx | | up"]})
    for bad in (base, {**base, "graphs": ["x | bogus=1 | up"]},
                {**base, "graphs": ["x | | up"], "queries": ["x | | up"]},
                {**base, "graphs": ["x_max | | up"], "queries": ["x | | up"]},
                {**base, "graphs": ["x | | up"], "range_hours": 168, "step": 60},
                {**base, "graphs": [f"s{i} | | up" for i in range(17)]}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(PromqlPlugin, bad)


async def test_graph_golden_frames(prom):
    for q, base in (("rx", 40e6), ("tx", 8e6)):
        prom.set_range(q, [(NOW - 300 * (99 - i), base * (1 + (i % 17) / 17)) for i in range(100)])
    h = graph_harness(prom, [NOW], ["wan.rx | unit=bit/s | rx", "wan.tx | unit=bit/s | tx"])
    try:
        snap = await h.plugin.poll(h.ctx)
        view = SourceView("t1", snap.items, snap.facts, SourceStatus(state=SourceState.FRESH, last_ok=NOW), NOW, "UTC",
                          {s.name: s for s in snap.series})
    finally:
        await h.sessions.close()
    check_golden("promql_graph", PromqlPlugin.widgets["graph"]({}), view)


# ---- widgets -----------------------------------------------------------------------------------------------------


async def test_widget_golden_frames(prom):
    view = view_of(await poll(prom), now=NOW)
    for name, opts in (("table", {}), ("meters", {"query": "cpu"}), ("tiles", {}), ("kpi", {"query": "up_count"}),
                       ("problems", {})):
        check_golden(f"promql_{name}", PromqlPlugin.widgets[name](opts), view)


async def test_widgets_survive_tiny_empty_and_stale_views(prom):
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    healthy = view_of(await poll(prom), now=NOW)
    prom.set("nan", ({"instance": "a"}, "NaN"))
    odd = view_of(await poll(prom, ["n | | nan", "e | | nothing"]), now=NOW)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), healthy, odd):
        for w in PromqlPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
