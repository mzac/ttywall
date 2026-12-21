"""http_json plugin against a fake JSON service (synthetic data only)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.httpjson import FakeHttpJson
from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.http_json import HttpJsonPlugin, _MISSING, parse_config, resolve_pointer

TOKEN = "synthetic-json-token-0001"
NOW = datetime(2026, 12, 17, 12, 0, 0, tzinfo=timezone.utc).timestamp()
CFG = {
    "endpoints": ["health /api/health", "stats /api/stats"],
    "values": [
        "health status /status title=Status ok_if=ok,up",
        'health db /db/connected title=Database crit_if=false',
        'health latency /db/latency_ms title="DB latency" unit=ms warn=50 crit=200',
        'health jobs /queues/1/depth title="Job queue" warn=100 crit=1000',
        "stats temp /temp title=Temperature unit=C warn=60 crit=80",
        "stats slash /a~1b",
        "stats tilde /m~0n",
    ]}
@pytest.fixture
async def svc():
    f = FakeHttpJson(TOKEN)
    await f.start()
    yield f
    await f.stop()


async def poll(svc, values=None, token: str = TOKEN, **config):
    cfg = {"base_url": svc.url, "auth": "bearer", **CFG, **({"values": values} if values else {}), **config}
    h = Harness(HttpJsonPlugin(), cfg, {"token": token})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(HttpJsonPlugin.config_schema)
    validate_options(HttpJsonPlugin, {"id": "j", "type": "http_json", "base_url": "http://svc.example.net",
                                      "auth": "bearer", "token_env": "J_TOKEN", **CFG})
    base = {"id": "j", "type": "http_json"}
    for bad in (base, {**CFG, **base, "endpoints": []}, {**base, "endpoints": CFG["endpoints"]},
                {**base, **CFG, "endpoints": ["A! /x"]}, {**base, **CFG, "values": ["only two"]},
                {**base, **CFG, "auth": "digest"}, {**base, **CFG, "token": "clear"},
                {**base, **CFG, "endpoints": [{"name": "a", "url": "/x"}]}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(HttpJsonPlugin, bad)
    assert HttpJsonPlugin.api == 1 and set(HttpJsonPlugin.secrets) == {"token", "password"}


def test_json_pointer():
    doc = {"a": {"b": [10, {"c": None}]}, "x/y": 1, "m~n": 2, "": 3}
    assert resolve_pointer(doc, "/a/b/0") == 10 and resolve_pointer(doc, "/x~1y") == 1 and resolve_pointer(doc, "/m~0n") == 2
    assert resolve_pointer(doc, "") is doc and resolve_pointer(doc, "/") == 3
    for miss in ("/a/b/2", "/a/b/-1", "/a/z", "/a/b/0/q", "/a/b/x"):
        assert resolve_pointer(doc, miss) is _MISSING
    with pytest.raises(ValueError):
        resolve_pointer(doc, "a/b")


def test_config_lines_parse_and_errors_name_the_line():
    eps = parse_config({"endpoints": ["a /x", "b https://svc.example.net/y"],
                        "values": ['a v1 "" crit_if=a,b', 'b v2 "/p q" title="Two words" warn=1.5 dir=below']})
    assert [e["name"] for e in eps] == ["a", "b"] and eps[0]["values"][0]["pointer"] == "" and eps[0]["values"][0]["crit_if"] == ["a", "b"]
    assert eps[1]["values"][0]["pointer"] == "/p q" and eps[1]["values"][0]["direction"] == "below"
    for cfg, why in (({"endpoints": ["a"], "values": ["a v /p"]}, "endpoints line 1"),
                     ({"endpoints": ["a /x"], "values": ["b v /p"]}, "no endpoint named"),
                     ({"endpoints": ["a /x"], "values": ["a v /p bogus=1"]}, "unknown option"),
                     ({"endpoints": ["a /x"], "values": ["a v /p warn=x"]}, "values line 1"),
                     ({"endpoints": ["a /x", "a /y"], "values": ["a v /p"]}, "used twice"),
                     ({"endpoints": ["a /x"], "values": ["a v /p", "a v /q"]}, "used twice"),
                     ({"endpoints": ["a /x"], "values": []}, "at least one value")):
        with pytest.raises(ValueError, match=why):
            parse_config(cfg)


async def test_healthy_values_facts_and_several_endpoints(svc):
    snap = await poll(svc)
    k = by_key(snap)
    assert set(k) == {"health/status", "health/db", "health/latency", "health/jobs", "stats/temp", "stats/slash", "stats/tilde"}
    assert all(i.severity is Severity.OK for i in snap.items)
    assert k["health/latency"].detail == "12.5 ms" and k["stats/temp"].detail == "41.5 C" and k["stats/slash"].detail == "x"
    assert snap.facts["health_latency"] == 12.5 and snap.facts["health_status"] == "ok" and snap.facts["stats_tilde"] == 7
    assert snap.facts["endpoints"] == 2 and k["health/db"].detail == "true"
    assert sorted(p for _, p in svc.requests) == ["/api/health", "/api/stats"]  # one GET per endpoint
    assert svc.violations == []


async def test_severity_rules_appear_and_clear(svc):
    h = svc.docs["/api/health"]
    h.update(status="degraded")
    h["db"].update(connected=False, latency_ms=250)
    h["queues"][1]["depth"] = 150
    k = by_key(await poll(svc))
    assert k["health/status"].severity is Severity.WARN  # not in ok_if
    assert k["health/db"].severity is Severity.CRIT and k["health/db"].detail == "false"
    assert k["health/latency"].severity is Severity.CRIT and k["health/jobs"].severity is Severity.WARN
    h.update(status="UP")  # case-insensitive
    h["db"].update(connected=True, latency_ms=60)
    h["queues"][1]["depth"] = 5
    k = by_key(await poll(svc))
    assert k["health/status"].severity is Severity.OK and k["health/db"].severity is Severity.OK
    assert k["health/latency"].severity is Severity.WARN and k["health/jobs"].severity is Severity.OK


async def test_direction_below_and_text_globs(svc):
    svc.docs["/api/stats"].update(temp=5, state="Failed: disk 2")
    vals = ["stats temp /temp warn=10 crit=2 dir=below", "stats state /state crit_if=failed* warn_if=*disk*"]
    k = by_key(await poll(svc, vals, endpoints=["stats /api/stats"]))
    assert k["stats/temp"].severity is Severity.WARN and k["stats/state"].severity is Severity.CRIT


async def test_missing_value_follows_on_missing_and_never_invents(svc):
    vals = ["health gone /nothing/here", "health gone2 /queues/9 on_missing=crit",
            "health ok_missing /db/nothing on_missing=ok", "health whole /queues"]
    snap = await poll(svc, vals, endpoints=["health /api/health"])
    k = by_key(snap)
    assert k["health/gone"].severity is Severity.WARN and k["health/gone"].detail == "not in the answer"
    assert k["health/gone2"].severity is Severity.CRIT and k["health/ok_missing"].severity is Severity.OK
    assert k["health/whole"].detail == "<list of 2>" and "health_gone" not in snap.facts


async def test_absolute_urls_and_custom_header(svc):
    svc.header = "X-Api-Key"
    cfg = {"endpoints": [f"stats {svc.url}/api/stats"], "values": ["stats temp /temp"]}
    h = Harness(HttpJsonPlugin(), {"auth": "header", "header_name": "X-Api-Key", **cfg}, {"token": TOKEN})
    try:
        assert (await h.plugin.poll(h.ctx)).facts["stats_temp"] == 41.5
    finally:
        await h.sessions.close()
    h = Harness(HttpJsonPlugin(), {"auth": "none", "endpoints": ["stats /relative"], "values": cfg["values"]}, {})
    try:
        with pytest.raises(ValueError, match="absolute URL or a base URL"):
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_basic_auth(svc):
    import base64

    class Basic(FakeHttpJson):
        async def handle(self, request):
            want = "Basic " + base64.b64encode(b"reader:synthetic-pw-1").decode()
            if request.headers.get("Authorization") != want:
                from aiohttp import web
                return web.json_response({}, status=401)
            from aiohttp import web
            return web.json_response(self.docs.get(request.path, {}))

    f = Basic()
    await f.start()
    try:
        cfg = {"base_url": f.url, "auth": "basic", "username": "reader", "endpoints": ["stats /api/stats"], "values": ["stats temp /temp"]}
        h = Harness(HttpJsonPlugin(), cfg, {"password": "synthetic-pw-1"})
        try:
            assert (await h.plugin.poll(h.ctx)).facts["stats_temp"] == 41.5
        finally:
            await h.sessions.close()
        h = Harness(HttpJsonPlugin(), cfg, {"password": "wrong-marker-pw"})
        try:
            with pytest.raises(AuthError):
                await h.plugin.poll(h.ctx)
        finally:
            await h.sessions.close()
    finally:
        await f.stop()


async def test_wrong_token_is_an_auth_error_without_the_secret(svc, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(svc, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(svc, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "js", "type": "http_json", "base_url": svc.url, "auth": "bearer", **CFG,
           "token_env": "HJ_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"HJ_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "js", SourceState.AUTH_FAILED)
        st = store.view("js").status
    assert "wrong-marker-token-9999" not in (st.last_error or "") + caplog.text


async def test_unreachable_is_failed(svc):
    url = svc.url
    await svc.stop()
    cfg = {"id": "js", "type": "http_json", "base_url": url, "auth": "bearer", **CFG,
           "token_env": "HJ_TEST_TOKEN2"}
    async with scheduled(Clock(), cfg, {"HJ_TEST_TOKEN2": TOKEN}) as store:
        await wait_state(store, "js", SourceState.FAILED)
        assert store.view("js").status.last_error and not store.view("js").items


async def test_malformed_answer_and_http_errors_raise_nothing_invented(svc):
    svc.raw["/api/stats"] = "<html>oops</html>"
    k = by_key(await poll(svc))
    assert k["stats/temp"].severity is Severity.UNKNOWN and "non-JSON" in k["stats/temp"].detail
    with pytest.raises(ValueError, match="non-JSON"):
        await poll(svc, endpoints=["stats /api/stats"], values=["stats temp /temp"])
    del svc.raw["/api/stats"]
    svc.status_override["/api/health"] = 502  # one endpoint failing: its values are unknown, the others count
    snap = await poll(svc)
    k = by_key(snap)
    assert k["health/status"].severity is Severity.UNKNOWN and "502" in k["health/status"].detail
    assert k["stats/temp"].severity is Severity.OK and snap.facts["endpoints_failed"] == 1
    assert "health_status" not in snap.facts
    svc.status_override["/api/stats"] = 503  # all of them failing fails the poll: old data stays, with its age
    with pytest.raises(ConnectionError, match="502"):
        await poll(svc)
    svc.status_override.clear()
    svc.raw["/api/health"] = "x" * (2 * 1024 * 1024 + 10)
    with pytest.raises(ValueError, match="too large"):
        await poll(svc, endpoints=["health /api/health"], values=["health status /status"])


async def test_a_large_answer_is_read_whole(svc):
    svc.docs["/api/stats"]["pad"] = "p" * (1536 * 1024)  # arrives in many chunks; under the 2 MiB limit
    snap = await poll(svc, ["stats temp /temp"], endpoints=["stats /api/stats"])
    assert snap.facts["stats_temp"] == 41.5 and by_key(snap)["stats/temp"].severity is Severity.OK


async def test_numeric_strings_and_non_numbers_with_thresholds(svc):
    svc.docs["/api/stats"].update(load="7.5", word="busy")
    vals = ["stats load /load warn=5 crit=10", "stats word /word warn=5", "stats plain /load"]
    k = by_key(await poll(svc, vals, endpoints=["stats /api/stats"]))
    assert k["stats/load"].severity is Severity.WARN and k["stats/load"].detail == "7.5"
    assert k["stats/word"].severity is Severity.UNKNOWN and k["stats/word"].detail == "busy"
    assert k["stats/plain"].severity is Severity.OK and k["stats/plain"].detail == "7.5"


async def test_redirects_are_not_followed_with_credentials(svc):
    from aiohttp import web

    class Redir(FakeHttpJson):
        async def handle(self, request):
            self.seen = getattr(self, "seen", []) + [request.headers.get("X-Api-Key")]
            if request.path == "/api/moved":
                raise web.HTTPFound("https://elsewhere.example.net/api/stats")
            return web.json_response({"temp": 1})

    f = Redir()
    await f.start()
    try:
        cfg = {"base_url": f.url, "auth": "header", "header_name": "X-Api-Key",
               "endpoints": ["moved /api/moved"], "values": ["moved temp /temp"]}
        h = Harness(HttpJsonPlugin(), cfg, {"token": TOKEN})
        try:
            with pytest.raises(ConnectionError, match="redirects"):
                await h.plugin.poll(h.ctx)
        finally:
            await h.sessions.close()
        for bad in ("X-Api-Key: x", "Bad Name", ""):
            h = Harness(HttpJsonPlugin(), {**cfg, "header_name": bad}, {"token": TOKEN})
            try:
                with pytest.raises(ValueError, match="header name"):
                    await h.plugin.poll(h.ctx)
            finally:
                await h.sessions.close()
    finally:
        await f.stop()


async def test_only_reads_and_secret_never_leaks(svc, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-json-4242"
    svc.token = marker
    snap = await poll(svc, token=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert svc.violations == [] and {m for m, _ in svc.requests} == {"GET"}


async def test_test_method(svc):
    h = Harness(HttpJsonPlugin(), {"base_url": svc.url, "auth": "bearer", **CFG}, {"token": TOKEN})
    try:
        assert await h.plugin.test(h.ctx) == "connected; 2 endpoints answered JSON"
    finally:
        await h.sessions.close()


# ---- widgets -----------------------------------------------------------------------------------------------------


async def _problem_view(svc):
    svc.docs["/api/health"].update(status="degraded")
    svc.docs["/api/health"]["db"]["latency_ms"] = 250
    svc.docs["/api/health"]["queues"][1]["depth"] = 150
    return view_of(await poll(svc), now=NOW)


async def test_widget_golden_frames(svc):
    view = await _problem_view(svc)
    for name, opts in (("table", {}), ("tiles", {}), ("kpi", {"value": "health/latency"}), ("problems", {})):
        check_golden(f"http_json_{name}", HttpJsonPlugin.widgets[name](opts), view)


async def test_widgets_survive_tiny_empty_and_stale_views(svc):
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    healthy = view_of(await poll(svc), now=NOW)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), healthy):
        for w in HttpJsonPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


def test_preferred_size_follows_the_content():
    """Issue #280: the table and the shared problems widget size to their rows and longest line."""
    from ttywall.core.state import Item
    from ttywall.plugin_api import Snapshot
    from ttywall.plugins._common import ProblemsWidget
    from ttywall.plugins.http_json import TableWidget

    def val(n, title, detail, sev=Severity.OK):
        return Item(f"t1/value/{n}", title, sev, detail, labels={"kind": "value"})

    items = [val(1, "temp", "21.5"), val(2, "a-much-longer-name", "1234567", Severity.CRIT), val(3, "x", "1", Severity.WARN)]
    v = view_of(Snapshot(items=items))
    w, h = TableWidget({}).preferred_size(v, 240)
    assert h == 3 + 3 and w >= len("a-much-longer-name") + len("1234567")
    assert TableWidget({"max": 1}).preferred_size(v, 240)[1] == 4
    assert TableWidget({}).preferred_size(view_of(Snapshot(items=[])), 240) == (24, 4)
    assert TableWidget({}).preferred_size(v, 20)[0] <= 32  # never wider than the page (or the 32 floor)
    pw, ph = ProblemsWidget({}).preferred_size(v, 240)
    assert ph == 2 + 3 and pw >= len("a-much-longer-name")
    assert ProblemsWidget({"max": 1}).preferred_size(v, 240)[1] == 4
