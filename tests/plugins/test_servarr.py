"""servarr plugin against the fake Sonarr-family server (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.servarr import FakeServarr
from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.servarr import ServarrPlugin

KEY = "synthetic-arr-key-0001"


@pytest.fixture
async def arr():
    f = FakeServarr(KEY)
    await f.start()
    yield f
    await f.stop()


async def poll(arr: FakeServarr, key: str = KEY, **config):
    h = Harness(ServarrPlugin(), {"url": arr.url, **config}, {"api_key": key})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(ServarrPlugin.config_schema)
    validate_options(ServarrPlugin, {"id": "a", "type": "servarr", "interval": 60, "url": "https://x.example.com",
                                     "app": "radarr", "api_key_env": "ARR_KEY"})
    for bad in ({"id": "a", "type": "servarr"}, {"id": "a", "type": "servarr", "url": "https://x", "app": "plex"},
                {"id": "a", "type": "servarr", "url": "https://x", "api_key": "clear text"},
                {"id": "a", "type": "servarr", "url": "https://x", "severity": {"error": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(ServarrPlugin, bad)


async def test_healthy(arr):
    snap = await poll(arr)
    assert snap.items == () and snap.facts["issues"] == 0 and snap.facts["version"] == "4.0.1.929"
    assert snap.facts["strip"] == "ok"
    assert arr.violations == []
    assert all(m == "GET" for m, _ in arr.requests)


async def test_each_problem_condition_appears_and_clears(arr):
    arr.set_health("UpdateCheck", "notice", "Update available")
    arr.set_health("IndexerStatusCheck", "warning", "Indexers unavailable due to failures: Indexer A")
    arr.set_health("DownloadClientCheck", "error", "No download client is available")
    by_key = {i.key: i for i in (await poll(arr)).items}
    assert by_key["health/UpdateCheck"].severity is Severity.INFO
    assert by_key["health/IndexerStatusCheck"].severity is Severity.WARN
    assert by_key["health/DownloadClientCheck"].severity is Severity.CRIT
    assert by_key["health/DownloadClientCheck"].detail == "No download client is available"
    over = {i.key: i.severity for i in (await poll(arr, severity={"error": "warn", "warning": "info"})).items}
    assert over["health/DownloadClientCheck"] is Severity.WARN and over["health/IndexerStatusCheck"] is Severity.INFO
    arr.clear_health()  # the problems clear
    assert (await poll(arr)).items == ()


async def test_two_messages_of_one_source_keep_distinct_stable_keys(arr):
    arr.set_health("RootFolderCheck", "error", "Missing root folder: /tv")
    arr.set_health("RootFolderCheck", "error", "Missing root folder: /anime")
    keys = [i.key for i in (await poll(arr)).items]
    assert keys == ["health/RootFolderCheck", "health/RootFolderCheck/2"]


async def test_app_selects_the_api_path():
    f = FakeServarr(KEY, prefix="/api/v1")
    await f.start()
    try:
        assert (await poll(f, app="prowlarr")).facts["version"] == "4.0.1.929"
        with pytest.raises(ConnectionError):  # sonarr asks /api/v3, which this server does not have
            await poll(f, app="sonarr")
    finally:
        await f.stop()


async def test_wrong_credentials_are_an_auth_error_without_the_secret(arr, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(arr, key="wrong-marker-key-9999")
    assert "wrong-marker-key-9999" not in str(e.value) + caplog.text


async def test_wrong_credentials_show_auth_failed_through_the_scheduler(arr, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "ar", "type": "servarr", "url": arr.url, "api_key_env": "ARR_TEST_KEY"}
    async with scheduled(Clock(), cfg, {"ARR_TEST_KEY": "wrong-marker-key-9999"}) as store:
        await wait_state(store, "ar", SourceState.AUTH_FAILED)
        assert "wrong-marker-key-9999" not in (store.view("ar").status.last_error or "") + caplog.text


async def test_unreachable_is_failed(arr):
    url = arr.url
    await arr.stop()
    cfg = {"id": "ar", "type": "servarr", "url": url, "api_key_env": "ARR_TEST_KEY2"}
    async with scheduled(Clock(), cfg, {"ARR_TEST_KEY2": KEY}) as store:
        await wait_state(store, "ar", SourceState.FAILED)
        assert store.view("ar").status.last_error and not store.view("ar").items


async def test_malformed_answer_raises_nothing_invented(arr):
    for raw in ("<html>oops</html>", '{"a": 1}', '[{"source": "X"}]', "[1]"):
        arr.raw = raw
        with pytest.raises(ValueError):
            await poll(arr)


async def test_unknown_health_type_is_a_warning(arr):
    arr.set_health("NewCheck", "Critical", "something new")
    assert [(i.key, i.severity) for i in (await poll(arr)).items] == [("health/NewCheck", Severity.WARN)]


def test_widget_healthy_says_so():
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    grid = render(ServarrPlugin.widgets["health"]({}), view_of(Snapshot(items=(), facts={"version": "4.0"})), 40, 8,
                  LINUX)
    assert "all checks pass" in str(grid)


async def test_secret_never_leaks(arr, caplog):
    caplog.set_level(logging.DEBUG)
    arr.set_health("DownloadClientCheck", "error", "No download client is available")
    snap = await poll(arr)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert KEY not in blob


async def test_test_method(arr):
    arr.set_health("DownloadClientCheck", "error", "x")
    h = Harness(ServarrPlugin(), {"url": arr.url}, {"api_key": KEY})
    try:
        assert await h.plugin.test(h.ctx) == "connected; version 4.0.1.929, 1 issues"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(arr):
    arr.set_health("UpdateCheck", "notice", "Update available")
    arr.set_health("IndexerStatusCheck", "warning", "Indexers unavailable due to failures: Indexer A")
    arr.set_health("DownloadClientCheck", "error", "No download client is available")
    check_golden("servarr_health", ServarrPlugin.widgets["health"]({}), view_of(await poll(arr)))


def test_widget_survives_tiny_and_empty_views():
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    for w, h in ((40, 8), (1, 1), (0, 0)):
        render(ServarrPlugin.widgets["health"]({}), view_of(Snapshot(items=(), facts={})), w, h, LINUX)
