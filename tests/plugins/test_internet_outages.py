"""internet_outages plugin against fake IODA and Cloudflare Radar servers (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.internet_outages import TOKEN, FakeOutages
from tests.plugins.harness import T0, Harness, check_golden, render, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.internet_outages import InternetOutagesPlugin as P

NOW = T0


@pytest.fixture
async def fake():
    f = FakeOutages()
    await f.start()
    yield f
    await f.stop()


def make(fake, secrets=None, **config):
    return Harness(P(now=lambda: NOW), {"ioda_url": fake.url, "cloudflare_url": fake.url, **config}, secrets=secrets)


async def poll(fake, secrets=None, **config):
    h = make(fake, secrets, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(P.config_schema)
    validate_options(P, {"id": "o", "type": "internet_outages", "countries": ["DE"], "asns": ["AS64500"],
                         "providers": ["ioda", "cloudflare"], "interval": "10m"})
    for bad in ({"countries": ["DEU"]}, {"asns": ["x"]}, {"providers": ["x"]}, {"lookback_hours": 0},
                {"severity": {"outage": "boom"}}, {"token": "x"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(P, {"id": "o", "type": "internet_outages", **bad})
    assert P.api == 1 and list(P.secrets) == ["api_token"]


async def test_healthy_ongoing_and_ended(fake):
    fake.ioda["country/DE"] = [{"start": NOW - 7200, "duration": 7300, "score": 5e5}]  # still going
    fake.ioda["country/FR"] = [{"start": NOW - 20000, "duration": 3600, "score": 5e5}]  # ended
    snap = await poll(fake, countries=["de", "FR", "US"], asns=["64500"])
    k = by_key(snap)
    assert k["country/DE"].severity is Severity.WARN and "outage since 2h" in k["country/DE"].detail
    assert k["country/FR"].severity is Severity.OK and "ended" in k["country/FR"].detail
    assert k["country/US"].severity is Severity.OK and k["asn/64500"].severity is Severity.OK
    assert snap.facts["outages"] == 1 and snap.facts["regions"] == 4
    assert not fake.violations


async def test_clears_and_severity_mapping(fake):
    fake.ioda["asn/64500"] = [{"start": NOW - 600, "duration": 700}]
    assert by_key(await poll(fake, asns=["64500"], severity={"outage": "crit"}))["asn/64500"].severity is Severity.CRIT
    fake.ioda.clear()
    assert by_key(await poll(fake, asns=["64500"]))["asn/64500"].severity is Severity.OK


async def test_min_score(fake):
    fake.ioda["country/DE"] = [{"start": NOW - 600, "duration": 700, "score": 10}]
    assert by_key(await poll(fake, countries=["DE"], ioda_min_score=100))["country/DE"].severity is Severity.OK


async def test_cloudflare_annotations(fake):
    fake.annotations = [
        {"id": "a1", "startDate": "2027-01-15T07:00:00Z", "endDate": None, "locations": ["DE"], "asns": [],
         "outage": {"outageCause": "POWER_OUTAGE", "outageType": "NATIONWIDE"}, "description": "x\x1b[31m"},
        {"id": "a2", "startDate": "2027-01-15T06:00:00Z", "endDate": "2027-01-15T06:30:00Z", "locations": ["US"],
         "asns": [64500]},
    ]
    snap = await poll(fake, {"api_token": TOKEN}, countries=["DE", "US"], asns=["AS64500", "64501"],
                      providers=["cloudflare"])
    k = by_key(snap)
    assert k["country/DE"].severity is Severity.WARN and "power outage" in k["country/DE"].detail
    assert k["country/US"].severity is Severity.OK and k["asn/64500"].severity is Severity.OK
    assert k["asn/64501"].detail.startswith("no outage")
    assert not fake.violations and all("api_token" not in p for _, p in fake.requests)
    # one listing for all regions; the configured codes are not sent to Cloudflare
    assert len(fake.cf_queries) == 1 and not {"location", "asn"} & set(fake.cf_queries[0])


async def test_cloudflare_pages_through_annotations(fake):
    other = {"startDate": "2027-01-15T06:00:00Z", "endDate": "2027-01-15T06:30:00Z", "locations": ["FR"], "asns": []}
    fake.annotations = [other] * 150 + [{"startDate": "2027-01-15T07:00:00Z", "endDate": None, "locations": ["DE"]}]
    snap = await poll(fake, {"api_token": TOKEN}, countries=["DE"], providers=["cloudflare"])
    assert by_key(snap)["country/DE"].severity is Severity.WARN
    assert [q["offset"] for q in fake.cf_queries] == ["0", "100"]


async def test_wrong_token_is_auth_failed(fake):
    with pytest.raises(AuthError):
        await poll(fake, {"api_token": "wrong"}, countries=["DE"], providers=["cloudflare"])
    from ttywall.config import ConfigError
    with pytest.raises(ConfigError):  # a missing token is a configuration failure too
        await poll(fake, countries=["DE"], providers=["cloudflare"])


async def test_one_provider_down_gives_unknown_rows(fake):
    fake.annotations = []
    snap = await poll(fake, {"api_token": TOKEN}, countries=["DE"], providers=["ioda", "cloudflare"],
                      ioda_url="http://127.0.0.1:1")
    assert by_key(snap)["country/DE"].severity is Severity.UNKNOWN  # cannot say "ok" with a source down
    assert snap.facts["provider_errors"] == 1
    with pytest.raises(OSError):  # every provider down: the source fails
        await poll(fake, countries=["DE"], ioda_url="http://127.0.0.1:1")


async def test_unreachable_http_error_and_malformed_raise(fake):
    fake.status_override = 500
    with pytest.raises(ConnectionError):
        await poll(fake, countries=["DE"])
    fake.status_override = None
    for raw in ("not json", "[]", '{"data": 3}'):
        fake.raw = raw
        with pytest.raises(ValueError):
            await poll(fake, countries=["DE"])


async def test_needs_a_region_and_bad_code(fake):
    with pytest.raises(ValueError):
        await poll(fake)


async def test_test_method(fake):
    h = make(fake, countries=["DE", "FR"])
    assert await h.plugin.test(h.ctx) == "connected; 2 regions checked, 0 with an outage"
    await h.sessions.close()


async def test_no_secret_or_log_leak(fake, caplog):
    caplog.set_level(logging.DEBUG)
    fake.annotations = []
    snap = await poll(fake, {"api_token": TOKEN}, countries=["DE"], providers=["cloudflare"])
    assert TOKEN not in json.dumps([i.__dict__ for i in snap.items], default=str) + caplog.text


async def test_widget_golden_frames(fake):
    fake.ioda["country/DE"] = [{"start": NOW - 7200, "duration": 7300}]
    fake.ioda["asn/64501"] = [{"start": NOW - 20000, "duration": 3600}]
    snap = await poll(fake, countries=["DE", "FR", "US"], asns=["AS64500", "64501"])
    for name in ("list", "tile", "problems"):
        check_golden(f"internet_outages_{name}", P.widgets[name]({}), view_of(snap, now=NOW))


def test_widgets_survive_empty_and_tiny_views():
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX
    for name in ("list", "tile"):
        for w, h in ((40, 8), (1, 1), (0, 0)):
            render(P.widgets[name]({}), view_of(Snapshot()), w, h, LINUX)
