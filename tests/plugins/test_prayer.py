"""prayer plugin (#814): the calculation against published times, the timetable, the widgets. No network. The places
are synthetic or a city centre; the position is never part of what is published."""
from __future__ import annotations

import json
import logging
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from ttywall.core.state import Severity, Snapshot, SourceState
from ttywall.plugin_api import AuthError, Context
from ttywall.settings.secrets import NeedsReentry
from ttywall.plugins import _prayer as P
from ttywall.plugins.base import validate_options
from ttywall.plugins.prayer import PrayerPlugin
from ttywall.render import prayermodel as M
from ttywall.render.term import LINUX, LINUX_BLOCKS, XTERM

GOLDEN_SIZES = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))
NOW = datetime(2026, 10, 20, 13, 25, tzinfo=timezone.utc).timestamp()      # a Tuesday
SECRET = {"location": "45.1234,1.4321"}
PUBLISHED = json.loads((Path(__file__).parent / "fixtures" / "prayer" / "published.json").read_text())


def minutes(text: str) -> int:
    h, m = text.split(":")
    return int(h) * 60 + int(m)


def check(method: str, lat: float, lon: float, tz: str, day: str, times: list[str], asr: int = 1,
          high: str = "angle") -> None:
    got, _ = P.calculate(P.Rules(P.METHODS[method], asr, high), lat, lon, date.fromisoformat(day), tz)
    for key, want in zip(P.KEYS, times):
        local = datetime.fromtimestamp(got[key], ZoneInfo(tz))
        diff = (local.hour * 60 + local.minute - minutes(want) + 720) % 1440 - 720
        assert abs(diff) <= 2, f"{method} {day} {key}: {local:%H:%M}, published {want}"


@pytest.mark.parametrize("row", PUBLISHED["aladhan"], ids=lambda r: f"{r[0]}-{r[4]}-{r[1]:g}")
def test_presets_match_an_independent_published_calculation(row):
    method, lat, lon, tz, day, school, times = row
    check(method, lat, lon, tz, day, times, 2 if school else 1)


@pytest.mark.parametrize("row", PUBLISHED["muis"]["days"], ids=lambda r: r[0])
def test_singapore_matches_the_official_timetable(row):
    lat, lon = PUBLISHED["muis"]["place"]
    check("singapore", lat, lon, "Asia/Singapore", row[0], row[1:])


def test_every_preset_is_tested():
    assert {r[0] for r in PUBLISHED["aladhan"]} == set(P.METHODS)


def test_high_latitude_rules():
    day = date(2026, 6, 21)
    none, moved = P.calculate(P.Rules(P.METHODS["mwl"], high_latitude="none"), 56.0, 10.0, day, "UTC")
    assert none["fajr"] is None or none["isha"] is None or not moved
    for rule, share in (("middle_of_night", 0.5), ("one_seventh", 1 / 7), ("angle", 18 / 60)):
        t, moved = P.calculate(P.Rules(P.METHODS["mwl"], high_latitude=rule), 56.0, 10.0, day, "UTC")
        assert t["fajr"] is not None and t["isha"] is not None
        night = 86400 - (t["maghrib"] - t["sunrise"])
        assert t["sunrise"] - t["fajr"] <= night * share + 120, rule
    # no sunset at all: nothing to divide, the times stay unknown
    polar, _ = P.calculate(P.Rules(P.METHODS["mwl"]), 78.0, 15.0, day, "UTC")
    assert polar["maghrib"] is None and polar["isha"] is None and polar["dhuhr"] is not None


def test_ramadan_isha_and_adjust_and_hijri():
    rules = P.Rules(P.METHODS["umm_al_qura"])
    for day, minutes_after in ((date(2027, 2, 20), 120), (date(2027, 4, 20), 90)):
        t, _ = P.calculate(rules, 30.0, 45.0, day, "UTC")
        assert t["isha"] - t["maghrib"] == minutes_after * 60
    plain, _ = P.calculate(P.Rules(P.METHODS["mwl"]), 45.0, 1.0, date(2026, 10, 20), "UTC")
    moved, _ = P.calculate(P.Rules(P.METHODS["mwl"], adjust={"asr": 3, "sunrise": -2}), 45.0, 1.0,
                           date(2026, 10, 20), "UTC")
    assert moved["asr"] - plain["asr"] == 180 and moved["sunrise"] - plain["sunrise"] == -120
    assert all(v % 60 == 0 for v in plain.values())
    assert P.hijri(date(2026, 10, 20)) == (8, 5, 1448)


TABLE = ["date,fajr,sunrise,dhuhr,asr,maghrib,isha",
         "2026-10-20,05:00,06:22,13:00,15:00,17:10,18:40",
         "2026-10-21,05:01,,,15:00,,"]


