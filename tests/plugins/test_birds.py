"""Source ``birds`` (#819): BirdNET-Go's MQTT messages, synthetic. Read-only, and the position never gets anywhere."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone

import pytest
import pytest_asyncio

from tests.plugins.fakes.mqtt import FakeMqtt
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import inherit_server_mqtt, validate_options
from ttywall.plugins.birds import LISTED, STATE_LIMIT, BirdsPlugin, Book, parse
from ttywall.render import birdsmodel as M
from ttywall.render.term import LINUX, LINUX_BLOCKS

NOW = datetime(2027, 5, 15, 14, 27, tzinfo=timezone.utc).timestamp()
DAY = datetime(2027, 5, 15, tzinfo=timezone.utc).timestamp()
GOLDEN_SIZES = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))
# a place in open ocean; none of these digits may show up anywhere
LAT, LON = 12.3456789, -36.9876543
PICTURE = "https://pictures.example.com/bird.jpg"
SECRET_WORDS = ("12.3456", "36.9876", "pictures.example.com", "Latitude", "Longitude", "BirdImage")


def message(name: str = "Blackcap", sci: str = "Sylvia atricapilla", conf: float | None = 0.91,
            at: float = NOW - 120, **extra) -> bytes:
    when = datetime.fromtimestamp(at, timezone.utc)
    doc = {"Date": f"{when:%Y-%m-%d}", "Time": f"{when:%H:%M:%S}", "BeginTime": when.isoformat(),
           "CommonName": name, "ScientificName": sci, "SpeciesCode": "x", "Latitude": LAT, "Longitude": LON,
           "BirdImage": {"URL": PICTURE}, "detectionId": int(at), "sourceName": "mic", "Unknown": {"deep": [1]}, **extra}
    if conf is not None:
        doc["Confidence"] = conf
    return json.dumps(doc).encode()


def harness(config=None, secrets=None, now=NOW, plugin=None):
    clock = [now]
    h = Harness(plugin or BirdsPlugin(now=lambda: clock[0]), {"timezone": "UTC", **(config or {})}, secrets)
    h.plugin.load(h.ctx)
    return h, clock


def widget(name: str, snap: Snapshot, w: int = 80, h: int = 24, now: float = NOW, state=SourceState.FRESH) -> str:
    return render(BirdsPlugin.widgets[name](), view_of(snap, now=now, state=state), w, h, LINUX_BLOCKS)


def test_parse_takes_only_names_confidence_and_time():
    d = parse(message(), "UTC", 0.7, NOW)
    assert d == {"name": "Blackcap", "sci": "Sylvia atricapilla", "conf": 91, "at": int(NOW - 120),
                 "id": str(int(NOW - 120))}
    assert not any(w in json.dumps(d) for w in SECRET_WORDS)


@pytest.mark.parametrize("payload", [
    message(conf=None), message(conf=0.69), message(conf="0.9"), message(conf=True), message(conf=7),
    message("", ""), message(at=NOW - 3 * 86400), b"not json", b"[1,2]", b"null", b"\xff\xfe", b"[" * 5000,
    message(filler="x" * 20000)])
def test_parse_refuses(payload):
    assert parse(payload, "UTC", 0.7, NOW) is None


def test_parse_missing_confidence_counts_only_without_a_floor():
    assert parse(message(conf=None), "UTC", 0.0, NOW)["conf"] is None
    assert parse(message(conf=None), "UTC", 0.01, NOW) is None


def test_confidence_is_the_percent_it_says():
    assert [parse(message(conf=c / 100), "UTC", 0.0, NOW)["conf"] for c in range(101)] == list(range(101))
    assert parse(message(conf=0.999), "UTC", 0.0, NOW)["conf"] == 99


def test_parse_times_and_names():
    no_begin = parse(message(BeginTime=None, Date="2027-05-15", Time="06:05:04"), "Europe/Berlin", 0.7, NOW)
    assert no_begin["at"] == int(datetime(2027, 5, 15, 4, 5, 4, tzinfo=timezone.utc).timestamp())
    zero = parse(message(BeginTime="0001-01-01T00:00:00Z", Date="", Time=""), "UTC", 0.7, NOW)
    assert zero["at"] == int(NOW)
    ahead = parse(message(at=NOW + 3600), "UTC", 0.7, NOW)
    assert ahead["at"] == int(NOW)
    nano = parse(message(BeginTime="2027-05-15T06:00:00.123456789+02:00"), "UTC", 0.7, NOW)
    assert nano["at"] == int(DAY + 4 * 3600)
    assert parse(message("", "Apus apus"), "UTC", 0.7, NOW)["name"] == "Apus apus"
    assert parse(message("A\x1b[2J\nbird" + "x" * 200), "UTC", 0.7, NOW)["name"].isprintable()


def test_counts_per_species_and_ten_minutes_with_ignore_and_duplicates():
    h, _ = harness({"ignore": ["  human   vocal", "Passer domesticus"]})
    for at in (DAY + 6 * 3600 + 60, DAY + 6 * 3600 + 120, DAY + 7 * 3600):
        assert h.plugin.handle(h.ctx, message(at=at))
        assert not h.plugin.handle(h.ctx, message(at=at))              # the same detection again
    assert not h.plugin.handle(h.ctx, message("Human Vocal", "Homo sapiens"))
    assert not h.plugin.handle(h.ctx, message("House Sparrow", "Passer domesticus"))
    h.plugin.handle(h.ctx, message("Wren", "Troglodytes troglodytes", 0.8, at=NOW - 60))
    f = h.plugin.snapshot(h.ctx).facts
    assert (f["species_count"], f["detections"]) == (2, 4)
    first = f["birds"][0]
    assert (first["name"], first["count"], first["bins"]) == ("Blackcap", 3, [[36, 2], [42, 1]])
    assert M.model(view_of(Snapshot(facts=f), now=NOW), NOW).latest.name == "Wren"
    assert f["new"] is None and f["last_new"] is None            # the first day of listening: nothing is "new"


def test_day_rolls_new_this_year_and_the_info_item():
    h, clock = harness({"new_species_item": True}, now=DAY - 3600)
    h.plugin.handle(h.ctx, message(at=DAY - 7200))
    assert not h.plugin.snapshot(h.ctx).items
    clock[0] = NOW
    h.plugin.handle(h.ctx, message("Common Swift", "Apus apus", at=NOW - 600))
    h.plugin.handle(h.ctx, message(at=NOW - 60))
    snap = h.plugin.snapshot(h.ctx)
    f = snap.facts
    assert f["day"] == "2027-05-15" and f["detections"] == 2
    assert f["yesterday"]["firsts"] == [22 * 60] and sum(f["yesterday"]["bins"]) == 1
    assert f["new"]["name"] == "Common Swift" and f["year_count"] == 2
    assert f["last_new"] == {"name": "Blackcap", "date": "05-14"} or f["last_new"] is None
    assert [(i.key, i.severity) for i in snap.items] == [("new/apus apus", Severity.INFO)]
    assert h.plugin.handle(h.ctx, message("Robin", "Erithacus rubecula", at=DAY - 60))    # sent after midnight
    assert sum(h.plugin.snapshot(h.ctx).facts["yesterday"]["bins"]) == 2
    clock[0] = NOW + 5 * 86400
    f = h.plugin.snapshot(h.ctx).facts
    assert f["yesterday"] is None and f["detections"] == 0 and f["year_count"] == 3 and not h.plugin.snapshot(h.ctx).items


def test_last_year_needs_a_whole_year_of_listening():
    new_year = datetime(2028, 1, 1, 12, tzinfo=timezone.utc).timestamp()
    book = Book()
    for when in (DAY + 3600, new_year):
        d = parse(message(at=when), "UTC", 0.7, when)
        book.add(d, when, "UTC")
    assert book.prev == {"sylvia atricapilla": "05-15"} and list(book.year) == ["sylvia atricapilla"]
    h, clock = harness(now=new_year)
    h.plugin._book = book
    assert h.plugin.snapshot(h.ctx).facts["last_year_by_now"] is None      # listening since May only
    book.since = "2026-06-01"
    clock[0] = new_year
    assert h.plugin.snapshot(h.ctx).facts["last_year_by_now"] == 0
    clock[0] = datetime(2028, 6, 1, tzinfo=timezone.utc).timestamp()
    assert h.plugin.snapshot(h.ctx).facts["last_year_by_now"] == 1


def test_the_state_stays_small_and_survives_a_restart():
    h, _ = harness()
    for n in range(260):
        for k in range(12):
            h.plugin.handle(h.ctx, message(f"Example bird number {n}", f"Avis exemplaris {n}", at=DAY + 3600 * k + n))
    assert len(h.plugin._book.today) == 200
    assert len(json.dumps(h.plugin._book.saved())) <= STATE_LIMIT
    book = Book()                                       # names as long as they may be: still something is kept
    for i in range(500):
        name = f"{i:03d}" + "x" * 57
        book.today[name] = [name, name, i, 1, 2, 90, {"1": 1}]
        book.year[name] = [name, "01-02"]
        book.prev[name] = "01-02"
    kept = book.saved()
    assert len(json.dumps(kept)) <= STATE_LIMIT and kept["year"] and len(book.today) == 500
    f = h.plugin.snapshot(h.ctx).facts
    assert len(f["birds"]) == LISTED and f["species_count"] == 200 and f["detections"] == 2400
    assert sum(n for r in f["birds"] for _, n in r["bins"]) + sum(n for _, n in f["rest"]) == 2400
    h.plugin._save(h.ctx)
    again, _ = harness()
    again.ctx = h.ctx
    again.plugin._book = None
    again.plugin.load(h.ctx)
    assert again.plugin.snapshot(h.ctx).facts["detections"] == 2400
    assert Book({"v": 1, "today": {"x": [1]}, "year": 5}).today == {}      # a broken state is dropped


def test_the_latest_species_is_listed_even_when_rare():
    h, _ = harness()
    for n in range(LISTED + 3):
        for k in range(2):
            h.plugin.handle(h.ctx, message(f"Bird {n}", f"Avis {n}", at=DAY + 3600 + n * 10 + k))
    h.plugin.handle(h.ctx, message("Late Owl", "Strix exempli", at=NOW - 30))
    f = h.plugin.snapshot(h.ctx).facts
    assert "Late Owl" in [r["name"] for r in f["birds"]] and len(f["birds"]) == LISTED
    assert sum(n for r in f["birds"] for _, n in r["bins"]) + sum(n for _, n in f["rest"]) == f["detections"]


def test_sunrise_only_with_a_place_and_the_place_goes_nowhere():
    h, _ = harness()
    assert h.plugin.snapshot(h.ctx).facts["sun"] is None
    h, _ = harness(secrets={"location": "51.5012,-0.1419"})
    f = h.plugin.snapshot(h.ctx).facts
    assert set(f["sun"]) == {"dawn", "rise", "set", "dusk"} and f["sun"]["dawn"] < f["sun"]["rise"] < NOW
    text = json.dumps(f, default=dict)
    assert "51.50" not in text and "0.1419" not in text
    h, _ = harness(secrets={"location": "nowhere 51.5012"})
    with pytest.raises(ValueError) as e:
        h.plugin.snapshot(h.ctx)
    assert "51.5012" not in str(e.value)


def test_options():
    validate_options(BirdsPlugin, {"id": "b", "type": "birds"})
    assert BirdsPlugin.check_config({"topic": "birdnet/#/x"}) is not None
    assert BirdsPlugin.check_config({}) is None
    raw, _ = inherit_server_mqtt(BirdsPlugin, {}, None, ({"host": "broker.example.net", "port": 1884}, lambda *a: None))
    assert (raw["host"], raw["port"]) == ("broker.example.net", 1884)


@pytest_asyncio.fixture
async def broker():
    b = FakeMqtt()
    await b.start()
    yield b
    await b.stop()


async def test_end_to_end_read_only_and_the_position_never_gets_anywhere(broker, caplog):
    caplog.set_level(logging.DEBUG)
    plugin = BirdsPlugin(now=lambda: NOW)
    h = Harness(plugin, {"host": broker.host, "port": broker.port, "timezone": "UTC"}, interval=2.0)
    assert "no detection in 3 s" in await plugin.test(h.ctx)
    h.start()
    await h.until(lambda: h.snaps and broker.subs)
    await broker.publish("birdnet", message())
    await broker.publish("birdnet", b"{broken " + str(LAT).encode())
    await broker.publish("other", message("Wren", "Troglodytes troglodytes"))
    await h.until(lambda: h.last.facts["detections"] == 1, timeout=8.0)
    saved = []
    keep = h.ctx.save_state
    h.ctx.save_state = lambda data: (saved.append(data), keep(data))
    await h.stop()
    assert saved                                               # written when the source stops
    everything = json.dumps([saved, [s.facts for s in h.snaps], [str(s.items) for s in h.snaps]], default=dict) + caplog.text
    assert not any(w in everything for w in SECRET_WORDS)
    assert broker.violations == [] and set(broker.packets) <= {1, 8, 12, 14}      # no PUBLISH


async def test_a_malformed_message_changes_nothing_and_the_new_species_problem_appears_and_clears():
    h, clock = harness({"new_species_item": True}, now=DAY - 3600)
    h.plugin.handle(h.ctx, message(at=DAY - 7200))
    clock[0] = NOW
    assert not h.plugin.handle(h.ctx, b"{malformed") and not h.plugin.snapshot(h.ctx).items
    h.plugin.handle(h.ctx, message("Common Swift", "Apus apus", at=NOW - 60))
    assert h.plugin.snapshot(h.ctx).items                       # appears
    clock[0] = NOW + 86400
    assert not h.plugin.snapshot(h.ctx).items                   # and clears


async def test_the_password_is_no_marker_in_logs_or_facts(broker, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-7391"
    broker.user, broker.password = "reader", marker
    h = Harness(BirdsPlugin(now=lambda: NOW), {"host": broker.host, "port": broker.port, "username": "reader"},
                {"password": marker}, interval=2.0)
    h.start()
    await h.until(lambda: h.snaps)
    await h.stop()
    assert marker not in caplog.text + json.dumps([s.facts for s in h.snaps], default=dict)


async def test_refused_login_and_an_unreachable_broker_shows_what_was_heard(broker):
    broker.user = "reader"
    h = Harness(BirdsPlugin(now=lambda: NOW), {"host": broker.host, "port": broker.port, "username": "reader"},
                {"password": "wrong"})
    with pytest.raises(AuthError):
        await h.plugin.run(h.ctx)
    assert not h.snaps
    old, _ = harness()
    old.plugin.handle(old.ctx, message())
    plugin = BirdsPlugin(now=lambda: NOW)
    h = Harness(plugin, {"host": "127.0.0.1", "port": 1, "timezone": "UTC"})
    h.ctx.save_state(old.plugin._book.saved())
    with pytest.raises(OSError):
        await plugin.run(h.ctx)
    assert h.last.facts["detections"] == 1
    await h.sessions.close()


def demo() -> Snapshot:
    h, _ = harness({"new_species_item": False}, {"location": "51.5012,-0.1419"}, now=DAY - 60)
    h.plugin.handle(h.ctx, message(at=DAY - 7200))
    h.plugin._book.since = "2027-03-01"
    h.plugin._now = lambda: NOW
    for i, (name, sci, count) in enumerate((("Blackbird", "Turdus merula", 40), ("Robin", "Erithacus rubecula", 22),
                                           ("Wren", "Troglodytes troglodytes", 9), ("Blackcap", "Sylvia atricapilla", 5),
                                           ("Eurasian Collared-Dove", "Streptopelia decaocto", 1))):
        for k in range(count):
            h.plugin.handle(h.ctx, message(name, sci, 0.7 + (k % 20) / 100, at=DAY + 4 * 3600 + i * 7 + k * 900))
    return h.plugin.snapshot(h.ctx)


def test_widgets_states():
    snap = demo()
    assert "5 species" in widget("today", snap) and "Blackbird" in widget("today", snap)
    latest = widget("latest", snap)
    assert "BLACKBIRD" in latest and "% sure" in latest and "min ago" in latest
    assert "Dawn chorus" in widget("chorus", snap) and "sunrise" in widget("chorus", snap)
    stale = widget("latest", snap, state=SourceState.FAILED)
    assert "not connected" in stale and " ago" not in stale
    empty, _ = harness()
    assert "nothing heard yet today" in widget("today", empty.plugin.snapshot(empty.ctx))
    assert "nothing heard yet today" in widget("today", snap, now=NOW + 86400)        # yesterday is not today
    for name in BirdsPlugin.widgets:
        widget(name, snap, 40, 8)
        render(BirdsPlugin.widgets[name](), view_of(Snapshot(), now=NOW), 40, 8, LINUX)


def test_model_takes_anything():
    for facts in ({}, {"birds": 5}, {"birds": [None, 1, {"name": 3}], "day": "2027-05-15", "tz": "UTC", "sun": 7,
                   "yesterday": [1], "new": [], "rest": [["a", 1], [999, 1]]}):
        M.model(view_of(Snapshot(facts=facts), now=NOW), NOW)


@pytest.mark.parametrize("name", ["today", "latest", "chorus"])
def test_golden(name):
    check_golden(f"birds_{name}", BirdsPlugin.widgets[name](), view_of(demo(), now=NOW), GOLDEN_SIZES)
