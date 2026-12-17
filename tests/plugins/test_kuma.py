"""kuma plugin against the fake Uptime Kuma /metrics (synthetic data only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.uptime import FakeKuma
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.kuma import KumaPlugin, parse_metrics

NOW = 1_800_000_000.0
KEY = "synthetic-kuma-key-0001"
SEC = {"api_key": KEY}

async def poll(plugin, fake, secrets=None, **config):
    h = Harness(plugin, {"url": fake.url, **config}, secrets or {})
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def run_test(plugin, fake, secrets=None, **config):
    h = Harness(plugin, {"url": fake.url, **config}, secrets or {})
    try:
        return await plugin.test(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def kuma():
    f = FakeKuma()
    await f.start()
    yield f
    await f.stop()



def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(KumaPlugin.config_schema)
    validate_options(KumaPlugin, {"id": "a", "type": "kuma", "url": "https://x.example.com", "interval": 30})
    for bad in ({"id": "a", "type": "kuma"},
                {"id": "a", "type": "kuma", "url": "https://x", "severity": {"down": "boom"}},
                {"id": "a", "type": "kuma", "url": "https://x", "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(KumaPlugin, bad)
    validate_options(KumaPlugin, {"id": "a", "type": "kuma", "url": "https://x", "api_key_env": "K"})
    with pytest.raises(jsonschema.ValidationError):
        validate_options(KumaPlugin, {"id": "a", "type": "kuma", "url": "https://x", "api_key": "clear"})
    assert set(KumaPlugin.secrets) == {"api_key"}

def test_metrics_parser_handles_escapes_and_ignores_the_rest():
    text = ('# TYPE x gauge\nmonitor_status{monitor_name="a \\"b\\", c",monitor_type="http"} 1 1700000000\n'
            'other_metric{a="b"} 5\nmonitor_status{monitor_name="plain"} 0\n')
    got = parse_metrics(text, {"monitor_status"})
    assert got == [("monitor_status", {"monitor_name": 'a "b", c', "monitor_type": "http"}, 1.0),
                   ("monitor_status", {"monitor_name": "plain"}, 0.0)]
    with pytest.raises(ValueError):
        parse_metrics('monitor_status{monitor_name=x} 1\n', {"monitor_status"})


async def test_kuma_states_and_severity(kuma):
    kuma.status.update(api=0, backup=2, web=3)
    snap = await poll(KumaPlugin(), kuma, SEC)
    k = by_key(snap)
    assert (k["api"].severity, k["backup"].severity, k["web"].severity) == (Severity.CRIT, Severity.INFO, Severity.INFO)
    assert snap.facts["down"] == 1 and snap.facts["total"] == 3 and snap.facts["monitors"][0]["name"] == "api"
    kuma.status.update(api=1, backup=1, web=1)
    snap = await poll(KumaPlugin(), kuma, SEC)
    assert all(i.severity is Severity.OK for i in snap.items) and snap.items[0].detail == "42 ms"
    assert by_key(await poll(KumaPlugin(), kuma, SEC, severity={"down": "warn"}))["api"].severity is Severity.OK


async def test_kuma_certificate_days(kuma):
    kuma.cert_days = {"web": 9, "api": 90}
    snap = await poll(KumaPlugin(), kuma, SEC)
    c = by_key(snap)["web: certificate"]
    assert c.severity is Severity.WARN and "9 d" in c.detail and "api: certificate" not in by_key(snap)
    assert "web: certificate" not in by_key(await poll(KumaPlugin(), kuma, SEC, cert_warn_days=0))


async def test_kuma_duplicate_names_stay_distinct(kuma):
    kuma.raw = ('monitor_status{monitor_name="dup",monitor_type="http"} 1\n'
                'monitor_status{monitor_name="dup",monitor_type="ping"} 0\n')
    snap = await poll(KumaPlugin(), kuma, SEC)
    assert set(by_key(snap)) == {"dup", "dup #2"}
    kuma.raw = ('monitor_status{monitor_name="dup",monitor_type="http"} 1\n'
                'monitor_status{monitor_name="dup",monitor_type="keyword"} 1\n'
                'monitor_cert_days_remaining{monitor_name="dup",monitor_type="http"} 3\n'
                'monitor_cert_days_remaining{monitor_name="dup",monitor_type="keyword"} 5\n')
    k = by_key(await poll(KumaPlugin(), kuma, SEC))  # one certificate item per monitor, keys as unique as theirs
    assert "3 d" in k["dup: certificate"].detail and "5 d" in k["dup #2: certificate"].detail


async def test_kuma_wrong_key_is_an_auth_error_without_the_secret(kuma, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(KumaPlugin(), kuma, {"api_key": "wrong-marker-key-9999"})
    assert "wrong-marker-key-9999" not in str(e.value) + caplog.text and "401" in str(e.value)
    kuma.key = None  # metrics authentication switched off: no key needed
    assert (await poll(KumaPlugin(), kuma)).facts["total"] == 3


async def test_kuma_malformed_and_errors(kuma):
    for raw in ("<html>oops</html>", "", 'monitor_status{monitor_name="a"} 9\n', 'monitor_status{monitor_name="a"} nan\n'):
        kuma.raw = raw
        with pytest.raises(ValueError):
            await poll(KumaPlugin(), kuma, SEC)
    kuma.raw = None
    kuma.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(KumaPlugin(), kuma, SEC)


async def test_kuma_problem_clears_when_the_monitor_recovers(kuma):
    kuma.status["api"] = 0
    assert by_key(await poll(KumaPlugin(), kuma, SEC))["api"].severity is Severity.CRIT
    kuma.status["api"] = 1
    assert by_key(await poll(KumaPlugin(), kuma, SEC))["api"].severity is Severity.OK


async def test_kuma_unreachable_is_failed(kuma):
    url = kuma.url
    await kuma.stop()
    cfg = {"id": "k", "type": "kuma", "url": url, "api_key_env": "KUMA_TEST_KEY2"}
    async with scheduled(Clock(), cfg, {"KUMA_TEST_KEY2": KEY}) as store:
        await wait_state(store, "k", SourceState.FAILED)


async def test_kuma_only_reads_and_test(kuma):
    assert await run_test(KumaPlugin(), kuma, SEC) == "connected; 3 monitors"
    assert kuma.violations == [] and {m for m, _ in kuma.requests} == {"GET"}



async def test_scheduler_shows_auth_failed(kuma, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "k", "type": "kuma", "url": kuma.url, "api_key_env": "KUMA_TEST_KEY"}
    async with scheduled(Clock(), cfg, {"KUMA_TEST_KEY": "wrong-marker-key-9999"}) as store:
        await wait_state(store, "k", SourceState.AUTH_FAILED)
        assert "wrong-marker-key-9999" not in (store.view("k").status.last_error or "") + caplog.text



async def test_widget_golden_frames(kuma):
    kuma.status.update(api=0, backup=2)
    kuma.cert_days = {"web": 5}
    view = view_of(await poll(KumaPlugin(), kuma, SEC), now=NOW)
    for wn in ("summary", "monitors", "problems"):
        check_golden(f"kuma_{wn}", KumaPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(kuma):
    from ttywall.render.term import LINUX

    snap = await poll(KumaPlugin(), kuma, SEC)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in KumaPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
        render(KumaPlugin.widgets["monitors"]({"only_problems": True, "max": 2}), view, 80, 24, LINUX)
