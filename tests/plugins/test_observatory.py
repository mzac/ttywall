"""observatory plugin against the fake Alpaca server and the fake PHD2 (synthetic data only)."""

from __future__ import annotations

import asyncio
import json
import logging
import math

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.observatory import SITE_MEMBERS, FakeAlpaca, FakePhd2, pointing, step
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _alpaca as al
from ttywall.plugins import _phd2
from ttywall.plugins.base import validate_options
from ttywall.plugins.observatory import ObservatoryPlugin, Pointing
from ttywall.render.term import LINUX

NOW = 1_797_544_800.0  # 2026-12-16 22:00 UTC: night
NOON = NOW + 14 * 3600
SECRET = "ZZ-marker-password-ZZ"


@pytest.fixture
async def alpaca():
    f = FakeAlpaca()
    await f.start()
    yield f
    await f.stop()
    assert f.violations == [], "the plugin sent something other than GET"


@pytest.fixture
async def phd():
    f = FakePhd2()
    await f.start()
    yield f
    await asyncio.sleep(0.02)
    await f.stop()
    assert f.violations == b"", "the plugin wrote to PHD2"


class Run:
    def __init__(self, alpaca=None, phd=None, now=NOW, secrets=None, **config) -> None:
        self.t = now
        if alpaca is not None:
            config["alpaca_url"] = alpaca.url
        if phd is not None:
            config.update(phd2_host="127.0.0.1", phd2_port=phd.port)
        self.h = Harness(ObservatoryPlugin(now=lambda: self.t), config, secrets)
        self.listener = self.h.plugin._listener(self.h.ctx)
        self.task = None

    async def poll(self) -> Snapshot:
        if self.listener is not None and self.task is None:
            self.task = asyncio.create_task(self.listener.run())
            await asyncio.wait_for(self.listener.ready.wait(), 5)
        return await self.h.plugin.step(self.h.ctx, self.listener)

    async def guide(self, phd, *events) -> None:
        g = self.listener.guiding
        seen = []
        real = g.handle
        g.handle = lambda e: (real(e), seen.append(e))
        phd.push(*events)
        for _ in range(500):
            if len(seen) >= len(events):
                break
            await asyncio.sleep(0.01)
        g.handle = real
        assert len(seen) >= len(events)

    async def close(self) -> None:
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        await self.h.sessions.close()


@pytest.fixture
async def run():
    made: list[Run] = []

    def make(*a, **k) -> Run:
        made.append(Run(*a, **k))
        return made[-1]

    yield make
    for r in made:
        await r.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


LIMITS = dict(pixel_scale=2.0, unsafe="crit", guide_warn=1.0, guide_crit=2.0, star_lost=30, cooler_warn=80,
              temp_delta_warn=2, roof_open_by_day="warn", not_tracking_while_guiding="warn", flip_minutes=30)


def test_schema_and_config_checks():
    jsonschema.Draft202012Validator.check_schema(ObservatoryPlugin.config_schema)
    base = {"id": "o", "type": "observatory"}
    validate_options(ObservatoryPlugin, {**base, "alpaca_url": "http://192.0.2.10:11111", "interval": "5s",
                                         "devices": [{"type": "telescope"}, {"type": "camera", "number": 1}]})
    check = ObservatoryPlugin.check_config
    assert check({"alpaca_url": "http://192.0.2.10:11111"}) is None and check({"phd2_host": "node1"}) is None
    assert check({})[0] == ["alpaca_url"]
    for url in ("ftp://node1", "http://user:pw@node1", "http://node1:x", "http://node1/?a=1", "node1:11111"):
        assert check({"alpaca_url": url})[0] == ["alpaca_url"], url
    assert check({"phd2_host": "node1", "guide_warn": 1})[0] == ["pixel_scale"]
    assert check({"phd2_host": "node1", "day_hours": "7-19"})[0] == ["day_hours"]
    assert ObservatoryPlugin.api == 1 and set(ObservatoryPlugin.secrets) == {"alpaca_user", "alpaca_password"}


async def test_the_request_helper_refuses_everything_but_get():
    class Session:
        def __getattr__(self, name):
            raise AssertionError(f"session.{name} was used")

    for method in ("PUT", "POST", "PATCH", "DELETE", "HEAD", "get", "OPTIONS"):
        with pytest.raises(ValueError, match="read-only"):
            await al.alpaca_request(Session(), method, "http://192.0.2.10/api/v1/telescope/0/park")


