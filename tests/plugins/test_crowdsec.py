"""crowdsec plugin against the fake Local API (synthetic data only)."""

from __future__ import annotations

import logging

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.crowdsec import FakeCrowdsec
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.crowdsec import CrowdsecPlugin, show_ip

NOW = 1_800_000_000.0
KEY, PW = "synthetic-bouncer-key-0001", "synthetic-machine-pw-0001"
SEC = {"bouncer_key": KEY, "machine_password": PW}
MACHINE = {"machine_id": "ttywall-m1"}


@pytest.fixture
async def cs():
    f = FakeCrowdsec()
    await f.start()
    yield f
    await f.stop()


async def poll(fake, secrets=None, plugin=None, **config):
    h = Harness(plugin or CrowdsecPlugin(now=lambda: NOW), {"url": fake.url, **config},
                SEC if secrets is None else secrets)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(CrowdsecPlugin.config_schema)
    validate_options(CrowdsecPlugin, {"id": "a", "type": "crowdsec", "url": "http://x.example.net:8080"})
    for bad in ({"id": "a", "type": "crowdsec"},
                {"id": "a", "type": "crowdsec", "url": "http://x", "ip_display": "some"},
                {"id": "a", "type": "crowdsec", "url": "http://x", "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(CrowdsecPlugin, bad)
    assert set(CrowdsecPlugin.secrets) == {"bouncer_key", "machine_password"}


def test_ip_masking():
    assert show_ip("192.0.2.10", "masked") == "192.0.2.x"
    assert show_ip("203.0.113.0/24", "masked") == "203.0.113.x/24"
    assert show_ip("2001:db8:1:2::9", "masked") == "2001:db8:1:x"
    for v, out in (("fe80::1", "fe80:0:0:x"), ("2001:db8::7", "2001:db8:0:x"), ("::ffff:192.0.2.5", "192.0.2.x"),
                   ("2001:db8::/32", "2001:db8:0:x/32"), ("from 2001:db8::5 and 192.0.2.4", "from 2001:db8:0:x and 192.0.2.x"),
                   ("12:30:00", "12:30:00")):
        assert show_ip(v, "masked") == out
    assert show_ip("192.0.2.10", "full") == "192.0.2.10"
    assert show_ip("192.0.2.10", "hidden") == ""
    assert show_ip("a\x1b[31mb\n", "full") == "a[31mb"


async def test_decisions_only(cs):
    snap = await poll(cs)
    f = snap.facts
    assert f["decisions"] == 4 and f["by_origin"] == {"crowdsec": 2, "CAPI": 1, "cscli": 1}  # simulated left out
    assert f["by_type"] == {"ban": 3, "captcha": 1} and f["scenarios"][0] == ["crowdsecurity/ssh-bf", 2]
    assert f["alerts_enabled"] is False and set(by_key(snap)) == {"decisions"}
    assert {m for m, _ in cs.requests} == {"GET"} and not any("alerts" in p for _, p in cs.requests)


async def test_no_decisions_is_null(cs):
    cs.raw = "null"
    assert (await poll(cs)).facts["decisions"] == 0


async def test_alerts_masked_by_default_and_rate(cs):
    snap = await poll(cs, **MACHINE, alert_warn=2)
    f = snap.facts
    assert f["alerts"] == 3 and [r["ip"] for r in f["recent_alerts"]] == ["192.0.2.x", "198.51.100.x", "2001:db8:1:x"]
    assert f["top_countries"][0] == ["ZZ", 2] and f["top_asn"][0] == ["Example AS", 2]
    assert by_key(snap)["alert_rate"].severity is Severity.WARN
    assert "192.0.2.10" not in repr(snap.facts) and "198.51.100.7" not in repr(snap.facts)
    k = by_key(await poll(cs, **MACHINE, alert_warn=3))
    assert k["alert_rate"].severity is Severity.OK  # clears
    full = await poll(cs, **MACHINE, ip_display="full")
    assert full.facts["recent_alerts"][0]["ip"] == "192.0.2.10"
    hid = await poll(cs, **MACHINE, ip_display="hidden")
    assert all(r["ip"] == "" for r in hid.facts["recent_alerts"])


async def test_warn_above_limit_reads_enough_alerts(cs):
    base = cs.alerts[0]
    cs.alerts = [dict(base, id=i) for i in range(5)]
    snap = await poll(cs, **MACHINE, alert_limit=2, alert_warn=4)
    assert any("limit=5" in p for _, p in cs.requests)
    assert by_key(snap)["alert_rate"].severity is Severity.WARN and snap.facts["alerts_capped"] is True


async def test_token_is_renewed_once(cs):
    p = CrowdsecPlugin(now=lambda: NOW)
    h = Harness(p, {"url": cs.url, **MACHINE}, SEC)
    try:
        await p.poll(h.ctx)
        await p.poll(h.ctx)
        assert cs.logins == 1  # the token is reused
        cs.expire_token = True
        await p.poll(h.ctx)
        assert cs.logins == 2
    finally:
        await h.sessions.close()


async def test_test_text(cs):
    h = Harness(CrowdsecPlugin(), {"url": cs.url, **MACHINE}, SEC)
    try:
        assert await h.plugin.test(h.ctx) == "connected; 4 decisions; alerts readable"
    finally:
        await h.sessions.close()


async def test_wrong_credentials_malformed_and_read_only(cs, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(cs, {"bouncer_key": "wrong-marker-key-9999"})
    assert "wrong-marker-key-9999" not in str(e.value) + caplog.text
    with pytest.raises(AuthError) as e:
        await poll(cs, {**SEC, "machine_password": "wrong-marker-pw-9999"}, **MACHINE)
    assert "wrong-marker-pw-9999" not in str(e.value) + caplog.text
    for raw in ("<html>x</html>", '{"a": 1}', "3"):
        cs.raw = raw
        with pytest.raises(ValueError):
            await poll(cs)
    cs.raw = None
    cs.alerts = {"x": 1}
    with pytest.raises(ValueError):
        await poll(cs, **MACHINE)
    cs.alerts = [{"id": 1, "scenario": "s", "created_at": "bad", "source": 5, "events_count": "x"}]
    assert (await poll(cs, **MACHINE)).facts["recent_alerts"][0]["at"] is None
    cs.status_override = 500
    with pytest.raises(ConnectionError, match="500"):
        await poll(cs)
    with pytest.raises(Exception):  # the secret is required
        await poll(cs, {})
    assert cs.violations == []
    assert {m for m, _ in cs.requests} <= {"GET", "POST"}
    assert {p for m, p in cs.requests if m == "POST"} <= {"/v1/watchers/login"}


async def test_secrets_never_in_snapshot(cs):
    snap = await poll(cs, **MACHINE)
    assert KEY not in repr(snap) and PW not in repr(snap)


async def test_widget_golden_frames(cs):
    view = view_of(await poll(cs, **MACHINE, alert_warn=2), now=NOW)
    for wn in ("summary", "alerts", "scenarios", "problems"):
        check_golden(f"crowdsec_{wn}", CrowdsecPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(cs):
    from ttywall.render.term import LINUX

    snap = await poll(cs, **MACHINE)
    plain = await poll(cs)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap), view_of(plain)):
        for w in CrowdsecPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
        render(CrowdsecPlugin.widgets["alerts"]({"max": 1}), view, 80, 24, LINUX)


async def test_unreachable_raises(cs):
    await cs.stop()
    with pytest.raises(aiohttp.ClientError):
        await poll(cs)


async def test_stale_bouncer_is_unknown(cs):
    clock = [NOW]
    plugin = CrowdsecPlugin(now=lambda: clock[0])
    h = Harness(plugin, {"url": cs.url, "metrics_url": f"{cs.url}/metrics", "bouncer_stale_after": 600}, SEC)
    try:
        k = by_key(await plugin.poll(h.ctx))
        assert k["bouncer/fw-bouncer"].severity is Severity.OK and k["bouncer/ttywall"].severity is Severity.OK
        clock[0] += 500
        cs.requests_total["ttywall"] += 3  # only one bouncer keeps pulling
        k = by_key(await plugin.poll(h.ctx))
        assert k["bouncer/fw-bouncer"].severity is Severity.OK
        clock[0] += 200
        cs.requests_total["ttywall"] += 3
        k = by_key(await plugin.poll(h.ctx))
        assert k["bouncer/fw-bouncer"].severity is Severity.UNKNOWN and "no request for" in k["bouncer/fw-bouncer"].detail
        assert k["bouncer/ttywall"].severity is Severity.OK
        cs.requests_total["fw-bouncer"] = 1  # counter reset after a restart still counts as a pull
        assert by_key(await plugin.poll(h.ctx))["bouncer/fw-bouncer"].severity is Severity.OK
    finally:
        await h.sessions.close()


async def test_bouncer_metrics_unreadable_is_unknown_not_a_failure(cs):
    k = by_key(await poll(cs, metrics_url=f"{cs.url}/nope"))
    assert k["bouncers"].severity is Severity.UNKNOWN and k["decisions"].severity is Severity.OK
    assert "bouncers" not in by_key(await poll(cs))


async def test_many_bouncers_are_capped_without_error(cs):
    # more bouncers than shown, inserted in an order that differs from the sorted one
    cs.requests_total = {f"b{n:03d}": n for n in range(80, 0, -1)}
    k = by_key(await poll(cs, metrics_url=f"{cs.url}/metrics"))
    shown = sorted(x for x in k if x.startswith("bouncer/"))
    assert len(shown) == 50 and shown[0] == "bouncer/b001"


async def test_stale_bouncer_does_not_colour_the_alerts_tile(cs):
    from ttywall.core.state import Item
    from ttywall.render.term import LINUX

    snap = await poll(cs, **MACHINE)
    stale = Snapshot(items=snap.items + (Item("bouncer/fw", "bouncer fw", Severity.UNKNOWN, "no request for 1h"),),
                     facts=snap.facts)
    w = CrowdsecPlugin.widgets["summary"]({})
    assert render(w, view_of(stale, now=NOW), 80, 24, LINUX) == render(w, view_of(snap, now=NOW), 80, 24, LINUX)