def test_timetable_wins_and_a_missing_day_is_calculated():
    table = P.parse_timetable(TABLE)
    tz = ZoneInfo("UTC")
    rules = P.Rules(P.METHODS["mwl"], adjust={"fajr": 30})
    d = P.day_of(rules, (45.0, 1.0), table, date(2026, 10, 20), tz, {})
    assert d["times"]["fajr"] == P.local_epoch(date(2026, 10, 20), 300, tz) and len(d["from_table"]) == 6
    part = P.day_of(rules, (45.0, 1.0), table, date(2026, 10, 21), tz, {})
    assert part["from_table"] == ["fajr", "asr"] and part["times"]["maghrib"] is not None
    missing = P.day_of(rules, (45.0, 1.0), table, date(2026, 10, 22), tz, {})
    assert missing["from_table"] == [] and missing["times"]["fajr"] is not None
    without = P.day_of(rules, None, table, date(2026, 10, 22), tz, {})
    assert set(without["times"].values()) == {None}
    # without a header, and with semicolons; Isha after midnight belongs to the night that follows
    t = P.parse_timetable(["2026-06-21;02:00;03:30;12:00;16:00;22:00;00:30"])
    late = P.day_of(rules, None, t, date(2026, 6, 21), tz, {})
    assert late["times"]["isha"] - late["times"]["maghrib"] == 150 * 60


@pytest.mark.parametrize("line,word", [("20.10.2026,05:00", "date"), ("2026-10-20,25:00", "time"),
                                       ("2026-10-20,06:00,05:00", "order"), ("2026-10-20,,,,,,,05:00", "cells")])
def test_bad_timetables_name_the_line_and_never_quote_it(line, word):
    with pytest.raises(P.TimetableError) as e:
        P.parse_timetable(["# ours", line])
    assert e.value.row == 1 and word in str(e.value) and line not in str(e.value)
    assert PrayerPlugin.check_config({"timetable": ["# ours", line]})[0] == ("timetable", 1)


def test_options():
    ok = {"id": "p", "type": "prayer", "timezone": "UTC", "adjust": [{"prayer": "asr", "minutes": 2}],
          "congregation": [{"prayer": "jumuah", "time": "13:15"}, {"prayer": "maghrib", "time": "+5"}]}
    validate_options(PrayerPlugin, ok)
    for bad in ({"timezone": None}, {"method": "moon"}, {"method": "custom"}, {"method": "custom", "fajr_angle": 18},
                {"fajr_angle": 18}, {"congregation": [{"prayer": "fajr", "time": "25:00"}]},
                {"adjust": [{"prayer": "asr", "minutes": 1}] * 2}):
        with pytest.raises(Exception):
            validate_options(PrayerPlugin, {**ok, **bad})
    validate_options(PrayerPlugin, {**ok, "method": "custom", "fajr_angle": 17.5, "isha_minutes": 75})


def harness(at: float = NOW, secrets=SECRET, **config) -> Harness:
    return Harness(PrayerPlugin(now=lambda: at), {"timezone": "UTC", **config}, secrets=secrets)


