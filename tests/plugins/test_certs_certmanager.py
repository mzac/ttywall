"""certs plugin, cert-manager Certificates through the fake Kubernetes API (synthetic data only)."""

from __future__ import annotations

import jsonschema
import pytest

from tests.plugins.fakes.certmanager import DAY, TOKEN, FakeCertManager, certificate
from tests.plugins.harness import Harness
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.certs import CertsPlugin

NOW = 1_800_000_000.0


async def poll(fake, secrets=None, test=False, **config):
    p = CertsPlugin(now=lambda: NOW)
    h = Harness(p, {"api_server": fake.url, "certmanager": True, **config},
                {"token": TOKEN} if secrets is None else secrets)
    try:
        return await (p.test(h.ctx) if test else p.poll(h.ctx))
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def cm():
    f = FakeCertManager(NOW)
    await f.start()
    yield f
    await f.stop()


def test_schema_and_check_config():
    jsonschema.Draft202012Validator.check_schema(CertsPlugin.config_schema)
    ok = {"id": "c", "type": "certs", "certmanager": True, "api_server": "https://192.0.2.10:6443"}
    validate_options(CertsPlugin, ok)
    with pytest.raises(jsonschema.ValidationError):
        validate_options(CertsPlugin, {**ok, "namespace": "Bad Ns"})
    assert CertsPlugin.check_config({"certmanager": True}) is None
    assert CertsPlugin.check_config({}) is not None


async def test_healthy(cm):
    snap = await poll(cm)
    k = by_key(snap)
    assert set(k) == {"certmanager/apps/web", "certmanager/apps/api", "certmanager/mail/mail"}
    assert all(i.severity is Severity.OK for i in snap.items)
    assert k["certmanager/apps/web"].labels["issuer"] == "letsencrypt"
    assert snap.facts["total"] == 3
    assert snap.facts["certs"][0][0] == "apps/web"  # soonest expiry first
    assert cm.violations == []
    assert all(m == "GET" for m, _ in cm.requests)


async def test_expiry_thresholds_as_probes(cm):
    cm.certs = [certificate("a", "x", NOW, days=10), certificate("b", "x", NOW, days=2),
                certificate("c", "x", NOW, days=-1)]
    k = by_key(await poll(cm))
    assert k["certmanager/x/a"].severity is Severity.WARN
    assert k["certmanager/x/b"].severity is Severity.CRIT
    assert k["certmanager/x/c"].severity is Severity.CRIT and "expired" in k["certmanager/x/c"].detail
    k = by_key(await poll(cm, warn_days=30))
    assert k["certmanager/x/a"].severity is Severity.WARN


async def test_not_ready_and_never_issued(cm):
    cm.certs = [certificate("a", "x", NOW, ready=False, reason="Failed"),
                certificate("b", "x", NOW, days=None, ready=False, reason="Pending", renew_days=None),
                certificate("c", "x", NOW, days=None, ready=True, renew_days=None)]
    k = by_key(await poll(cm))
    assert k["certmanager/x/a"].severity is Severity.WARN and "not ready: Failed" in k["certmanager/x/a"].detail
    assert k["certmanager/x/b"].severity is Severity.WARN
    assert k["certmanager/x/c"].severity is Severity.OK


async def test_renewal_overdue(cm):
    cm.certs = [certificate("a", "x", NOW, days=20, renew_days=-2), certificate("b", "x", NOW, days=20, renew_days=-0.01)]
    k = by_key(await poll(cm, warn_days=14))
    assert k["certmanager/x/a"].severity is Severity.WARN and "renewal overdue" in k["certmanager/x/a"].detail
    assert k["certmanager/x/b"].severity is Severity.OK  # inside the grace hour... (a few minutes past)


async def test_namespace_ignore_and_paging(cm):
    cm.page = 1
    assert set(by_key(await poll(cm, namespace="apps"))) == {"certmanager/apps/web", "certmanager/apps/api"}
    assert "/namespaces/apps/" in cm.requests[-1][1] or any("/namespaces/apps/" in p for _, p in cm.requests)
    k = by_key(await poll(cm, ignore_certificates=["mail/*"]))
    assert "certmanager/mail/mail" not in k and len(k) == 2
    assert len(by_key(await poll(cm))) == 3  # every page read


async def test_forbidden_and_missing_crd(cm):
    cm.status = 403
    with pytest.raises(AuthError):
        await poll(cm)
    cm.status = 404
    with pytest.raises(ValueError, match="cert-manager"):
        await poll(cm)


async def test_wrong_token(cm):
    with pytest.raises(AuthError):
        await poll(cm, secrets={"token": "wrong"})


async def test_untrusted_text_is_cleaned(cm):
    cm.certs = [certificate("a\x1b[31m", "x", NOW, ready=False, reason="Bad\x07Reason")]
    snap = await poll(cm)
    for i in snap.items:
        assert "\x1b" not in i.title + i.detail and "\x07" not in i.detail


async def test_connection_test(cm):
    assert "3 cert-manager Certificate(s)" in await poll(cm, test=True)
