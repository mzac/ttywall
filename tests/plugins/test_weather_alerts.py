"""weather alerts of Environment Canada and MeteoAlarm against the fake server (invented areas around 0,0)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

import ttywall.plugins._weather_alerts as wa
import ttywall.plugins.weather as weather
from tests.plugins.fakes.weather import FakeWeather, atom_entry, ca_alert
from tests.plugins.harness import Harness, render, view_of
from ttywall.plugin_api import Severity
from ttywall.plugins.weather import WeatherPlugin
from ttywall.render.term import LINUX_BLOCKS

NOW = datetime(2026, 12, 17, 14, tzinfo=timezone.utc).timestamp()


@pytest.fixture
async def wx():
    f = FakeWeather()
    await f.start()
    yield f
    await f.stop()


def harness(wx: FakeWeather, secrets: dict | None = None, interval: float = 1.0, **config) -> Harness:
    cfg = {"url": wx.url, "canada_url": wx.url, "meteoalarm_url": wx.url, **config}
    return Harness(WeatherPlugin(now=lambda: NOW), cfg, secrets={"location": "0,0", **(secrets or {})},
                   interval=interval)


async def poll(wx: FakeWeather, secrets: dict | None = None, **config):
    h = harness(wx, secrets, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def alerts(snap):
    return [i for i in snap.items if i.key.startswith("alert/")]


async def test_canada_matches_here_maps_and_sends_no_place(wx):
    wx.ca = [ca_alert(1, colour="red"), ca_alert(2, colour="orange"), ca_alert(3, kind="statement"),
             ca_alert(4, box=(10, 10, 12, 12)),  # elsewhere
             ca_alert(5, status="ended"), ca_alert(6, expires="2026-12-17T13:00:00.000Z")]
    snap = await poll(wx, alerts="canada")
    assert [i.severity for i in alerts(snap)] == [Severity.CRIT, Severity.WARN, Severity.INFO]
    first = alerts(snap)[0]
    assert first.title == "Synthetic warning 1" and first.since
    assert "Node1 County - ECCC, issued 17 Dec 12:00 UTC" in first.detail
    assert snap.facts["alerts"] == 3 and "Environment and Climate Change Canada" in snap.facts["alerts_source"]
    q = [p for _, p in wx.requests if p.startswith("/collections")]
    assert len(q) == 1 and "bbox" not in q[0] and "0.0000" not in q[0]
    assert all(m == "GET" for m, _ in wx.requests) and wx.violations == []


async def test_canada_french_update_replacement_and_paging(wx, monkeypatch):
    monkeypatch.setattr(wa, "CANADA_PAGE", 2)
    old = ca_alert(1, colour="yellow", published="2026-12-17T08:00:00.000Z")
    new = ca_alert(1, colour="orange", status="continued")
    wx.ca = [ca_alert(9, box=(10, 10, 12, 12)), old, new]
    snap = await poll(wx, alerts="canada", alert_language="fr")
    (a,) = alerts(snap)
    assert a.severity is Severity.WARN and a.title == "Avertissement synthetique 1" and "Comte Node1" in a.detail
    key = a.key
    wx.ca = [ca_alert(1, colour="orange", status="ended")]  # cancelled
    assert alerts(await poll(wx, alerts="canada")) == []
    wx.ca = [ca_alert(1, colour="red", published="2026-12-17T13:00:00.000Z")]
    assert alerts(await poll(wx, alerts="canada"))[0].key == key  # same alert, same key: an ack survives an update
    wx.ca = [ca_alert(1, status="changed_from"), ca_alert(2)]
    assert [i.title for i in alerts(await poll(wx, alerts="canada"))] == ["Synthetic warning 2"]
    wx.ca = [ca_alert(1, status="changed_from"), ca_alert(2, published="2026-12-17T08:00:00.000Z")]
    assert len(alerts(await poll(wx, alerts="canada"))) == 2  # an older, unrelated alert hides nothing
    for pair in (("issued", "ended"), ("ended", "issued")):  # upgraded: both messages carry the same time
        wx.ca = [ca_alert(1, status=s) for s in pair]
        assert len(alerts(await poll(wx, alerts="canada"))) == 1
    wx.ca = [ca_alert(1, status="changed_from")]
    assert len(alerts(await poll(wx, alerts="canada"))) == 1


def test_polygons_holes_and_junk():
    ring = [[-2, -2], [2, -2], [2, 2], [-2, 2], [-2, -2]]
    hole = [[-1, -1], [1, -1], [1, 1], [-1, 1], [-1, -1]]
    assert wa.contains({"type": "Polygon", "coordinates": [ring]}, 0, 0)
    assert not wa.contains({"type": "Polygon", "coordinates": [ring, hole]}, 0, 0)
    assert wa.contains({"type": "MultiPolygon", "coordinates": [[hole], [ring, hole]]}, 1.5, 0)
    for junk in (None, {}, {"type": "Point", "coordinates": [0, 0]}, {"type": "Polygon", "coordinates": [[1, 2]]}):
        assert not wa.contains(junk, 0, 0)


async def test_meteoalarm_area_colours_updates_and_expiry(wx):
    wx.atom = [atom_entry(1, colour="Red", severity="Minor"), atom_entry(2, severity="Minor"),
               atom_entry(3, colour="Green"), atom_entry(4, area="Node2 Hills", code="XX002"),
               atom_entry(5, expires="2026-12-17T13:00:00+00:00"), atom_entry(6, status="Test"),
               atom_entry(7, colour="Orange"),
               atom_entry(7, message_type="Cancel", sent="2026-12-17T13:00:00+00:00")]
    cfg = {"alerts": "meteoalarm", "alert_country": "austria"}
    snap = await poll(wx, {"alert_area": "xx001"}, **cfg)
    assert [i.severity for i in alerts(snap)] == [Severity.CRIT, Severity.INFO]
    a = alerts(snap)[0]
    assert "GeoSphere Austria, meteoalarm.org, issued 17 Dec 12:00 UTC" in a.detail
    assert snap.facts["alerts_source"] == "GeoSphere Austria, www.meteoalarm.org"
    paths = [p for _, p in wx.requests if p.startswith("/feeds")]
    assert paths == ["/feeds/meteoalarm-legacy-atom-austria"]  # neither the place nor the area is sent
    # by area name, several areas; an update replaces the earlier message of the same warning
    wx.atom = [atom_entry(1, event="storm"), atom_entry(1, event="storm", colour="Orange", message_type="Update",
                                                        sent="2026-12-17T13:00:00+00:00"),
               atom_entry(2, area="Node2 Hills", code="XX002")]
    snap = await poll(wx, {"alert_area": "node1 valley; Node2 Hills"}, **cfg)
    assert [i.severity for i in alerts(snap)] == [Severity.WARN, Severity.INFO]
    wx.atom = []
    assert alerts(await poll(wx, {"alert_area": "XX001"}, **cfg)) == []


async def test_meteoalarm_long_area_names_match_and_stay_apart(wx):
    base = "Node1 Synthetic District with a Very Long Official Name - the "
    wx.atom = [atom_entry(1, area=base + "eastern part"), atom_entry(1, area=base + "western part")]
    cfg = {"alerts": "meteoalarm", "alert_country": "germany"}
    (a,) = alerts(await poll(wx, {"alert_area": base + "western part"}, **cfg))
    assert "western part" in a.detail
    assert len(alerts(await poll(wx, {"alert_area": "XX001"}, **cfg))) == 2


async def test_source_test_reports_an_alert_failure(wx):
    h = harness(wx, alerts="meteoalarm", alert_country="austria")
    try:
        assert "alert_area secret is not set" in await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()


async def test_meteoalarm_key_survives_an_update_that_moves_the_onset(wx):
    cfg, area = {"alerts": "meteoalarm", "alert_country": "austria"}, {"alert_area": "XX001"}
    wx.atom = [atom_entry(1)]
    (a,) = alerts(await poll(wx, area, **cfg))
    later = dict(sent="2026-12-17T13:00:00+00:00", onset="2026-12-17T13:00:00+00:00")
    wx.atom = [atom_entry(1), atom_entry(1, message_type="Update", **later),
               atom_entry(1, sent="2026-12-17T13:30:00+00:00", expires="2026-12-17T13:45:00+00:00")]  # over already
    (b,) = alerts(await poll(wx, area, **cfg))
    assert b.key == a.key and "issued 17 Dec 13:00" in b.detail
    wx.atom = [atom_entry(1), atom_entry(1, onset="2026-12-18T06:00:00+00:00")]  # in force, and a second period
    both = alerts(await poll(wx, area, **cfg))
    assert len(both) == 2 and sum("from 18 Dec 06:00 UTC" in i.detail for i in both) == 1
    wx.atom = [atom_entry(1), atom_entry(1, message_type="Cancel", **later)]
    assert alerts(await poll(wx, area, **cfg)) == []


async def test_one_missed_answer_keeps_the_alerts_for_a_while(wx):
    clock = [NOW]
    h = harness(wx, alerts="canada")
    h.plugin._now = lambda: clock[0]
    try:
        wx.ca = [ca_alert(1)]
        assert len(alerts(await h.plugin.poll(h.ctx))) == 1
        wx.ca_status = 503
        clock[0] += 300
        snap = await h.plugin.poll(h.ctx)
        assert len(alerts(snap)) == 1 and snap.items[-1].key == "alerts" and "503" in snap.facts["alerts_error"]
        clock[0] += 300
        assert alerts(await h.plugin.poll(h.ctx)) == []
    finally:
        await h.sessions.close()


async def test_failures_keep_the_weather_and_flag_alerts(wx, monkeypatch):
    ma = {"alerts": "meteoalarm", "alert_country": "austria"}
    area = {"alert_area": "XX001"}

    async def error(secrets, **config) -> str:
        snap = await poll(wx, secrets, **config)
        assert snap.items[0].severity is Severity.OK and snap.items[-1].severity is Severity.UNKNOWN
        return snap.facts["alerts_error"]

    assert "alert_area" in await error(None, **ma)
    wx.atom_status = wx.ca_status = 503
    assert "503" in await error(area, **ma)
    assert "503" in await error(None, alerts="canada")
    wx.atom_status = wx.ca_status = None
    for raw in ("not xml", "<html/>", '<!DOCTYPE x [<!ENTITY a "b">]><feed/>'):
        wx.atom_raw = raw
        assert "unexpected" in await error(area, **ma)
    for raw in ("{}", "nope", '{"features": 3}', "[" * 200_000):
        wx.ca_raw = raw
        assert "unexpected" in await error(None, alerts="canada")
    monkeypatch.setattr(wa, "METEOALARM_MAX_BYTES", 10)
    assert "larger than" in await error(area, **ma)
    assert "could not be reached" in await error(None, alerts="canada", canada_url="http://127.0.0.1:1")
    assert "XX001" not in str((await poll(wx, area, **ma)).facts)


async def test_hostile_text_is_cleaned(wx):
    wx.atom = [atom_entry(1, title="Yellow \x85bad\u202e title " + "x" * 500, event="e\u2028vent")]
    a = alerts(await poll(wx, {"alert_area": "XX001"}, alerts="meteoalarm", alert_country="austria"))[0]
    assert a.detail.isprintable() and a.title == "e vent" and len(a.detail) <= 300 and a.detail.endswith("issued 17 Dec 12:00 UTC")


async def test_alerts_are_reread_between_weather_polls(wx, monkeypatch):
    monkeypatch.setattr(weather, "ALERT_EVERY", 0.05)
    wx.ca = [ca_alert(1)]
    h = harness(wx, interval=0.4, alerts="canada")
    h.start()
    try:
        await h.until(lambda: len(h.snaps) >= 1)
        wx.ca = []
        await h.until(lambda: h.last.facts["alerts"] == 0)
        assert sum(p.startswith("/v1/forecast") for _, p in wx.requests) == 1
        await h.until(lambda: sum(p.startswith("/v1/forecast") for _, p in wx.requests) >= 2)
    finally:
        await h.stop()


async def test_widget_shows_the_attribution(wx):
    wx.ca = [ca_alert(1)]
    view = view_of(await poll(wx, alerts="canada"))
    for w, hgt in ((30, 6), (40, 8), (160, 45), (240, 67)):
        render(WeatherPlugin.widgets["current"]({}), view, w, hgt, LINUX_BLOCKS)
    out = str(render(WeatherPlugin.widgets["current"]({}), view, 100, 20, LINUX_BLOCKS))
    assert "1 weather alert" in out and "Environment and Climate Change Canada" in out


def test_country_is_required_for_meteoalarm():
    assert WeatherPlugin.check_config({"alerts": "meteoalarm"})[0] == ["alert_country"]
    assert WeatherPlugin.check_config({"alerts": "meteoalarm", "alert_country": "spain"}) is None
    assert WeatherPlugin.check_config({"alerts": "canada"}) is None
