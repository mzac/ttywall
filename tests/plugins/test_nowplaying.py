"""Source ``nowplaying`` (#824): a fake MPD server and synthetic Home Assistant facts. Read-only; invented songs."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

import pytest
import pytest_asyncio

from tests.plugins.fakes.mpd import FakeMpd
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError
from ttywall.plugins import _mpd
from ttywall.plugins._nowplaying import History
from ttywall.plugins.base import SourceHealth, validate_options
from ttywall.plugins.homeassistant import HomeAssistantPlugin
from ttywall.plugins.nowplaying import NowPlayingPlugin, clean, track
from ttywall.render import nowplayingmodel as M
from ttywall.render.term import LINUX, LINUX_BLOCKS

NOW = datetime(2026, 12, 22, 14, 27, tzinfo=timezone.utc).timestamp()
GOLDEN_SIZES = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))
ALLOWED = {"password", "status", "currentsong", "playlistinfo", "idle"}


@pytest_asyncio.fixture
async def mpd():
    server = FakeMpd()
    await server.start()
    yield server
    await server.stop()


def harness(server, config=None, secrets=None, clock=None, interval=5.0):
    clock = clock or [NOW]
    plugin = NowPlayingPlugin(now=lambda: clock[0])
    return Harness(plugin, {"host": server.host, "port": server.port, **(config or {})}, secrets, interval=interval), clock


def test_only_the_allowed_commands_can_be_built():
    assert _mpd.COMMANDS == ALLOWED
    for command in ("play", "pause", "stop", "next", "previous", "setvol", "add", "clear", "consume", "kill", "noidle",
                    "command_list_begin", "albumart", "readpicture", "status\nplay"):
        with pytest.raises(ValueError):
            _mpd.line(command)
    with pytest.raises(ValueError):
        _mpd.line("password", "a\nplay")
    assert _mpd.line("password", 'a "b" \\c') == b'password "a \\"b\\" \\\\c"\n'


async def test_reads_the_song_and_the_queue_and_sends_nothing_else(mpd):
    mpd.password = "marker-secret-824"
    h, clock = harness(mpd, secrets={"password": mpd.password}, interval=0.3)
    h.start()
    await h.until(lambda: h.snaps)
    f = h.last.facts
    assert (f["state"], f["title"], f["artist"], f["album"], f["year"]) == (
        "playing", "Paper Lanterns Over the Harbour", "The Quiet Ferries", "Low Tide Radio", "2019")
    assert f["duration"] == 246 and f["started"] == round(NOW - 12.5)
    assert [q["title"] for q in f["queue"]] == ["Salt Road", "Half a Sky", "Cartographer's Waltz"]
    assert f["queue"][1]["length"] == 312 and not h.last.items
    # a change is seen through idle, on the same connection
    clock[0] = NOW + 100
    mpd.pos, mpd.elapsed = 1, 0.4
    mpd.change()
    await h.until(lambda: h.last.facts["title"] == "Salt Road")
    assert [x["title"] for x in h.last.facts["history"]] == ["Paper Lanterns Over the Harbour"]
    # nothing happens: the idle connection is left and a new one made
    before = mpd.connections
    await h.until(lambda: mpd.connections > before)
    await h.stop()
    assert {c.split()[0] for c in mpd.commands} == ALLOWED and mpd.violations == []
    assert mpd.password not in json.dumps([s.facts for s in h.snaps], default=dict)


async def test_paused_stopped_random(mpd):
    h, _ = harness(mpd)
    client = await h.plugin._connect(h.ctx)
    mpd.state, mpd.random = "pause", "1"
    f = (await h.plugin.read_mpd(h.ctx, client)).facts
    assert f["state"] == "paused" and f["position"] == 12 and f["started"] is None
    assert [q["title"] for q in f["queue"]] == ["Salt Road"]          # random: only the next one is known
    mpd.state = "stop"
    f = (await h.plugin.read_mpd(h.ctx, client)).facts
    assert (f["state"], f["title"], f["queue"], f["duration"]) == ("stopped", "", [], None)
    await client.close()
    assert "currentsong" not in mpd.commands[-1]
    assert "connected to MPD 0.23.5; stopped" == await h.plugin.test(h.ctx)
    await h.sessions.close()


async def test_wrong_credentials_unreachable_and_malformed_answer(mpd, caplog):
    caplog.set_level(logging.DEBUG)
    mpd.password = "right"
    for secrets in ({"password": "wrong-marker-824"}, {}):
        h, _ = harness(mpd, secrets=secrets)
        with pytest.raises(AuthError) as e:
            await h.plugin.run(h.ctx)
        assert "wrong-marker-824" not in str(e.value) and not h.snaps
        await h.sessions.close()
    assert "wrong-marker-824" not in caplog.text
    mpd.password, mpd.garbage = "", True
    h, _ = harness(mpd)
    with pytest.raises(ConnectionError):
        await h.plugin.run(h.ctx)
    await h.sessions.close()
    mpd.port = 1
    h, _ = harness(mpd)
    with pytest.raises(ConnectionError):
        await h.plugin.run(h.ctx)
    await h.sessions.close()


async def test_queue_that_got_shorter_and_a_silent_server(mpd):
    mpd.short_queue = True
    h, _ = harness(mpd)
    client = await h.plugin._connect(h.ctx)
    f = (await h.plugin.read_mpd(h.ctx, client)).facts
    assert f["title"] == "Paper Lanterns Over the Harbour" and f["queue"] == []
    await client.close()
    await h.sessions.close()
    mpd.silent = True
    with pytest.raises(_mpd.MpdError, match="does not answer"):
        await _mpd.Client(mpd.host, mpd.port, timeout=0.1).connect()


def test_titles_of_a_radio_stream_begin_when_they_changed():
    h = History()
    for n in range(4):                                           # elapsed runs on since the stream was started
        h.update(NOW + n * 200, "playing", f"s{n}", "x", 7200 + n * 200)
    assert [p["at"] for p in h.earlier(10)] == [NOW + 200, NOW, NOW - 7200]


def test_tags_are_untrusted():
    assert clean("A\x1b[2J\nsong\u202e" + "x" * 900, 200).isprintable() and len(clean("x" * 900, 200)) == 200
    assert clean(None) == "" and clean(5) == ""
    assert track({"file": "a/b/07 Night Ferry.flac"})["title"] == "07 Night Ferry"
    t = track({"file": "http://user:pw@stream.example.net/radio", "Name": "Example Radio"})
    assert t["title"] == "Example Radio" and "pw" not in json.dumps(t)
    assert track({"file": "http://user:pw@stream.example.net/radio"})["title"] == "Unknown title"
    assert track({"Title": "x", "duration": "nan", "Date": "someday"}) == {
        "title": "x", "artist": "", "album": "", "year": "", "length": None}
    assert len(_mpd.songs([("file", "a"), ("Artist", "one"), ("Artist", "two"), ("file", "b")])) == 2


def test_history_pauses_repeats_gaps_and_limits():
    h = History()
    h.update(NOW, "playing", "A", "x", 30, 200)
    assert h.spans[0]["a"] == NOW - 30 and h.earlier(10) == []
    h.update(NOW + 10, "paused", "A", "x", 40, 200)
    h.update(NOW + 70, "playing", "A", "x", 40, 200)
    assert [(s["paused"], s["b"]) for s in h.spans] == [(False, NOW + 10), (True, NOW + 70), (False, None)]
    assert h.earlier(10) == []
    h.update(NOW + 100, "playing", "B", "y", 2, 100)
    assert [p["title"] for p in h.earlier(10)] == ["A"] and h.spans[-1]["a"] == NOW + 98
    h.update(NOW + 150, "playing", "B", "y", 52, 100)
    h.update(NOW + 199, "playing", "B", "y", 1, 100)             # the same song once more, after its end
    assert [p["title"] for p in h.earlier(10)] == ["B", "A"]
    h.update(NOW + 200, "stopped")
    assert [p["title"] for p in h.earlier(10)] == ["B", "B", "A"] and h.spans[-1]["b"] == NOW + 200
    h.update(NOW + 210, "playing", "C", "z", 0, 100)
    h.update(NOW + 900, "playing", "C", "z", 5, 100)             # the player was not read for a while
    assert h.spans[-2]["b"] == NOW + 210
    for n in range(300):
        h.update(NOW + 1000 + n * 30, "playing", f"s{n}", "x", 0, 30)
    assert len(h.plays) == 40 and len(h.spans) <= 121 and h.earlier(0) == [] and len(h.earlier(5)) == 5


def ha(now=NOW, clock=None, **values):
    clock = clock or [now]
    facts = {}
    for eid, attrs in values.items():
        for k, v in attrs.items():
            facts[("ha1", f"entity/media_player.{eid}/{k}")] = v
    health = {"ha1": SourceHealth("fresh", 1.0)}
    h = Harness(NowPlayingPlugin(now=lambda: clock[0]),
                {"mode": "homeassistant", "source": "ha1",
                 "entities": ["media_player.kitchen", "media_player.cafe"]}, facts=facts, health=health)
    h.ctx._fact_lookup = lambda s, k: facts.get((s, k))
    h.ctx._source_lookup = health.get
    return h, clock, facts, health


CAFE = {"state": "playing", "domain": "media_player", "name": "Café speaker", "avail": 1, "media_title": "Salt Road",
        "media_artist": "Ines Marrow", "media_album_name": "Example Album", "media_duration": 221,
        "media_position": 20, "media_position_updated_at": "2026-12-22T14:26:50+00:00",
        "entity_picture": "/api/media_player_proxy/x"}


def test_home_assistant_picks_the_player_that_plays_and_never_the_picture():
    h, clock, facts, health = ha(cafe=CAFE, kitchen={"state": "paused", "avail": 1, "media_title": "Half a Sky"})
    h.plugin.ha_step(h.ctx)
    f = h.last.facts
    assert (f["player"], f["state"], f["title"], f["queue"]) == ("Café speaker", "playing", "Salt Road", [])
    assert f["started"] == round(NOW - 30) and f["duration"] == 221
    assert "proxy" not in json.dumps(f, default=dict)
    facts["ha1", "entity/media_player.cafe/state"] = "idle"
    h.plugin.ha_step(h.ctx)
    assert (h.last.facts["state"], h.last.facts["title"]) == ("paused", "Half a Sky")
    facts["ha1", "entity/media_player.kitchen/avail"] = 0
    facts["ha1", "entity/media_player.cafe/avail"] = 0
    h.plugin.ha_step(h.ctx)
    assert h.last.facts["state"] == "unavailable" and h.last.facts["title"] == ""


def test_home_assistant_not_current_or_without_the_player():
    h, clock, facts, health = ha()
    h.plugin.ha_step(h.ctx)
    assert not h.snaps and not h.statuses                      # still starting
    clock[0] = NOW + 120
    h.plugin.ha_step(h.ctx)
    assert h.statuses[-1][0] is SourceState.FAILED and "media players" in h.statuses[-1][1]
    health["ha1"] = SourceHealth("failed", 300.0)
    h.plugin.ha_step(h.ctx)
    assert h.statuses[-1][0] is SourceState.STALE and not h.snaps
    del health["ha1"]
    h.plugin.ha_step(h.ctx)
    assert h.statuses[-1] == (SourceState.FAILED, "there is no source 'ha1'")


def test_home_assistant_publishes_the_media_attributes_and_not_the_picture():
    p = HomeAssistantPlugin()
    p._on_entities({"a": {"media_player.cafe": {"s": "playing", "a": {
        "friendly_name": "Café speaker", "media_title": "T" * 500, "media_artist": "Ines Marrow",
        "media_duration": 221, "entity_picture": "/api/media_player_proxy/x", "media_content_id": "http://x.example.com"}}}})
    h = Harness(p, {"url": "http://192.0.2.1:8123"})
    facts = p._facts(h.ctx)
    base = "entity/media_player.cafe/"
    assert facts[base + "media_artist"] == "Ines Marrow" and len(facts[base + "media_title"]) == 200
    assert facts[base + "media_duration"] == 221
    assert "proxy" not in json.dumps(facts, default=dict) and "media_content_id" not in json.dumps(facts, default=dict)


def test_options():
    validate_options(NowPlayingPlugin, {"id": "n", "type": "nowplaying", "host": "music.example.net"})
    check = NowPlayingPlugin.check_config
    assert check({})[0] == ["host"] and check({"mode": "homeassistant"})[0] == ["source"]
    assert check({"mode": "homeassistant", "source": "ha1"})[0] == ["entities"]
    for bad in ({"host": "http://x"}, {"host": "h", "history": 31}, {"mode": "homeassistant", "source": "ha1",
                                                                  "entities": ["sensor.x"]}):
        with pytest.raises(Exception):
            validate_options(NowPlayingPlugin, {"id": "n", "type": "nowplaying", **bad})


def demo(state: str = "playing") -> Snapshot:
    clock = [NOW - 700]
    p = NowPlayingPlugin(now=lambda: clock[0])
    h = Harness(p, {"host": "192.0.2.1"})
    for at, title, artist, length in ((-700, "Glasshouse Weather", "Mara Oyelund", 236),
                                      (-464, "Nine Small Hours", "Tin Orchard", 280),
                                      (-134, "Paper Lanterns Over the Harbour", "The Quiet Ferries", 246)):
        clock[0] = NOW + at
        p._snapshot(h.ctx, mode="mpd", player="mpd", state="playing",
                    song={"title": title, "artist": artist, "length": length}, elapsed=0)
    clock[0] = NOW
    return p._snapshot(h.ctx, mode="mpd", player="mpd", state=state, elapsed=134,
                       song={"title": "Paper Lanterns Over the Harbour", "artist": "The Quiet Ferries",
                             "album": "Low Tide Radio", "year": "2019", "length": 246},
                       queue=[{"title": "Salt Road", "artist": "Ines Marrow", "length": 221},
                              {"title": "Half a Sky", "artist": "Tin Orchard", "length": 312}] if state != "stopped" else [])


def widget(name, snap, w=80, h=24, state=SourceState.FRESH):
    return render(NowPlayingPlugin.widgets[name](), view_of(snap, now=NOW, state=state), w, h, LINUX_BLOCKS)


def test_widgets_states():
    snap = demo()
    now = widget("now", snap)
    assert "Playing" in now and "Paper Lanterns" in now and "2:14" in now and "4:06" in now
    assert "Salt Road" in widget("queue", snap) and "Nine Small Hours" in widget("history", snap)
    assert "Paused" in widget("now", demo("paused"))
    stopped = widget("now", demo("stopped"))
    assert "Nothing is playing" in stopped and "Paper" not in stopped
    assert "while a song is on" in widget("queue", demo("stopped"))     # it may have a queue: not "nothing queued"
    stale = widget("now", snap, state=SourceState.FAILED)
    assert "cannot be read" in stale and "Paper" not in stale
    assert "Nine Small Hours" in widget("history", snap, state=SourceState.FAILED)   # said to be old in the title
    assert "waiting" in widget("now", Snapshot())
    for name in NowPlayingPlugin.widgets:
        widget(name, snap, 40, 8)
        render(NowPlayingPlugin.widgets[name](), view_of(Snapshot(), now=NOW), 40, 8, LINUX)


def test_model_takes_anything():
    for facts in ({"state": 5, "queue": 1, "history": [None, 1, {}], "spans": [{"a": "x"}], "duration": "a",
                   "started": []}, {"state": "playing", "title": "x", "started": 1e300}):
        M.model(view_of(Snapshot(facts=facts), now=NOW)).elapsed(NOW)


@pytest.mark.parametrize("name", ["now", "queue", "history"])
def test_golden(name):
    check_golden(f"nowplaying_{name}", NowPlayingPlugin.widgets[name](), view_of(demo(), now=NOW), GOLDEN_SIZES)
