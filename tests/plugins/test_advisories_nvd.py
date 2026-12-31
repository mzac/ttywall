"""advisories plugin, NVD CVE API 2.0 provider, against a fake (synthetic CVEs and products)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime

import jsonschema
import pytest

from tests.plugins.fakes.advisories import FakeAdvisories, cpe, cve
from tests.plugins.harness import Harness, render, view_of
from tests.plugins.test_advisories import NOW, by_key
from ttywall.core.credit import credit_of
from ttywall.plugin_api import AuthError, Severity, SourceHealth
from ttywall.plugins import _nvd
from ttywall.plugins.advisories import AdvisoriesPlugin
from ttywall.plugins.base import validate_options
from ttywall.render.term import LINUX


@pytest.fixture
async def fake():
    f = FakeAdvisories()
    await f.start()
    yield f
    await f.stop()


def plugin(fake, now=lambda: NOW):
    return AdvisoriesPlugin(now=now, pause=0, nvd_url=fake.url + "/rest/json/cves/2.0", nvd_pause=0)


def make(fake, p=None, secrets=None, facts=None, health=None, interval=1.0, **config):
    config.setdefault("cpes", ["example:server:2.4.1"])
    return Harness(p or plugin(fake), {"kev": False, "min_severity": "low", "kev_url": fake.url + "/kev.json",
                                                  "github_url": fake.url, **config}, secrets=secrets, facts=facts,
                   health=health, interval=interval)


async def poll(fake, p=None, **kw):
    h = make(fake, p, **kw)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_entries():
    e = _nvd.parse_cpe("Example:Server:v1.2.3")
    assert (e.criteria, e.version, e.ref) == ("cpe:2.3:a:example:server", "v1.2.3", None)
    assert _nvd.parse_cpe("example:server").version == ""
    assert _nvd.parse_cpe("cpe:2.3:o:example:os:7.2:*:*:*:*:*:*:*").criteria == "cpe:2.3:o:example:os"
    assert _nvd.parse_cpe("cpe:2.3:a:example:server:2.0:*:*").version == "2.0"
    assert _nvd.parse_cpe("example:server:fact:k8s1.node/node1/version").ref == ("k8s1", "node/node1/version")
    for bad in ("server", "example:", "a b:c", "example:server:latest", "example:server:1.x", "cpe:2.3:x:a:b",
                "example:server:fact:nodot"):
        with pytest.raises(ValueError):
            _nvd.parse_cpe(bad)


@pytest.mark.parametrize("version,bound,want", [
    ("1.2", "1.2.0", 0), ("1.10", "1.9", 1), ("v1.33.2+k3s1", "1.33.2", 0), ("2.0.0-rc1", "2.0.0", None),
    ("2.0.0-rc1", "2.1", -1), ("1.0.2k", "1.0.2", None), ("1.0.2k", "1.0.2k", 0), ("latest", "1.0", None),
    ("1.0", "-", None),
])
def test_compare(version, bound, want):
    assert _nvd.compare(version, bound) == want


def test_affected_never_guesses():
    def row(*m, u=False):
        return {"m": [list(x) for x in m], "u": u}
    rng = ("*", "*", "2.0", "", "", "2.4.2")
    assert _nvd.affected("2.4.1", row(rng)) is True and _nvd.affected("2.4.2", row(rng)) is False
    assert _nvd.affected("2.4.2-1", row(rng)) is None and _nvd.affected("1.0", row(rng)) is False
    assert _nvd.affected("2.4.1", row(("2.4.1", "p1", "", "", "", ""))) is None
    assert _nvd.affected("2.4.1", row(("-", "*", "", "", "", ""))) is None
    assert _nvd.affected("2.4.1", row(u=True)) is None and _nvd.affected("2.4.1", row()) is False
    assert _nvd.affected("", row(rng)) is True and _nvd.affected("", row(u=True)) is None


async def test_rows_for_a_version(fake):
    snap = await poll(fake)
    k = by_key(snap)
    assert set(k) == {"nvd/CVE-2026-3001", "nvd/CVE-2026-3005", "nvd/CVE-2026-3006"}
    a = k["nvd/CVE-2026-3001"]
    assert a.severity is Severity.WARN and a.labels["score"] == "9.8" and "affects example:server 2.4.1" in a.detail
    assert k["nvd/CVE-2026-3005"].severity is Severity.INFO
    assert k["nvd/CVE-2026-3006"].severity is Severity.UNKNOWN and "cannot tell" in k["nvd/CVE-2026-3006"].detail
    assert snap.facts["nvd"] == snap.facts["advisories"] == 3 and snap.facts["failed_feeds"] == 0
    c = credit_of(snap.facts)
    assert c.required and c.text == "This product uses the NVD API but is not endorsed or certified by the NVD."
    q = fake.nvd_queries[0]
    assert q["virtualMatchString"] == "cpe:2.3:a:example:server" and "noRejected" in q
    span = datetime.fromisoformat(q["pubEndDate"]) - datetime.fromisoformat(q["pubStartDate"])
    assert span.days == 15 and fake.api_keys == [""] and fake.violations == []
    render(AdvisoriesPlugin.widgets["list"]({}), view_of(snap, now=NOW), 70, 12, LINUX)


async def test_window_floor_any_version_and_paging(fake):
    fake.page = 2
    k = by_key(await poll(fake, cpes=["example:server"], min_severity="high", days=365))
    assert set(k) == {f"nvd/CVE-2026-300{n}" for n in (1, 2, 3, 6)}  # not the platform-only, low, rejected or old one
    assert len(fake.nvd_queries) == 4 and [q["startIndex"] for q in fake.nvd_queries] == ["0", "2", "4", "6"]
    q = fake.nvd_queries[0]
    assert (datetime.fromisoformat(q["pubEndDate"]) - datetime.fromisoformat(q["pubStartDate"])).days == 120


async def test_too_many_is_said(fake):
    fake.nvd["cpe:2.3:a:example:server"] = [cve(f"CVE-2026-{4000 + n}", [cpe("example:server")]) for n in range(120)]
    k = by_key(await poll(fake))
    assert k["nvd/incomplete/example:server"].severity is Severity.UNKNOWN and len(k) == _nvd.MAX_ROWS + 1


async def test_rows_that_do_not_count_take_no_room(fake):
    """Platform-only and low CVEs, however many and new, never push out one that matters."""
    fake.nvd["cpe:2.3:a:example:server"] = [
        *(cve(f"CVE-2026-{4000 + n}", [cpe("example:server", vulnerable=False)]) for n in range(120)),
        *(cve(f"CVE-2026-{5000 + n}", [cpe("example:server")], 2.0, "LOW") for n in range(120)),
        cve("CVE-2026-6000", [cpe("example:server")], published="2026-12-10T00:00:00.000")]
    assert set(by_key(await poll(fake, min_severity="high"))) == {"nvd/CVE-2026-6000"}


async def test_known_exploited_is_never_hidden(fake):
    """Not by the lowest severity, and not by a quieter GitHub row of the same CVE."""
    fake.nvd["cpe:2.3:a:example:server"] = [
        cve("CVE-2026-2001", [cpe("example:server")], 5.0, "MEDIUM", cisaExploitAdd="2026-12-16"),
        cve("CVE-2026-1001", [cpe("example:server")])]
    k = by_key(await poll(fake, min_severity="high", packages=["pip:exampledjango"]))
    assert k["nvd/CVE-2026-2001"].severity is Severity.CRIT and k["nvd/CVE-2026-2001"].labels["kev"] == "yes"
    assert "ghsa/GHSA-aaaa-bbbb-cccc" not in k
    assert "ghsa/GHSA-mmmm-nnnn-oooo" in k and "nvd/CVE-2026-1001" not in k


async def test_version_from_a_fact(fake):
    ref = "example:server:fact:app1.version"
    fresh = {"app1": SourceHealth("fresh", 0.0)}
    for facts, health in (({}, fresh), ({("app1", "version"): "latest"}, fresh), ({("app1", "version"): 2.4}, fresh),
                          ({("app1", "version"): "2.4.1"}, {"app1": SourceHealth("stale", 99.0)})):
        k = by_key(await poll(fake, cpes=[ref], facts=facts, health=health))
        assert set(k) == {"nvd/version/example:server/app1.version"}
        row = k["nvd/version/example:server/app1.version"]
        assert row.severity is Severity.UNKNOWN and "version not known" in row.detail
    k = by_key(await poll(fake, cpes=[ref], facts={("app1", "version"): "v2.4.2"}, health=fresh))
    assert "nvd/CVE-2026-3001" not in k and "nvd/CVE-2026-3005" in k


async def test_a_version_that_appears_does_not_wait_for_the_interval(fake, monkeypatch):
    monkeypatch.setattr("ttywall.plugins.advisories.PENDING_STEP", 0.02)
    facts: dict = {}
    h = make(fake, cpes=["example:server:fact:app1.version"], interval=3600)
    h.ctx._fact_lookup = lambda s, k: facts.get((s, k))
    h.start()
    await h.until(lambda: len(h.snaps) == 1)
    await asyncio.sleep(0.1)
    assert len(h.snaps) == 1
    facts[("app1", "version")] = "2.4.1"
    await h.until(lambda: len(h.snaps) == 2)
    assert "nvd/CVE-2026-3001" in by_key(h.last) and len(fake.nvd_queries) == 1  # the cached answer
    await h.stop()


async def test_cached_two_hours_and_over_a_restart(fake):
    t = [NOW]
    p = plugin(fake, lambda: t[0])
    h = make(fake, p)
    await p.poll(h.ctx)
    t[0] += 3600
    await p.poll(h.ctx)
    assert len(fake.nvd_queries) == 1
    saved = json.loads(json.dumps(h.ctx.load_state()))
    await h.sessions.close()
    h2 = make(fake, plugin(fake, lambda: t[0]))
    h2.ctx.save_state(saved)
    assert "nvd/CVE-2026-3001" in by_key(await h2.plugin.poll(h2.ctx)) and len(fake.nvd_queries) == 1
    t[0] += 3601
    await h2.plugin.poll(h2.ctx)
    await h2.sessions.close()
    assert len(fake.nvd_queries) == 2


@pytest.mark.parametrize("status", [403, 429, 503])
async def test_back_off(fake, status):
    t = [NOW]
    p = plugin(fake, lambda: t[0])
    cpes = ["example:server:2.4.1", "example:other:1.0"]
    await poll(fake, p, cpes=cpes)
    fake.nvd_status = status
    t[0] += 7300
    snap = await poll(fake, p, cpes=cpes)
    assert len(fake.nvd_queries) == 3  # the second product is not asked after a refusal
    assert snap.facts["stale"] == 2 and "nvd/CVE-2026-3001" in by_key(snap)
    t[0] += 300
    await poll(fake, p, cpes=cpes)
    assert len(fake.nvd_queries) == 3
    fake.nvd_status = None
    t[0] += 600
    snap = await poll(fake, p, cpes=cpes)
    assert snap.facts["stale"] == 0 and len(fake.nvd_queries) == 5


async def test_back_off_with_nothing_cached_survives_a_restart(fake):
    fake.nvd_status, fake.nvd_headers = 429, {"Retry-After": "7200"}
    h = make(fake)
    with pytest.raises(ConnectionError):
        await h.plugin.poll(h.ctx)
    saved = h.ctx.load_state()
    await h.sessions.close()
    h2 = make(fake, plugin(fake, lambda: NOW + 3600))
    h2.ctx.save_state(saved)
    with pytest.raises(ConnectionError, match="waiting"):
        await h2.plugin.poll(h2.ctx)
    await h2.sessions.close()
    assert len(fake.nvd_queries) == 1


async def test_key_is_a_header_and_a_bad_one_is_auth_failed(fake, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(fake, secrets={"nvd_api_key": "SECRETMARKER123"})
    assert fake.api_keys == ["SECRETMARKER123"] and "SECRETMARKER123" not in json.dumps(fake.nvd_queries)
    assert "SECRETMARKER123" not in caplog.text + str(snap)
    fake.nvd_status, fake.nvd_headers = 404, {"message": "Invalid apiKey."}
    with pytest.raises(AuthError):
        await poll(fake, secrets={"nvd_api_key": "x"})


async def test_dedup_with_kev_and_a_test_asks_little(fake):
    fake.kev[0]["cveID"] = "CVE-2026-3001"
    k = by_key(await poll(fake, kev=True, products=["examplevendor"]))
    assert "kev/CVE-2026-3001" in k and "nvd/CVE-2026-3001" not in k
    fake.nvd_queries.clear()
    h = make(fake, cpes=[f"example:p{n}" for n in range(5)])
    assert "at most 2 products" in await h.plugin.test(h.ctx)
    await h.sessions.close()
    assert len(fake.nvd_queries) == 2


def test_options():
    base = {"id": "a", "type": "advisories"}
    validate_options(AdvisoriesPlugin, {**base, "kev": False, "cpes": ["example:server"]})
    for bad in (["server"], ["example:server:x"]):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(AdvisoriesPlugin, {**base, "kev": False, "cpes": bad})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(AdvisoriesPlugin, {**base, "kev": False, "cpes": ["example:server"], "nvd_url": "http://x"})
    assert _nvd.NVD_URL.startswith("https://services.nvd.nist.gov/")
