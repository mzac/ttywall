"""domains plugin against a fake IANA bootstrap and RDAP server (synthetic data only)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.rdap import FakeRdap, record
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.domains import DomainsPlugin, parse_record

NOW = datetime(2026, 12, 20, tzinfo=timezone.utc).timestamp()


def plugin(now=NOW):
    p = DomainsPlugin(now=lambda: now)
    p.pause = 0.0
    return p


@pytest.fixture
async def rdap():
    f = FakeRdap()
    await f.start()
    f.domains = {"example.com": record("example.com", "2027-06-01T00:00:00Z"),
                 "example.net": record("example.net", "2027-03-01T00:00:00Z", registrar="Other Registrar LLC")}
    yield f
    await f.stop()


async def poll(p, fake, domains=("example.com", "example.net"), **config):
    h = Harness(p, {"domains": list(domains), "bootstrap_url": fake.url + "/dns.json", **config})
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(DomainsPlugin.config_schema)
    validate_options(DomainsPlugin, {"id": "d", "type": "domains", "domains": ["example.com"], "interval": "1d"})
    for bad in ({"id": "d", "type": "domains"}, {"id": "d", "type": "domains", "domains": []},
                {"id": "d", "type": "domains", "domains": ["example.com"], "warn_days": 0},
                {"id": "d", "type": "domains", "domains": ["example.com"], "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(DomainsPlugin, bad)
    assert not DomainsPlugin.secrets


def test_parse_record_untrusted_and_partial():
    r = parse_record(record("example.com", None, registrar="Reg\x1b[31m Inc"))
    assert r["expires"] is None and "\x1b" not in r["registrar"] and r["ns"] == ["ns1.example.net", "ns2.example.net"]
    assert parse_record({"events": [{"eventAction": "expiration", "eventDate": "garbage"}]})["expires"] is None
    with pytest.raises(ValueError):
        parse_record([1])


async def test_healthy_expiry_thresholds(rdap):
    k = by_key(await poll(plugin(), rdap))
    assert k["domain/example.com"].severity is Severity.OK and "expires 2027-06-01 (163d)" in k["domain/example.com"].detail
    assert k["domain/example.net"].severity is Severity.OK
    assert by_key(await poll(plugin(), rdap, warn_days=200))["domain/example.com"].severity is Severity.WARN
    rdap.domains["example.net"] = record("example.net", "2026-12-25T00:00:00Z")
    snap = await poll(plugin(), rdap)
    assert by_key(snap)["domain/example.net"].severity is Severity.CRIT
    assert [r[0] for r in snap.facts["domains"]] == ["example.net", "example.com"]  # soonest first
    rdap.domains["example.net"] = record("example.net", "2026-12-01T00:00:00Z")  # clears when renewed, expired is crit
    assert "expired" in by_key(await poll(plugin(), rdap))["domain/example.net"].detail
    rdap.domains["example.net"] = record("example.net", "2028-01-01T00:00:00Z")
    assert by_key(await poll(plugin(), rdap))["domain/example.net"].severity is Severity.OK


async def test_lifecycle_statuses_warn(rdap):
    for st, text in (("redemption period", "redemption"), ("pending delete", "pending delete"),
                     ("pending restore", "pending restore")):
        rdap.domains["example.com"] = record("example.com", status=(st,))
        it = by_key(await poll(plugin(), rdap))["domain/example.com"]
        assert it.severity is Severity.WARN and text in it.detail
        assert by_key(await poll(plugin(), rdap, warn_on_hold=False))["domain/example.com"].severity is Severity.OK


async def test_hold_and_option(rdap):
    rdap.domains["example.com"] = record("example.com", status=("client hold", "server hold"))
    assert by_key(await poll(plugin(), rdap))["domain/example.com"].severity is Severity.WARN
    assert by_key(await poll(plugin(), rdap, warn_on_hold=False))["domain/example.com"].severity is Severity.OK


async def test_nameserver_change_warns_then_clears(rdap):
    t = [NOW]
    p = DomainsPlugin(now=lambda: t[0])
    p.pause = 0.0
    assert by_key(await poll(p, rdap))["domain/example.com"].severity is Severity.OK  # first sight: baseline
    rdap.domains["example.com"] = record("example.com", ns=("ns1.example.org",))
    t[0] += 86400
    item = by_key(await poll(p, rdap))["domain/example.com"]
    assert item.severity is Severity.WARN and "nameservers changed" in item.detail
    t[0] += 7 * 86400
    assert by_key(await poll(p, rdap))["domain/example.com"].severity is Severity.OK
    p2 = DomainsPlugin(now=lambda: t[0])
    p2.pause = 0.0
    await poll(p2, rdap, warn_on_ns_change=False)
    rdap.domains["example.com"] = record("example.com", ns=("ns9.example.org",))
    assert by_key(await poll(p2, rdap, warn_on_ns_change=False))["domain/example.com"].severity is Severity.OK


async def test_baseline_survives_a_restart_and_own_user_agent(rdap):
    t = [NOW]
    p = DomainsPlugin(now=lambda: t[0])
    p.pause = 0.0
    cfg = {"domains": ["example.com"], "bootstrap_url": rdap.url + "/dns.json"}
    h = Harness(p, cfg)
    await p.poll(h.ctx)
    saved = h.ctx.load_state()
    assert saved["ns"]["example.com"]["changed"] is None
    await h.sessions.close()
    # ttywall restarts while the nameservers change: a new plugin object gets the saved state
    rdap.domains["example.com"] = record("example.com", ns=("ns1.example.org",))
    t[0] += 3600
    p2 = DomainsPlugin(now=lambda: t[0])
    p2.pause = 0.0
    h2 = Harness(p2, cfg)
    h2.ctx.save_state(saved)
    snap = await p2.poll(h2.ctx)
    await h2.sessions.close()
    item = by_key(snap)["domain/example.com"]
    assert item.severity is Severity.WARN and "nameservers changed" in item.detail
    assert h2.ctx.load_state()["ns"]["example.com"]["changed"] == t[0]
    assert rdap.agents and all(a.startswith("ttywall/") and "@" not in a for a in rdap.agents)


async def test_damaged_saved_state_is_ignored(rdap):
    p = plugin()
    h = Harness(p, {"domains": ["example.com"], "bootstrap_url": rdap.url + "/dns.json"})
    h.ctx.save_state({"ns": {"example.com": {"ns": "x"}, "example.net": 5}})
    snap = await p.poll(h.ctx)
    await h.sessions.close()
    assert by_key(snap)["domain/example.com"].severity is Severity.OK


async def test_missing_expiry_unknown_tld_and_not_found(rdap):
    rdap.domains["example.com"] = record("example.com", None)
    rdap.domains.pop("example.net")
    k = by_key(await poll(plugin(), rdap, domains=["example.com", "example.net", "example.xyz"]))
    assert k["domain/example.com"].severity is Severity.UNKNOWN and "no expiry" in k["domain/example.com"].detail
    assert k["domain/example.net"].severity is Severity.CRIT and "not found" in k["domain/example.net"].detail
    assert k["domain/example.xyz"].severity is Severity.UNKNOWN and "no RDAP server" in k["domain/example.xyz"].detail


async def test_bootstrap_is_cached_and_requests_spaced(rdap):
    p = plugin()
    await poll(p, rdap)
    await poll(p, rdap)
    paths = [path for _, path in rdap.requests]
    assert paths.count("/dns.json") == 1 and paths.count("/rdap/domain/example.com") == 2
    assert rdap.max_inflight == 1  # one request at a time per registry


async def test_one_failing_domain_uses_cache_then_unknown(rdap):
    t = [NOW]
    p = DomainsPlugin(now=lambda: t[0])
    p.pause = 0.0
    await poll(p, rdap)
    rdap.status_override["example.com"] = 429
    t[0] += 86400
    item = by_key(await poll(p, rdap))["domain/example.com"]
    assert item.severity is Severity.OK and "earlier answer" in item.detail
    t[0] += 3 * 86400
    k = by_key(await poll(p, rdap))
    assert k["domain/example.com"].severity is Severity.UNKNOWN and "429" in k["domain/example.com"].detail
    assert k["domain/example.net"].severity is Severity.OK


async def test_dropped_connection_uses_cache(rdap):
    # aiohttp's own errors (a dropped connection is not an OSError) count as a failed lookup, not a failed poll
    t = [NOW]
    p = DomainsPlugin(now=lambda: t[0])
    p.pause = 0.0
    await poll(p, rdap)
    real = p._get_json

    async def flaky(ctx, url, what, **kw):
        if url.endswith("/domain/example.com"):
            raise aiohttp.ServerDisconnectedError()
        return await real(ctx, url, what, **kw)

    p._get_json = flaky
    t[0] += 86400
    k = by_key(await poll(p, rdap))
    assert k["domain/example.com"].severity is Severity.OK and "earlier answer" in k["domain/example.com"].detail


async def test_old_bootstrap_kept_when_refresh_fails(rdap):
    t = [NOW]
    p = DomainsPlugin(now=lambda: t[0])
    p.pause = 0.0
    await poll(p, rdap)
    t[0] += 2 * 86400  # the cached copy is due again
    rdap.boot_raw = "<html>"
    k = by_key(await poll(p, rdap))
    assert k["domain/example.com"].severity is Severity.OK
    assert [path for _, path in rdap.requests].count("/dns.json") == 2  # it did ask again


def test_next_poll_has_jitter():
    waits = [DomainsPlugin.next_wait(86400.0) for _ in range(200)]
    assert all(86400.0 <= w <= 86400.0 + 3600.0 for w in waits) and len(set(waits)) > 1
    assert all(60.0 <= DomainsPlugin.next_wait(60.0) <= 66.0 for _ in range(50))


async def test_nothing_readable_raises(rdap):
    rdap.status_override = {"example.com": 503, "example.net": 503}
    with pytest.raises(ConnectionError):
        await poll(plugin(), rdap)
    rdap.boot_raw = "<html>"
    with pytest.raises(ValueError):
        await poll(plugin(), rdap)
    rdap.boot_raw = '{"services": []}'
    with pytest.raises(ValueError):
        await poll(plugin(), rdap)
    rdap.boot_raw = None
    rdap.raw = "not json"
    with pytest.raises(ConnectionError):
        await poll(plugin(), rdap)  # every domain failed to parse


async def test_unreachable_bootstrap_raises(rdap):
    url = rdap.url
    await rdap.stop()
    h = Harness(plugin(), {"domains": ["example.com"], "bootstrap_url": url + "/dns.json"})
    try:
        with pytest.raises(Exception):
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_bad_domain_name_is_refused(rdap):
    for bad in ("not a domain", "example", "http://example.com/x"):
        with pytest.raises(ValueError):
            await poll(plugin(), rdap, domains=[bad])
    k = by_key(await poll(plugin(), rdap, domains=["EXAMPLE.com.", "example.com"]))
    assert list(k) == ["domain/example.com"]


async def test_only_reads_and_nothing_secret(rdap, caplog):
    # no credentials exist (no AuthError / auth_failed case): a refusal (403) is a plain failure, and no marker leaks
    marker = "marker-secret-rdap-4242"
    caplog.set_level(logging.DEBUG)
    snap = await poll(plugin(), rdap)
    assert marker not in caplog.text + repr(snap)
    rdap.status_override = {"example.com": 403, "example.net": 403}
    with pytest.raises(ConnectionError, match="403"):
        await poll(plugin(), rdap)
    assert rdap.violations == [] and {m for m, _ in rdap.requests} == {"GET"}


async def test_test_method(rdap):
    h = Harness(plugin(), {"domains": ["example.com"], "bootstrap_url": rdap.url + "/dns.json"})
    try:
        assert await h.plugin.test(h.ctx) == "connected; 2 top-level domains in the RDAP bootstrap file, 1 to watch"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(rdap):
    rdap.domains.update({"example.org": record("example.org", "2026-12-28T00:00:00Z", registrar="A Very Long Registrar Name Corporation"),
                         "example.edu": record("example.edu", "2027-01-10T00:00:00Z", status=("server hold",))})
    rdap.tlds = ["com", "net", "org", "edu"]
    snap = await poll(plugin(), rdap, domains=["example.com", "example.net", "example.org", "example.edu"])
    view = view_of(snap, now=NOW)
    for name in ("list", "problems"):
        check_golden(f"domains_{name}", DomainsPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(rdap):
    from ttywall.render.term import LINUX

    snap = await poll(plugin(), rdap)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), view_of(snap, state=SourceState.STALE, age=300)):
        for w in DomainsPlugin.widgets.values():
            for opts in ({}, {"max": 1, "only_problems": "true"}):
                for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                    render(w(opts), view, *size, LINUX)


# ---- differences found against real registries (docs/plugins/domains.md "Checked against"); names are synthetic ----

def test_real_world_date_and_event_forms():
    def rec(action, date):
        return {"objectClassName": "domain", "events": [{"eventAction": action, "eventDate": date}]}
    want = datetime(2027, 3, 14, 23, tzinfo=timezone.utc).timestamp()
    assert parse_record(rec("expiration", "2027-03-14T23:00:00+00:00"))["expires"] == want       # offset instead of Z
    assert parse_record(rec("Expiration", "2027-03-14T23:00:00Z"))["expires"] == want            # capitalised action
    assert parse_record(rec("expiration", "2027-03-14T23:00:00.123456789Z"))["expires"] == want + 0.123456  # nanoseconds
    assert parse_record(rec("expiration", "2027-03-14T23:00:00.772Z"))["expires"] == want + 0.772
    assert parse_record(rec("last changed", "2027-03-14T23:00:00Z"))["expires"] is None          # SIDN/Nominet style: no expiry


def test_status_spellings_and_empty_lists():
    r = parse_record({"objectClassName": "domain", "status": ["locked", "client hold", "serverHold", "Server Delete Prohibited"],
                      "nameservers": []})
    assert r["status"] == ["clienthold", "locked", "serverdeleteprohibited", "serverhold"] and r["ns"] == []
    assert parse_record({"objectClassName": "domain", "status": []})["status"] == []             # a registry with no status


async def test_registry_without_expiry_says_so(rdap):
    rdap.domains["example.com"] = record("example.com", None, status=("locked",))
    k = by_key(await poll(plugin(), rdap, domains=["example.com"]))
    assert k["domain/example.com"].severity is Severity.UNKNOWN
    assert "registry publishes no expiry" in k["domain/example.com"].detail


async def test_not_found_with_registry_reason(rdap):
    rdap.errors["example.net"] = (404, {})
    k = by_key(await poll(plugin(), rdap))
    d = k["domain/example.net"]
    assert d.severity is Severity.CRIT and "not found" in d.detail and "usage restrictions" in d.detail


async def test_rate_limit_with_retry_after_is_stale_not_crit(rdap):
    p = plugin()
    await poll(p, rdap)
    rdap.errors["example.net"] = (429, {"Retry-After": "3600"})
    k = by_key(await poll(p, rdap))
    assert k["domain/example.net"].severity is Severity.OK and "earlier answer" in k["domain/example.net"].detail
    k = by_key(await poll(plugin(), rdap))   # no earlier answer: unknown with the wait
    assert k["domain/example.net"].severity is Severity.UNKNOWN and "retry after 3600" in k["domain/example.net"].detail


async def test_redirect_is_followed(rdap):
    rdap.domains["example.org"] = record("example.org", "2027-06-01T00:00:00Z")
    rdap.tlds.append("org")
    rdap.redirects["example.org"] = "/moved/domain/example.org"
    k = by_key(await poll(plugin(), rdap, domains=["example.org"]))
    assert k["domain/example.org"].severity is Severity.OK


def test_unreadable_expiry_does_not_hide_a_good_one_and_retry_after_forms():
    from ttywall.plugins.domains import _retry_after
    body = {"objectClassName": "domain", "events": [{"eventAction": "expiration", "eventDate": "2027-03-14T23:00:00Z"},
                                                    {"eventAction": "expiration", "eventDate": "soon"}]}
    assert parse_record(body)["expires"] == datetime(2027, 3, 14, 23, tzinfo=timezone.utc).timestamp()
    assert _retry_after("120") == "120 s"
    assert _retry_after("Wed, 21 Oct 2026 07:28:00 GMT") == "Wed, 21 Oct 2026 07:28:00 GMT"
    assert _retry_after("\x1b[2J" + "9" * 80) == "[2J" + "9" * 37


async def test_not_found_with_broken_error_body(rdap):
    rdap.status_override["example.net"] = 404   # empty, non-JSON body
    d = by_key(await poll(plugin(), rdap))["domain/example.net"]
    assert d.severity is Severity.CRIT and d.detail == "not found at the registry"
