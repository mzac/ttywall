"""onthisday plugin against a fake "On this day" feed (invented events)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.onthisday import FakeOnThisDay
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError
from ttywall.plugins._common import PROJECT_USER_AGENT, PoliteError, PoliteFetch
from ttywall.plugins.base import validate_options
from ttywall.plugins.onthisday import OnThisDayPlugin, clean, spread
from ttywall.render import onthisdaymodel as M
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM

NOW = datetime(2026, 10, 4, 10, 24, tzinfo=timezone.utc).timestamp()
GOLDEN_SIZES = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))


@pytest.fixture
async def fake():
    f = FakeOnThisDay()
    await f.start()
    yield f
    await f.stop()


class Clock:
    def __init__(self, t: float = NOW) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


def make(fake, at=None, **config):
    return Harness(OnThisDayPlugin(now=at or Clock()), {"url": fake.feed_url, "timezone": "UTC", **config})


async def poll(fake, **config) -> Snapshot:
    h = make(fake, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def texts(snap: Snapshot) -> list[str]:
    return [e["text"] for e in snap.facts["entries"]]


def test_schema():
    jsonschema.Draft202012Validator.check_schema(OnThisDayPlugin.config_schema)
    validate_options(OnThisDayPlugin, {"id": "o", "type": "onthisday", "types": ["events", "births"], "calm": True})
    for bad in ({"types": []}, {"types": ["news"]}, {"language": "../x"}, {"max_items": 50}, {"rotate_seconds": 1},
                {"calm": True, "language": "de"}, {"language": "zh"}, {"timezone": "Nowhere/Town"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(OnThisDayPlugin, {"id": "o", "type": "onthisday", **bad})


async def test_healthy(fake):
    snap = await poll(fake)
    f = snap.facts
    assert snap.items == () and f["onthisday_date"] == "2026-10-04" and f["count"] == 5 and f["filtered"] == "calm"
    assert [e["year"] for e in f["entries"]] == [1204, 1650, 1883, 1957, 2004] and f["few"] is False
    assert f["credit"] == "Wikipedia contributors" and f["licence"] == "CC BY-SA 4.0" and f["credit_required"] is True
    assert fake.days == [("selected", "10/04")] and fake.agents == [PROJECT_USER_AGENT]
    assert fake.violations == []


async def test_types_dedupe_and_holidays(fake):
    snap = await poll(fake, types=["holidays", "selected", "events", "births", "deaths"], calm=False)
    f = snap.facts
    assert [k for k, _ in fake.days] == ["selected", "events", "births", "deaths", "holidays"]
    assert sum("radio telescope" in t for t in texts(snap)) == 1
    assert f["entries"][0] == {"year": -44, "kind": "event", "text": "Surveyors lay out the first road across the Example valley."}
    assert "Christian feast day: Saint Example · Saint Sample" in texts(snap)
    m = M.model(view_of(snap, now=NOW), NOW)
    assert {e.kind for e in m.main} == {"event"} and {e.kind for e in m.also} == {"birth", "death", "holiday"}


async def test_calm_is_on_for_english_unless_said(fake):
    for config, filtered in (({}, "calm"), ({"language": "en"}, "calm"), ({"language": "de"}, ""),
                             ({"language": "fr"}, ""), ({"calm": False}, "")):
        snap = await poll(fake, **config)
        assert snap.facts["filtered"] == filtered, config
        assert any("battle" in t for t in texts(snap)) == (not filtered), config
    fake.days.clear()
    await poll(fake, types=["deaths"])                        # never asks for the deaths
    await poll(fake, types=["deaths"], language="de")
    assert [k for k, _ in fake.days] == ["selected", "deaths"]


@pytest.mark.parametrize("sentence", [
    "A clerk is raped in Exampleton.", "Raiders rape the people of a village.", "A man is charged with raping a guest.",
    "The Exampleton rapist is caught.", "A gang-rape in the harbour is reported.",
    "The court hears of sexual abuse at a school.", "A report on sexual violence is published.",
    "A miller is sexually assaulted.", "Two people are molested on a ferry.",
    "The baker is murdered.", "A murderer flees the town.",
    "A crowd lynches a stranger.", "A stranger is lynched.", "The lynching of a farmer shocks the county.",
    "A mob threatens to lynch the mayor.",
    "The massacre at Example Bridge.", "Villagers are massacred.", "Soldiers go on massacring for a week.",
    "The duke is assassinated.", "An assassin waits at the gate.", "An attempt to assassinate the mayor fails.",
    "A forger is executed.", "The town executes a pirate.", "The executioner retires.", "Three executions in one day.",
    "A killer is on the loose.", "Floods kill hundreds.", "A monk is killed.", "The killings stop.",
    "A case of manslaughter opens.", "A homicide is reported.", "The rebel chief is beheaded.",
    "A thief is hanged.", "A man is stabbed at the fair.", "The king is slain.", "A printer is burned at the stake.",
    "A prisoner is tortured.", "A pogrom begins.", "A guard is gunned down.",
    "A man shoots at a crowd.", "Two people are wounded.", "A fatal fall ends the race.", "A wave of suicides.",
    "A Lynch mob gathers.", "A prisoner is electrocuted.", "A mass grave is found.", "A firing squad is called.",
    "A sex trafficking ring is broken up.", "A case of sexual harassment.", "A sex offender is caught.",
    "The deadliest day of the year.", "Two disasters in a week.", "Earthquakes strike the coast.",
])
async def test_calm_catches_violence(fake, sentence):
    fake.feed["selected"] = [{"year": 1900, "text": sentence}, {"year": 1901, "text": "A library opens."}]
    assert texts(await poll(fake)) == ["A library opens."]


async def test_calm_keeps_harmless_words(fake):
    kept = ["The first rapeseed oil press opens.", "David Lynch shows a film in Exampleton.",
            "A new executive is appointed.", "The therapist opens a practice.", "A skilled grape grower wins a prize."]
    fake.feed["selected"] = [{"year": 1900 + i, "text": s} for i, s in enumerate(kept)]
    assert texts(await poll(fake)) == kept


async def test_few_entries_are_said_and_nothing_is_filled_up(fake):
    fake.feed["selected"] = [{"year": 1900, "text": "A battle."}, {"year": 1901, "text": "A library opens."}]
    snap = await poll(fake)
    assert texts(snap) == ["A library opens."] and snap.facts["few"] is True
    view = view_of(snap, now=NOW)
    for name in ("today", "one"):
        assert "few entries pass" in render(OnThisDayPlugin.widgets[name](), view, 80, 24, XTERM)
    long = view_of(Snapshot(facts={**snap.facts, "entries": [
        {"year": 1900 + i, "kind": "event", "text": "A library opens in the old market hall of the town, " * 3}
        for i in range(3)]}), now=NOW)
    for name in ("today", "one"):                                      # no row to spare: beside the date
        assert "filter: few" in render(OnThisDayPlugin.widgets[name](), long, 40, 8, XTERM).splitlines()[0]
    assert (await poll(fake, calm=False)).facts["few"] is False        # a short day is not the filter's doing
    fake.feed["selected"] = [{"year": 1900, "text": "A battle."}]
    snap = await poll(fake)
    assert texts(snap) == [] and M.model(view_of(snap, now=NOW), NOW).reason == "no entries pass the filter"


def test_no_space_before_a_comma_or_full_stop():
    assert clean("the choice of Ottawa , then a town .", 100) == "the choice of Ottawa, then a town."
    assert clean("Ottawa <span></span> , then", 100) == "Ottawa, then"
    assert clean('They call it "the end ." Later (see above) , it opens.', 100) == \
        'They call it "the end." Later (see above), it opens.'
    assert clean("The .example domain , worth .5 of it . . . or not", 100) == \
        "The .example domain, worth .5 of it. . . or not"


async def test_calm_and_exclude(fake):
    snap = await poll(fake, calm=True, exclude=["tramway"], types=["selected", "deaths"])
    assert not any("battle" in t or "tramway" in t for t in texts(snap))
    assert [k for k, _ in fake.days] == ["selected"]      # calm never asks for the deaths
    assert snap.facts["filtered"] == "calm, 1 excluded word"
    assert any("night train" in t for t in texts(snap))


def test_untrusted_text():
    assert clean("<b>Bold</b> \x1b[31mred\x07 text\u202e", 100) == "Bold [31mred text"
    assert clean("A first sentence here. " + "x" * 80, 40) == "A first sentence here."
    assert clean("word " * 100, 60).endswith("…") and len(clean("word " * 100, 60)) <= 60
    assert clean("An old coin (example pictured) is retired (pictured), says the mint (in 1960).", 100) == \
        "An old coin is retired, says the mint (in 1960)."
    assert clean(None, 100) == "" and clean("3 < 4 and 5 > 2", 40) == "3 < 4 and 5 > 2"
    assert spread(list(range(10)), 4) == [1, 3, 6, 8]


async def test_bad_entries_are_skipped(fake):
    fake.feed["selected"] = [{"year": True, "text": "a"}, {"year": 9999, "text": "b"}, {"text": "c"},
                             {"year": 1900, "text": 7}, {"year": 1901, "text": "kept"}]
    assert texts(await poll(fake)) == ["kept"]


async def test_one_request_a_day_and_a_failed_new_day_stays_old(fake):
    clock = Clock()
    h = make(fake, at=clock)
    h.plugin._fetch_polite = PoliteFetch(clock=clock)      # the back-off on the test's clock too
    try:
        first = await h.plugin.poll(h.ctx)
        clock.t += 3600
        await h.plugin.poll(h.ctx)
        assert len(fake.days) == 1
        clock.t += 86400
        fake.status = 503
        with pytest.raises(ConnectionError):
            await h.plugin.poll(h.ctx)
        m = M.model(view_of(first, now=clock.t, state=SourceState.FAILED), clock.t)
        assert m.old == "set of 4 October" and m.day.day == 4
        # after a restart the saved set comes back, as the old day's
        again = OnThisDayPlugin(now=clock)
        with pytest.raises(ConnectionError):
            await again.poll(h.ctx)
        assert h.last.facts["onthisday_date"] == "2026-10-04"
        fake.status = 200
        clock.t += 7200
        assert (await h.plugin.poll(h.ctx)).facts["onthisday_date"] == "2026-10-05"
        assert fake.days[-1] == ("selected", "10/05")
    finally:
        await h.sessions.close()


async def test_new_options_do_not_show_the_saved_set(fake):
    h = make(fake)
    try:
        await h.plugin.poll(h.ctx)
        fake.status = 503
        other = make(fake, calm=False)
        other.ctx._state_mem = h.ctx.load_state()
        with pytest.raises(ConnectionError):
            await OnThisDayPlugin(now=Clock()).poll(other.ctx)
        assert other.snaps == []
        await other.sessions.close()
    finally:
        await h.sessions.close()


@pytest.mark.parametrize("status,word", [(404, "language"), (503, "503"), (403, "403"), (429, "429")])
async def test_errors(fake, status, word):
    fake.status = status
    with pytest.raises((ValueError, ConnectionError), match=word):
        await poll(fake)


async def test_malformed(fake):
    for body in ("not json", "[1]", '{"selected": 3}'):
        fake.body = body
        with pytest.raises(ValueError):
            await poll(fake)


async def test_test_button(fake):
    h = make(fake)
    try:
        assert await h.plugin.test(h.ctx) == "connected; 4 October: 5 entries pass the filter"
    finally:
        await h.sessions.close()


async def test_polite_fetch(fake):
    """Cache-Control, ETag, the hourly budget and the back-off of the shared helper."""
    clock = Clock(1000.0)
    pf = PoliteFetch(per_hour=3, clock=clock)
    url = fake.feed_url + "/selected/10/04"
    h = make(fake)
    try:
        fake.etag, fake.cache_control = 'W/"1"', "max-age=60"
        first = await pf.get(h.ctx.http(), url)
        assert await pf.get(h.ctx.http(), url) == first and len(fake.days) == 1       # still fresh
        clock.t += 61
        assert await pf.get(h.ctx.http(), url) == first and len(fake.days) == 2       # 304
        clock.t += 61
        fake.status = 429
        with pytest.raises(PoliteError) as e:
            await pf.get(h.ctx.http(), url, headers={"User-Agent": "other"})
        assert e.value.status == 429 and set(fake.agents) == {PROJECT_USER_AGENT}
        fake.status = 200
        clock.t += 500                                  # Retry-After said 600
        with pytest.raises(PoliteError, match="answered 429: waiting"):
            await pf.get(h.ctx.http(), url)
        clock.t += 101
        with pytest.raises(PoliteError, match="requests in the last hour"):
            await pf.get(h.ctx.http(), url)
        clock.t += 3600
        assert await pf.get(h.ctx.http(), url) == first
    finally:
        await h.sessions.close()


def test_widgets_say_old_and_rotate():
    facts = {"onthisday_date": "2026-10-03", "tz": "UTC", "rotate_seconds": 60,
             "entries": [{"year": 1900, "kind": "event", "text": "First thing"},
                         {"year": 1950, "kind": "event", "text": "Second thing"}]}
    view = view_of(Snapshot(facts=facts), now=NOW)
    for name in ("today", "one"):
        out = render(OnThisDayPlugin.widgets[name](), view, 40, 8, LINUX)
        assert "old set" in out and "3 October" in out
    a, b = (render(OnThisDayPlugin.widgets["one"](), view_of(Snapshot(facts=facts), now=NOW + s), 80, 24, XTERM)
            for s in (0, 60))
    assert a != b
    assert "waiting" in render(OnThisDayPlugin.widgets["one"](), view_of(Snapshot(facts={}), now=NOW), 40, 8, LINUX)


@pytest.mark.parametrize("name", ["today", "one"])
async def test_golden(fake, name):
    snap = await poll(fake, types=["selected", "births", "holidays"])
    check_golden(f"onthisday_{name}", OnThisDayPlugin.widgets[name](), view_of(snap, now=NOW), GOLDEN_SIZES)


async def test_auth_failed_unreachable_and_the_problem_clears(fake):
    fake.status = 401
    with pytest.raises(AuthError):
        await poll(fake)
    h = Harness(OnThisDayPlugin(now=Clock()), {"url": "http://127.0.0.1:1/feed"})
    with pytest.raises(OSError):                      # unreachable
        await h.plugin.poll(h.ctx)
    await h.sessions.close()
    fake.status = 200
    assert (await poll(fake)).facts["count"] == 5     # the problem clears with the next good answer


async def test_no_marker_leaks(fake, caplog):
    """The source has no secret; what it sends is the project name, and nothing of the instance."""
    caplog.set_level(logging.DEBUG)
    fake.status = 503
    h = Harness(OnThisDayPlugin(now=Clock()), {"url": fake.feed_url, "exclude": ["marker-word"]})
    with pytest.raises(ConnectionError) as e:
        await h.plugin.poll(h.ctx)
    await h.sessions.close()
    assert "marker-word" not in str(e.value) + caplog.text + str(fake.requests)
    assert fake.agents == [PROJECT_USER_AGENT]
