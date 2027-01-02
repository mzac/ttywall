"""wspr plugin against a fake wspr.live (synthetic callsigns and grid squares only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.wspr import ME, FakeWsprLive, document, row
from tests.plugins.harness import T0, Harness, check_golden, render, view_of
from ttywall.plugin_api import AuthError
from ttywall.plugins import pskreporter as P
from ttywall.plugins import wspr as W
from ttywall.plugins.base import validate_options
from ttywall.render.term import LINUX

SECRETS = {"callsign": "n0call", "locator": "JJ00aa"}


class Clock:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
async def hq():
    f = FakeWsprLive()
    await f.start()
    yield f
    await f.stop()
    assert not f.violations


def harness(hq, secrets=SECRETS, clock=None, gate=None, **config):
    return Harness(W.WsprPlugin(clock or Clock(), gate or P.Gate(min_gap=W.MIN_GAP)), {"url": hq.url, **config}, secrets)


async def poll(hq, **kw):
    h = harness(hq, **kw)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_is_strict_and_the_callsign_is_a_secret():
    jsonschema.Draft202012Validator.check_schema(W.WsprPlugin.config_schema)
    validate_options(W.WsprPlugin, {"id": "w", "type": "wspr", "window": 30, "interval": "15m"})
    for bad in ({"callsign": ME}, {"locator": "JJ00aa"}, {"window": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(W.WsprPlugin, {"id": "w", "type": "wspr", **bad})
    assert set(W.WsprPlugin.secrets) == {"callsign", "locator"}
    assert W.WsprPlugin.default_interval >= 900
    assert W.WsprPlugin.GATE is not P.PskReporterPlugin.GATE


async def test_one_select_limited_by_time_and_band_and_no_locator_sent(hq):
    await poll(hq, window=30)
    (query,) = hq.queries
    assert query.startswith("SELECT ") and "FROM wspr.rx WHERE band IN (" in query and ";" not in query
    assert f"time >= toDateTime({int(T0) - 1800})" in query and "LIMIT 5000" in query
    assert "tx_sign IN ('N0CALL')" in query and "rx_sign LIKE 'N0CALL/%'" in query
    assert "JJ00" not in hq.requests[0][1]


def test_a_prefixed_call_also_asks_for_the_base_call():
    q = W.query_of("VE0/N0CALL", 0)
    assert "tx_sign IN ('N0CALL', 'VE0/N0CALL')" in q


async def test_spots_distances_facts_and_the_credit(hq):
    snap = await poll(hq)
    items = {i.key: i for i in snap.items}
    assert set(items) == {"band/40m", "band/20m", "spot/heard_by/20m/X1TEST", "spot/heard_by/40m/X2TEST",
                          "spot/heard_by/20m/X3TEST", "spot/heard/20m/X4TEST"}
    f = snap.facts
    assert f["credit"] == W.CREDIT and f["credit_required"] is True
    assert (f["heard_by"], f["heard"], f["reports"]) == (3, 1, 4)
    assert (f["snr_best_20m"], f["snr_best_40m"]) == (-8, -21)  # the newest report per station and band
    assert f["farthest_km"] > 2000
    x1 = items["spot/heard_by/20m/X1TEST"].labels
    assert x1["mode"] == "WSPR" and 1150 < int(x1["km"]) < 1300
    assert ME not in repr(snap)
    view = view_of(snap)
    for name in ("spots", "bands"):
        text = render(W.WsprPlugin.widgets[name]({}), view, 80, 24, LINUX)
        assert W.CREDIT in text and "PSK Reporter" not in text


async def test_no_account_so_a_refusal_is_not_auth_failed(hq):
    hq.status = 403
    with pytest.raises(ConnectionError) as e:
        await poll(hq)
    assert not isinstance(e.value, AuthError)


async def test_golden_frames(hq):
    view = view_of(await poll(hq))
    check_golden("wspr_spots", W.WsprPlugin.widgets["spots"]({}), view)
    check_golden("wspr_bands", W.WsprPlugin.widgets["bands"]({}), view)


async def test_malformed_answers_and_rows(hq):
    hq.body = document(row(ME, "X1TEST", ago=5, hz=14_097_000), ["short"], "text", [None] * 7,
                       row(ME, "<b>", ago=5, hz=14_097_000))
    snap = await poll(hq)
    assert [i.title for i in snap.items if i.labels["kind"] == "spot"] == ["X1TEST"]
    for bad in ("not json", "[]", '{"data": 3}', ""):
        hq.body = bad
        with pytest.raises(ValueError):
            await poll(hq)


async def test_the_request_rate_is_limited(hq):
    clock, gate = Clock(), P.Gate(min_gap=W.MIN_GAP)
    h = harness(hq, clock=clock, gate=gate)
    try:
        await h.plugin.poll(h.ctx)
        clock.t += 600
        await h.plugin.poll(h.ctx)                       # cached
        assert hq.count() == 1
        clock.t += 301
        await h.plugin.poll(h.ctx)
        assert hq.count() == 2
        hq.status = 429
        clock.t += P.MIN_QUERY + 1
        with pytest.raises(ConnectionError, match="429"):
            await h.plugin.poll(h.ctx)
        hq.status = 200
        clock.t += P.BLOCKED_FOR - 60
        with pytest.raises(ConnectionError, match="wspr.live may be asked again"):
            await h.plugin.poll(h.ctx)
        assert hq.count() == 3
    finally:
        await h.sessions.close()


async def test_the_callsign_never_appears_in_errors_or_logs(hq, caplog):
    caplog.set_level(logging.DEBUG)
    secrets = {"callsign": "X8LEAK", "locator": "JJ00aa"}
    errors = []
    for status, body in ((500, ""), (200, "not json X8LEAK")):
        hq.status, hq.body = status, body
        with pytest.raises(Exception) as e:
            await poll(hq, secrets=secrets)
        errors.append(str(e.value))
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("ttywall")]
    assert not any("X8LEAK" in s or "JJ00" in s for s in errors + ours)
