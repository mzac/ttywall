"""launches plugin against a fake Launch Library 2 (invented launches)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.launches import FakeLaunches
from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins._common import PROJECT_USER_AGENT, PoliteError
from ttywall.plugins.base import validate_options
from ttywall.plugins.launches import LaunchesPlugin, _seconds
from ttywall.render import launchesmodel as M
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM

NOW = datetime(2026, 9, 23, 13, 17, 43, tzinfo=timezone.utc).timestamp()
GOLDEN_SIZES = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))


class Clock:
    def __init__(self, t: float = NOW) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
async def fake():
    f = FakeLaunches(NOW)
    await f.start()
    yield f
    await f.stop()


def make(fake, clock=None, secrets=None, interval=900.0, **config):
    return Harness(LaunchesPlugin(now=clock or Clock()), {"url": fake.api_url, "timezone": "UTC", **config},
                   secrets, interval=interval)


async def poll(fake, secrets=None, **config) -> Snapshot:
    h = make(fake, secrets=secrets, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def names(snap: Snapshot) -> list[str]:
    return [r["rocket"] for r in snap.facts["launches"]]


def test_schema():
    jsonschema.Draft202012Validator.check_schema(LaunchesPlugin.config_schema)
    validate_options(LaunchesPlugin, {"id": "l", "type": "launches", "providers": ["ELC"], "sites": ["Coral"],
                                      "crewed_only": True, "count": 3, "interval": "10m"})
    for bad in ({"count": 0}, {"count": 11}, {"providers": "ELC"}, {"interval": "5m"}, {"timezone": "Nowhere/Town"},
                {"api_key": 5, "nonsense": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(LaunchesPlugin, {"id": "l", "type": "launches", **bad})


def test_durations():
    assert [_seconds(v) for v in ("-PT38M", "P0D", "PT1H6M7S", "-P1DT1S", "soon", None)] == \
        [-2280, 0, 3967, -86401, None, None]


async def test_healthy_text_only_and_polite(fake):
    snap = await poll(fake)
    f = snap.facts
    assert snap.items == () and names(snap) == ["Kestrel 9", "Aurora II", "Minnow", "Vela Heavy"]
    first = f["launches"][0]
    assert first["status"] == "go" and first["net"] == int(NOW + 2537) and first["precision"] == "minute"
    assert first["timeline"] == [[-3000, "Prop Load"], [0, "Liftoff"], [570, "SECO-1"]]
    assert f["launches"][2]["status"] == "tbc" and f["launches"][3]["precision"] == "day"
    assert f["credit"] == "Launch data: The Space Devs, Launch Library 2" and f["credit_required"] is True
    assert "example.com" not in str(f)              # no picture or logo address is kept
    assert fake.queries == ["mode=detailed&limit=20"] and fake.agents == [PROJECT_USER_AGENT] and fake.auth == [""]
    assert fake.violations == []


async def test_key_is_sent_and_refusal_is_auth_failed(fake):
    await poll(fake, secrets={"api_key": "synthetic-key"})
    assert fake.auth == ["Token synthetic-key"]
    fake.status = 401
    with pytest.raises(AuthError):
        await poll(fake, secrets={"api_key": "synthetic-key"})


@pytest.mark.parametrize("config,expect", [
    ({"providers": ["nel"]}, ["Aurora II"]),
    ({"providers": ["Example Launch Company"]}, ["Kestrel 9", "Minnow", "Vela Heavy"]),
    ({"sites": ["skerry", "Coral Point"]}, ["Aurora II", "Minnow"]),
    ({"sites": ["sker"]}, []),                                   # whole words
    ({"crewed_only": True}, ["Vela Heavy"]),
])
async def test_filters(fake, config, expect):
    snap = await poll(fake, **config)
    assert names(snap) == expect and snap.facts["filtered"]
    assert fake.queries[0].endswith("is_crewed=true" if config.get("crewed_only") else "limit=50")


async def test_asks_once_an_interval_and_at_most_six_times_an_hour(fake):
    clock = Clock()
    h = make(fake, clock, interval=600.0)
    try:
        for _ in range(5):
            await h.plugin.poll(h.ctx)
        assert len(fake.queries) == 1
        clock.t += 600
        await h.plugin.poll(h.ctx)
        assert len(fake.queries) == 2
        for _ in range(4):
            clock.t += 600
            await h.plugin.poll(h.ctx)
        clock.t += 600                      # the fetch helper counts on the monotonic clock: all within this hour
        with pytest.raises(PoliteError):
            await h.plugin.poll(h.ctx)
        assert len(fake.queries) == 6
    finally:
        await h.sessions.close()


async def test_a_time_slip_keeps_the_old_time_for_a_day(fake):
    clock = Clock()
    h = make(fake, clock)
    try:
        first = (await h.plugin.poll(h.ctx)).facts["launches"][0]
        assert first["was"] is None
        fake.rows[0]["net"] = "2026-09-23T15:00:00Z"
        clock.t += 900
        moved = (await h.plugin.poll(h.ctx)).facts["launches"][0]
        assert moved["was"] == first["net"] and moved["net"] > first["net"]
        clock.t += 900
        assert (await h.plugin.poll(h.ctx)).facts["launches"][0]["was"] == first["net"]
        clock.t += 86400
        assert (await h.plugin.poll(h.ctx)).facts["launches"][0]["was"] is None
    finally:
        await h.sessions.close()


async def test_a_day_that_gets_a_time_is_not_struck_through(fake):
    clock = Clock()
    h = make(fake, clock)
    try:
        await h.plugin.poll(h.ctx)
        fake.rows[3]["net"], fake.rows[3]["net_precision"] = "2026-10-02T11:00:00Z", {"abbrev": "MIN"}
        clock.t += 900
        assert (await h.plugin.poll(h.ctx)).facts["launches"][3]["was"] is None
    finally:
        await h.sessions.close()


async def test_saved_list_after_a_restart(fake, monkeypatch):
    saved: dict = {}
    clock = Clock()
    h = make(fake, clock)
    h.ctx.save_state = lambda v: saved.update(v=v)
    await h.plugin.poll(h.ctx)
    await h.sessions.close()
    h = make(fake, clock)                   # a young saved list: nothing is asked
    h.ctx.load_state = lambda: saved["v"]
    await h.plugin.poll(h.ctx)
    await h.sessions.close()
    assert len(fake.queries) == 1
    clock.t += 7200                         # an old one and the service is down: shown, and the failure is raised
    fake.status = 500
    h = make(fake, clock)
    h.ctx.load_state = lambda: saved["v"]
    with pytest.raises(PoliteError):
        await h.plugin.poll(h.ctx)
    assert len(h.last.facts["launches"]) == 4
    await h.sessions.close()


async def test_notice_is_opt_in(fake):
    assert (await poll(fake)).items == ()
    assert (await poll(fake, notice_minutes=30)).items == ()          # 42 minutes to go
    (item,) = (await poll(fake, notice_minutes=60)).items
    assert item.key == "next" and item.severity == Severity.INFO and "Kestrel 9 Tern-4" in item.title
    fake.rows[0]["status"] = {"id": 5}
    assert (await poll(fake, notice_minutes=60)).items == ()          # on hold


async def test_bad_answers(fake):
    fake.body = "<html>"
    with pytest.raises(ValueError):
        await poll(fake)
    fake.body = None
    fake.rows = [None, {"net": "soon"}, {"name": "x"}, {"name": "Rocket \x1b[31m| M\nission", "net": "2026-09-24T00:00:00Z",
                                                        "pad": {"latitude": "999"}}]
    (r,) = (await poll(fake)).facts["launches"]
    assert "\x1b" not in r["rocket"] and "\n" not in r["mission"] and r["lat"] is None and r["status"] == "unknown"


async def test_test_button(fake):
    h = make(fake)
    assert "next: Kestrel 9" in await h.plugin.test(h.ctx)
    await h.sessions.close()


# ---- the countdown and what leaves the page ---------------------------------------------------------------------
def one(**kw) -> M.Launch:
    return M.Launch("a", "Kestrel 9", **{"status": "go", "net": NOW + 2537, **kw})


def test_countdown_through_zero():
    x = one()
    assert M.countdown(x, NOW) == ("T−", "00:42:17", "liftoff in")
    assert M.countdown(x, x.net - 0.4)[1] == "00:00:01"
    assert M.countdown(x, x.net) == ("T+", "00:00:00", "time passed, no report yet")
    assert M.countdown(x, x.net + 61) == ("T+", "00:01:01", "time passed, no report yet")
    assert M.countdown(one(status="success"), x.net + 61)[2] == "launched"
    assert M.countdown(one(status="tbc"), x.net + 61) == ("", "time passed", "not confirmed by the source")
    assert M.countdown(one(status="hold"), NOW)[:2] == ("", "HOLD")
    assert M.countdown(one(net=NOW + 3 * 86400 + 3600), NOW)[1] == "3 d 01 h"
    assert M.countdown(one(precision="day", net=NOW + 6 * 86400), NOW)[:2] == ("", "6 days")
    assert M.countdown(one(precision="hour", net=NOW + 7200), NOW)[:2] == ("T−", "2 h")


def test_when_a_launch_leaves():
    a, b = one(), one(net=NOW + 86400)
    assert M.upcoming([b, a], a.net + 3 * 3600) == [a, b]
    assert M.upcoming([a, b], a.net + 3 * 3600 + 1) == [b]
    done = one(status="success")
    assert M.upcoming([done, b], done.net + 1800) == [done, b]
    assert M.upcoming([done, b], done.net + 1801) == [b]
    close = one(net=a.net + 3000)
    assert M.upcoming([a, close], a.net + 1900) == [close]       # the next one is near: it takes the first place


# ---- widgets ------------------------------------------------------------------------------------------------------
def widget(name, snap, now=NOW, w=80, h=24, state=SourceState.FRESH):
    return render(LaunchesPlugin.widgets[name](), view_of(snap, now=now, state=state), w, h, XTERM)


async def test_widgets_states(fake):
    snap = await poll(fake)
    assert "Status: Go" in widget("next", snap) and "liftoff in" in widget("next", snap)
    assert widget("next", snap) != widget("next", snap, now=NOW + 1)           # it ticks
    old = widget("next", snap, state=SourceState.FAILED)
    assert "no countdown" in old and "liftoff" not in old
    assert old.split("--- fg")[0] == widget("next", snap, now=NOW + 5, state=SourceState.FAILED).split("--- fg")[0]
    assert "TBD" in widget("list", snap) and "time moved" not in widget("list", snap)
    rows = [dict(r) for r in snap.facts["launches"]]
    rows[0]["was"] = rows[0]["net"] - 1800
    slipped = Snapshot(facts={**snap.facts, "launches": rows})
    assert "(was Wed 23 Sep 13:" in widget("next", slipped)
    assert "* time moved" in widget("list", slipped)
    assert "waiting" in widget("next", Snapshot(facts={}), w=40, h=8)
    assert "no launch passes" in widget("list", Snapshot(facts={**snap.facts, "launches": [], "filtered": "x"}))


@pytest.mark.parametrize("name", ["next", "list"])
async def test_golden(fake, name):
    snap = await poll(fake)
    check_golden(f"launches_{name}", LaunchesPlugin.widgets[name](), view_of(snap, now=NOW), GOLDEN_SIZES)


async def test_unreachable_malformed_and_the_problem_appears_and_clears(fake):
    h = Harness(LaunchesPlugin(now=Clock()), {"url": "http://127.0.0.1:1/2.3.0"}, interval=900.0)
    with pytest.raises(OSError):                      # unreachable
        await h.plugin.poll(h.ctx)
    await h.sessions.close()
    fake.body = '{"detail": "no list"}'               # malformed
    with pytest.raises(ValueError):
        await poll(fake)
    fake.body = None
    clock = Clock()
    h = make(fake, clock, notice_minutes=60)          # the notice appears and clears after liftoff
    try:
        assert [i.key for i in (await h.plugin.poll(h.ctx)).items] == ["next"]
        clock.t += 3600
        assert (await h.plugin.poll(h.ctx)).items == ()
    finally:
        await h.sessions.close()


async def test_the_key_never_leaks(fake, caplog):
    marker = "marker-secret-4417"
    with caplog.at_level(logging.DEBUG):
        snap = await poll(fake, secrets={"api_key": marker})
        fake.status = 500
        h = make(fake, secrets={"api_key": marker})
        with pytest.raises(PoliteError) as e:
            await h.plugin.poll(h.ctx)
        await h.sessions.close()
    assert marker not in str(snap) + caplog.text + str(e.value)


# ---- found in review ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("abbrev,net,long,short", [
    ("M", "2027-03-31T00:00:00Z", "March 2027", "Mar 2027"),
    ("Q1", "2027-01-31T00:00:00Z", "Q1 2027", "Q1 2027"),
    ("Q4", "2027-12-31T00:00:00Z", "Q4 2027", "Q4 2027"),
    ("H1", "2027-06-30T00:00:00Z", "1st half 2027", "1st half 2027"),
    ("H2", "2027-12-31T00:00:00Z", "2nd half 2027", "2nd half 2027"),
    ("FY", "2027-06-30T00:00:00Z", "2027", "2027"),
])
async def test_a_quarter_is_not_shown_as_a_month(fake, abbrev, net, long, short):
    fake.rows = [{**fake.rows[0], "net": net, "net_precision": {"abbrev": abbrev}}]
    snap = await poll(fake)
    (x,) = M.model(view_of(snap, now=NOW), NOW).launches
    assert M.when_text(x, "America/New_York", "24h") == long
    assert M.countdown(x, NOW) == ("", short, "no launch date yet")
    assert long in widget("next", snap) and short in widget("list", snap)


def test_a_day_keeps_its_date_west_of_greenwich():
    x = one(precision="day", net=datetime(2026, 10, 2, tzinfo=timezone.utc).timestamp())
    assert M.when_text(x, "America/Los_Angeles", "24h") == "Fri 2 Oct, time open"
    assert M.launch_day(x, "America/Los_Angeles").day == 2


async def test_launches_of_the_last_day_are_left_out(fake):
    fake.rows.insert(0, {**fake.rows[0], "id": "gone", "name": "Old One | Done", "net": "2026-09-23T01:00:00Z",
                         "rocket": {"configuration": {"name": "Old One"}}})
    h = make(fake)
    assert "next: Kestrel 9" in await h.plugin.test(h.ctx)
    await h.sessions.close()
    assert "Old One" not in names(await poll(fake))


async def test_a_short_outage_does_not_use_up_the_hour(fake):
    clock = Clock()
    h = make(fake, clock)
    try:
        fake.body = "<html>"
        for _ in range(40):                 # the runtime tries again and again for ten minutes
            with pytest.raises(ValueError):
                await h.plugin.poll(h.ctx)
            clock.t += 15
        assert len(fake.queries) == 3
        fake.body = None
        clock.t += 100
        assert len((await h.plugin.poll(h.ctx)).facts["launches"]) == 4
    finally:
        await h.sessions.close()