async def test_healthy_alpaca(alpaca, run):
    r = run(alpaca)
    snap = await r.poll()
    f = snap.facts
    assert snap.items == ()  # nothing without a limit
    assert f["mount.state"] == "tracking" and f["mount.pier_side"] == "east" and f["mount.tracking_rate"] == "sidereal"
    assert f["mount.ra"] == 5.5883 and f["mount.dec"] == -5.39
    assert (f["camera.state"], f["camera.ccd_temperature"], f["camera.cooler_power"]) == ("exposing", -10.1, 48.0)
    assert (f["focuser.position"], f["filter.name"], f["rotator.position"]) == (12450.0, "Ha", 91.5)
    assert (f["dome.shutter"], f["cover.state"], f["safe"]) == ("open", "open", True)
    assert f["conditions.skyquality"] == 21.3 and "conditions.starfwhm" not in f
    assert list(f["switches.names"]) == ["Dew heater 1", "12 V rail"] and list(f["switches.on_off"]) == [1, 0]
    assert f["adapters.alpaca"] == "ok" and f["strip"] == "tracking"
    assert not any(k.startswith(("sequence", "frame", "guide")) for k in f)
    # the site is never asked for, nor is sidereal time
    assert not alpaca.members() & set(SITE_MEMBERS)
    assert not any("latitude" in k or "longitude" in k or "sidereal" in k for k in f)
    assert alpaca.authorization == [None] * len(alpaca.authorization)


async def test_slow_members_every_30_s(alpaca, run):
    r = run(alpaca)
    await r.poll()
    alpaca.requests.clear()
    alpaca.devices[("focuser", 0)]["position"] = 13000
    r.t += 5
    f = (await r.poll()).facts
    assert f["focuser.position"] == 12450.0 and all("/telescope/" in p for _, p in alpaca.requests)
    r.t += 30
    assert (await r.poll()).facts["focuser.position"] == 13000.0


async def test_member_errors_and_disconnected_device(alpaca, run):
    alpaca.errors[("camera", 0, "coolerpower")] = 0x400  # not implemented
    alpaca.errors[("focuser", 0, "temperature")] = 0x500  # driver error
    alpaca.devices[("rotator", 0)]["connected"] = False
    del alpaca.devices[("observingconditions", 0)]["windgust"]
    f = (await run(alpaca).poll()).facts
    assert "camera.cooler_power" not in f and f["camera.ccd_temperature"] == -10.1
    assert "focuser.temperature" not in f and f["focuser.position"] == 12450.0
    assert f["rotator.connected"] is False and "rotator.position" not in f
    assert "conditions.windgust" not in f and f["conditions.windspeed"] == 2.4


async def test_chosen_devices_and_labels(alpaca, run):
    alpaca.devices[("camera", 1)] = {"connected": True, "ccdtemperature": 12.0}
    r = run(alpaca, devices=[{"type": "camera", "number": 0}, {"type": "camera", "number": 1, "label": "guide cam"},
                             {"type": "dome", "number": 7}])
    f = (await r.poll()).facts
    assert f["camera2.ccd_temperature"] == 12.0 and f["camera2.label"] == "guide cam" and "mount.state" not in f
    assert "dome.shutter" not in f  # no such device: HTTP 400, its values are missing
    assert not any("configureddevices" in p for _, p in alpaca.requests)


async def test_equipment_shows_the_chosen_names(alpaca, run):
    alpaca.devices[("camera", 1)] = {"connected": True, "ccdtemperature": 12.0}
    wanted = [{"type": "camera", "number": 0, "label": "main cam"}, {"type": "camera", "number": 1},
              {"type": "dome", "number": 0, "label": "roll-off"}]
    text = render(ObservatoryPlugin.widgets["equipment"]({}), view_of(await run(alpaca, devices=wanted).poll()), 60, 8, LINUX)
    assert "main cam" in text and "camera2" in text and "roll-off" in text and "roof" not in text
    snap = await run(alpaca).poll()  # the server's own names tell only the second device of a type apart
    text = render(ObservatoryPlugin.widgets["equipment"]({}), view_of(snap), 60, 12, LINUX)
    assert text.count("Example camera") == 1 and "roof" in text


async def test_mount_states(alpaca, run):
    r = run(alpaca)
    mount = alpaca.devices[("telescope", 0)]
    for change, want in (({"atpark": True, "tracking": False}, "parked"), ({"atpark": False, "slewing": True}, "slewing"),
                         ({"slewing": False}, "idle"), ({"tracking": True}, "tracking")):
        mount.update(change)
        assert (await r.poll()).facts["mount.state"] == want


