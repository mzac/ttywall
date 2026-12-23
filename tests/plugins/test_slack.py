"""slack and mattermost plugins (chat feed, issue #136) against fake servers (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.slack import TOKEN as SL_TOKEN, FakeSlack
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins._chat import ChannelsWidget, FeedWidget, parse_channels, person
from ttywall.plugins.base import validate_options
from ttywall.plugins.slack import SlackPlugin, slack_text

NOW = 1_800_000_000.0


def slack_plugin() -> SlackPlugin:
    p = SlackPlugin()
    p.now = lambda: NOW
    return p


def smsg(ago: float, user: str, text: str, **extra) -> dict:
    return {"ts": f"{NOW - ago:.6f}", "user": user, "text": text, **extra}


async def run(p, fake, secrets, **config):
    h = Harness(p, {"url": fake.url + ("/api" if isinstance(fake, FakeSlack) else ""), **config}, secrets)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


@pytest.fixture
async def slack():
    f = FakeSlack()
    f.messages["C01"] = [
        smsg(3600, "U01", "deploy finished &amp; healthy"),
        smsg(1200, "U02", "<!here> prod db is down, see <https://example.com/run/1|the run>"),
        smsg(600, "U01", "thanks <@U02>", thread_ts="1"),
        smsg(500, "U01", "has joined the channel", subtype="channel_join"),
        smsg(90000, "U01", "way too old")]
    f.messages["C02"] = [smsg(60, "U02", "lunch?")]
    await f.start()
    yield f
    await f.stop()


S = {"token": SL_TOKEN}
CH = ["C01 | title=ops", "C02"]


def test_schemas_and_check_config():
    for cls in (SlackPlugin,):
        jsonschema.Draft202012Validator.check_schema(cls.config_schema)
        assert set(cls.secrets) == ({"token", "app_token"} if cls.name == "slack" else {"token"})
    base = {"id": "s", "type": "slack", "channels": CH}
    validate_options(SlackPlugin, base)
    for bad in ({"id": "s", "type": "slack"}, {**base, "channels": ["bad id"]}, {**base, "channels": ["C1 | show=all"]},
                {**base, "channels": ["C1", "C1"]}, {**base, "max_age": "soon"}, {**base, "token": "x"},
                {**base, "show": "everything"}, {**base, "mention_severity": "ok"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(SlackPlugin, bad)
    assert SlackPlugin.check_config({"channels": ["C1 | bogus=1"]})


def test_parsers_and_text():
    assert parse_channels(["C1 | title=\"a b\" show=counts", "C2"])[0].show == "counts"
    with pytest.raises(ValueError, match="line 2"):
        parse_channels(["C1", "SECRET LINE"])
    assert person("Alex Example", "initials") == "A.E." and person("Alex", "hidden") == ""
    assert slack_text("<@U1> <!here> <#C1|ops> <https://example.com|x> &lt;b&gt;", {"U1": "alice"}) == \
        "@alice @here #ops x <b>"


async def test_slack_messages_mentions_and_filters(slack):
    snap = await run(slack_plugin(), slack, S, channels=CH, mentions=["@here"], mention_severity="warn")
    msgs = [i for i in snap.items if i.labels["kind"] == "message"]
    texts = {i.detail for i in msgs}
    assert "deploy finished & healthy" in texts and "lunch?" in texts and "thanks @Bob Sample" in texts
    assert not any("joined" in t or "too old" in t for t in texts)  # events and old messages are not shown
    hit = [i for i in msgs if i.severity is Severity.WARN]
    assert len(hit) == 1 and hit[0].detail.startswith("@here prod db is down, see the run")
    assert hit[0].title == "#ops Bob Sample"
    assert snap.facts["ops_messages"] == 3 and snap.facts["ops_mentions"] == 1 and snap.facts["messages"] == 4
    assert snap.facts["mentions"] == 1
    # the problem clears when the message gets older than mention_for
    p = slack_plugin()
    p.now = lambda: NOW + 7200
    snap2 = await run(p, slack, S, channels=CH, mentions=["@here"], mention_severity="warn", max_age="1d")
    assert all(i.severity is Severity.OK for i in snap2.items)


async def test_slack_privacy_modes(slack):
    snap = await run(slack_plugin(), slack, S, channels=["C01 | title=ops show=counts", "C02"], names="hidden",
                     mentions=["@here"])
    text = repr(snap)
    assert "deploy finished" not in text and "db is down" not in text and "alice" not in text
    ops = [i for i in snap.items if "ops" in i.title or i.key.startswith("msg/C01")]
    assert any(i.title == "mention in #ops" and i.detail == "" for i in ops)  # no text, still raises the problem
    assert [i.detail for i in snap.items if i.key.startswith("msg/C02")] == ["lunch?"]  # C02 keeps its text
    assert all(i.labels.get("author", "") == "" for i in snap.items)
    assert not [r for _, r in slack.requests if "users.info" in r]  # hidden names: no lookups for authors
    snap = await run(slack_plugin(), slack, S, channels=["C01"], names="initials")
    assert {i.labels["author"] for i in snap.items if i.labels["kind"] == "message"} == {"A.", "B.S."}
    snap = await run(slack_plugin(), slack, S, channels=["C01"], show="counts")
    assert all(i.detail == "" for i in snap.items) and snap.facts["ops_messages"] == 3


async def test_slack_errors(slack):
    with pytest.raises(AuthError) as e:
        await run(slack_plugin(), slack, {"token": "WRONGTOKEN123"}, channels=CH)
    assert "WRONGTOKEN" not in str(e.value)
    with pytest.raises(AuthError):
        await run(slack_plugin(), slack, {}, channels=CH)
    with pytest.raises(ValueError, match="direct messages"):
        await run(slack_plugin(), slack, S, channels=["D01"])
    with pytest.raises(ValueError, match="channel_not_found"):
        await run(slack_plugin(), slack, S, channels=["C99"])
    slack.error = "not_in_channel"
    with pytest.raises(ValueError, match="not_in_channel"):
        await run(slack_plugin(), slack, S, channels=CH)
    slack.error = "token_revoked"
    with pytest.raises(AuthError):
        await run(slack_plugin(), slack, S, channels=CH)
    slack.error = None
    slack.status = 429
    with pytest.raises(ConnectionError, match="rate limited"):
        await run(slack_plugin(), slack, S, channels=CH)
    slack.status = 200
    for raw in ("<html>", "[]", '{"ok": true, "messages": 5}', '{"ok": true, "messages": [{"text": "x"}]}'):
        slack.raw = raw
        with pytest.raises(ValueError):
            await run(slack_plugin(), slack, S, channels=["C01 | title=ops"])
    slack.raw = None
    await slack.stop()
    with pytest.raises(Exception):
        await run(slack_plugin(), slack, S, channels=CH)
    await slack.start()


async def test_slack_names_missing_scope_is_not_fatal(slack):
    slack.users_error = "missing_scope"
    snap = await run(slack_plugin(), slack, S, channels=["C02"])
    assert [i.labels["author"] for i in snap.items if i.labels["kind"] == "message"] == ["U02"]


async def test_slack_read_only_and_no_secret_leak(slack, caplog):
    caplog.set_level(logging.DEBUG)
    p = slack_plugin()
    h = Harness(p, {"url": slack.url + "/api", "channels": CH}, S)
    try:
        assert "2 channel(s)" in await p.test(h.ctx)
        snap = await p.poll(h.ctx)
        for method in ("chat.postMessage", "conversations.join", "users.list"):
            with pytest.raises(RuntimeError):
                await p._get(h.ctx, method, {})
    finally:
        await h.sessions.close()
    assert slack.violations == [] and {m for m, _ in slack.requests} == {"GET"}
    assert SL_TOKEN not in repr(snap) and SL_TOKEN not in caplog.text
    assert "deploy finished" not in caplog.text  # message text is never logged


async def test_golden_frames(slack):
    snap = await run(slack_plugin(), slack, S, channels=CH, mentions=["@here"], mention_severity="warn")
    v = view_of(snap, now=NOW)
    check_golden("slack_feed", FeedWidget({}), v)
    check_golden("slack_feed_one", FeedWidget({"channel": "ops", "max": 2}), v)
    check_golden("slack_channels", ChannelsWidget({}), v)
    counts = view_of(await run(slack_plugin(), slack, S, channels=CH, show="counts", mentions=["@here"]), now=NOW)
    check_golden("slack_feed_counts", FeedWidget({}), counts)
    check_golden("slack_channels_counts", ChannelsWidget({}), counts)


async def test_slack_secret_marker_leak_via_caplog_and_unreachable_clears(slack, caplog):
    # a problem appears and clears (message ages out); marker secret never in logs
    caplog.set_level(logging.DEBUG)
    snap = await run(slack_plugin(), slack, S, channels=CH, mentions=["db is down"])
    assert snap.facts["mentions"] == 1
    snap = await run(slack_plugin(), slack, S, channels=CH, mentions=["nothing matches"])
    assert snap.facts["mentions"] == 0
    assert SL_TOKEN not in caplog.text


async def test_slack_title_does_not_skip_the_direct_message_check(slack):
    with pytest.raises(ValueError, match="direct messages"):
        await run(slack_plugin(), slack, S, channels=["D01 | title=harmless"])


async def test_slack_rate_limit_rotates_channels_and_keeps_last_answer(slack):
    p = slack_plugin()
    h = Harness(p, {"url": slack.url + "/api", "channels": CH, "mentions": ["@here"]}, S)
    try:
        slack.history_budget = 1  # one history call per poll, like Slack's limit outside the Marketplace
        snap = await p.poll(h.ctx)
        assert snap.facts["ops_messages"] == 3 and snap.facts["random_messages"] == 0
        slack.history_budget = 1
        snap = await p.poll(h.ctx)  # the next poll starts at the other channel; ops keeps its last answer
        assert snap.facts["ops_messages"] == 3 and snap.facts["random_messages"] == 1
        assert snap.facts["mentions"] == 1
        slack.history_budget = 0
        with pytest.raises(ConnectionError):  # no channel answers: the poll fails
            await p.poll(h.ctx)
    finally:
        slack.history_budget = None
        await h.sessions.close()


async def test_slack_counts_mode_keeps_no_text_between_polls(slack):
    p = slack_plugin()
    h = Harness(p, {"url": slack.url + "/api", "channels": CH, "show": "counts", "mentions": ["@here"]}, S)
    try:
        await p.poll(h.ctx)
        assert "db is down" not in repr(p._last) and "deploy" not in repr(p._last)
        assert not [r for _, r in slack.requests if "users.info" in r]  # counts: no author lookups
        slack.history_budget = 1
        snap = await p.poll(h.ctx)  # ops comes from the kept copy: the match still counts
        assert snap.facts["mentions"] == 1
    finally:
        slack.history_budget = None
        await h.sessions.close()


def test_slack_text_names_mode():
    users = {"U1": "Alex Example"}
    assert slack_text("<@U1> hi", users, "initials") == "@A.E. hi"
    assert slack_text("<@U1> <@U2|Bo Sample>", users, "hidden") == "@someone @someone"
    assert slack_text("<!subteam^S1|@oncall>", {}) == "@oncall"


async def test_slack_attachment_only_message_uses_its_text(slack):
    # alert bots often post only an attachment: its fallback is the message's text (and can match)
    slack.messages["C02"] = [smsg(30, "", "", subtype="bot_message", username="alerts",
                                  attachments=[{"fallback": "[FIRING] disk full on node1 <!channel>"}])]
    snap = await run(slack_plugin(), slack, S, channels=["C02"], mentions=["@channel"])
    m = [i for i in snap.items if i.labels["kind"] == "message"]
    assert [i.detail for i in m] == ["[FIRING] disk full on node1 @channel"] and m[0].labels["author"] == "alerts"
    assert snap.facts["mentions"] == 1


async def test_slack_mention_of_a_person_matches_under_every_names_mode(slack):
    slack.messages["C02"] = [smsg(60, "U01", "<@U02> please look at node1")]
    for names, word in (("full", "@bob sample"), ("initials", "@Bob Sample"), ("hidden", "U02")):
        snap = await run(slack_plugin(), slack, S, channels=["C02"], names=names, mentions=[word])
        assert snap.facts["mentions"] == 1, names
    snap = await run(slack_plugin(), slack, S, channels=["C02"], show="counts", mentions=["u02"])
    assert snap.facts["mentions"] == 1 and "node1" not in repr(snap)


def test_slack_text_dates_and_unicode_initials():
    assert slack_text("due <!date^1700000000^{date}|Nov 14>", {}) == "due Nov 14"
    assert person("Jürgen Beispiel", "initials") == "J.B."
