"""jellyfin plugin against its fake server (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.media import FakeJellyfin
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.jellyfin import JellyfinPlugin
from ttywall.render.term import LINUX

JF_KEY = "synthetic-jf-key-0001"
CASES = [
    pytest.param((JellyfinPlugin, FakeJellyfin, "api_key", JF_KEY, "10.9.0"), id="jellyfin"),
]


def fill(srv) -> None:
    srv.play("s1", "user-a", "Living room TV", "Episode One", series="Show A", transcode=True)
    srv.play("s2", "user-b", "Phone", "Movie B", paused=True)


@pytest.fixture(params=CASES)
async def case(request):
    cls, fake, secret, key, version = request.param
    srv = fake()
    await srv.start()
    yield cls, srv, secret, key, version
    await srv.stop()


async def poll(case, key=None, **config):
    cls, srv, secret, good, _ = case
    h = Harness(cls(), {"url": srv.url, **config}, {secret: key or good})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_strict():
    for cls, t in ((JellyfinPlugin, "jellyfin"),):
        jsonschema.Draft202012Validator.check_schema(cls.config_schema)
        validate_options(cls, {"id": "a", "type": t, "url": "https://x.example.com", "show_users": False,
                               "transcode_warn": 2})
        for bad in ({"id": "a", "type": t}, {"id": "a", "type": t, "url": "https://x", "transcode_warn": 0},
                    {"id": "a", "type": t, "url": "https://x", "token": "clear"}):
            with pytest.raises(jsonschema.ValidationError):
                validate_options(cls, bad)


async def test_idle(case):
    snap = await poll(case)
    assert snap.items == () and snap.facts["streams"] == 0 and snap.facts["strip"] == "idle"
    assert snap.facts["version"] == case[4]
    assert case[1].violations == [] and all(m == "GET" for m, _ in case[1].requests)


async def test_sessions_and_transcode_warning_appear_and_clear(case):
    srv = case[1]
    fill(srv)
    snap = await poll(case)
    by = {i.key: i for i in snap.items}
    assert set(by) == {"session/s1", "session/s2"}  # the idle Jellyfin client is not a session
    assert by["session/s1"].detail == "user-a - Show A: Episode One"
    assert by["session/s1"].labels["transcode"] == "yes" and by["session/s2"].labels["state"] == "paused"
    assert all(i.severity is Severity.OK for i in snap.items)
    assert (snap.facts["streams"], snap.facts["playing"], snap.facts["transcodes"], snap.facts["users"]) == (2, 1, 1, 2)
    warned = {i.key: i for i in (await poll(case, transcode_warn=1)).items}
    assert warned["load/transcodes"].severity is Severity.WARN
    assert "load/transcodes" not in {i.key for i in (await poll(case, transcode_warn=2)).items}
    srv.sessions = []
    assert (await poll(case, transcode_warn=1)).items == ()


async def test_privacy_options(case):
    fill(case[1])
    snap = await poll(case, show_users=False, show_titles=False)
    assert [i.detail for i in snap.items] == ["", ""]
    snap = await poll(case, show_users=False)
    assert "user-a" not in snap.items[0].detail and "Episode One" in snap.items[0].detail
    # a device name can carry a person's name: with user names hidden only the app is shown
    assert [i.title for i in snap.items] == ["Jellyfin Web", "Jellyfin Web"]
    assert [i.title for i in (await poll(case)).items] == ["Living room TV", "Phone"]


async def test_wrong_credentials(case, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(case, key="wrong-marker-key-9999")
    assert "wrong-marker-key-9999" not in str(e.value) + caplog.text


async def test_auth_failed_through_scheduler(case):
    cls, srv, secret, _, _ = case
    cfg = {"id": "ms", "type": cls.name, "url": srv.url, f"{secret}_env": "MEDIA_TEST_KEY"}
    async with scheduled(Clock(), cfg, {"MEDIA_TEST_KEY": "wrong-marker-key-9999"}) as store:
        await wait_state(store, "ms", SourceState.AUTH_FAILED)


async def test_unreachable_is_failed(case):
    cls, srv, secret, key, _ = case
    url = srv.url
    await srv.stop()
    cfg = {"id": "ms", "type": cls.name, "url": url, f"{secret}_env": "MEDIA_TEST_KEY2"}
    async with scheduled(Clock(), cfg, {"MEDIA_TEST_KEY2": key}) as store:
        await wait_state(store, "ms", SourceState.FAILED)
        assert not store.view("ms").items


async def test_malformed_answer_invents_nothing(case):
    for raw in ("<html>oops</html>", '{"a": 1}', "[1]",
                '[{"NowPlayingItem": {"Name": "x"}}]', '{"MediaContainer": {"Metadata": [{"title": "x"}]}}'):
        case[1].raw = raw
        with pytest.raises(ValueError):
            await poll(case)


async def test_secret_never_leaks(case, caplog):
    caplog.set_level(logging.DEBUG)
    fill(case[1])
    snap = await poll(case)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert case[3] not in blob


async def test_test_method(case):
    cls, srv, secret, key, version = case
    fill(srv)
    h = Harness(cls(), {"url": srv.url}, {secret: key})
    try:
        assert await h.plugin.test(h.ctx) == f"connected; version {version}, 2 streams"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(case):
    fill(case[1])
    check_golden(f"{case[0].name}_sessions", case[0].widgets["sessions"]({}), view_of(await poll(case)))


async def test_widget_idle_and_tiny(case):
    from ttywall.core.state import Snapshot
    w = case[0].widgets["sessions"]({})
    assert "nothing is playing" in str(render(w, view_of(await poll(case)), 40, 8, LINUX))
    for dims in ((40, 8), (1, 1), (0, 0)):
        render(w, view_of(Snapshot(items=(), facts={})), *dims, LINUX)


async def test_widget_overflow_and_options(case):
    for n in range(10):
        case[1].play(f"x{n}", f"user-{n}", f"dev-{n}", f"Title {n}")
    w = case[0].widgets["sessions"]({})
    frame = str(render(w, view_of(await poll(case)), 40, 8, LINUX))
    assert "+3 more" in frame and "dev-6" in frame and "dev-7" not in frame
    validate_widget = case[0].widgets["sessions"].options_schema
    jsonschema.validate({"max": 3}, validate_widget)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"max": 0, "x": 1}, validate_widget)
