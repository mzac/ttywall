"""discord plugin (chat feed, issue #136) against the fake Discord API (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.discord import ALICE, BOB, TOKEN, FakeDiscord, message
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins._chat import ChannelsWidget, FeedWidget
from ttywall.plugins.base import validate_options
from ttywall.plugins.discord import DiscordPlugin, discord_text

NOW = 1_800_000_000.0
OPS = "200000000000000001"


async def run(fake, token=TOKEN, now=NOW, **config):
    p = DiscordPlugin()
    p.now = lambda: now
    h = Harness(p, {"url": fake.url + "/api/v10", "channels": [OPS], **config}, {"token": token})
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def messages(snap):
    return sorted((i for i in snap.items if i.labels["kind"] == "message"), key=lambda i: i.labels["ts"])


@pytest.fixture
async def dc():
    f = FakeDiscord()
    f.messages[OPS] = [
        message("1", ALICE, "hello", NOW - 900),
        message("2", BOB, "@everyone maintenance at noon", NOW - 300),
        message("3", BOB, "", NOW - 250, type_=7),  # a join
        message("4", ALICE, f"ask <@{BOB['id']}> in <#200000000000000009> <:ok:300000000000000001>", NOW - 200,
                mentions=[BOB]),
        message("5", BOB, "", NOW - 100, embeds=[{"title": "Alert", "description": "disk full on node1"}]),
    ]
    await f.start()
    yield f
    await f.stop()


def test_schema():
    jsonschema.Draft202012Validator.check_schema(DiscordPlugin.config_schema)
    assert set(DiscordPlugin.secrets) == {"token"}
    validate_options(DiscordPlugin, {"id": "d", "type": "discord", "channels": [OPS]})
    with pytest.raises((jsonschema.ValidationError, ValueError)):
        validate_options(DiscordPlugin, {"id": "d", "type": "discord", "channels": ["general"]})


def test_markup():
    users = {"1": "Alice Example"}
    assert discord_text("<@!1> <@&2> <t:1700000000:R>", users) == "@Alice Example @role [time]"
    assert discord_text("<@1> <@9>", users, "initials") == "@A.E. @someone"
    assert discord_text("<@1>", users, "hidden") == "@someone"


async def test_discord_healthy(dc):
    snap = await run(dc, mentions=["@everyone"])
    msgs = messages(snap)
    assert [i.detail for i in msgs] == ["hello", "@everyone maintenance at noon",
                                        "ask @bob.sample in #channel :ok:", "Alert disk full on node1"]
    assert [i.labels["author"] for i in msgs] == ["Alice Example", "bob.sample", "Alice Example", "bob.sample"]
    assert msgs[1].severity is Severity.INFO and msgs[0].severity is Severity.OK
    assert snap.facts["ops_messages"] == 4
    assert dc.violations == [] and {m for m, _ in dc.requests} == {"GET"}
    snap = await run(dc, names="initials", mentions=[BOB["id"]])
    assert messages(snap)[2].detail == "ask @B.S. in #channel :ok:" and messages(snap)[2].labels["mention"] == "1"


async def test_discord_refused_and_errors(dc):
    for cid, why in (("200000000000000002", "never read"), ("200000000000000003", "not a text channel"),
                     ("999", "404")):
        with pytest.raises(ValueError, match=why):
            await run(dc, channels=[f"{cid} | title=t"])
    assert not any("/messages" in p for _, p in dc.requests)
    with pytest.raises(AuthError) as e:
        await run(dc, token="WRONG-TOKEN-9")
    assert "WRONG-TOKEN" not in str(e.value)
    dc.status = 429
    with pytest.raises(ConnectionError, match="rate limited"):
        await run(dc)
    dc.status = 200
    for raw in ("<html>", "[]", '{"type": "x"}'):
        dc.raw = raw
        with pytest.raises(ValueError):
            await run(dc)


async def test_discord_allow_list(dc):
    p = DiscordPlugin()
    h = Harness(p, {"url": dc.url + "/api/v10", "channels": [OPS]}, {"token": TOKEN})
    try:
        for path in ("/users/@me", f"/channels/{OPS}/typing", f"/channels/{OPS}/messages/1/ack"):
            with pytest.raises(RuntimeError):
                await p._get(h.ctx, path)
    finally:
        await h.sessions.close()
    assert dc.requests == []


async def test_discord_leak_check_problem_clears_and_unreachable(dc, caplog):
    caplog.set_level(logging.DEBUG)
    assert (await run(dc, mentions=["@everyone"])).facts["mentions"] == 1
    assert (await run(dc, mentions=["@everyone"], now=NOW + 7200)).facts["mentions"] == 0
    snap = await run(dc, show="counts", mentions=["@everyone"])
    assert "maintenance" not in repr(snap) and "Alice" not in repr(snap) and snap.facts["mentions"] == 1
    assert TOKEN not in caplog.text and "maintenance" not in caplog.text
    await dc.stop()
    with pytest.raises(Exception):
        await run(dc)


async def test_golden_frames(dc):
    snap = await run(dc, mentions=["@everyone"])
    v = view_of(snap, now=NOW)
    check_golden("discord_feed", FeedWidget({}), v)
    check_golden("discord_channels", ChannelsWidget({}), v)
