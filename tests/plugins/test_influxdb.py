"""influxdb plugin against the fake InfluxDB (synthetic data only)."""

from __future__ import annotations

import json
import logging
import math
import re
from pathlib import Path

import jsonschema
import pytest

from tests.plugins.fakes.influxdb import FakeInflux
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins._influxguard import Refused, check
from ttywall.plugins.base import validate_options
from ttywall.plugins.influxdb import InfluxdbPlugin, parse_v2

TOKEN = "synthetic-influx-token-0001"
NOW = 1_700_000_000.0
RX = 'SELECT mean("rx") FROM "wan" WHERE time > now() - 24h GROUP BY time(5m)'
TX = "SELECT mean(tx) FROM wan"
FLUX = 'from(bucket: "telegraf") |> range(start: -24h)'
CASES = {"1": ({"database": "telegraf"}, RX), "2": ({"org": "example"}, FLUX),
         "3": ({"database": "telegraf"}, "SELECT time, value FROM wan")}


def wave(base: float, amp: float):
    return [(NOW - 300 * (99 - i), round(base + amp * math.sin(i / 7), 1)) for i in range(100)]


@pytest.fixture
async def fake():
    f = FakeInflux(TOKEN)
    await f.start()
    yield f
    await f.stop()


def config(fake, version="2", graphs=None, **extra):
    opts, q = CASES[version]
    return {"url": fake.url, "version": version, "graphs": graphs or [f"wan.rx | unit=bit/s | {q}"], **opts, **extra}


async def poll(fake, version="2", graphs=None, secrets=None, **extra):
    cfg = config(fake, version, graphs, **extra)
    if version == "1":
        cfg.setdefault("username", "reader")
    sec = secrets if secrets is not None else {"token": TOKEN, "password": TOKEN}
    h = Harness(InfluxdbPlugin(now=lambda: NOW), cfg, sec)
    if version == "1":
        fake.token = ""  # basic authentication: checked by the test
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


@pytest.mark.parametrize("version,path,method", [("1", "/query", "GET"), ("2", "/api/v2/query", "POST"),
                                                 ("3", "/api/v3/query_sql", "GET")])
async def test_each_version_gives_series_facts_and_rows(fake, version, path, method):
    query = CASES[version][1]
    fake.set(query, [(NOW - 600, 1.5), (NOW - 300, None), (NOW, 4)])
    snap = await poll(fake, version, [f"wan.rx | unit=bit/s scale=8 warn=30 crit=100 | {query}"])
    (s,) = snap.series
    assert s.name == "wan.rx" and s.unit == "bit/s" and s.points == ((NOW - 600, 12.0), (NOW, 32.0))
    assert snap.facts["wan.rx"] == 32.0 and snap.facts["queries_failed"] == 0
    (item,) = snap.items
    assert item.severity is Severity.WARN and item.labels["value"] == "32.0"
    assert fake.requests == [(method, path, query)] and not fake.violations
    scheme = {"1": "Basic ", "2": "Token ", "3": "Bearer "}[version]
    assert fake.auth.startswith(scheme)


async def test_v3_influxql(fake):
    fake.set(RX, [(NOW, 2)])
    snap = await poll(fake, "3", [f"a | | {RX}"], language="influxql")
    assert snap.facts["a"] == 2 and fake.requests[0][1] == "/api/v3/query_influxql"


@pytest.mark.parametrize("version", ["1", "2", "3"])
async def test_a_bad_query_and_several_series_are_unknown_and_the_others_work(fake, version):
    query = CASES[version][1]
    bad = query.replace("SELECT", "SELECT ").replace("24h)", "25h)")
    two = query.replace("SELECT", "SELECT  ").replace("24h)", "26h)")
    fake.set(query, [(NOW, 1)])
    fake.rejected.add(bad)
    fake.set(two, [(NOW, 1)], [(NOW, 2)])
    snap = await poll(fake, version, [f"good | | {query}", f"bad | | {bad}", f"two | | {two}"])
    k = {i.key: i for i in snap.items}
    assert k["g/bad/error"].severity is Severity.UNKNOWN and k["g/two/error"].severity is Severity.UNKNOWN
    assert [s.name for s in snap.series] == ["good"] and snap.facts["queries_failed"] == 2
    assert "marker-server-text" not in json.dumps([i.detail for i in snap.items])


