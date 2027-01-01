"""The online inputs of the ``ais`` plugin (#790) against fake services: synthetic ships, observer at 0/0."""

from __future__ import annotations

import asyncio
import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.ais_online import (NOW0, TOKEN, FakeAisHub, FakeBarentsWatch, FakeCommunity,
                                            FakeDigitraffic)
from tests.plugins.harness import Harness
from ttywall.plugin_api import AuthError
from ttywall.plugins import _ais as M
from ttywall.plugins import _ais_online as O
from ttywall.plugins.ais import AisPlugin
from ttywall.plugins.base import validate_options

INPUTS = ("digitraffic", "barentswatch", "aiscatcher_community", "aishub")
KEY = "synthetic-online-key"
SECRETS = {"location": "0.01234,0.02345", "api_key": KEY, "client_id": "synthetic-client",
           "client_secret": "synthetic-client-secret"}
HIDDEN = ("0.01234", "0.02345", KEY, "synthetic-client", TOKEN, "-0.")


@pytest.fixture
async def fakes(monkeypatch):
    made = {"digitraffic": FakeDigitraffic(), "barentswatch": FakeBarentsWatch(),
            "aiscatcher_community": FakeCommunity(), "aishub": FakeAisHub()}
    for f in made.values():
        await f.start()
    monkeypatch.setattr(O, "DIGITRAFFIC_URL", made["digitraffic"].url)
    monkeypatch.setattr(O, "BARENTSWATCH_TOKEN_URL", made["barentswatch"].url + "/connect/token")
    monkeypatch.setattr(O, "BARENTSWATCH_URL", made["barentswatch"].url + "/latest/combined")
    monkeypatch.setattr(O, "COMMUNITY_URL", made["aiscatcher_community"].url + "/v1/vessels")
    monkeypatch.setattr(O, "AISHUB_URL", made["aishub"].url + "/ws.php")
    yield made
    for f in made.values():
        await f.stop()


@pytest.fixture
async def run(fakes):
    made = []

    class Run:
        def __init__(self, kind, secrets=None, interval=10.0, **config):
            self.fake = fakes[kind]
            self.t = [NOW0]
            self.plugin = AisPlugin(now=lambda: self.t[0])
            self.h = Harness(self.plugin, {"input": kind, "max_range": 10, **config},
                             SECRETS if secrets is None else secrets, interval=interval)
            made.append(self)

        async def poll(self):
            return await self.plugin.poll_online(self.h.ctx)

        async def tick(self, dt):
            self.t[0] += dt
            self.fake.now += dt
            return await self.poll()

    yield Run
    for r in made:
        await r.h.sessions.close()


def logged(caplog):
    """Everything logged, but the fake server's own access log (the other end of the request)."""
    return "\n".join(r.getMessage() for r in caplog.records if r.name != "aiohttp.access")


def listed(snap):
    return {v.label: v for v in M.vessels_of(snap.facts)}


def test_options_need_a_range_of_at_most_60_nm():
    base = {"id": "a", "type": "ais"}
    for kind in INPUTS:
        validate_options(AisPlugin, {**base, "input": kind, "max_range": 60})
        validate_options(AisPlugin, {**base, "input": kind, "max_range": 111, "units": "metric"})
        for bad in ({}, {"max_range": 0}, {"max_range": 61}, {"max_range": 112, "units": "metric"}):
            with pytest.raises(jsonschema.ValidationError):
                validate_options(AisPlugin, {**base, "input": kind, **bad})


def test_the_box_is_that_of_the_rounded_centre():
    assert O.centre((60.149, 24.951)) == (60.1, 25.0)
    assert O.box((60.149, 24.951), 20) == O.box((60.06, 25.04), 20) != O.box((60.16, 25.0), 20)
    west, south, east, north = O.box((60.149, 24.951), 20)
    assert south < 60.149 - 20 / O.KM_PER_DEG and north > 60.149 + 20 / O.KM_PER_DEG and west < 24.6 < 25.3 < east
    assert O.box((0.0, 0.0), 10)[0] == -O.box((0.0, 0.0), 10)[2]


