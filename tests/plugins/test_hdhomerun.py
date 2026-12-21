"""hdhomerun plugin against the fake tuner (synthetic data only)."""

from __future__ import annotations

import logging

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.hdhomerun import FakeHdHomeRun
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.hdhomerun import HdHomeRunPlugin

NOW = 1_800_000_000.0


async def poll(fake, **config):
    plugin = HdHomeRunPlugin()
    h = Harness(plugin, {"url": fake.url, **config})
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def hd():
    f = FakeHdHomeRun()
    await f.start()
    yield f
    await f.stop()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(HdHomeRunPlugin.config_schema)
    validate_options(HdHomeRunPlugin, {"id": "a", "type": "hdhomerun", "url": "http://tuner.example.net"})
    for bad in ({"id": "a", "type": "hdhomerun"},
                {"id": "a", "type": "hdhomerun", "url": "http://x", "quality_warn": 101},
                {"id": "a", "type": "hdhomerun", "url": "http://x", "severity": {"upgrade": "boom"}},
                {"id": "a", "type": "hdhomerun", "url": "http://x", "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(HdHomeRunPlugin, bad)
    assert HdHomeRunPlugin.api == 1 and not HdHomeRunPlugin.secrets


async def test_healthy(hd):
    snap = await poll(hd)
    k = by_key(snap)
    assert all(i.severity is Severity.OK for i in snap.items)
    assert k["tuner0/signal"].detail.startswith("5.1 KEX1")
    assert k["tuner1/signal"].detail == "idle" and k["firmware"].detail == "20250101"
    f = snap.facts
    assert f["tuners_in_use"] == 1 and f["tuners_total"] == 4 and f["model"] == "HDVR-4US"
    assert f["tuners"][0]["mbps"] == 19.4 and f["scan"]["running"] is False
    assert "TargetIP" not in str(f) and "192.0.2.77" not in str(f)


async def test_firmware_upgrade_available_appears_and_clears(hd):
    hd.discover["UpgradeAvailable"] = "20250601"
    k = by_key(await poll(hd))
    assert k["firmware"].severity is Severity.INFO and "20250601" in k["firmware"].detail
    assert by_key(await poll(hd, severity={"upgrade": "warn"}))["firmware"].severity is Severity.WARN
    del hd.discover["UpgradeAvailable"]
    assert by_key(await poll(hd))["firmware"].severity is Severity.OK


async def test_poor_signal_on_active_tuner_only(hd):
    hd.status[0]["SignalQualityPercent"] = 30
    k = by_key(await poll(hd))
    assert k["tuner0/signal"].severity is Severity.WARN and "quality 30%" in k["tuner0/signal"].detail
    hd.status[0].update(SignalQualityPercent=100, SignalStrengthPercent=20)
    assert by_key(await poll(hd))["tuner0/signal"].severity is Severity.WARN
    assert by_key(await poll(hd, strength_warn=10))["tuner0/signal"].severity is Severity.OK
    hd.status[0] = {"Resource": "tuner0"}  # tuner released: the warning clears
    k = by_key(await poll(hd))
    assert k["tuner0/signal"].severity is Severity.OK and k["tuner0/signal"].detail == "idle"


async def test_lineup_scan_state_and_missing_lineup(hd):
    hd.lineup = {"ScanInProgress": 1, "Progress": 42, "Found": 7, "Source": "Cable"}
    s = (await poll(hd)).facts["scan"]
    assert s == {"running": True, "progress": 42, "found": 7, "source": "Cable"}
    hd.lineup = None  # 404: older models
    assert "scan" not in (await poll(hd)).facts


async def test_errors(hd, caplog):
    caplog.set_level(logging.DEBUG)
    for path in ("/discover.json", "/status.json"):
        for raw in ("<html>x</html>", "[1]" if path == "/discover.json" else '{"a": 1}', "{}"):
            hd.raw = {path: raw}
            with pytest.raises(ValueError):
                await poll(hd)
        hd.raw = {}
        hd.status_override = {path: 503}
        with pytest.raises(ConnectionError, match="503"):
            await poll(hd)
        hd.status_override = {}


async def test_read_only_and_test_method(hd):
    await poll(hd)
    plugin = HdHomeRunPlugin()
    h = Harness(plugin, {"url": hd.url})
    try:
        assert await plugin.test(h.ctx) == "connected; HDVR-4US, firmware 20250101, 4 tuners"
    finally:
        await h.sessions.close()
    assert hd.violations == [] and {m for m, _ in hd.requests} == {"GET"}


async def test_widget_golden_frames(hd):
    hd.status[1] = {"Resource": "tuner1", "VctNumber": "7.1", "VctName": "KWB2", "Frequency": 569000000,
                    "SignalStrengthPercent": 35, "SignalQualityPercent": 55, "SymbolQualityPercent": 90,
                    "NetworkRate": 4000000}
    hd.discover["UpgradeAvailable"] = "20250601"
    view = view_of(await poll(hd), now=NOW)
    for wn in ("summary", "tuners", "problems"):
        check_golden(f"hdhomerun_{wn}", HdHomeRunPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(hd):
    from ttywall.render.term import LINUX

    snap = await poll(hd)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in HdHomeRunPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
        render(HdHomeRunPlugin.widgets["tuners"]({"only_active": True}), view, 80, 24, LINUX)


async def test_unreachable_raises(hd):
    await hd.stop()
    with pytest.raises(aiohttp.ClientError):
        await poll(hd)


async def test_auth_failed_by_a_proxy_is_not_retried_quickly_and_nothing_leaks(hd, caplog):
    caplog.set_level(logging.DEBUG)
    hd.status_override = {"/discover.json": 401}
    with pytest.raises(AuthError):  # -> auth_failed
        await poll(hd)
    assert "wrong-marker-secret-9999" not in caplog.text


async def test_odd_tuner_entries_and_configured_floors_in_the_widget(hd):
    from ttywall.render.term import LINUX

    hd.status[0] = {"Resource": "tuner0", "VctNumber": "", "Frequency": 0, "SignalStrengthPercent": None}
    hd.status[1] = {"Resource": "tuner0", "VctName": "DUP"}  # a repeated resource is counted once
    hd.status[2] = {"Resource": "tuner2", "VctNumber": "9.1", "SignalStrengthPercent": 50,
                    "SignalQualityPercent": 70}
    snap = await poll(hd, strength_warn=60)
    k = by_key(snap)
    assert k["tuner0/signal"].detail == "-, strength -, quality -"
    assert "None" not in str([i.detail for i in snap.items])
    assert [t["name"] for t in snap.facts["tuners"]] == ["tuner0", "tuner2", "tuner3"]
    assert k["tuner2/signal"].severity is Severity.WARN and snap.facts["strength_warn"] == 60
    text, fg = render(HdHomeRunPlugin.widgets["tuners"]({}), view_of(snap), 40, 8, LINUX).split("--- fg\n")
    lines, colours = text.split("\n"), fg.split("\n")
    r = next(i for i, ln in enumerate(lines) if "9.1" in ln)
    col = lines[r].index("50%")
    assert colours[r][col] == "3"  # yellow: below the configured 60, not the default 40
