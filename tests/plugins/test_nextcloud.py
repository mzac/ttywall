"""nextcloud plugin against the fake serverinfo API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.nextcloud import FakeNextcloud
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.nextcloud import NextcloudPlugin

TOKEN = "synthetic-nc-token-0001"
GB = 1024 ** 3


@pytest.fixture
async def nc():
    f = FakeNextcloud()
    await f.start()
    yield f
    await f.stop()


TOKEN_ONLY = {"token": TOKEN}


async def poll(nc, secrets=None, **config):
    h = Harness(NextcloudPlugin(), {"url": nc.url, **config}, TOKEN_ONLY if secrets is None else secrets)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(NextcloudPlugin.config_schema)
    validate_options(NextcloudPlugin, {"id": "n", "type": "nextcloud", "url": "https://cloud.example.com",
                                       "token_env": "NC", "free_warn_gb": 20, "interval": 300})
    for bad in ({"id": "n", "type": "nextcloud"}, {"id": "n", "type": "nextcloud", "url": "http://x", "token": "clear"},
                {"id": "n", "type": "nextcloud", "url": "http://x", "free_warn_gb": -1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(NextcloudPlugin, bad)
    assert set(NextcloudPlugin.secrets) == {"token", "app_password"}


async def test_healthy(nc):
    snap = await poll(nc)
    k = by_key(snap)
    assert set(k) == {"storage/free"} and k["storage/free"].severity is Severity.OK
    f = snap.facts
    assert f["version"] == "30.0.4.1" and f["users"] == 12 and f["active_24h"] == 9 and f["free_gb"] == 500
    assert f["load"] == [0.4, 0.3, 0.2] and f["database"] == "mysql" and f["mem_total"] == 8 * 1024 ** 3


async def test_free_space_thresholds_appear_and_clear(nc):
    nc.data["nextcloud"]["system"]["freespace"] = 8 * GB
    assert by_key(await poll(nc))["storage/free"].severity is Severity.WARN
    nc.data["nextcloud"]["system"]["freespace"] = 1 * GB
    assert by_key(await poll(nc))["storage/free"].severity is Severity.CRIT
    nc.data["nextcloud"]["system"]["freespace"] = 8 * GB
    assert by_key(await poll(nc, free_warn_gb=5))["storage/free"].severity is Severity.OK
    assert by_key(await poll(nc, free_warn_gb=0, free_crit_gb=0))["storage/free"].severity is Severity.OK
    nc.data["nextcloud"]["system"]["freespace"] = 500 * GB
    assert by_key(await poll(nc))["storage/free"].severity is Severity.OK


async def test_updates_are_info_and_can_be_off(nc):
    s = nc.data["nextcloud"]["system"]
    s["apps"]["num_updates_available"] = 3
    s["update"] = {"lastupdatedat": 1700000000, "available": True, "available_version": "30.0.5"}
    k = by_key(await poll(nc))
    assert k["update/apps"].severity is Severity.INFO and "3 app updates" in k["update/apps"].detail
    assert k["update/core"].severity is Severity.INFO and "30.0.5" in k["update/core"].detail
    assert not {"update/core", "update/apps"} & set(by_key(await poll(nc, updates=False)))
    s["apps"]["num_updates_available"] = 0
    s["update"] = {"available": False}
    assert set(by_key(await poll(nc))) == {"storage/free"}


async def test_missing_parts_are_tolerated(nc):
    nc.data = {"nextcloud": {"system": {}}}
    snap = await poll(nc)
    assert not snap.items and snap.facts["free_gb"] is None and snap.facts["users"] == 0


async def test_untrusted_text_is_cleaned(nc):
    nc.data["nextcloud"]["system"]["version"] = "30\x1b[31m" + "x" * 200
    assert len((await poll(nc)).facts["version"]) <= 20
    assert (await poll(nc)).facts["version"].isprintable()


async def test_basic_auth_with_app_password():
    f = FakeNextcloud(basic=("admin1", "app-pass-marker-77"))
    await f.start()
    try:
        snap = await poll(f, {"app_password": "app-pass-marker-77"}, username="admin1")
        assert snap.facts["users"] == 12
        with pytest.raises(AuthError):
            await poll(f, {"app_password": "wrong"}, username="admin1")
    finally:
        await f.stop()


async def test_no_credentials_is_auth_error(nc):
    with pytest.raises(AuthError):
        await poll(nc, {})
    with pytest.raises(AuthError):
        await poll(nc, {"app_password": "x"})  # no username


async def test_wrong_token_is_auth_error_without_the_secret(nc, caplog):
    nc.token = TOKEN
    with pytest.raises(AuthError) as e:
        await poll(nc, {"token": "wrong-marker-token-9999"})
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text


async def test_ocs_status_997_is_auth_error(nc):
    nc.raw = json.dumps({"ocs": {"meta": {"status": "failure", "statuscode": 997}, "data": []}})
    with pytest.raises(AuthError):
        await poll(nc)


async def test_scheduler_shows_auth_failed(nc):
    nc.token = TOKEN
    cfg = {"id": "nc", "type": "nextcloud", "url": nc.url, "token_env": "NC_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"NC_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "nc", SourceState.AUTH_FAILED)


async def test_unreachable_is_failed(nc):
    url = nc.url
    await nc.stop()
    cfg = {"id": "nc", "type": "nextcloud", "url": url, "token_env": "NC_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"NC_TEST_TOKEN": TOKEN}) as store:
        await wait_state(store, "nc", SourceState.FAILED)
        assert not store.view("nc").items


async def test_malformed_answers_raise_nothing_invented(nc):
    for raw in ("<html>oops</html>", "{}", "[1]", '"x"', "null", '{"ocs": {"data": []}}', '{"ocs": {"data": {"nextcloud": 1}}}'):
        nc.raw = raw
        with pytest.raises(ValueError):
            await poll(nc)
    nc.raw = None
    nc.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(nc)


async def test_only_reads_and_secret_never_leaks(nc, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-nc-4242"
    nc.token = marker
    snap = await poll(nc, {"token": marker})
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert nc.violations == [] and {m for m, _ in nc.requests} == {"GET"}
    assert all(p.startswith("/ocs/v2.php/apps/serverinfo/api/v1/info") for _, p in nc.requests)


async def test_test_method(nc):
    h = Harness(NextcloudPlugin(), {"url": nc.url}, {"token": TOKEN})
    try:
        assert await h.plugin.test(h.ctx) == "connected; Nextcloud 30.0.4.1"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(nc):
    s = nc.data["nextcloud"]["system"]
    s["freespace"] = 6 * GB
    s["apps"]["num_updates_available"] = 2
    s["update"] = {"lastupdatedat": 1700000000, "available": True, "available_version": "30.0.5"}
    view = view_of(await poll(nc))
    for name in ("summary", "system", "problems"):
        check_golden(f"nextcloud_{name}", NextcloudPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(nc):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(nc)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in NextcloudPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