@pytest.mark.parametrize("kind", INPUTS)
async def test_vessels_units_and_no_secret_anywhere(run, kind, caplog):
    caplog.set_level(logging.DEBUG)
    r = run(kind)
    snap = await r.poll()
    v = listed(snap)["TEST CARGO 1"]
    assert (v.speed, v.course, v.heading) == ((9.0, 80, 81) if kind == "aiscatcher_community" else (12.4, 88, 90))
    assert v.east == pytest.approx(1.2 * 1.852 - 0.02345 * 111.195, abs=0.05)
    assert v.age == {"digitraffic": 70, "barentswatch": 90, "aiscatcher_community": 65, "aishub": 60}[kind]
    assert v.mmsi == "199000001"
    if kind != "aiscatcher_community":
        assert (v.destination, v.eta, v.callsign, v.length, v.beam, v.draught) == \
            ("TESTPORT", "24 Dec 06:00", "TST1", 130, 20, 5.5)
    f = snap.facts
    assert f["feed"] == r.plugin._feed.name and f["credit"] and f["credit_required"] is True
    assert f["interval"] == r.plugin._feed.floor
    assert snap.items[0].title == "AIS feed"
    shown = json.dumps(dict(snap.facts)) + repr(snap.items) + logged(caplog).replace("127.0.0.1", "")
    for secret in HIDDEN[:-1]:
        assert secret not in shown
    assert not r.fake.violations
    for _, _, _, headers, _ in r.fake.seen:
        assert headers["User-Agent"] == "ttywall (+https://github.com/mzac/ttywall)"
    assert "gzip" in r.fake.seen[0][3].get("Accept-Encoding", "gzip")


async def test_digitraffic_requests_and_static_data(run):
    r = run("digitraffic")
    snap = await r.poll()
    method, path, q, headers, _ = r.fake.seen[0]
    assert (method, path, q["latitude"], q["longitude"]) == ("GET", "/locations", ["0.0"], ["0.0"])
    assert q["radius"] == ["27"] and q["from"] == [str(int((NOW0 - 600) * 1000))]
    assert headers["Digitraffic-User"] == "ttywall" and headers["Accept-Encoding"] == "gzip"
    assert r.fake.paths() == ["/locations", "/vessels"] and not r.fake.seen[1][2]
    yacht = listed(snap)["TEST YACHT 4"]
    assert (yacht.speed, yacht.course, yacht.heading, yacht.status) == (-1, -1, -1, -1)
    await r.tick(60)
    assert r.fake.paths().count("/vessels") == 1
    await r.tick(600)
    assert r.fake.paths().count("/vessels") == 2 and "from" in r.fake.seen[-1][2]
    assert snap.facts["credit"] == "Source: Fintraffic / digitraffic.fi, license CC 4.0 BY"


async def test_commercial_identity_where_the_class_is_unknown(run):
    for kind in ("digitraffic", "aishub"):
        assert "TEST FERRY 5" in listed(await run(kind).poll())
        names = listed(await run(kind, identity="commercial").poll())
        assert "TEST CARGO 1" in names and not {"TEST YACHT 4", "TEST FERRY 5"} & set(names)
    names = listed(await run("barentswatch", identity="commercial").poll())
    assert "TEST CARGO 1" in names and "TEST YACHT 4" not in names


@pytest.mark.parametrize("kind", INPUTS)
async def test_floor_whatever_the_interval(run, kind):
    r = run(kind, interval=5.0)
    await r.poll()
    asked = len(r.fake.seen)
    floor = r.plugin._feed.floor
    assert floor == (120 if kind == "aiscatcher_community" else 60)
    snap = await r.tick(floor - 1)
    assert len(r.fake.seen) == asked and "TEST CARGO 1" in listed(snap)  # the last answer again, older
    await r.tick(1)
    assert len(r.fake.seen) == asked + 1


async def test_community_box_key_and_merge(run):
    r = run("aiscatcher_community")
    await r.poll()
    _, _, q, headers, _ = r.fake.seen[0]
    assert headers["Authorization"] == f"Bearer {KEY}" and q["limit"] == ["100"] and q["max_age_s"] == ["600"]
    assert q["bbox"] == [",".join(str(x) for x in O.box((0.01234, 0.02345), 10 * 1.852))]
    r.fake.rows, r.fake.more = [r.fake.row(199000002, "TEST CARGO 2", 2.0, 0.0)], 5
    snap = await r.tick(120)
    assert set(listed(snap)) == {"TEST CARGO 1", "TEST CARGO 2"} and snap.facts["truncated"] is True
    snap = await r.tick(600)
    assert set(listed(snap)) == {"TEST CARGO 2"}  # not heard for ``expire``


async def test_community_asks_for_what_changed(run):
    r = run("aiscatcher_community")
    r.fake.poll = "https://elsewhere.example.com/other?cursor=v_12&limit=3"  # only the cursor is taken from it
    await r.poll()
    assert "cursor" not in r.fake.seen[0][2]
    r.fake.rows, r.fake.poll = [], "/v1/vessels?cursor=a%0Ab"
    assert "TEST CARGO 1" in listed(await r.tick(120))
    assert r.fake.seen[1][2]["cursor"] == ["v_12"] and r.fake.seen[1][2]["bbox"] == r.fake.seen[0][2]["bbox"]
    r.fake.poll = "/v1/vessels?cursor=v_13"
    await r.tick(120)
    assert "cursor" not in r.fake.seen[2][2]
    r.fake.status["/v1/vessels"] = 400             # a cursor that is no longer kept
    with pytest.raises(ConnectionError):
        await r.tick(120)
    r.fake.status.clear()
    await r.tick(120)
    assert r.fake.seen[3][2]["cursor"] == ["v_13"] and "cursor" not in r.fake.seen[4][2]


