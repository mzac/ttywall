"""matrix plugin (chat feed, issue #136) against the fake Matrix API (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.matrix import DM, OPS, TOKEN, FakeMatrix, event
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins._chat import ChannelsWidget, FeedWidget
from ttywall.plugins.base import validate_options
from ttywall.plugins.matrix import MatrixPlugin

NOW = 1_800_000_000.0


def ms(ago: int) -> int:
    return int((NOW - ago) * 1000)


async def run(fake, token=TOKEN, now=NOW, **config):
    p = MatrixPlugin()
    p.now = lambda: now
    h = Harness(p, {"url": fake.url, "channels": [OPS], **config}, {"token": token})
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def messages(snap):
    return sorted((i for i in snap.items if i.labels["kind"] == "message"), key=lambda i: i.labels["ts"])


@pytest.fixture
async def mx():
    f = FakeMatrix()
    f.events[OPS] = [
        event("$1", "@alice:example.com", "hello", ms(900)),
        event("$2", "@bob:example.com", "@room maintenance at noon", ms(300)),
        {"type": "m.room.message", "event_id": "$gone", "sender": "@bob:example.com",
         "origin_server_ts": ms(250), "content": {}},  # redacted
        event("$3", "@carol:example.com", "> <@alice:example.com> hello\n\nhi @alice:example.com", ms(200),
              **{"m.relates_to": {"m.in_reply_to": {"event_id": "$1"}}}),
        event("$4", "@alice:example.com", "secret.pdf", ms(100), "m.file"),
    ]
    await f.start()
    yield f
    await f.stop()


def test_schema():
    jsonschema.Draft202012Validator.check_schema(MatrixPlugin.config_schema)
    assert set(MatrixPlugin.secrets) == {"token"}
    base = {"id": "m", "type": "matrix", "url": "https://matrix.example.com"}
    validate_options(MatrixPlugin, {**base, "channels": [OPS, "!abcDEF_-123 | title=v12 show=counts"]})
    for bad in ("#alias:example.com", "!a/../b:example.com"):
        with pytest.raises((jsonschema.ValidationError, ValueError)):
            validate_options(MatrixPlugin, {**base, "channels": [bad]})


async def test_matrix_healthy(mx):
    snap = await run(mx, mentions=["@room"])
    msgs = messages(snap)
    assert [i.detail for i in msgs] == ["hello", "@room maintenance at noon", "hi @alice:example.com", "[file]"]
    assert [i.labels["author"] for i in msgs] == ["Alice Example", "Bob Sample", "carol", "Alice Example"]
    assert msgs[1].severity is Severity.INFO and msgs[0].severity is Severity.OK
    assert msgs[1].title == "#Operations Bob Sample" and snap.facts["operations_messages"] == 4
    assert mx.violations == [] and {m for m, _ in mx.requests} == {"GET"}
    assert not any(w in p for _, p in mx.requests for w in ("/sync", "/join", "receipt", "typing"))
    snap = await run(mx, names="initials", mentions=["@alice:example.com"])
    assert messages(snap)[2].detail == "hi @someone" and messages(snap)[2].labels["mention"] == "1"
    assert {i.labels["author"] for i in messages(snap)} == {"A.E.", "B.S.", "C."}


async def test_matrix_edit_replaces_only_by_its_sender(mx):
    for eid, sender, ago in (("$e1", "@alice:example.com", 50), ("$e2", "@bob:example.com", 40)):
        mx.events[OPS].append(event(eid, sender, "* x", ms(ago), **{
            "m.new_content": {"msgtype": "m.text", "body": f"edited by {sender[1:4]}"},
            "m.relates_to": {"rel_type": "m.replace", "event_id": "$1"}}))
    snap = await run(mx)
    assert [i.detail for i in messages(snap)][0] == "edited by ali" and len(messages(snap)) == 4


async def test_matrix_refused_rooms_and_errors(mx):
    for room, why in ((DM, "never read"), ("!unnamed:example.com", "name or alias"),
                      ("!secret:example.com", "encrypted"), ("!nosuch:example.com", "403")):
        with pytest.raises(ValueError, match=why):
            await run(mx, channels=[f"{room} | title=t"])
        assert not any("/messages" in p for _, p in mx.requests)
    snap = await run(mx, channels=["!alias:example.com"])
    assert snap.facts["lab_example_com_messages"] == 0 and snap.items[0].title == "#lab:example.com"
    with pytest.raises(AuthError) as e:
        await run(mx, token="WRONG-TOKEN-9")
    assert "WRONG-TOKEN" not in str(e.value)
    for raw in ("<html>", "[]", '{"chunk": 1, "user_id": "@wall:example.com", "name": "x"}'):
        mx.raw = raw
        with pytest.raises(ValueError):
            await run(mx)


async def test_matrix_old_messages_need_no_name_lookup_and_ids_are_hidden(mx):
    mx.events[OPS].append(event("$old", "@dave:example.com", "old", ms(7 * 3600)))
    mx.events[OPS].append(event("$long", "@bob:example.com", "@" * 60000, ms(10)))
    snap = await run(mx)
    assert "old" not in [i.detail for i in messages(snap)] and len(messages(snap)) == 5
    assert not any("dave" in p for _, p in mx.requests)
    snap = await run(mx, names="hidden")
    assert [i.detail for i in messages(snap)][:4] == ["hello", "@room maintenance at noon", "hi @someone", "[file]"]
    assert {i.labels["author"] for i in messages(snap)} == {""}


async def test_matrix_allow_list(mx):
    p = MatrixPlugin()
    h = Harness(p, {"url": mx.url, "channels": [OPS]}, {"token": TOKEN})
    try:
        for path in ("/join/x", "/rooms/x/send/m.room.message", "/rooms/x/receipt/m.read/y", "/presence/x/status",
                     "/rooms/x/messages/../join"):
            with pytest.raises(RuntimeError):
                await p._get(h.ctx, path)
    finally:
        await h.sessions.close()
    assert mx.requests == []


async def test_matrix_leak_check_problem_clears_and_unreachable(mx, caplog):
    caplog.set_level(logging.DEBUG)
    assert (await run(mx, mentions=["@room"])).facts["mentions"] == 1
    assert (await run(mx, mentions=["@room"], now=NOW + 7200)).facts["mentions"] == 0
    snap = await run(mx, show="counts", mentions=["@room"])
    assert "maintenance" not in repr(snap) and "Alice" not in repr(snap) and snap.facts["mentions"] == 1
    assert not any("profile" in p for _, p in mx.requests[-4:])
    assert TOKEN not in caplog.text and "maintenance" not in caplog.text
    await mx.stop()
    with pytest.raises(Exception):
        await run(mx)


async def test_golden_frames(mx):
    snap = await run(mx, mentions=["@room"])
    v = view_of(snap, now=NOW)
    check_golden("matrix_feed", FeedWidget({}), v)
    check_golden("matrix_channels", ChannelsWidget({}), v)
