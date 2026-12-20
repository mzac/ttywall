"""certs plugin against fake TLS services with generated certificates (synthetic data only)."""

from __future__ import annotations

import logging
import time

import jsonschema
import pytest

from tests.plugins.fakes.tlsserver import FakeTls, Pki, have_openssl
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.certs import CertsPlugin, Target, parse_certificate, parse_when

pytestmark = pytest.mark.skipif(not have_openssl(), reason="needs the openssl command")
DAY = 86400.0


@pytest.fixture(scope="module")
def pki(tmp_path_factory):
    return Pki(tmp_path_factory.mktemp("pki"), days=40)


async def serve(ctx, mode="tls"):
    f = FakeTls(ctx, mode)
    await f.start()
    return f


def plugin(offset_days=0.0):
    t0 = time.time()
    return CertsPlugin(now=lambda: t0 + offset_days * DAY)


async def poll(p, **config):
    h = Harness(p, config)
    try:
        return await p.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(CertsPlugin.config_schema)
    validate_options(CertsPlugin, {"id": "c", "type": "certs", "probes": ["example.com"], "interval": "1h"})
    validate_options(CertsPlugin, {"id": "c", "type": "certs", "known": [{"name": "token", "expires": "2027-01-01"}]})
    for bad in ({"id": "c", "type": "certs", "warn_days": 0}, {"id": "c", "type": "certs", "bogus": 1},
                {"id": "c", "type": "certs", "known": [{"name": "x"}]}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(CertsPlugin, bad)
    assert set(CertsPlugin.secrets) == {"token", "kubeconfig_data"}


def test_targets_parse():
    t = Target("example.com")
    assert (t.host, t.port, t.starttls, t.sni, t.name) == ("example.com", 443, None, "example.com", "example.com:443")
    assert Target("smtp://mail.example.com").port == 25 and Target("smtp://mail.example.com").starttls == "smtp"
    assert Target("imaps://mail.example.com:1993").port == 1993
    assert Target("192.0.2.5:8443").sni == "" and Target("[2001:db8::1]:8443").host == "2001:db8::1"
    for bad in ("", "ftp://example.com", "example.com/path", "user@example.com:1", "example.com:99999"):
        with pytest.raises(ValueError):
            Target(bad)


def test_parse_when():
    assert parse_when("2027-01-01") == parse_when("2027-01-01T23:59:59Z")
    with pytest.raises(ValueError):
        parse_when("soon")


async def test_expiry_thresholds_and_sni(pki):
    srv = await serve(pki.context("good"))
    try:
        probe = f"localhost:{srv.port}"
        k = by_key(await poll(plugin(), probes=[probe], ca_file=pki.ca))
        item = k[f"cert/{probe}"]
        assert item.severity is Severity.OK and "expires" in item.detail and "chain" not in item.detail
        assert item.labels["issuer"] == "Example Test CA"
        assert srv.sni and set(srv.sni) == {"localhost"}
        assert by_key(await poll(plugin(30), probes=[probe], ca_file=pki.ca))[f"cert/{probe}"].severity is Severity.WARN
        assert by_key(await poll(plugin(30), probes=[probe], ca_file=pki.ca, warn_days=5))[f"cert/{probe}"].severity is Severity.OK
        assert by_key(await poll(plugin(38), probes=[probe], ca_file=pki.ca))[f"cert/{probe}"].severity is Severity.CRIT
        gone = by_key(await poll(plugin(45), probes=[probe], ca_file=pki.ca))[f"cert/{probe}"]
        assert gone.severity is Severity.CRIT and "expired" in gone.detail and "chain" not in gone.detail
    finally:
        await srv.stop()


async def test_chain_problems_appear_and_clear(pki):
    good, selfs, wrong = await serve(pki.context("good")), await serve(pki.context("self")), await serve(pki.context("wrongname"))
    try:
        g, s, w = (f"localhost:{x.port}" for x in (good, selfs, wrong))
        k = by_key(await poll(plugin(), probes=[g, s, w], ca_file=pki.ca))
        assert k[f"cert/{g}"].severity is Severity.OK
        assert k[f"cert/{s}"].severity is Severity.WARN and "chain:" in k[f"cert/{s}"].detail
        assert k[f"cert/{w}"].severity is Severity.WARN and "chain: " in k[f"cert/{w}"].detail
        # without the private CA the good one is untrusted too; the option turns the check off
        assert by_key(await poll(plugin(), probes=[g]))[f"cert/{g}"].severity is Severity.WARN
        assert by_key(await poll(plugin(), probes=[g, s], check_chain=False))[f"cert/{s}"].severity is Severity.OK
        # an expiring certificate with a chain problem keeps the worse severity and both reasons
        item = by_key(await poll(plugin(38), probes=[s], ca_file=pki.ca))[f"cert/{s}"]
        assert item.severity is Severity.CRIT and "expires" in item.detail and "chain:" in item.detail
    finally:
        for x in (good, selfs, wrong):
            await x.stop()


async def test_nothing_is_sent_after_the_handshake(pki):
    srv = await serve(pki.context("good"))
    try:
        await poll(plugin(), probes=[f"localhost:{srv.port}"], ca_file=pki.ca)
        assert all(r == b"" for r in srv.received)
    finally:
        await srv.stop()


@pytest.mark.parametrize("mode", ["smtp", "imap"])
async def test_starttls(pki, mode):
    srv = await serve(pki.context("good"), mode)
    try:
        probe = f"{mode}://localhost:{srv.port}"
        snap = await poll(plugin(), probes=[probe], ca_file=pki.ca)
        item = snap.items[0]
        assert item.severity is Severity.OK and item.key == f"cert/localhost:{srv.port}"
        assert any(c.upper().endswith(b"STARTTLS") for c in srv.commands)
    finally:
        await srv.stop()


async def test_starttls_not_offered_or_silent(pki):
    srv = await serve(pki.context("good"), "smtp")
    srv.offer_starttls = False
    try:
        k = by_key(await poll(plugin(), probes=[f"smtp://localhost:{srv.port}", ], known=[{"name": "t", "expires": "2099-01-01"}]))
        assert k[f"cert/localhost:{srv.port}"].severity is Severity.UNKNOWN
        assert "does not offer STARTTLS" in k[f"cert/localhost:{srv.port}"].detail
    finally:
        await srv.stop()
    quiet = await serve(pki.context("good"), "imap")
    quiet.silent = True
    try:
        with pytest.raises(ConnectionError, match="timeout"):
            await poll(plugin(), probes=[f"imap://localhost:{quiet.port}"], timeout=0.3)
    finally:
        await quiet.stop()


async def test_known_expiries():
    k = by_key(await poll(plugin(), known=[{"name": "ops token", "expires": time.strftime("%Y-%m-%d", time.gmtime(time.time() + 40 * DAY))},
                                           {"name": "old", "expires": "2001-01-01"}]))
    assert k["known/ops token"].severity is Severity.OK and k["known/old"].severity is Severity.CRIT
    assert "expired 2001-01-01" in k["known/old"].detail
    snap = await poll(plugin(30), known=[{"name": "ops token", "expires": time.strftime("%Y-%m-%d", time.gmtime(time.time() + 40 * DAY))}])
    assert snap.items[0].severity is Severity.WARN
    with pytest.raises(ValueError):
        await poll(plugin(), known=[{"name": "bad", "expires": "soon"}])
    with pytest.raises(ValueError, match="nothing to watch"):
        await poll(plugin())


async def test_no_credentials_and_a_malformed_certificate_is_a_failure():
    # nothing to authenticate (never AuthError / auth_failed); a server presenting a malformed certificate is
    # reported as unreadable, like any other malformed answer
    from ttywall.plugins import certs

    async def bad(*a, **k):
        return b"\x30\x03\x01\x01\x01"

    orig, certs.handshake = certs.handshake, bad
    try:
        with pytest.raises(ConnectionError, match="no certificate could be read"):
            await poll(plugin(), probes=["localhost:1"])
    finally:
        certs.handshake = orig


async def test_unreachable_one_is_unknown_all_is_failed(pki):
    srv = await serve(pki.context("good"))
    dead = await serve(pki.context("good"))
    dead_port = dead.port
    await dead.stop()
    try:
        g = f"localhost:{srv.port}"
        k = by_key(await poll(plugin(), probes=[g, f"localhost:{dead_port}"], ca_file=pki.ca))
        assert k[f"cert/localhost:{dead_port}"].severity is Severity.UNKNOWN and k[f"cert/{g}"].severity is Severity.OK
        with pytest.raises(ConnectionError, match="no certificate could be read"):
            await poll(plugin(), probes=[f"localhost:{dead_port}"])
    finally:
        await srv.stop()


async def test_plain_service_and_garbage_are_failures():
    import asyncio

    async def junk(reader, writer):
        writer.write(b"HTTP/1.1 400 nope\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(junk, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        with pytest.raises(ConnectionError, match="TLS handshake failed"):
            await poll(plugin(), probes=[f"localhost:{port}"])
    finally:
        server.close()
        await server.wait_closed()


def test_parse_certificate_rejects_garbage(pki):
    import ssl
    der = ssl.PEM_cert_to_DER_cert((pki.dir / "good.pem").read_text())
    c = parse_certificate(der)
    assert c["subject"] == "localhost" and c["issuer"] == "Example Test CA" and c["not_after"] > c["not_before"]
    for bad in (b"", b"\x30", b"\x30\x03\x01\x01\x01", der[:40], b"\x00" * 50):
        with pytest.raises(ValueError):
            parse_certificate(bad)


async def test_only_reads_and_nothing_secret(pki, caplog):
    marker = "marker-secret-certs-4242"
    caplog.set_level(logging.DEBUG)
    srv = await serve(pki.context("good"))
    try:
        snap = await poll(plugin(), probes=[f"localhost:{srv.port}"], ca_file=pki.ca, known=[{"name": "t", "expires": "2099-01-01"}])
        assert marker not in caplog.text + repr(snap)
        assert all(r == b"" for r in srv.received)
        assert srv.violations == []   # a TLS probe never sends application data: no request, so no write
    finally:
        await srv.stop()


async def test_test_method(pki):
    srv = await serve(pki.context("good"))
    h = Harness(plugin(), {"probes": [f"localhost:{srv.port}"], "ca_file": pki.ca, "known": [{"name": "t", "expires": "2099-01-01"}]})
    try:
        assert await h.plugin.test(h.ctx) == "1 certificate(s) read, 1 known expiry date(s)"
    finally:
        await h.sessions.close()
        await srv.stop()


async def test_widget_golden_frames():
    t0 = 1_800_000_000.0
    p = CertsPlugin(now=lambda: t0)
    known = [{"name": "api token", "expires": "2027-01-04"}, {"name": "cluster client cert", "expires": "2027-03-01"},
             {"name": "vpn cert", "expires": "2026-12-01"}, {"name": "backup key", "expires": "2028-01-01"}]
    snap = await poll(p, known=known)
    view = view_of(snap, now=t0)
    for name in ("list", "problems"):
        check_golden(f"certs_{name}", CertsPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views():
    from ttywall.render.term import LINUX

    snap = await poll(plugin(), known=[{"name": "x", "expires": "2099-01-01"}])
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), view_of(snap, state=SourceState.STALE, age=300)):
        for w in CertsPlugin.widgets.values():
            for opts in ({}, {"max": 1, "only_problems": "true"}):
                for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                    render(w(opts), view, *size, LINUX)


def test_check_config_refuses_bad_probes_dates_and_duplicates():
    base = {"id": "c", "type": "certs"}
    for bad, path in (({"probes": ["example.com", "ftp://example.com"]}, ["probes", 1]),
                      ({"known": [{"name": "t", "expires": "soon"}]}, ["known", 0, "expires"]),
                      ({"known": [{"name": "t", "expires": "2027-01-01"}, {"name": "T", "expires": "2027-02-01"}]},
                       ["known", 1, "name"]),
                      ({}, ["probes"])):
        with pytest.raises(jsonschema.ValidationError) as e:
            validate_options(CertsPlugin, {**base, **bad})
        assert list(e.value.path) == path


def test_ipv6_name_is_bracketed():
    assert Target("[2001:db8::1]:8443").name == "[2001:db8::1]:8443"
    assert Target("192.0.2.5").name == "192.0.2.5:443"


def test_thresholds_compare_the_exact_time_left():
    p = CertsPlugin(now=lambda: 0.0)
    # 3.5 days left: not "within 3 days" (crit), but within 14 (warn)
    item, _row = p._judge("k", "n", "known", 3.5 * DAY, 0.0, 14, 3, "", "")
    assert item.severity is Severity.WARN
    item, _row = p._judge("k", "n", "known", 2.9 * DAY, 0.0, 14, 3, "", "")
    assert item.severity is Severity.CRIT
    # crit_days 0: only an expired certificate is critical
    item, _row = p._judge("k", "n", "known", 0.5 * DAY, 0.0, 14, 0, "", "")
    assert item.severity is Severity.WARN
