"""speedtest plugin against the fake Speedtest Tracker API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.speedtest import FakeSpeedtest, result
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.speedtest import SpeedtestPlugin

TOKEN = "synthetic-speedtest-token-0001"
NOW = 1_797_544_800.0  # 2026-12-17 22:00 UTC, an hour after the newest synthetic run
SUB = {"subscribed_download": 1000, "subscribed_upload": 500}


@pytest.fixture
async def st():
    f = FakeSpeedtest()
    await f.start()
    yield f
    await f.stop()


async def poll(st: FakeSpeedtest, token: str = TOKEN, **config):
    h = Harness(SpeedtestPlugin(), {"url": st.url, **config}, {"token": token})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(SpeedtestPlugin.config_schema)
    validate_options(SpeedtestPlugin, {"id": "s", "type": "speedtest", "url": "https://speedtest.example.com",
                                       "token_env": "ST", "subscribed_download": 1000, "runs": 3, "interval": "10m"})
    for bad in ({"id": "s", "type": "speedtest"}, {"id": "s", "type": "speedtest", "url": "https://x", "token": "clear"},
                {"id": "s", "type": "speedtest", "url": "https://x", "runs": 0},
                {"id": "s", "type": "speedtest", "url": "https://x", "severity": {"slow": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(SpeedtestPlugin, bad)
    assert SpeedtestPlugin.api == 1 and set(SpeedtestPlugin.secrets) == {"token"}


async def test_healthy_values_and_history(st):
    snap = await poll(st, **SUB)
    assert all(i.severity is Severity.OK for i in snap.items) and {i.key for i in snap.items} == {"download", "upload", "last_run"}
    f = snap.facts
    assert (f["down"], f["up"], f["ping"], f["runs"]) == (940.0, 480.0, 11.2, 5)
    assert f["history_down"] == [940.0] * 5
    assert f["strip"] == "940/480 Mbit/s"


async def test_slow_runs_in_a_row_warn_and_clear(st):
    st.results = [result(n) for n in range(1, 4)] + [result(n, down_mbps=300) for n in range(4, 7)]
    snap = await poll(st, **SUB)
    s = by_key(snap)["download"]
    assert s.severity is Severity.WARN and "3 runs below 70% of 1000" in s.detail and by_key(snap)["upload"].severity is Severity.OK
    st.results.append(result(7))  # one good run: no longer N in a row
    assert by_key(await poll(st, **SUB))["download"].severity is Severity.OK
    st.results = [result(n, down_mbps=300) for n in range(1, 3)]  # fewer completed runs than asked for
    assert by_key(await poll(st, **SUB))["download"].severity is Severity.OK
    st.results = [result(n, down_mbps=300) for n in range(1, 3)]
    assert by_key(await poll(st, runs=2, **SUB))["download"].severity is Severity.WARN
    assert by_key(await poll(st, runs=2, severity={"slow": "crit"}, **SUB))["download"].severity is Severity.CRIT


async def test_not_judged_without_subscribed_speed(st):
    st.results = [result(n, down_mbps=1) for n in range(1, 6)]
    assert all(i.severity is Severity.OK for i in (await poll(st)).items)


async def test_upload_slow_and_share_option(st):
    st.results = [result(n, up_mbps=100) for n in range(1, 5)]
    assert by_key(await poll(st, **SUB))["upload"].severity is Severity.WARN
    assert by_key(await poll(st, min_share=10, **SUB))["upload"].severity is Severity.OK


async def test_failed_last_run_is_info_and_not_counted_as_slow(st):
    st.results = [result(n) for n in range(1, 5)] + [result(5, status="failed", down_mbps=0, up_mbps=0)]
    snap = await poll(st, **SUB)
    k = by_key(snap)
    assert k["last_run"].severity is Severity.INFO and k["download"].severity is Severity.OK
    assert snap.facts["down"] == 940.0 and snap.facts["last_failed"] is True
    st.results.append(result(6))
    assert by_key(await poll(st, **SUB))["last_run"].severity is Severity.OK  # cleared


async def test_a_run_still_going_is_not_judged(st):
    st.results = [result(n) for n in range(1, 4)] + [result(4, status="failed", down_mbps=0, up_mbps=0)]
    st.results.append({**result(5), "status": "running", "download": None, "upload": None, "download_bits": None,
                       "upload_bits": None, "ping": None})
    snap = await poll(st, **SUB)
    k = by_key(snap)
    assert k["last_run"].severity is Severity.INFO  # the latest finished run failed; the running one does not hide it
    assert snap.facts["down"] == 940.0 and snap.facts["last_failed"] is True and snap.facts["runs"] == 5


async def test_legacy_bytes_only_fields_and_no_results(st):
    r = result(1)
    del r["download_bits"], r["upload_bits"]
    st.results = [r]
    assert (await poll(st)).facts["down"] == 940.0
    st.results = []
    snap = await poll(st)
    assert snap.items == () and snap.facts["runs"] == 0


async def test_wrong_token_is_an_auth_error_without_the_secret(st, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(st, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(st, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "st", "type": "speedtest", "url": st.url, "token_env": "ST_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"ST_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "st", SourceState.AUTH_FAILED)
        assert "wrong-marker-token-9999" not in (store.view("st").status.last_error or "") + caplog.text


async def test_unreachable_is_failed(st):
    url = st.url
    await st.stop()
    cfg = {"id": "st", "type": "speedtest", "url": url, "token_env": "ST_TEST_TOKEN2"}
    async with scheduled(Clock(), cfg, {"ST_TEST_TOKEN2": TOKEN}) as store:
        await wait_state(store, "st", SourceState.FAILED)
        assert store.view("st").status.last_error and not store.view("st").items


async def test_malformed_answer_raises_nothing_invented(st):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", '{"data": {"a": 1}}', '{"data": [5]}'):
        st.raw = raw
        with pytest.raises(ValueError):
            await poll(st)
    st.raw = None
    bad = result(1)
    bad["created_at"] = "yesterday"
    st.results = [bad]
    with pytest.raises(ValueError):
        await poll(st)
    bad = result(1)
    bad["download_bits"] = "fast"
    st.results = [bad]
    with pytest.raises(ValueError):
        await poll(st)
    st.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(st)


async def test_only_reads_and_secret_never_leaks(st, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-st-4242"
    st.token = marker
    snap = await poll(st, token=marker, **SUB)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert st.violations == [] and {m for m, _ in st.requests} == {"GET"}


async def test_test_method(st):
    h = Harness(SpeedtestPlugin(), {"url": st.url}, {"token": TOKEN})
    try:
        assert await h.plugin.test(h.ctx) == "connected; latest result #5"
        st.results = []
        assert await h.plugin.test(h.ctx) == "connected; no results yet"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(st):
    st.results = ([result(n, down_mbps=900 + n * 7 % 50, up_mbps=450 + n * 3 % 30, ping=10 + n % 4) for n in range(1, 9)]
                  + [result(9, down_mbps=410, up_mbps=455, ping=24.5), result(10, down_mbps=380, up_mbps=450, ping=26.0),
                     result(11, down_mbps=395, up_mbps=440, ping=31.0)])
    view = view_of(await poll(st, **SUB), now=NOW)
    for name in ("summary", "history", "problems"):
        check_golden(f"speedtest_{name}", SpeedtestPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(st):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(st, **SUB)
    st.results = [result(1, status="failed")]
    failed = await poll(st, **SUB)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), view_of(failed),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in SpeedtestPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