async def test_empty_result(fake):
    snap = await poll(fake, "2", [f"a | | {FLUX}", f"b | empty=warn | {FLUX}"])
    assert not snap.series and "a" not in snap.facts
    assert [i.severity for i in snap.items] == [Severity.OK, Severity.WARN]


def test_flux_csv_blocks_and_errors():
    assert parse_v2(",result,table,_time,_value\r\n,_result,0,2026-01-01T00:00:00.123456789Z,7\r\n\r\n")[0][1] == 7
    assert parse_v2("") == []
    from ttywall.plugins.influxdb import _Rejected

    with pytest.raises(_Rejected):
        parse_v2("error,reference\r\nfailed,897\r\n")


async def test_auth_failed_and_outage_without_the_secret(fake, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(fake, secrets={"token": "wrong-marker-token-9999"})
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text
    fake.status = 503
    with pytest.raises(ConnectionError, match="503"):
        await poll(fake)
    fake.status = None
    fake.raw = "<html>oops</html>"
    with pytest.raises(ValueError):
        await poll(fake, "3")


async def test_a_writing_query_is_never_sent(fake):
    snap = await poll(fake, "1", ["a | | DROP MEASUREMENT wan", "b | | SELECT * INTO copy FROM wan"])
    assert not fake.requests and snap.facts["queries_failed"] == 2
    assert all("refused" in i.detail for i in snap.items)


async def test_a_series_that_stopped_has_no_current_value(fake):
    fake.set(FLUX, [(NOW - 7200 + 300 * i, 5) for i in range(12)])
    snap = await poll(fake, "2", [f"a | warn=1 empty=crit | {FLUX}"])
    (item,) = snap.items
    assert item.detail == "no recent data" and item.severity is Severity.CRIT
    assert "a" not in snap.facts and len(snap.series[0].points) == 12


async def test_text_values_fail_only_their_query(fake):
    fake.set(TX, [(NOW, "up")])
    fake.set(RX, [(NOW, 1)])
    snap = await poll(fake, "1", [f"a | | {TX}", f"b | | {RX}"])
    assert snap.facts["b"] == 1 and {i.key for i in snap.items} == {"g/a/error", "g/b"}


GOOD = {
    "influxql": [RX, TX + ";", "SHOW MEASUREMENTS", 'SELECT "set", "delete" FROM m WHERE h =~ /drop;\'/ -- into x',
                 "SELECT a / 2, b / 4 FROM m", "SELECT a FROM /into.*/", "SELECT a FROM m WHERE h = 'x;DROP \\' y'"],
    "sql": ["select 1", "SELECT 'a;''delete' AS x /* drop */ FROM t", "show tables"],
    "flux": [FLUX + ' |> filter(fn: (r) => r.host =~ /to\\/delete/ and r._field == "to") // |> to(bucket: "x")',
             FLUX + ' |> map(fn: (r) => ({r with _value: r["used"] / r["total"] * 100.0 / 5.0}))',
             'from(bucket: "a") |> range(start: 2026-01-01T00:00:00.5Z, stop: -1h30m) x = 4 / 2',
             'import "strings" import j "join" from(bucket: "a") |> map(fn: (r) => ({r with v: r._value / 2.0}))'],
}
BAD = {
    "influxql": ["DROP DATABASE x", "delete from m", "SELECT * INTO n FROM m", "SELECT 1; DROP MEASUREMENT m",
                 "SELECT a / 2 INTO b FROM m", "CREATE USER x WITH PASSWORD 'y'", "SELECT 'open", "/* x */ GRANT ALL TO a",
                 "SELECT 1 /* open",
                 "SELECT a FROM d.r./'/; DROP MEASUREMENT m -- '",
                 r"SELECT a FROM m WHERE h =~ /\\/ '/; DROP MEASUREMENT m -- '", "SELECT a FROM m WHERE t > 5sinto"],
    "sql": ["INSERT INTO t VALUES (1)", "select 1; select 2", "COPY t TO '/tmp/x'", "SELECT E'\\'' INTO x",
            "SELECT 'a\\' INTO x FROM t", "WITH a AS (SELECT 1) DELETE FROM t", "SELECT $$x$$"],
    "flux": [FLUX + ' |> to(bucket: "x")', FLUX + " |> to (bucket: \"x\")", 'x = to ' + FLUX,
             'import "experimental" ' + FLUX + ' |> experimental.to(bucket: "x")', 'import "http" http.post(url: "x")',
             'import s "sql" s.to()', 'import "influxdata/influxdb" influxdb.wideTo()', 'x = "${ 1 }"',
             'import "influxdata/influxdb/secrets" secrets.get(key: "k")', FLUX + " // x\n |> to()",
             'x = 1dto(bucket: "x")', 'x = 2026-01-01T00:00:00Zto(bucket: "x")',
             'f = () => /"/ from(bucket: "a") |> to(bucket: "x")', 'import "math" /"/ from(bucket: "a") |> to(bucket: "x")',
             'f = () => { return 1 } /"/ from(bucket: "a") |> to(bucket: "x")',
             'x = a =~ /\\\\/ "/ |> to(bucket: "x")', 'x = true and /"/ |> to(bucket: "x")'],
}


@pytest.mark.parametrize("lang,query", [(k, q) for k, v in GOOD.items() for q in v])
def test_reads_pass(lang, query):
    check(query, lang)


def test_the_queries_in_the_docs_pass():
    text = (Path(__file__).parents[2] / "docs/plugins/influxdb.md").read_text()
    flux = re.findall(r"^ +- '\S+ \|[^|]*\| (from\(.*)'$", text, re.M)
    influxql, sql = re.findall(r"```sql\n(.*?)```", text, re.S)
    assert len(flux) == 2
    for q in flux:
        check(q, "flux")
    check(influxql, "influxql")
    check(sql, "sql")


@pytest.mark.parametrize("lang,query", [(k, q) for k, v in BAD.items() for q in v])
def test_writes_are_refused(lang, query):
    with pytest.raises(Refused):
        check(query, lang)


def test_schema_and_save_time_checks():
    jsonschema.Draft202012Validator.check_schema(InfluxdbPlugin.config_schema)
    base = {"id": "i", "type": "influxdb", "url": "http://influxdb.example.net:8086", "org": "example",
            "token_env": "INFLUX_TOKEN", "graphs": [f"wan.rx | | {FLUX}"]}
    validate_options(InfluxdbPlugin, base)
    for bad in ({**base, "org": ""}, {**base, "version": "1"}, {**base, "version": "3"}, {**base, "version": 2},
                {**base, "graphs": []}, {**base, "graphs": ["x | | " + FLUX + ' |> to(bucket: "a")']},
                {**base, "graphs": ["Bad Name | | x"]}, {**base, "token": "clear"}, {**base, "interval": "5s"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(InfluxdbPlugin, bad)
    assert set(InfluxdbPlugin.secrets) == {"token", "password"}


async def test_test_method(fake):
    fake.set(FLUX, [(NOW, 1)])
    h = Harness(InfluxdbPlugin(), config(fake), {"token": TOKEN})
    try:
        assert await h.plugin.test(h.ctx) == "connected; wan.rx: 1 points"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(fake):
    rx, tx = FLUX, FLUX + " |> yield()"
    fake.set(rx, wave(40e6, 30e6))
    fake.set(tx, wave(8e6, 5e6))
    snap = await poll(fake, "2", [f"wan.rx | title=Down unit=bit/s warn=50e6 | {rx}",
                                  f"wan.tx | title=Up unit=bit/s | {tx}"])
    view = SourceView("t1", snap.items, snap.facts, SourceStatus(state=SourceState.FRESH, last_ok=NOW), NOW, "UTC",
                      {s.name: s for s in snap.series})
    for name in ("graph", "table", "meters", "tiles", "kpi", "problems"):
        check_golden(f"influxdb_{name}", InfluxdbPlugin.widgets[name]({}), view)
