"""pskreporter plugin against a fake PSK Reporter (synthetic callsigns and grid squares only)."""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import parse_qs, urlsplit

import jsonschema
import pytest

from tests.plugins.fakes.pskreporter import ME, XML, FakePskReporter, document, report
from tests.plugins.harness import T0, Harness, check_golden, render, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import pskreporter as P
from ttywall.plugins.base import validate_options
from ttywall.plugins.pskreporter import Gate, PskReporterPlugin
from ttywall.render.term import LINUX

SECRETS = {"callsign": "n0call", "locator": "JJ00aa"}


class Clock:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> float:
        return self.t


@pytest.fixture
async def hq():
    f = FakePskReporter()
    await f.start()
    yield f
    await f.stop()
    assert not f.violations


def harness(hq, secrets=SECRETS, clock=None, gate=None, **config):
    return Harness(PskReporterPlugin(clock or Clock(), gate or Gate()), {"url": hq.url, **config}, secrets)


async def poll(hq, **kw):
    h = harness(hq, **kw)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_schema_is_strict_and_the_callsign_is_a_secret():
    jsonschema.Draft202012Validator.check_schema(PskReporterPlugin.config_schema)
    validate_options(PskReporterPlugin, {"id": "p", "type": "pskreporter", "window": 30, "interval": "15m"})
    for bad in ({"callsign": ME}, {"locator": "JJ00aa"}, {"window": 1}, {"window": 2000}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(PskReporterPlugin, {"id": "p", "type": "pskreporter", **bad})
    assert set(PskReporterPlugin.secrets) == {"callsign", "locator"}


def test_check_secret_never_quotes_the_value():
    PskReporterPlugin.check_secret("callsign", "n0call/p", {})
    PskReporterPlugin.check_secret("locator", "JJ00", {})
    for name, value in (("callsign", "qrz please"), ("callsign", "ABCDEF"), ("locator", "ZZ99zz")):
        with pytest.raises(ValueError) as e:
            PskReporterPlugin.check_secret(name, value, {})
        assert value not in str(e.value)


async def test_request_is_one_get_with_the_project_as_contact(hq):
    await poll(hq, window=30)
    (method, path), = hq.requests
    q = parse_qs(urlsplit(path).query)
    assert method == "GET" and q["callsign"] == [ME] and q["flowStartSeconds"] == ["-1800"] and q["rronly"] == ["1"]
    assert q["appcontact"] == ["https://github.com/mzac/ttywall"]
    assert "JJ00" not in path


async def test_both_directions_bands_distances_and_nothing_is_a_problem(hq):
    snap = await poll(hq)
    items = {i.key: i for i in snap.items}
    assert set(items) == {"band/40m", "band/20m", "spot/heard_by/20m/X1TEST", "spot/heard_by/40m/X2TEST_P",
                          "spot/heard_by/20m/X3TEST", "spot/heard/20m/X4TEST"}
    assert all(i.severity is Severity.OK for i in snap.items)
    f = snap.facts
    assert f["credit"] == "PSK Reporter" and f["credit_required"] is True     # #805
    assert (f["heard_by"], f["heard"], f["reports"], f["bands"]) == (3, 1, 4, 2)
    assert (f["heard_by_20m"], f["heard_20m"], f["heard_by_40m"], f["best_band"]) == (2, 1, 1, "20m")
    assert f["farthest_call"] == "X2TEST/P" and f["farthest_km"] > 2000 and f["farthest_call_heard"] == "X4TEST"
    x1 = items["spot/heard_by/20m/X1TEST"].labels
    assert x1["snr"] == "-8" and 1150 < int(x1["km"]) < 1300 and 55 < int(x1["deg"]) < 70  # the newer of the two
    assert items["spot/heard_by/20m/X3TEST"].labels["km"] == ""  # no locator, no distance
    assert ME not in repr(snap) and "n0call" not in repr(snap)


async def test_without_a_locator_no_distances(hq):
    snap = await poll(hq, secrets={"callsign": ME})
    assert "farthest_km" not in snap.facts
    assert all(not i.labels.get("km") for i in snap.items)


async def test_no_account_so_a_refusal_is_not_auth_failed(hq):
    """There are no credentials to be wrong: 401/403 is an ordinary failure, never ``auth_failed``."""
    hq.status = 403
    with pytest.raises(ConnectionError) as e:
        await poll(hq)
    assert not isinstance(e.value, AuthError)


async def test_malformed_and_untrusted_answers_are_dropped_or_refused(hq):
    hq.xml = document(report(ME, "&#127;[2J", ago=5, hz=14_074_000),
                      report(ME, "X1TEST", ago=5, hz=14_074_000, mode="<bad>".replace("<", "&lt;"), snr="nan"),
                      report(ME, "X2TEST", ago=5, hz=1, receiver_grid="nonsense"))
    snap = await poll(hq)
    spots = [i for i in snap.items if i.labels["kind"] == "spot"]
    assert sorted(i.title for i in spots) == ["X1TEST", "X2TEST"]
    assert {i.labels["mode"] for i in spots} <= {"", "FT8"} and {i.labels["band"] for i in spots} == {"20m", "other"}
    for bad in ("not xml", "", "<html><body/></html>",
                '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "b">]><receptionReports>&a;</receptionReports>'):
        hq.xml = bad
        with pytest.raises(ValueError):
            await poll(hq)


async def test_an_empty_answer_is_zero_reports(hq):
    hq.xml = document()
    snap = await poll(hq)
    assert snap.items == () and snap.facts["heard_by"] == 0 and snap.facts["heard"] == 0


async def test_the_request_rate_is_limited_across_instances_and_restarts(hq):
    clock, gate = Clock(), Gate()
    h = harness(hq, clock=clock, gate=gate)
    try:
        await h.plugin.poll(h.ctx)
        clock.t += 300
        await h.plugin.poll(h.ctx)                       # cached
        assert "connected" in await h.plugin.test(h.ctx)  # cached too
        assert hq.count() == 1
        other = harness(hq, {"callsign": "X9TEST"}, clock, gate)  # another call, same server: the gap holds
        try:
            with pytest.raises(ConnectionError, match="waiting"):
                await other.plugin.poll(other.ctx)
            assert "not asked" in await other.plugin.test(other.ctx)
            clock.t += P.MIN_GAP
            await other.plugin.poll(other.ctx)
        finally:
            await other.sessions.close()
        assert hq.count() == 2
        clock.t = T0 + P.MIN_QUERY + P.MIN_GAP
        await h.plugin.poll(h.ctx)
        assert hq.count() == 3
        saved = h.ctx.load_state()
        assert set(saved) == {"next"}
        restarted = harness(hq, clock=clock, gate=Gate())  # a new process: only the saved time is left
        restarted.ctx.save_state(saved)
        try:
            with pytest.raises(ConnectionError, match="waiting"):
                await restarted.plugin.poll(restarted.ctx)
        finally:
            await restarted.sessions.close()
        assert hq.count() == 3
    finally:
        await h.sessions.close()


async def test_429_silences_for_an_hour(hq):
    clock, gate = Clock(), Gate()
    hq.status = 429
    h = harness(hq, clock=clock, gate=gate)
    try:
        with pytest.raises(ConnectionError, match="429"):
            await h.plugin.poll(h.ctx)
        hq.status = 200
        clock.t += P.BLOCKED_FOR - 60
        with pytest.raises(ConnectionError, match="waiting"):
            await h.plugin.poll(h.ctx)
        assert hq.count() == 1
        clock.t += 61
        await h.plugin.poll(h.ctx)
        assert hq.count() == 2
    finally:
        await h.sessions.close()


async def test_run_waits_instead_of_failing_when_nothing_may_be_asked(hq):
    gate = Gate()
    gate.asked(hq.url + "/query", ME, T0)
    h = harness(hq, gate=gate)
    h.start()
    await asyncio.sleep(0.1)
    assert not h.task.done() and not h.snaps and hq.count() == 0
    await h.stop()


async def test_the_callsign_never_appears_in_errors_or_logs(hq, caplog):
    caplog.set_level(logging.DEBUG)
    secrets = {"callsign": "X8LEAK", "locator": "JJ00aa"}
    errors = []
    for status, location, xml in ((500, "", XML), (302, "http://192.0.2.1/?callsign=X8LEAK", XML),
                                  (200, "", "not xml X8LEAK")):
        hq.status, hq.location, hq.xml = status, location, xml
        with pytest.raises(Exception) as e:
            await poll(hq, secrets=secrets)
        errors.append(str(e.value))
    url = hq.url
    await hq.stop()
    hq.url = url
    with pytest.raises(ConnectionError) as e:
        await poll(hq, secrets=secrets)
    errors.append(str(e.value))
    assert e.value.__suppress_context__
    ours = [r.getMessage() for r in caplog.records if r.name.startswith("ttywall")]
    assert not any("X8LEAK" in s or "JJ00" in s for s in errors + ours)


async def test_widgets(hq):
    snap = await poll(hq)
    view = view_of(snap)
    check_golden("pskreporter_spots", PskReporterPlugin.widgets["spots"]({}), view)
    check_golden("pskreporter_bands", PskReporterPlugin.widgets["bands"]({}), view)
    only = render(PskReporterPlugin.widgets["spots"]({"direction": "heard", "units": "mi"}), view, 80, 24, LINUX)
    assert "X4TEST" in only and "X1TEST" not in only and " mi" in only
    empty = view_of(P.snapshot_of([], 60))
    for name in ("spots", "bands"):
        assert "no reports" in render(PskReporterPlugin.widgets[name]({}), empty, 40, 8, LINUX)


def test_a_long_suffix_is_not_the_callsign():
    assert P.base_call("N0CALL/MOBILE") == P.base_call("VE0/N0CALL/P") == "N0CALL"
    reports = P.parse_reports(document(report("X1TEST/MOBILE", "X2TEST", ago=5, hz=14_074_000)).encode())
    assert P.spots_of(reports, "N0CALL/MOBILE", None, T0, 3600) == []


def test_a_full_table_keeps_the_credit_and_keys_are_unique():
    calls = [c for n in range(100, 130) for c in (f"X{n}T/P", f"X{n}T-P")]
    reports = P.parse_reports(document(*(report(ME, c, ago=5, hz=14_074_000) for c in calls)).encode())
    snap = P.snapshot_of(P.spots_of(reports, ME, None, T0, 3600), 60)
    assert len({i.key for i in snap.items}) == len(snap.items) == len(calls) + 1
    for w, h in ((40, 8), (160, 45), (240, 67)):
        text = render(PskReporterPlugin.widgets["spots"]({}), view_of(snap), w, h, LINUX)
        assert "PSK Reporter" in text and (h > 60 or " more" in text)


async def test_more_records_than_asked_for_keep_the_newest_wherever_they_are(hq):
    """The service may ignore ``rptlimit``, and its order is not documented."""
    old = [report(ME, "X1TEST", ago=3000, hz=14_074_000)] * (P.ASK_REPORTS + 500)
    hq.xml = document(*old, report(ME, "X2TEST", ago=5, hz=14_074_000))
    snap = await poll(hq)
    assert [i.title for i in snap.items if i.labels["kind"] == "spot"] == ["X2TEST", "X1TEST"]
