"""starlink plugin against the fake dish (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.starlink import FakeStarlink, status
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import Severity
from ttywall.plugins import _grpcweb as pb
from ttywall.plugins.base import validate_options
from ttywall.plugins.starlink import StarlinkPlugin
from ttywall.render.term import LINUX

NOW = 1_797_544_800.0


@pytest.fixture
async def dish():
    f = FakeStarlink()
    await f.start()
    yield f
    await f.stop()


class Run:
    """One plugin instance and one Harness, so the ring and the outage log persist across polls."""

    def __init__(self, dish: FakeStarlink, now: float = NOW, **config) -> None:
        self.t = now
        self.h = Harness(StarlinkPlugin(now=lambda: self.t), {"url": dish.url, **config})

    async def poll(self):
        return await self.h.plugin.poll(self.h.ctx)

    async def close(self):
        await self.h.sessions.close()


async def poll(dish, **config):
    r = Run(dish, **config)
    try:
        return await r.poll()
    finally:
        await r.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(StarlinkPlugin.config_schema)
    validate_options(StarlinkPlugin, {"id": "s", "type": "starlink", "url": "http://192.168.100.1:9201",
                                      "obstruction_warn": 3, "interval": "30s"})
    validate_options(StarlinkPlugin, {"id": "s", "type": "starlink"})
    for bad in ({"id": "s", "type": "starlink", "loss_warn": 101}, {"id": "s", "type": "starlink", "token": "x"},
                {"id": "s", "type": "starlink", "severity": {"alert": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(StarlinkPlugin, bad)
    assert StarlinkPlugin.api == 1 and not StarlinkPlugin.secrets


async def test_healthy(dish):
    snap = await poll(dish)
    assert all(i.severity is Severity.OK for i in snap.items)
    assert {i.key for i in snap.items} == {"link", "obstruction", "loss"}
    f = snap.facts
    assert (f["state"], f["down_mbps"], f["up_mbps"], f["latency_ms"]) == ("connected", 180.0, 22.0, 31.0)
    assert f["loss_pct"] == 0.2 and f["obstruction_pct"] == 1.2 and f["uptime"] == 864000.0
    assert f["software"] == "2026.12.01.mr0" and f["alerts"] == [] and f["outages_24h"] == 0
    assert f["strip"] == "180/22 Mbit/s"


async def test_searching_and_booting(dish):
    dish.message = status(state=2, outage=(5, 1000, 42.0))
    k = by_key(await poll(dish))["link"]
    assert k.severity is Severity.CRIT and "searching: no satellites" in k.detail
    dish.message = status(state=3)
    assert by_key(await poll(dish))["link"].severity is Severity.WARN
    dish.message = status(state=2)
    assert by_key(await poll(dish, severity={"disconnected": "warn"}))["link"].severity is Severity.WARN
    dish.message = status(state=1)
    assert by_key(await poll(dish))["link"].severity is Severity.OK  # cleared


async def test_state_field_missing_falls_back(dish):
    dish.message = status(state=None, outage=(6, 5, 3.0))
    assert by_key(await poll(dish))["link"].severity is Severity.CRIT
    dish.message = status(state=None, outage=(1, 5, 3.0))
    k = by_key(await poll(dish))["link"]
    assert k.severity is Severity.WARN and k.detail == "booting"
    dish.message = status(state=1, outage=(5, 5, 3.0))  # the outage in progress wins over an old state field
    assert by_key(await poll(dish))["link"].severity is Severity.CRIT
    dish.message = status(state=None)
    assert by_key(await poll(dish))["link"].severity is Severity.OK
    dish.message = status(state=None, down_mbps=0, latency=0)
    assert (await poll(dish)).facts["state"] == "connected"


async def test_obstruction_loss_latency_thresholds(dish):
    dish.message = status(obstruction=0.08, drop=0.2, latency=180.0)
    k = by_key(await poll(dish, latency_warn=100))
    assert k["obstruction"].severity is Severity.WARN and "8.0%" in k["obstruction"].detail
    assert k["loss"].severity is Severity.WARN and k["latency"].severity is Severity.WARN
    k = by_key(await poll(dish))
    assert "latency" not in k  # not judged without a limit
    k = by_key(await poll(dish, obstruction_warn=0, loss_warn=0))
    assert k["obstruction"].severity is Severity.OK and k["loss"].severity is Severity.OK
    k = by_key(await poll(dish, obstruction_warn=10, severity={"loss": "crit"}))
    assert k["obstruction"].severity is Severity.OK and k["loss"].severity is Severity.CRIT
    dish.message = status()
    assert all(i.severity is Severity.OK for i in (await poll(dish, latency_warn=100)).items)


async def test_alerts(dish):
    dish.message = status(alerts=(2, 8, 1, 3))
    snap = await poll(dish)
    k = by_key(snap)
    assert k["alert/thermal_throttle"].severity is Severity.WARN and k["alert/motors_stuck"].severity is Severity.WARN
    assert k["alert/install_pending"].severity is Severity.INFO and k["alert/thermal_shutdown"].severity is Severity.CRIT
    assert snap.facts["alerts"] == ["motors_stuck", "thermal_throttle", "thermal_shutdown", "install_pending"]
    k = by_key(await poll(dish, severity={"alert": "crit", "update": "ok"}))
    assert k["alert/motors_stuck"].severity is Severity.CRIT and k["alert/install_pending"].severity is Severity.OK
    dish.message = status()
    assert not [i for i in (await poll(dish)).items if i.key.startswith("alert/")]  # cleared


async def test_outage_log_is_kept_deduplicated_and_expires(dish):
    r = Run(dish)
    try:
        dish.message = status(state=2, outage=(5, 1000, 60.0))
        f = (await r.poll()).facts
        assert f["outages_24h"] == 1 and f["outages"][0]["cause"] == "no satellites"
        r.t += 30
        dish.message = status(state=2, outage=(5, 1000, 90.0))  # the same outage, longer
        f = (await r.poll()).facts
        assert f["outages_24h"] == 1 and f["outage_seconds_24h"] == 90.0
        dish.message = status()
        r.t += 30
        assert (await r.poll()).facts["outages_24h"] == 1  # still remembered after it ended
        dish.message = status(state=2, outage=(6, 2000, 5.0))
        r.t += 600
        assert (await r.poll()).facts["outages_24h"] == 2
        dish.message = status()
        r.t += 25 * 3600
        assert (await r.poll()).facts["outages_24h"] == 0  # older than 24 h
        # a restart: a new plugin instance reads the log from the saved state
        r.t = NOW
        dish.message = status(state=2, outage=(5, 3000, 10.0))
        await r.poll()
        again = StarlinkPlugin(now=lambda: r.t + 5)
        assert (await again.poll(r.h.ctx)).facts["outages_24h"] == 1
        # an outage without a start time is matched by when it began
        r.t += 3600
        dish.message = status(state=2, outage=(4, 0, 20.0))
        n = (await r.poll()).facts["outages_24h"]
        r.t += 30
        dish.message = status(state=2, outage=(4, 0, 50.0))
        assert (await r.poll()).facts["outages_24h"] == n
    finally:
        await r.close()


async def test_history_ring_grows(dish):
    r = Run(dish)
    try:
        for v in (10, 20, 30):
            dish.message = status(down_mbps=v)
            snap = await r.poll()
        assert snap.facts["history_down"] == [10.0, 20.0, 30.0] and len(snap.facts["history_latency"]) == 3
    finally:
        await r.close()


async def test_http_and_grpc_errors(dish):
    dish.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(dish)
    dish.status_override = None
    dish.grpc_status = "12"
    with pytest.raises(ValueError, match="does not offer"):
        await poll(dish)
    dish.grpc_status = "0"


async def test_malformed_answers_raise_nothing_invented(dish):
    good = pb.frame(pb._enc_varint(2004 << 3 | 2) + b"\x00")
    for raw in (b"<html>no</html>", b"\x00\x00\x00\x00\x09abc", b"", pb.frame(b"\xff\xff\xff"), good,
                pb.frame(pb._enc_varint(2004 << 3 | 2) + pb._enc_varint(5) + b"\x01"),
                pb.frame(pb._enc_varint(2004 << 3 | 2) + pb._enc_varint(10)
                         + pb._enc_varint(1007 << 3 | 0) + b"\x01" + b"\x00" * 7)):
        dish.raw = raw
        with pytest.raises(ValueError):
            await poll(dish)
    dish.raw = None
    # nothing that says what the link is: refused
    dish.message = pb._enc_varint(1007 << 3) + b"\x01"
    with pytest.raises(ValueError, match="no state"):
        await poll(dish)


async def test_field_of_another_wire_type_is_read_as_absent(dish):
    # a firmware where the down rate is a varint and the latency is NaN: the rest still works, Test names the field
    dish.message = status(latency=float("nan")) + pb._enc_varint(1007 << 3) + b"\x01"  # the last value counts
    snap = await poll(dish)
    assert snap.facts["state"] == "connected" and "latency_ms" not in snap.facts and "down_mbps" not in snap.facts
    assert snap.facts["up_mbps"] == 22.0
    h = Harness(StarlinkPlugin(), {"url": dish.url})
    try:
        msg = await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()
    assert "fields not understood" in msg and "downlink_throughput_bps" in msg


async def test_scheduler_unreachable_is_failed(dish):
    url = dish.url
    await dish.stop()
    cfg = {"id": "sl", "type": "starlink", "url": url}
    async with scheduled(Clock(), cfg, {}) as store:
        await wait_state(store, "sl", SourceState.FAILED)
        assert store.view("sl").status.last_error and not store.view("sl").items


async def test_refused_request_is_auth_failed_and_nothing_leaks(dish, caplog):
    caplog.set_level(logging.DEBUG)
    dish.status_override = 401
    cfg = {"id": "sl", "type": "starlink", "url": dish.url}
    async with scheduled(Clock(), cfg, {}) as store:
        await wait_state(store, "sl", SourceState.AUTH_FAILED)
        assert "marker" not in (store.view("sl").status.last_error or "") + caplog.text


async def test_only_one_read_only_call(dish, caplog):
    caplog.set_level(logging.DEBUG)
    dish.message = status(alerts=(2,), outage=(5, 1, 3.0), state=2)
    snap = await poll(dish)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert "marker-secret" not in blob  # there is no secret here: nothing of the request but its name is logged
    assert dish.violations == [] and {m for m, _ in dish.requests} == {"POST"} and len(dish.requests) == 1


async def test_test_method(dish):
    h = Harness(StarlinkPlugin(), {"url": dish.url})
    try:
        assert await h.plugin.test(h.ctx) == "connected to the dish (software 2026.12.01.mr0); link connected"
    finally:
        await h.sessions.close()


def test_reader_rejects_bad_input():
    for bad in (b"\x80", b"\x08", b"\x0d\x00", b"\x12\x05ab", b"\x00\x01", b"\x0b"):
        with pytest.raises(ValueError):
            pb.parse(bad)
    with pytest.raises(ValueError):
        pb.unframe(b"\x01\x00\x00\x00\x01x")  # compressed
    assert pb.unframe(pb.frame(b"hi") + pb.frame(b"grpc-status: 0\r\n", 0x80)) == ([b"hi"], {"grpc-status": "0"})


async def test_widget_golden_frames(dish):
    r = Run(dish)
    try:
        for i in range(30):
            dish.message = status(down_mbps=120 + (i * 37) % 90, up_mbps=15 + (i * 7) % 12, latency=28 + (i * 5) % 17,
                                  state=2 if i == 12 else 1, outage=(5, 1000, 20.0) if i == 12 else None,
                                  obstruction=0.07, drop=0.01, alerts=(2,))
            if i == 12:
                r.t -= 6 * 3600
            r.t += 60 * (1 if i != 12 else 0)
            snap = await r.poll()
        dish.message = status(obstruction=0.07, drop=0.01, alerts=(2,))
        r.t = NOW + 10 * 3600
        snap = await r.poll()
    finally:
        await r.close()
    view = view_of(snap, now=r.t)
    for name in ("status", "outages", "problems"):
        check_golden(f"starlink_{name}", StarlinkPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(dish):

    snap = await poll(dish)
    dish.message = status(state=2, outage=(5, 1, 99999.0), obstruction=None)
    down = await poll(dish)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), view_of(down),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in StarlinkPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67), (80, 24), (12, 3)):
                render(w({}), view, *size, LINUX)


async def test_history_shares_one_time_axis(dish):
    r = Run(dish, latency_warn=100)
    try:
        await r.poll()
        r.t += 30
        dish.status_override = 502  # no answer: a gap in every series
        with pytest.raises(ConnectionError):
            await r.poll()
        dish.status_override = None
        r.t += 30
        dish.message = status(state=2, outage=(6, 1000, 42.0), latency=float("nan"))
        f = (await r.poll()).facts
    finally:
        await r.close()
    assert f["history_at"] == [NOW, NOW + 30, NOW + 60]
    assert f["history_down"] == [180.0, None, 180.0] and f["history_latency"] == [31.0, None, None]
    assert f["history_loss"] == [0.2, None, 0.2]
    assert (f["cause"], f["outage_now"], f["interval"]) == ("obstructed", 42.0, 1.0)
    assert (f["obstruction_warn"], f["loss_warn"], f["latency_warn"]) == (5.0, 5.0, 100.0)
    for size in ((80, 24), (40, 8)):  # the sparklines leave the gaps out
        render(StarlinkPlugin.widgets["status"]({}), view_of(Snapshot(facts=f), now=NOW + 60), *size, LINUX)
