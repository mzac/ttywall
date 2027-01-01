"""sky plugin: no network, documentation places only (0 N 0 E, 45 N, 45 S, high latitudes on the Greenwich meridian)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core import astro, skycatalogue as cat
from ttywall.core.state import Snapshot
from ttywall.plugin_api import Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.sky import SkyPlugin, moons_row, night_window, parse_targets, curve_range
from ttywall.render.term import LINUX


def epoch(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


NOW = epoch("2027-02-10 16:50")
TARGETS = ["M 42", "m45", "NGC 2237", {"name": "My comet", "ra": "10 0 0", "dec": "+20 30"}]


def no_network(*a, **k):
    raise AssertionError("the sky source has no network access")


async def poll(place="45,0", now=NOW, **config):
    h = Harness(SkyPlugin(now=lambda: now), config, secrets={"location": place} if place else {})
    h.ctx._http_factory = no_network
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def plain(snap) -> str:
    return json.dumps(dict(snap.facts), default=dict) + json.dumps([i.__dict__ for i in snap.items], default=str)


def test_schema_and_targets_are_checked_on_write():
    jsonschema.Draft202012Validator.check_schema(SkyPlugin.config_schema)
    validate_options(SkyPlugin, {"id": "s", "type": "sky", "targets": TARGETS, "min_altitude": 20, "dark": "nautical"})
    for bad in ({"dark": "civil"}, {"min_altitude": 90}, {"location": "0,0"}, {"targets": ["M 111"]},
                {"targets": [{"name": "x", "ra": 25, "dec": 0}]}, {"targets": [{"name": "x", "ra": 1, "dec": "north"}]},
                {"targets": [{"name": "x", "ra": 1}]},
                {"targets": [{"name": "x", "ra": "5 75", "dec": 0}]}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(SkyPlugin, {"id": "s", "type": "sky", **bad})
    assert "location" in SkyPlugin.secrets


def test_catalogue_and_targets():
    assert [t.id for t in cat.CATALOGUE[:110]] == [f"M {i}" for i in range(1, 111)]
    assert len({t.id for t in cat.CATALOGUE}) == len(cat.CATALOGUE)
    assert all(t.type in cat.TYPES and 0 <= t.ra < 360 and -90 <= t.dec <= 90 for t in cat.CATALOGUE)
    assert cat.find("messier 31").name == "Andromeda Galaxy" and cat.find("ngc 884").id == "NGC 869"
    assert cat.find("IC 434") is None
    assert [t["id"] for t in parse_targets([{"name": "m 13"}])] == ["M 13"]       # a row of the form with only a name
    got = parse_targets(["M 42", "m42", {"name": "C/x", "ra": 5.5, "dec": "-05 30"}])
    assert [t["id"] for t in got] == ["M 42", "C/x"]
    assert got[1]["ra"] == pytest.approx(82.5) and got[1]["dec"] == pytest.approx(-5.5)


async def test_a_winter_night():
    snap = await poll(targets=TARGETS, timezone="UTC", bortle=4)
    f = snap.facts
    order = ["sunset", "civil_end", "nautical_end", "astro_end", "astro_start", "nautical_start", "civil_start", "sunrise"]
    assert [f[k] for k in order] == sorted(f[k] for k in order)
    assert f["dark_kind"] == "astronomical" and f["dark_start"] == f["astro_end"] and f["dark_end"] == f["astro_start"]
    assert 0 < f["moonfree_hours"] < f["dark_hours"] and f["sun_state"] == "normal" and f["bortle"] == 4
    ids = [t["id"] for t in f["targets"]]
    assert ids[:4] == ["M 42", "M 45", "NGC 2244", "My comet"] and len(ids) == 8
    for t in f["targets"]:
        assert "ra" not in t and len(t["curve"]["alt"]) > 50
        if t["suggested"]:
            assert t["hours"] >= 1 and t["best_alt"] >= 30
    m42 = f["targets"][0]
    assert f["dark_start"] <= m42["best"] == m42["transit"] <= f["dark_end"] and m42["best_alt"] == 40
    assert [p["id"] for p in f["planets"]] == ["Mercury", "Venus", "Mars", "Jupiter", "Saturn"]
    assert all(d["alt"] > 0 and 0 <= d["az"] < 360 and 0 <= d["ra"] < 360 and -90 <= d["dec"] <= 90 for d in f["sky"]) and len(f["jupiter_moons"]) == 4
    assert snap.items == ()


async def test_options_planets_suggestions_and_dark():
    f = (await poll(planets=False, suggest=False)).facts
    assert f["planets"] == () or list(f["planets"]) == []
    assert not f["targets"]
    f = (await poll(outer_planets=True, dark="nautical")).facts
    assert [p["id"] for p in f["planets"]][-2:] == ["Uranus", "Neptune"]
    assert f["dark_kind"] == "nautical" and f["dark_start"] == f["nautical_end"]


async def test_the_night_changes_at_sunrise():
    a = (await poll(now=epoch("2027-02-11 05:00"))).facts
    b = (await poll(now=epoch("2027-02-11 08:00"))).facts
    assert a["sunset"] < epoch("2027-02-11 05:00") < a["sunrise"]
    assert b["sunset"] > epoch("2027-02-11 08:00")


@pytest.mark.parametrize("lon", [180, -180, 178, -178, 176.5, -176.5, 0, 90])
def test_the_window_is_one_day_everywhere_all_year(lon):
    """Near the date line solar noon crosses 0:00 UTC during the year."""
    for k in range(0, 366 * 24, 7):
        now = epoch("2027-01-01 00:30") + k * 3600
        t0, t1 = night_window(0.0, lon, now)
        assert 86000 < t1 - t0 < 86800 and t0 - now < 6.5 * 3600 and now < t1


async def test_no_astronomical_darkness_in_a_high_summer_night():
    snap = await poll(place="54,0", now=epoch("2027-06-21 15:00"))
    f = snap.facts
    assert f["dark_kind"] == "nautical" and f["dark_wanted"] == "astronomical" and "astro_end" not in f
    text = render(SkyPlugin.widgets["night"](), view_of(snap, now=epoch("2027-06-21 15:00")), 40, 8, LINUX)
    assert "nautical only" in text
    f = (await poll(place="65,0", now=epoch("2027-06-21 15:00"))).facts
    assert f["dark_kind"] == "none" and f["dark_hours"] == 0 and "dark_start" not in f


@pytest.mark.parametrize("day,state,head", [("2027-06-21", "polar_day", "Sun does not set"),
                                            ("2027-12-21", "polar_night", "Dark in")])
async def test_polar_day_and_night(day, state, head):
    now = epoch(day + " 13:00")
    snap = await poll(place="80,0", now=now)
    assert snap.facts["sun_state"] == state and "sunset" not in snap.facts and "sunrise" not in snap.facts
    for name in SkyPlugin.widgets:
        out = render(SkyPlugin.widgets[name](), view_of(snap, now=now), 40, 8, LINUX)
        if name == "night":
            assert head in out


@pytest.mark.parametrize("day", range(1, 9))
async def test_dark_from_noon_to_noon_reads_dark_all_day(day):
    now = epoch(f"2027-12-{day + 14} 13:00")
    snap = await poll(place="90,0", now=now)
    assert snap.facts["dark_start"] == snap.facts["night_start"] and snap.facts["dark_end"] == snap.facts["night_end"]
    assert "Dark all day" in render(SkyPlugin.widgets["night"](), view_of(snap, now=now), 40, 8, LINUX)


async def test_times_are_shown_in_the_site_zone_across_a_clock_change():
    # Europe/London goes to summer time on 2027-03-28 at 01:00 UTC, inside the night
    now = epoch("2027-03-27 16:00")
    snap = await poll(now=now, timezone="Europe/London")
    f = snap.facts
    out = render(SkyPlugin.widgets["night"](), view_of(snap, now=now), 60, 8, LINUX)

    def hm(t, shift):
        return datetime.fromtimestamp(round(t / 60) * 60 + shift, timezone.utc).strftime("%H:%M")

    assert f"Dark {hm(f['dark_start'], 0)} - {hm(f['dark_end'], 3600)}" in out
    twelve = render(SkyPlugin.widgets["night"]({"hour_format": "12h"}), view_of(snap, now=now), 60, 8, LINUX)
    assert "p - " in twelve


async def test_hour_labels_in_a_half_hour_zone():
    snap = await poll(place="25,80", now=epoch("2027-02-10 11:00"), targets=["M 42"], suggest=False, timezone="Asia/Kolkata")
    out = render(SkyPlugin.widgets["altitude"](), view_of(snap, now=NOW), 160, 12, LINUX).splitlines()[11]
    first, last = curve_range(snap.facts)                # sunset to sunrise: what the box draws
    t = epoch("2027-02-10 14:30")                                             # 20:00 there
    assert out.index("20") == 3 + int((t - first) / (last - first) * 157)


async def test_darkness_item_appears_and_clears():
    start = (await poll()).facts["dark_start"]
    snap = await poll(now=start - 600, notify_dark_minutes=15)
    assert [(i.key, i.severity, i.detail) for i in snap.items] == [("dark/soon", Severity.INFO, "dark in 10 min")]
    assert not (await poll(now=start - 3600, notify_dark_minutes=15)).items
    assert not (await poll(now=start + 60, notify_dark_minutes=15)).items


async def test_no_source_so_no_requests_and_a_malformed_setup_is_loud(caplog):
    """Nothing to reach: there is no wrong password (never an AuthError) and no unreachable server, and nothing but the
    options and the location to be malformed. ``violations`` of the read-only rule would need a request."""
    violations: list[str] = []
    h = Harness(SkyPlugin(now=lambda: NOW), {"targets": ["M 999"]}, secrets={"location": "45,0"})
    h.ctx._http_factory = lambda *a, **k: violations.append("http")
    with pytest.raises(ValueError, match="not in ttywall's table"):     # malformed targets
        await h.plugin.poll(h.ctx)
    await h.sessions.close()
    assert violations == []


async def test_location_is_needed_and_never_published(caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ValueError, match="location"):
        await poll(place=None)
    with pytest.raises(ValueError) as e:
        await poll(place="ZZSECRET,1")
    assert "ZZSECRET" not in str(e.value)
    snap = await poll(place="45.123456,7.654321")
    blob = plain(snap) + caplog.text
    assert "123456" not in blob and "654321" not in blob   # the leak marker
    assert "45.12" not in blob and "7.65" not in blob
    # the times are those of a rounded position: nobody can work out the place itself from them
    assert plain(await poll(place="45.123456,7.654321")) == plain(await poll(place="45.08,7.66"))


async def test_test_button_and_cache():
    h = Harness(SkyPlugin(now=lambda: NOW), {}, secrets={"location": "JJ00aa"})
    h.ctx._http_factory = no_network
    assert "dark tonight" in await h.plugin.test(h.ctx)
    night = h.plugin._night
    await h.plugin.poll(h.ctx)
    assert h.plugin._night is night
    await h.sessions.close()


def test_moons_row():
    moons = [{"x": 5.9, "hidden": False}, {"x": -9.4, "hidden": False}, {"x": 0.3, "hidden": True},
             {"x": -26.4, "hidden": False}]
    row = moons_row(moons, 55)
    assert len(row) == 55 and row[27] == "O" and row.index("4") < row.index("2") < row.index("O") < row.index("1")
    assert "3" not in row


async def test_widget_golden_frames():
    start = (await poll(place="40,0")).facts["dark_start"]
    soon = await poll(place="40,0", now=start - 600, notify_dark_minutes=15)
    check_golden("sky_problems", SkyPlugin.widgets["problems"]({}), view_of(soon, now=start - 600))
    snap = await poll(place="40,0", targets=TARGETS, timezone="UTC")
    for name in ("night", "targets", "planets", "altitude", "tonight"):
        check_golden(f"sky_{name}", SkyPlugin.widgets[name]({}), view_of(snap, now=NOW))


def test_widgets_survive_empty_and_tiny_views():
    for name in ("night", "targets", "planets", "altitude"):
        for w, h in ((40, 8), (10, 2), (1, 1), (0, 0)):
            render(SkyPlugin.widgets[name]({}), view_of(Snapshot()), w, h, LINUX)


async def test_widgets_survive_tiny_boxes_with_data():
    snap = await poll(targets=TARGETS)
    for name in ("night", "targets", "planets", "altitude"):
        for w, h in ((24, 4), (12, 3), (8, 2), (1, 1), (0, 0)):
            render(SkyPlugin.widgets[name]({}), view_of(snap, now=NOW), w, h, LINUX)