@pytest.mark.parametrize("ha,dec", [(-3.15, -5.39), (-0.5, 62.0), (1.2, -5.39), (-7.5, 70.0), (8.0, 70.0),
                                    (0.001, 10.0), (-5.99, 30.0)])
def test_hour_angle_from_pointing(ha, dec):
    p = Pointing()
    ra = 5.0
    out = None
    for i in range(3):
        t = i * 30.0
        alt, az = pointing(ha + t * 1.0027379 / 3600, dec)
        out = p.hour_angle(t, ra, dec, alt, az)
    assert out == pytest.approx(ha + 60 / 3600, abs=0.02)
    alt, az = pointing(2.0, dec)
    assert p.hour_angle(90, ra + 2, dec, alt, az) is None  # a new target starts over


def test_hour_angle_survives_a_nudge():
    """Moved half a degree east with the hand controller: the hour angle went back, the target did not change sides."""
    p = Pointing()
    out = []
    for t, ha, ra in ((0, -3.0, 5.0), (10, -3.0 + 10 / 3600, 5.0), (20, -3.03 + 20 / 3600, 5.03),
                      (30, -3.03 + 30 / 3600, 5.03)):
        out.append(p.hour_angle(t, ra, 10.0, *pointing(ha, 10.0)))
    assert out[0] is None and out[1:] == pytest.approx([-3.0, -3.03, -3.03], abs=0.02)


async def test_many_devices_of_one_type(alpaca, run):
    for n in range(1, 5):
        alpaca.devices[("focuser", n)] = {"connected": True, "position": 100 + n}
    text = render(ObservatoryPlugin.widgets["equipment"]({}), view_of(await run(alpaca).poll()), 60, 20, LINUX)
    assert all(str(100 + n) in text for n in range(1, 5))


async def test_meridian(alpaca, run):
    r = run(alpaca, flip_minutes=30)
    mount = alpaca.devices[("telescope", 0)]

    async def at(ha):
        mount["altitude"], mount["azimuth"] = pointing(ha, mount["declination"])
        return await r.poll()

    f = (await at(-3.15)).facts
    assert "mount.meridian_in_s" not in f  # one look cannot tell which way it moves
    r.t += 30
    snap = await at(-3.15 + 30 / 3600)
    assert snap.facts["mount.meridian_in_s"] == pytest.approx(3.14 * 3600, abs=120)
    assert by_key(snap)["mount/meridian"].severity is Severity.OK
    mount["rightascension"] += 1
    await at(-0.3)
    r.t += 30
    item = by_key(await at(-0.3 + 30 / 3600))["mount/meridian"]
    assert item.severity is Severity.INFO and item.detail.startswith("meridian in 0 h 1")
    mount["tracking"] = False
    assert "mount.meridian_in_s" not in (await at(-0.2)).facts


async def test_thresholds_appear_and_clear(alpaca, phd, run):
    r = run(alpaca, phd, now=NOON, **LIMITS)
    await r.poll()
    await r.guide(phd, *[step(0.1 * (-1) ** i, 0.05 * (-1) ** i) for i in range(10)])
    k = by_key(await r.poll())
    assert k["guiding/rms"].severity is Severity.OK and k["safety/monitor"].severity is Severity.OK
    assert k["camera/cooler"].severity is Severity.OK and k["mount/tracking"].severity is Severity.OK
    assert k["dome/roof"].severity is Severity.WARN and k["dome/roof"].detail == "open by day"
    alpaca.devices[("safetymonitor", 0)]["issafe"] = False
    alpaca.devices[("camera", 0)].update(coolerpower=95.0, ccdtemperature=-4.0)
    alpaca.devices[("telescope", 0)]["tracking"] = False
    alpaca.devices[("dome", 0)]["shutterstatus"] = 1
    await r.guide(phd, *[step(1.5 * (-1) ** i, 0.0) for i in range(40)])
    r.t += 31
    k = by_key(await r.poll())
    assert k["safety/monitor"].severity is Severity.CRIT and k["safety/monitor"].detail == "not safe"
    assert k["camera/cooler"].severity is Severity.WARN and k["camera/temperature"].severity is Severity.WARN
    assert k["mount/tracking"].severity is Severity.WARN and k["dome/roof"].severity is Severity.OK
    assert k["guiding/rms"].severity is Severity.CRIT
    alpaca.errors[("safetymonitor", 0, "issafe")] = 0x500
    r.t += 31
    assert by_key(await r.poll())["safety/monitor"].severity is Severity.UNKNOWN


