"""advisories plugin against a fake CISA KEV feed and GitHub advisories list (synthetic data only)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.advisories import FakeAdvisories
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.advisories import AdvisoriesPlugin, parse_package
from ttywall.plugins.base import validate_options

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture
async def fake():
    f = FakeAdvisories()
    await f.start()
    yield f
    await f.stop()


def make(fake, plugin=None, secrets=None, **config):
    plugin = plugin or AdvisoriesPlugin(now=lambda: NOW, pause=0)
    return Harness(plugin, {"kev_url": fake.url + "/kev.json", "github_url": fake.url, **config}, secrets=secrets)


async def poll(fake, plugin=None, secrets=None, **config):
    h = make(fake, plugin, secrets, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


WATCH = {"products": ["examplevendor", "sample corp"], "packages": ["pip:exampledjango", "npm:examplelib"]}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(AdvisoriesPlugin.config_schema)
    validate_options(AdvisoriesPlugin, {"id": "a", "type": "advisories", "products": ["xx"], "days": 7, "interval": "1h"})
    for bad in ({"id": "a", "type": "advisories", "days": 0}, {"id": "a", "type": "advisories", "min_severity": "x"},
                {"id": "a", "type": "advisories", "severity": {"kev": "boom"}}, {"id": "a", "type": "advisories", "token": "x"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(AdvisoriesPlugin, bad)
    assert AdvisoriesPlugin.api == 1 and set(AdvisoriesPlugin.secrets) == {"token", "nvd_api_key"}


def test_check_config_at_save_time():
    base = {"id": "a", "type": "advisories"}
    validate_options(AdvisoriesPlugin, {**base, "packages": ["pip:django"], "kev": False})
    for bad in ({"products": ["x"]}, {"packages": ["django"]}, {}, {"products": ["fortinet"], "kev": False},
                {"products": ["bad\x01"]}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(AdvisoriesPlugin, {**base, **bad})


def test_products_match_at_the_start_of_a_word():
    from ttywall.plugins.advisories import kev_match
    row = {"vendorProject": "Fortinet", "product": "FortiOS SSL-VPN"}
    assert kev_match(row, ["forti"]) and kev_match(row, ["ssl"]) and kev_match(row, ["fortinet fortios"])
    assert not kev_match(row, ["net"]) and not kev_match(row, ["os"])
    assert not kev_match({"vendorProject": "OpenBSD", "product": "OpenSSH"}, ["ssh"])


def test_package_entries():
    assert parse_package("PIP: django") == ("pip", "django")
    assert parse_package("go:github.com/example/lib") == ("go", "github.com/example/lib")
    for bad in ("django", "nope:x", "pip:", "pip:a b"):
        with pytest.raises(ValueError):
            parse_package(bad)


async def test_kev_and_ghsa_rows_and_severities(fake):
    snap = await poll(fake, **WATCH)
    k = by_key(snap)
    assert set(k) == {"kev/CVE-2026-1001", "kev/CVE-2026-1002", "ghsa/GHSA-aaaa-bbbb-cccc", "ghsa/GHSA-dddd-eeee-ffff"}
    assert k["kev/CVE-2026-1001"].severity is Severity.CRIT and "ransomware" in k["kev/CVE-2026-1001"].detail
    assert k["ghsa/GHSA-aaaa-bbbb-cccc"].severity is Severity.WARN and k["ghsa/GHSA-aaaa-bbbb-cccc"].labels["score"] == "9.8"
    assert k["ghsa/GHSA-dddd-eeee-ffff"].severity is Severity.INFO
    assert snap.facts["advisories"] == 4 and snap.facts["kev"] == 2


async def test_window_floor_and_overrides(fake):
    k = by_key(await poll(fake, days=4, **WATCH))
    assert set(k) == {"kev/CVE-2026-1001", "ghsa/GHSA-aaaa-bbbb-cccc"}  # 1002 and the XSS are older than 4 days
    k = by_key(await poll(fake, min_severity="low", **WATCH))
    assert "ghsa/GHSA-gggg-hhhh-iiii" in k
    k = by_key(await poll(fake, severity={"kev": "warn", "critical": "info", "advisory": "ok"}, **WATCH))
    assert k["kev/CVE-2026-1001"].severity is Severity.WARN and k["ghsa/GHSA-aaaa-bbbb-cccc"].severity is Severity.INFO
    assert k["ghsa/GHSA-dddd-eeee-ffff"].severity is Severity.OK


async def test_an_advisory_clears_when_it_ages_out(fake):
    t = [NOW]
    p = AdvisoriesPlugin(now=lambda: t[0], pause=0)
    assert "kev/CVE-2026-1001" in by_key(await poll(fake, p, **WATCH))
    t[0] += 20 * 86400
    assert by_key(await poll(fake, p, **WATCH)) == {}


async def test_kev_off_and_nothing_to_watch(fake):
    snap = await poll(fake, kev=False, **WATCH)
    assert all(k.startswith("ghsa/") for k in by_key(snap)) and fake.count("/kev.json") == 0
    with pytest.raises(ValueError, match="nothing to watch"):
        await poll(fake, kev=False, products=["xx"])
    with pytest.raises(ValueError, match="nothing to watch"):
        await poll(fake)


async def test_conditional_requests_and_state_survive_restart(fake):
    p = AdvisoriesPlugin(now=lambda: NOW, pause=0)
    h = make(fake, p, **WATCH)
    await p.poll(h.ctx)
    await p.poll(h.ctx)
    assert fake.not_modified == 3  # kev + two packages
    assert fake.violations == [] and all(m == "GET" for m, _ in fake.requests)
    saved = h.ctx.load_state()
    await h.sessions.close()
    h2 = make(fake, AdvisoriesPlugin(now=lambda: NOW, pause=0), **WATCH)
    h2.ctx.save_state(json.loads(json.dumps(saved)))
    snap = await h2.plugin.poll(h2.ctx)
    await h2.sessions.close()
    assert fake.not_modified == 6 and "kev/CVE-2026-1001" in by_key(snap)
    fake.version = 2
    fake.kev.append({"cveID": "CVE-2026-1009", "vendorProject": "ExampleVendor", "product": "X", "vulnerabilityName": "New",
                     "dateAdded": "2026-12-19", "knownRansomwareCampaignUse": "Unknown"})
    assert "kev/CVE-2026-1009" in by_key(await poll(fake, **WATCH))


async def test_changed_product_list_drops_the_filtered_cache(fake):
    p = AdvisoriesPlugin(now=lambda: NOW, pause=0)
    await poll(fake, p, products=["examplevendor"])
    snap = await poll(fake, p, products=["sample corp"])
    assert set(by_key(snap)) == {"kev/CVE-2026-1002"}
    assert len([k for k in p._cache if k.startswith("kev:")]) == 1
    await poll(fake, p, kev=False, products=["sample corp"], packages=["pip:exampledjango"])
    assert not [k for k in p._cache if k.startswith("kev:")]


async def test_stale_cache_survives_an_outage_but_nothing_cached_raises(fake):
    p = AdvisoriesPlugin(now=lambda: NOW, pause=0)
    await poll(fake, p, **WATCH)
    fake.status_override = 503
    snap = await poll(fake, p, **WATCH)
    assert "kev/CVE-2026-1001" in by_key(snap) and snap.facts["stale"] == 3
    with pytest.raises(ConnectionError):
        await poll(fake, **WATCH)


async def test_one_failing_feed_does_not_blank_the_other(fake):
    fake.raw = None
    del fake.ghsa["npm/examplelib"]
    snap = await poll(fake, products=["examplevendor"], packages=["pip:exampledjango"])
    assert snap.facts["failed_feeds"] == 0
    await fake.stop()
    with pytest.raises(Exception):
        await poll(fake, **WATCH)


async def test_malformed_answer_raises(fake):
    for raw in ("not json", "[]", '{"vulnerabilities": 5}', "{}"):
        fake.raw = raw
        with pytest.raises(ValueError):
            await poll(fake, products=["examplevendor"])
    for raw in ("{}", '[{"summary": "no id"}]', "5"):
        fake.raw = raw
        with pytest.raises(ValueError):
            await poll(fake, packages=["pip:exampledjango"])


async def test_wrong_token_is_auth_failed_and_token_is_sent_not_leaked(fake, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(fake, secrets={"token": "SECRETMARKER123"}, **WATCH)
    assert "Bearer SECRETMARKER123" in fake.auth_seen
    blob = json.dumps([i.__dict__ for i in snap.items], default=str) + caplog.text
    assert "SECRETMARKER123" not in blob
    fake.status_override = 401
    with pytest.raises(AuthError):
        await poll(fake, secrets={"token": "x"}, packages=["pip:exampledjango"])
    fake.status_override = 403
    with pytest.raises(ConnectionError):
        await poll(fake, packages=["pip:exampledjango"])


async def test_untrusted_text_is_sanitised(fake):
    fake.kev[1]["vulnerabilityName"] = "bad\x1b[31m\x07name"
    snap = await poll(fake, **WATCH)
    d = by_key(snap)["kev/CVE-2026-1002"].detail
    assert "\x1b" not in d and "\x07" not in d


async def test_test_method(fake):
    h = make(fake, **WATCH)
    assert await h.plugin.test(h.ctx) == "connected; 4 advisories in the last 14 days"
    await h.sessions.close()


async def test_widget_golden_frames(fake):
    snap = await poll(fake, min_severity="low", **WATCH)
    check_golden("advisories_list", AdvisoriesPlugin.widgets["list"]({}), view_of(snap, now=NOW))
    check_golden("advisories_problems", AdvisoriesPlugin.widgets["problems"]({}), view_of(snap, now=NOW))


def test_widget_survives_empty_and_tiny_views():
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX
    for w, h in ((40, 8), (1, 1), (0, 0)):
        render(AdvisoriesPlugin.widgets["list"]({}), view_of(Snapshot()), w, h, LINUX)