async def snapshot(at: float = NOW, secrets=SECRET, **config) -> Snapshot:
    h = harness(at, secrets, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


JOINS = [{"prayer": "fajr", "time": "05:15"}, {"prayer": "asr", "time": "15:15"}, {"prayer": "maghrib", "time": "+5"},
         {"prayer": "jumuah", "time": "13:15"}]


async def test_next_prayer_countdown_and_the_announcement():
    snap = await snapshot(congregation=JOINS, place="Example Town", notify_before=90)
    m = M.model(view_of(snap, now=NOW), NOW)
    assert m.next.name == "Asr" and M.countdown_text(m.next.at, NOW) == "1 h 08"
    assert [r.past for r in m.rows] == [True, True, True, False, False, False]
    assert [i.severity for i in snap.items] == [Severity.INFO] and snap.items[0].title.startswith("Asr at 14:")
    assert (await snapshot(notify_before=30)).items == () and (await snapshot()).items == ()


async def test_after_isha_the_next_is_tomorrows_fajr_and_friday_has_jumuah():
    late = datetime(2026, 10, 22, 22, 0, tzinfo=timezone.utc).timestamp()      # Thursday night
    m = M.model(view_of(await snapshot(late, congregation=JOINS), now=late), late)
    assert m.next.key == "fajr" and m.next.tomorrow and m.next.at > late and m.next.today < late
    friday = datetime(2026, 10, 23, 9, 0, tzinfo=timezone.utc).timestamp()
    m = M.model(view_of(await snapshot(friday, congregation=JOINS), now=friday), friday)
    assert m.next.name == "Jumu'ah" and datetime.fromtimestamp(m.next.meet, timezone.utc).strftime("%H:%M") == "13:15"


async def test_isha_after_midnight_is_still_the_next_one_until_it_begins():
    """In a northern summer Isha of one day begins after midnight: the new day must not hide it."""
    north = {"location": "56.0,0.5"}
    opts = {"timezone": "Europe/London", "congregation": [{"prayer": "isha", "time": "00:50"}], "notify_before": 120,
            "method": "custom", "fajr_angle": 18, "isha_minutes": 150}
    tz = ZoneInfo("Europe/London")
    for day, hour, key in ((20, 23, "isha"), (21, 0, "isha"), (21, 1, "fajr")):
        at = datetime(2026, 6, day, hour, 5, tzinfo=tz).timestamp()
        snap = await snapshot(at, north, **opts)
        m = M.model(view_of(snap, now=at), at)
        assert m.next.key == key and not m.next.tomorrow and snap.facts["next_prayer"].lower() == key, (day, hour)
        if key == "isha":
            begins, meet = (datetime.fromtimestamp(t, tz) for t in (m.next.at, m.next.meet))
            assert (begins.day, begins.hour) == (21, 0) and (meet.day, meet.hour, meet.minute) == (21, 0, 50)
            assert at < m.next.at <= m.next.meet


async def test_the_position_is_never_published_or_logged(caplog):
    """The marker check: no leak of the secret place."""
    caplog.set_level(logging.DEBUG)
    snap = await snapshot(place="Example Town", notify_before=120)
    h = harness()
    said = await h.plugin.test(h.ctx)
    await h.sessions.close()
    out = json.dumps([dict(snap.facts), [(i.key, i.title) for i in snap.items]]) + said + caplog.text
    for mark in ("45.12", "1.43", "1234", "4321"):
        assert mark not in out
    bad = harness(secrets={"location": "999,888"})
    with pytest.raises(ValueError) as e:
        await bad.plugin.poll(bad.ctx)
    await bad.sessions.close()
    assert "999" not in str(e.value)


async def test_without_a_place():
    with pytest.raises(ValueError):
        await snapshot(secrets={})
    snap = await snapshot(secrets={}, timetable=TABLE)
    m = M.model(view_of(snap, now=NOW), NOW)
    assert m.source == "timetable" and m.next.name == "Asr" and "timetable" in M.method_text(m)
    later = NOW + 5 * 86400
    m = M.model(view_of(await snapshot(later, secrets={}, timetable=TABLE), now=later), later)
    assert not m.rows and m.reason == "today is not in the timetable"


async def test_old_and_other_days_are_said():
    snap = await snapshot()
    m = M.model(view_of(snap, now=NOW + 3 * 86400), NOW + 3 * 86400)
    assert not m.rows and m.reason == "the times are of another day"
    failed = view_of(snap, now=NOW, state=SourceState.FAILED)
    assert M.model(failed, NOW).old
    for name in ("today", "next"):
        out = render(PrayerPlugin.widgets[name](), failed, 40, 8, LINUX)
        assert "not updated" in out and " in 1 h" not in out
        assert "waiting" in render(PrayerPlugin.widgets[name](), view_of(Snapshot(), now=NOW), 40, 8, LINUX)


async def test_small_and_12h_widgets():
    snap = await snapshot(congregation=JOINS, hour_format="12h")
    view = view_of(snap, now=NOW)
    today = render(PrayerPlugin.widgets["today"](), view, 40, 8, LINUX)
    for word in ("Fajr", "Dhuhr", "Asr", "Maghrib", "Isha", "2:3", "PM", "1 h 08"):
        assert word in today, word
    nxt = render(PrayerPlugin.widgets["next"](), view, 40, 8, XTERM)
    assert "Asr in" in nxt and "congregation 3:15 PM" in nxt


@pytest.mark.parametrize("name", ["today", "next"])
async def test_golden(name):
    snap = await snapshot(congregation=JOINS, place="Example Town")
    check_golden(f"prayer_{name}", PrayerPlugin.widgets[name](), view_of(snap, now=NOW), GOLDEN_SIZES)


async def test_no_network_a_stored_place_that_needs_re_entry_and_a_malformed_one():
    """The plugin requests nothing: ``violations`` collects every use of the HTTP session."""
    violations: list[str] = []

    def lost(cfg, name):
        raise NeedsReentry(name)

    for lookup, error in ((lost, AuthError), (lambda cfg, name: "nowhere at all", ValueError),
                          (lambda cfg, name: SECRET["location"], None)):
        ctx = Context("t1", {"id": "t1", "type": "prayer", "timezone": "UTC"}, publish=lambda s: None,
                      set_status=lambda s, e=None: None, secret_lookup=lookup,
                      http_factory=lambda *a, **k: violations.append("a request"))
        plugin = PrayerPlugin(now=lambda: NOW)
        if error:
            with pytest.raises(error):
                await plugin.poll(ctx)
        else:
            assert (await plugin.poll(ctx)).facts["calculated"]
    assert violations == []


async def test_the_announcement_problem_appears_and_clears():
    before = await snapshot(notify_before=90)
    at = M.model(view_of(before, now=NOW), NOW).next.at
    assert before.items and (await snapshot(at + 1, notify_before=90)).items == ()