async def test_star_lost(phd, run):
    r = run(phd=phd, star_lost=30)
    await r.poll()
    await r.guide(phd, {"Event": "StarLost", "Host": "node1"})
    snap = await r.poll()
    assert snap.facts["guide.state"] == "star lost" and by_key(snap)["guiding/star"].severity is Severity.OK
    r.t += 31
    await r.guide(phd, {"Event": "StarLost", "Host": "node1"})
    snap = await r.poll()
    assert by_key(snap)["guiding/star"].severity is Severity.WARN and snap.facts["guide.star_lost"] == 2
    await r.guide(phd, step(0.1, 0.1))
    snap = await r.poll()
    assert by_key(snap)["guiding/star"].severity is Severity.OK and snap.facts["guide.state"] == "guiding"


def test_guiding_rms_dither_settle_and_window():
    t = [1000.0]
    g = _phd2.Guiding(lambda: t[0], 600)
    g.handle({"Event": "AppState", "State": "Guiding"})
    for i in range(20):
        g.handle(step(1.0 if i % 2 else -1.0, 0.5 if i % 2 else -0.5))
    assert g.rms()[:3] == pytest.approx((1.0, 0.5, (1.25) ** 0.5))
    g.handle({"Event": "GuidingDithered", "dx": 5, "dy": 5})
    g.handle(step(30.0, 30.0))
    g.handle({"Event": "Settling", "Distance": 4})
    g.handle(step(20.0, 20.0))
    g.handle({"Event": "SettleDone", "Status": 0})
    assert g.rms()[0] == pytest.approx(1.0) and len(g.dithers) == 1
    assert [s[3] for s in g.samples][-2:] == [_phd2.DITHER, _phd2.SETTLING]
    t[0] += 601
    g.prune()
    assert g.rms() is None and not g.dithers and not g.samples


def test_odd_events_are_ignored():
    g = _phd2.Guiding(lambda: 0.0)
    for event in ({"Event": ["x"]}, {"Event": {}}, {"Event": "AppState", "State": ["x"]}, {"Event": "Alert", "Type": []},
                  {"Event": "GuideStep", "RADistanceRaw": "1", "DECDistanceRaw": 10**400}):
        g.handle(event)
    assert not g.samples


@pytest.mark.parametrize("event,state", [("Paused", "Paused"), ("LoopingExposures", "Looping"),
                                         ("LoopingExposuresStopped", "Stopped"), ("GuidingStopped", "Stopped"),
                                         ("StartCalibration", "Calibrating"), ("StarLost", "LostLock")])
def test_phd2_states(event, state):
    g = _phd2.Guiding(lambda: 0.0)
    g.handle({"Event": "AppState", "State": "Guiding"})
    g.handle({"Event": event})
    assert g.state == state


async def test_pixels_without_a_scale_and_history(phd, run):
    r = run(phd=phd)
    await r.poll()
    await r.guide(phd, step(0.5, 0.2), step(-0.5, -0.2), {"Event": "Alert", "Type": "warning", "Msg": "example alert"})
    f = (await r.poll()).facts
    assert (f["guide.unit"], f["guide.rms_ra"], f["guide.rms_dec"]) == ("px", 0.5, 0.2)
    assert list(f["guide.history_ra"]) == [0.5, -0.5] and len(f["guide.history_t"]) == 2
    assert f["guide.alert"] == "example alert" and "Host" not in json.dumps(dict(f), default=list)
    assert f["strip"] == "RMS 0.54 px"


async def test_one_adapter_down_does_not_hide_the_other(alpaca, phd, run):
    r = run(alpaca, phd)
    await r.poll()
    await phd.stop()
    await asyncio.sleep(0.1)
    snap = await r.poll()
    assert snap.facts["mount.state"] == "tracking" and snap.facts["adapters.phd2"] == "down"
    assert "guide.unit" not in snap.facts and by_key(snap)["adapter/phd2"].severity is Severity.UNKNOWN


async def test_alpaca_down_with_phd2_up(alpaca, phd, run):
    r = run(alpaca, phd)
    await r.poll()
    alpaca.status = 500
    r.t += 31
    snap = await r.poll()
    assert "mount.state" not in snap.facts and snap.facts["guide.state"] == "guiding"
    assert by_key(snap)["adapter/alpaca"].severity is Severity.UNKNOWN
    for name in ("status", "equipment", "conditions"):
        assert "not reachable" in render(ObservatoryPlugin.widgets[name]({}), view_of(snap), 40, 8, LINUX)
    alpaca.status = 200
    assert (await r.poll()).facts["mount.state"] == "tracking"