async def test_digitraffic_names_make_room_for_new_ones(run, monkeypatch):
    monkeypatch.setattr(O, "MAX_STATIC", 3)
    r = run("digitraffic")
    await r.poll()
    static = r.plugin._feed._static
    static[1] = static.pop(199000004)              # as if heard last of all, then not again
    await r.tick(660)
    assert list(static) == [199000001, 199000004, 199000005]


async def test_community_box_over_four_degrees_asks_nothing(run):
    r = run("aiscatcher_community", secrets={**SECRETS, "location": "65.0,10.0"}, max_range=60)
    with pytest.raises(ValueError, match="lower max_range") as e:
        await r.poll()
    assert not r.fake.seen and "65" not in str(e.value)


async def test_barentswatch_token_and_filtered_query(run):
    r = run("barentswatch")
    await r.poll()
    (_, token_path, _, _, form), (_, path, _, headers, body) = r.fake.seen
    assert token_path == "/connect/token" and "scope=ais" in form and "grant_type=client_credentials" in form
    assert path == "/latest/combined" and headers["Authorization"] == f"Bearer {TOKEN}"
    query = json.loads(body)
    west, south, east, north = O.box((0.01234, 0.02345), 10 * 1.852)
    assert query["geometry"]["coordinates"][0][0] == [west, south] and query["modelType"] == "Full"
    assert query["geometry"]["coordinates"][0][2] == [east, north]
    await r.tick(60)
    assert r.fake.tokens == 1
    await r.tick(3600)
    assert r.fake.tokens == 2
    r.fake.status["/latest/combined"] = 401        # a token that stopped working: a new one next time, once
    with pytest.raises(ConnectionError):
        await r.tick(60)
    with pytest.raises(AuthError):
        await r.tick(60)


async def test_barentswatch_wrong_secret(run):
    r = run("barentswatch")
    r.fake.status["/connect/token"] = 400
    with pytest.raises(AuthError, match="client id or secret"):
        await r.poll()


async def test_aishub_parameters_and_errors(run):
    r = run("aishub")
    await r.poll()
    q = r.fake.seen[0][2]
    assert q["username"] == [KEY] and q["format"] == ["1"] and q["output"] == ["json"] and q["interval"] == ["10"]
    assert float(q["latmin"][0]) < 0 < float(q["latmax"][0])
    r.fake.plain = "Too frequent requests!"
    with pytest.raises(ConnectionError, match="too frequent"):
        await r.tick(60)
    r.fake.plain, r.fake.error = None, "Invalid username or password!"
    with pytest.raises(AuthError, match="does not know the key"):
        await r.tick(60)


@pytest.mark.parametrize("kind", INPUTS)
async def test_429_waits_as_asked_and_says_no_url(run, kind, caplog):
    r = run(kind)
    await r.poll()
    path = r.fake.paths()[-1] if kind != "digitraffic" else "/locations"
    r.fake.status[path], r.fake.headers = 429, {"Retry-After": "300"}
    with pytest.raises(ConnectionError, match="429"):
        await r.tick(120)
    asked = len(r.fake.seen)
    with pytest.raises(ConnectionError, match="waiting") as e:
        await r.tick(120)
    assert len(r.fake.seen) == asked
    for secret in HIDDEN[:-1]:
        assert secret not in str(e.value) + logged(caplog).replace("127.0.0.1", "")
    r.fake.status.clear()
    await r.tick(300)
    assert len(r.fake.seen) > asked


@pytest.mark.parametrize("kind", INPUTS)
async def test_unreachable_names_no_url(run, kind, fakes):
    r = run(kind)
    await fakes[kind].stop()
    with pytest.raises(ConnectionError) as e:
        await r.poll()
    assert str(e.value).endswith("request failed (ClientConnectorError)") and e.value.__cause__ is None


async def test_a_failed_request_is_not_repeated_early(run):
    r = run("aishub")
    r.fake.status["/ws.php"] = 404
    r.h.start()
    await r.h.until(lambda: r.h.statuses)
    await asyncio.sleep(0.05)
    assert len(r.fake.seen) == 1 and "AISHub answered 404" in r.h.statuses[0][1]
    await r.h.stop()


@pytest.mark.parametrize("kind,missing", [("digitraffic", "location"), ("aiscatcher_community", "api_key"),
                                          ("aishub", "api_key"), ("barentswatch", "client_secret")])
async def test_missing_secret_asks_nothing(run, kind, missing):
    r = run(kind, secrets={k: v for k, v in SECRETS.items() if k != missing})
    with pytest.raises((ValueError, AuthError), match=missing):
        await r.poll()
    assert not r.fake.seen


async def test_test_button(run):
    assert await run("digitraffic").plugin.test(run("digitraffic").h.ctx) == \
        "Digitraffic: 3 vessels in the area asked for"
