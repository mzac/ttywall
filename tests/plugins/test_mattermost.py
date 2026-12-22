"""mattermost plugin (chat feed, issue #136) against the fake Mattermost API (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.mattermost import TOKEN as MM_TOKEN, FakeMattermost, post
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins._chat import ChannelsWidget, FeedWidget
from ttywall.plugins.base import validate_options
from ttywall.plugins.mattermost import MattermostPlugin

NOW = 1_800_000_000.0


def mm_plugin() -> MattermostPlugin:
    p = MattermostPlugin()
    p.now = lambda: NOW
    return p


async def run(p, fake, secrets, **config):
    h = Harness(p, config, secrets)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


@pytest.fixture
async def mm():
    f = FakeMattermost()
    ms = lambda ago: int((NOW - ago) * 1000)
    f.posts["town"] = [post("p1", "u1", "hello", ms(900)), post("p2", "u2", "@all maintenance at noon", ms(300)),
                       post("p3", "u1", "joined", ms(200), "system_join_channel")]
    await f.start()
    yield f
    await f.stop()


def test_schema():
    jsonschema.Draft202012Validator.check_schema(MattermostPlugin.config_schema)
    assert set(MattermostPlugin.secrets) == {"token"}
    validate_options(MattermostPlugin, {"id": "m", "type": "mattermost", "url": "https://chat.example.com",
                                        "channels": ["abc123"]})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(MattermostPlugin, {"id": "m", "type": "mattermost", "channels": ["abc123"]})


async def test_mattermost(mm):
    p = mm_plugin()
    snap = await run(p, mm, {"token": MM_TOKEN}, url=mm.url, channels=["town"], mentions=["@all"])
    msgs = sorted((i for i in snap.items if i.labels["kind"] == "message"), key=lambda i: i.labels["ts"])
    assert [i.detail for i in msgs] == ["hello", "@all maintenance at noon"]  # the system post is skipped
    assert [i.labels["author"] for i in msgs] == ["alice", "bob.sample"]
    assert msgs[1].severity is Severity.INFO and msgs[0].severity is Severity.OK
    assert msgs[1].title == "#Town Square bob.sample" and snap.facts["town_square_messages"] == 2
    snap = await run(mm_plugin(), mm, {"token": MM_TOKEN}, url=mm.url, channels=["town"], names="initials")
    assert {i.labels["author"] for i in snap.items if i.labels["kind"] == "message"} == {"A.", "B.S."}
    with pytest.raises(ValueError, match="never read"):
        await run(mm_plugin(), mm, {"token": MM_TOKEN}, url=mm.url, channels=["dm1"])
    with pytest.raises(AuthError) as e:
        await run(mm_plugin(), mm, {"token": "WRONG-TOKEN-9"}, url=mm.url, channels=["town"])
    assert "WRONG-TOKEN" not in str(e.value)
    for raw in ("<html>", "[]", '{"order": 1, "posts": {}}', '{"order": ["x"], "posts": {}}'):
        mm.raw = raw
        with pytest.raises(ValueError):
            await run(mm_plugin(), mm, {"token": MM_TOKEN}, url=mm.url, channels=["town | title=t"])
    mm.raw = None
    h = Harness(p, {"url": mm.url, "channels": ["town"]}, {"token": MM_TOKEN})
    try:
        with pytest.raises(RuntimeError):
            await p._get(h.ctx, "/api/v4/posts")
        with pytest.raises(RuntimeError):
            await p._get(h.ctx, "/api/v4/users/me/../../x")
    finally:
        await h.sessions.close()
    assert mm.violations == [] and {m for m, _ in mm.requests} == {"GET"}




async def test_mattermost_leak_check_problem_appears_and_clears_and_unreachable(mm, caplog):
    caplog.set_level(logging.DEBUG)
    s = {"token": MM_TOKEN}
    snap = await run(mm_plugin(), mm, s, url=mm.url, channels=["town"], mentions=["@all"])
    assert snap.facts["mentions"] == 1
    p = mm_plugin()
    p.now = lambda: NOW + 7200  # the match ages out: the problem clears
    snap = await run(p, mm, s, url=mm.url, channels=["town"], mentions=["@all"], max_age="1d")
    assert snap.facts["mentions"] == 0 and snap.facts["messages"] == 2
    snap = await run(mm_plugin(), mm, s, url=mm.url, channels=["town | show=counts"], mentions=["@all"])
    assert "maintenance" not in repr(snap) and "alice" not in repr(snap)
    assert MM_TOKEN not in caplog.text and "maintenance" not in caplog.text
    await mm.stop()
    with pytest.raises(Exception):
        await run(mm_plugin(), mm, s, url=mm.url, channels=["town"])
    await mm.start()


async def test_golden_frames(mm):
    snap = await run(mm_plugin(), mm, {"token": MM_TOKEN}, url=mm.url, channels=["town"], mentions=["@all"])
    v = view_of(snap, now=NOW)
    check_golden("mattermost_feed", FeedWidget({}), v)
    check_golden("mattermost_channels", ChannelsWidget({}), v)


async def test_mattermost_attachments_kept_and_forbidden_channel_fails(mm):
    ms = int((NOW - 60) * 1000)
    a = post("p9", "u2", "", ms, "slack_attachment")
    a["props"] = {"attachments": [{"title": "Alert", "text": "disk full on node1"}]}
    mm.posts["town"].append(a)
    snap = await run(mm_plugin(), mm, {"token": MM_TOKEN}, url=mm.url, channels=["town"])
    assert "Alert disk full on node1" in [i.detail for i in snap.items if i.labels["kind"] == "message"]
    with pytest.raises(ValueError, match="404"):  # an unknown channel is a setup error, not an outage
        await run(mm_plugin(), mm, {"token": MM_TOKEN}, url=mm.url, channels=["nosuch"])