async def test_unreachable_and_malformed(alpaca, run):
    with pytest.raises(ConnectionError):
        await run(None, alpaca_url="http://127.0.0.1:1").poll()
    with pytest.raises(ConnectionError):
        await run(None, phd2_host="127.0.0.1", phd2_port=1).poll()
    r = run(alpaca)
    for body in ("<html>", "[]", '{"Value": 1}', '{"ErrorNumber": 0, "Value": "x"}'):
        alpaca.body = body
        with pytest.raises(ValueError):
            await r.poll()
    alpaca.body, alpaca.status = None, 404
    with pytest.raises(ConnectionError):
        await r.poll()


@pytest.mark.parametrize("greeting", [b"hello\r\n", b'{"nothing": 1}\r\n', b"x" * 70000 + b"\r\n"])
async def test_malformed_phd2(phd, run, greeting):
    phd.greeting = greeting
    with pytest.raises(ConnectionError):
        await run(phd=phd).poll()


async def test_auth(alpaca, run, caplog):
    caplog.set_level(logging.DEBUG)
    alpaca.require_auth = aiohttp.encode_basic_auth("viewer", SECRET)
    ok = await run(alpaca, secrets={"alpaca_user": "viewer", "alpaca_password": SECRET}).poll()
    assert ok.facts["mount.state"] == "tracking"
    alpaca.require_auth = "Basic other"
    with pytest.raises(AuthError) as e:
        await run(alpaca, secrets={"alpaca_user": "viewer", "alpaca_password": SECRET}).poll()
    assert SECRET not in str(e.value) and SECRET not in caplog.text
    assert SECRET not in json.dumps(dict(ok.facts), default=list) + str(ok.items)


async def test_run_publishes_and_test_button(alpaca, phd):
    h = Harness(ObservatoryPlugin(), {"alpaca_url": alpaca.url, "phd2_host": "127.0.0.1", "phd2_port": phd.port},
                interval=0.05)
    h.start()
    try:
        await h.until(lambda: len(h.snaps) >= 2)
        assert h.last.facts["mount.state"] == "tracking" and h.last.facts["guide.state"] == "guiding"
    finally:
        await h.stop()
    h = Harness(ObservatoryPlugin(), {"alpaca_url": alpaca.url, "phd2_host": "127.0.0.1", "phd2_port": phd.port})
    try:
        answer = await h.plugin.test(h.ctx)
        assert "telescope 0" in answer and "PHD2: Guiding" in answer
    finally:
        await h.sessions.close()


async def test_scheduler_states(alpaca, phd):
    async with scheduled(Clock(), {"id": "o", "type": "observatory", "alpaca_url": "http://127.0.0.1:1"}) as store:
        await wait_state(store, "o", SourceState.FAILED)
    alpaca.require_auth = "Basic other"
    async with scheduled(Clock(), {"id": "o", "type": "observatory", "alpaca_url": alpaca.url}) as store:
        await wait_state(store, "o", SourceState.AUTH_FAILED)


async def test_golden(alpaca, phd, run):
    r = run(alpaca, phd, **LIMITS)
    mount = alpaca.devices[("telescope", 0)]
    await r.poll()
    await r.guide(phd, *[step(0.5 * math.sin(i / 6), 0.35 * math.cos(i / 9)) for i in range(100)])
    r.t += 30
    mount["altitude"], mount["azimuth"] = pointing(-3.15 + 30 / 3600, mount["declination"])
    snap = await r.poll()
    view = view_of(snap, now=r.t)
    for name in ("status", "pointing", "guiding", "equipment", "conditions", "problems"):
        check_golden(f"observatory_{name}", ObservatoryPlugin.widgets[name]({}), view)


def test_widgets_without_data_and_tiny():
    for snap in (Snapshot(), Snapshot(facts={"mount.connected": False, "adapters.phd2": "down"})):
        for name, factory in ObservatoryPlugin.widgets.items():
            for w, h in ((0, 0), (1, 1), (40, 8)):
                render(factory({}), view_of(snap), w, h, LINUX)
    star = Snapshot(facts={"guide.unit": "arcsec", "guide.state": "star lost"})
    assert "STAR LOST" in render(ObservatoryPlugin.widgets["guiding"]({}), view_of(star), 40, 8, LINUX)
