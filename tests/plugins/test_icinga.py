"""icinga plugin against the fake Icinga 2 API and event stream (synthetic data only)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import time

import jsonschema
import pytest

from tests.plugins.fakes.base import self_signed
from tests.plugins.fakes.icinga import FakeIcinga
from tests.plugins.harness import Harness, check_golden, view_of
from tests.plugins.s2_helpers import Clock, OffsetClock, scheduled, wait_for, wait_state
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import icinga as I
from ttywall.plugins.base import validate_options
from ttywall.plugins.icinga import IcingaPlugin

PASSWORD = "synthetic-icinga-pass-0001"
CORE, NAS, WEB = "core1.example.com", "nas1.example.com", "web1.example.com"


@pytest.fixture(autouse=True)
def quick_retries(monkeypatch):
    monkeypatch.setattr(I, "RETRY_START", 0.05)


@pytest.fixture
async def ic():
    f = FakeIcinga()
    await f.start()
    yield f
    await f.stop()


class Run:
    """The plugin's ``run`` in a task; the monotonic clock is injected (resync and stream-loss timing)."""

    def __init__(self, ic: FakeIcinga, password: str = PASSWORD, **config) -> None:
        self.clock = OffsetClock()
        self.h = Harness(IcingaPlugin(mono=self.clock), {"url": ic.url, "username": "ttywall-ro", **config},
                         {"password": password}, interval=0.2)

    async def __aenter__(self) -> "Run":
        self.h.start()
        await self.h.until(lambda: self.h.snaps)
        return self

    async def __aexit__(self, *a) -> None:
        await self.h.stop()

    async def sees(self, key: str, severity: Severity | None = None, ack: bool | None = None, gone: bool = False) -> None:
        def ok() -> bool:
            i = self.h.item(key)
            if gone:
                return i is None
            return i is not None and (severity is None or i.severity is severity) and (ack is None or i.upstream_ack is ack)

        await self.h.until(ok, timeout=3)

    async def resync(self) -> None:
        n = len(self.h.snaps) + len(self.h.statuses)
        self.clock.advance(301)
        await self.h.until(lambda: len(self.h.snaps) + len(self.h.statuses) > n)


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(IcingaPlugin.config_schema)
    validate_options(IcingaPlugin, {"id": "i", "type": "icinga", "url": "https://icinga.example.com:5665",
                                    "username": "ttywall-ro", "password_file": "/run/secrets/icinga",
                                    "ca_file": "/etc/ca.pem", "resync": 300})
    for bad in ({"id": "i", "type": "icinga", "url": "https://x"},  # username required
                {"id": "i", "type": "icinga", "url": "https://x", "username": "u", "password": "clear text"},
                {"id": "i", "type": "icinga", "url": "https://x", "username": "u", "resync": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(IcingaPlugin, bad)
    assert IcingaPlugin.api == 1 and set(IcingaPlugin.secrets) == {"password"}


async def test_healthy_and_the_subscription_asks_for_exactly_the_documented_events(ic):
    async with Run(ic) as r:
        assert r.h.last.items == ()
        f = r.h.last.facts
        assert (f["hosts_up"], f["hosts_down"], f["services_ok"], f["services_critical"]) == (3, 0, 3, 0)
        await r.h.until(lambda: ic.streams)
        assert ic.stream_requests[0]["types"] == ["StateChange", "AcknowledgementSet", "AcknowledgementCleared",
                                                  "DowntimeStarted", "DowntimeRemoved"]
    assert ic.violations == [] and {p for m, p in ic.requests if m == "POST"} == {"/v1/events"}


async def test_states_from_the_first_read_hard_soft_ack_and_downtime(ic):
    ic.set_state(CORE, None, 1, output="PING CRITICAL - Packet loss = 100%", event=False)
    ic.set_state(NAS, "disk /volume1", 2, output="DISK CRITICAL - free space: 3 GB", event=False)
    ic.set_state(WEB, "http", 1, output="HTTP WARNING: 301", event=False)
    ic.set_state(WEB, "load", 3, output="LOAD UNKNOWN - no data", event=False)
    ic.set_state(NAS, None, 1, hard=False, output="PING WARNING", event=False)  # soft: info
    ic.ack(WEB, "http")
    ic.downtime(CORE, None)
    async with Run(ic) as r:
        k = {i.key: i for i in r.h.last.items}
        assert k[f"host/{CORE}"].severity is Severity.CRIT and k[f"host/{CORE}"].upstream_ack  # in a downtime
        assert k[f"service/{NAS}!disk /volume1"].severity is Severity.CRIT and not k[f"service/{NAS}!disk /volume1"].upstream_ack
        assert k[f"service/{WEB}!http"].severity is Severity.WARN and k[f"service/{WEB}!http"].upstream_ack  # acknowledged
        assert k[f"service/{WEB}!load"].severity is Severity.WARN
        assert k[f"host/{NAS}"].severity is Severity.INFO and "soft" in k[f"host/{NAS}"].detail
        assert "free space: 3 GB" in k[f"service/{NAS}!disk /volume1"].detail
        assert k[f"host/{CORE}"].since == pytest.approx(time.time(), abs=60)
        assert k[f"service/{WEB}!load"].labels == {"host": WEB, "kind": "service", "service": "load", "state": "UNKNOWN"}
        assert r.h.last.facts["problems_hosts"] == 1 and r.h.last.facts["hosts_down"] == 1  # the soft one is not counted
        assert r.h.last.facts["soft"] == 1
        # one way of counting: the summary, the box tag and the list agree (hard states only)
        f = r.h.last.facts
        assert f["services_critical"] == 1 and f["services_warning"] == 1 and f["services_unknown"] == 1
        problems = [i for i in r.h.last.items if i.severity >= Severity.WARN]
        assert len(problems) == f["problems_hosts"] + f["problems_services"] == 4
        assert f["acked"] == 2  # the host in downtime and the acknowledged warning
        from tests.plugins.harness import render
        from ttywall.render.term import LINUX
        out = render(IcingaPlugin.widgets["summary"]({}), view_of(r.h.last), 70, 6, LINUX)
        assert "soft" in out and "1 retrying" in out and "(2 acknowledged)" in out


async def test_events_make_problems_appear_and_clear_quickly(ic):
    async with Run(ic) as r:
        await r.h.until(lambda: ic.streams)
        t0 = time.monotonic()
        ic.set_state(WEB, "http", 2, output="connection refused")
        await r.sees(f"service/{WEB}!http", Severity.CRIT)
        assert time.monotonic() - t0 < 1.0  # an event, not a poll
        assert "connection refused" in r.h.item(f"service/{WEB}!http").detail
        ic.set_state(WEB, "http", 0)  # recovers
        await r.sees(f"service/{WEB}!http", gone=True)
        ic.set_state(CORE, None, 1, hard=False)
        await r.sees(f"host/{CORE}", Severity.INFO)
        ic.set_state(CORE, None, 1, hard=True)  # soft -> hard
        await r.sees(f"host/{CORE}", Severity.CRIT)
    assert ic.violations == []


async def test_acknowledgement_and_downtime_events_are_honoured(ic):
    async with Run(ic) as r:
        await r.h.until(lambda: ic.streams)
        ic.set_state(NAS, "disk /volume1", 2)
        await r.sees(f"service/{NAS}!disk /volume1", Severity.CRIT, ack=False)
        ic.ack(NAS, "disk /volume1")
        await r.sees(f"service/{NAS}!disk /volume1", ack=True)
        ic.ack(NAS, "disk /volume1", on=False)
        await r.sees(f"service/{NAS}!disk /volume1", ack=False)
        ic.downtime(NAS, "disk /volume1")
        await r.sees(f"service/{NAS}!disk /volume1", ack=True)
        ic.downtime(NAS, "disk /volume1", on=False)
        await r.sees(f"service/{NAS}!disk /volume1", ack=False)
        ic.ack(WEB, "load")  # an acknowledgement for an object that is fine: ignored, no crash
        for q in ic.streams:
            q.put_nowait("this is not json")  # nor does a garbage line
        ic.set_state(CORE, None, 1)
        await r.sees(f"host/{CORE}", Severity.CRIT)


async def test_full_resync_every_5_minutes_repairs_what_the_stream_missed(ic):
    async with Run(ic) as r:
        await r.h.until(lambda: ic.streams)
        ic.set_state(WEB, "http", 2, output="silent failure", event=False)  # no event: the stream missed it
        await asyncio.sleep(0.3)
        assert r.h.item(f"service/{WEB}!http") is None
        await r.resync()
        await r.sees(f"service/{WEB}!http", Severity.CRIT)
        await r.h.until(lambda: len(ic.stream_requests) >= 2)  # the stream is recycled with every resync
        ic.set_state(WEB, "http", 0, event=False)
        await r.resync()
        await r.sees(f"service/{WEB}!http", gone=True)


async def test_resync_reads_only_after_the_new_subscription_is_open(ic):
    """Recycling the stream at a resync: the new subscription is open before the full read, so an event between the
    two cannot be lost for 5 minutes."""
    async with Run(ic) as r:
        await r.h.until(lambda: ic.streams)
        n = len(ic.requests)
        await r.resync()
        await r.h.until(lambda: len(ic.stream_requests) >= 2 and any(p.startswith("/v1/status") for _, p in ic.requests[n:]))
        later = [p.split("?")[0] for _, p in ic.requests[n:]]
        assert later.index("/v1/events") < later.index("/v1/objects/hosts")


async def test_stream_lost_for_60_seconds_is_stale_and_recovers(ic):
    async with Run(ic) as r:
        await r.h.until(lambda: ic.streams)
        ic.refuse_stream = True
        ic.drop_streams()
        await asyncio.sleep(0.3)  # the plugin notices the loss
        r.clock.advance(30)
        await asyncio.sleep(0.5)
        assert not any(s[0].value == "stale" for s in r.h.statuses)  # 30 s: not yet
        r.clock.advance(31)
        await r.h.until(lambda: any(s[0].value == "stale" for s in r.h.statuses), timeout=3)
        assert [e for s, e in r.h.statuses if s.value == "stale"][-1] == "event stream lost"
        ic.refuse_stream = False  # back
        await r.h.until(lambda: ic.streams, timeout=3)
        n = len(r.h.statuses)
        await r.h.until(lambda: len(r.h.statuses) > n and r.h.statuses[-1][0].value == "fresh", timeout=3)
        ic.set_state(CORE, None, 1)
        await r.sees(f"host/{CORE}", Severity.CRIT)


async def test_scheduler_shows_stale_with_age_when_the_stream_is_lost(ic, monkeypatch):
    monkeypatch.setattr(I, "STREAM_LOST_AFTER", 0.4)
    clock = Clock()
    cfg = {"id": "ic", "type": "icinga", "url": ic.url, "username": "ttywall-ro", "password_env": "ICINGA_TEST_PW",
           "interval": 0.2}
    async with scheduled(clock, cfg, {"ICINGA_TEST_PW": PASSWORD}) as store:
        await wait_for(lambda: store.view("ic").facts.get("hosts_up") == 3)
        await wait_for(lambda: ic.streams)
        ic.set_state(CORE, None, 1)
        await wait_for(lambda: store.view("ic").item(f"host/{CORE}") is not None)
        ic.refuse_stream = True
        ic.drop_streams()
        await wait_state(store, "ic", SourceState.STALE)
        clock.advance(90)
        v = store.view("ic")
        assert v.item(f"host/{CORE}") is not None and v.age == pytest.approx(90, abs=5)  # old data kept, with its age


async def test_scheduler_unreachable_is_failed_with_old_data(ic):
    clock = Clock()
    cfg = {"id": "ic", "type": "icinga", "url": ic.url, "username": "ttywall-ro", "password_env": "ICINGA_TEST_PW2",
           "stream": False, "interval": 0.05}  # polling mode: every interval is a full read
    async with scheduled(clock, cfg, {"ICINGA_TEST_PW2": PASSWORD}) as store:
        await wait_for(lambda: store.view("ic").facts.get("hosts_up") == 3)
        await ic.stop()
        await wait_state(store, "ic", SourceState.FAILED)
        assert store.view("ic").facts["hosts_up"] == 3
        clock.advance(120)
        assert store.view("ic").age == pytest.approx(120, abs=5)


async def test_wrong_password_is_an_auth_error_without_the_secret(ic, caplog):
    caplog.set_level(logging.DEBUG)
    h = Harness(IcingaPlugin(), {"url": ic.url, "username": "ttywall-ro"}, {"password": "wrong-marker-pass-9999"})
    with pytest.raises(AuthError) as e:
        await asyncio.wait_for(h.plugin.run(h.ctx), 5)
    await h.sessions.close()
    assert "wrong-marker-pass-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


@pytest.mark.parametrize("status", [403, 404])
async def test_without_the_events_permission_it_polls_instead(ic, status, caplog):
    """An ApiUser without "events/*" gets 403 (or 404, as Icinga 2.16 answers) for /v1/events: the source keeps
    working by polling every interval and says why, instead of going stale."""
    ic.stream_status = status
    ic.set_state(WEB, "http", 2, output="connection refused", event=False)
    async with Run(ic) as r:
        await r.sees(f"service/{WEB}!http", Severity.CRIT)
        ic.set_state(WEB, "http", 0, event=False)  # no event: only a poll can see it
        await r.sees(f"service/{WEB}!http", gone=True)
    assert "events/*" in caplog.text and "polling" in caplog.text


async def test_a_refused_stream_is_tried_again_at_the_next_resync(ic, caplog):
    """After the permission is granted the stream comes back without a restart, and it is logged once."""
    caplog.set_level(logging.INFO)
    ic.stream_status = 403
    ic.set_state(WEB, "http", 2, output="connection refused", event=False)
    async with Run(ic) as r:
        await r.sees(f"service/{WEB}!http", Severity.CRIT)
        assert len(ic.stream_requests) == 1
        r.clock.advance(301)  # still refused at the first retry: polling goes on, quietly
        await r.h.until(lambda: len(ic.stream_requests) == 2, timeout=5)
        assert len(ic.stream_requests) == 2, "the subscription was not retried"
        ic.stream_status = 200  # the admin grants "events/*"
        r.clock.advance(301)
        await r.h.until(lambda: ic.streams, timeout=5)
        assert ic.streams, "the subscription was not retried"
        ic.set_state(WEB, "http", 0)  # an event now clears it quickly
        await r.sees(f"service/{WEB}!http", gone=True)
        assert len(ic.stream_requests) == 3  # one subscription per try, not reopened right after it worked
    assert caplog.text.count("event stream works again") == 1
    assert caplog.text.count("not allowed for this API user") == 1


async def test_filters_never_contain_spaces(ic):
    """A query string encodes spaces as "+", which Icinga 2 does not decode: "service.state != 0" would silently
    match nothing (the fake behaves the same way), so problems must still be seen."""
    ic.set_state(NAS, "disk /volume1", 2, output="free space: 3 GB", event=False)
    async with Run(ic) as r:
        await r.sees(f"service/{NAS}!disk /volume1", Severity.CRIT)


async def test_scheduler_shows_auth_failed(ic, caplog):
    caplog.set_level(logging.DEBUG)
    cfg = {"id": "ic", "type": "icinga", "url": ic.url, "username": "ttywall-ro", "password_env": "ICINGA_TEST_PW3"}
    async with scheduled(Clock(), cfg, {"ICINGA_TEST_PW3": "wrong-marker-pass-9999"}) as store:
        await wait_state(store, "ic", SourceState.AUTH_FAILED)
        st = store.view("ic").status
    assert "wrong-marker-pass-9999" not in (st.last_error or "") + caplog.text


async def test_ca_pinning_with_a_private_ca(ic, dev_tmp):
    ctx, cert = self_signed(dev_tmp)
    tls = FakeIcinga()
    await tls.start(ssl_context=ctx)
    try:
        async with Run(tls, ca_file=str(cert)) as r:  # the private CA is trusted: works, stream included
            await r.h.until(lambda: tls.streams)
            tls.set_state(CORE, None, 1)
            await r.sees(f"host/{CORE}", Severity.CRIT)
        h = Harness(IcingaPlugin(), {"url": tls.url, "username": "ttywall-ro"}, {"password": PASSWORD})  # not pinned
        with pytest.raises(Exception) as e:
            await asyncio.wait_for(h.plugin.run(h.ctx), 5)
        await h.sessions.close()
        assert not isinstance(e.value, AuthError)  # a certificate problem is a failure, never "auth failed"
    finally:
        await tls.stop()


async def test_malformed_answers_raise_nothing_invented(ic):
    for raw in ("<html>", "[1]", "{}", '{"results": "x"}', '{"results": [{"name": "x"}]}'):
        ic.raw = raw
        h = Harness(IcingaPlugin(), {"url": ic.url, "username": "ttywall-ro"}, {"password": PASSWORD}, interval=0.2)
        with pytest.raises(ValueError):
            await asyncio.wait_for(h.plugin.run(h.ctx), 5)
        await h.sessions.close()
        assert not h.snaps
    ic.raw = None
    ic.status_override = 502
    h = Harness(IcingaPlugin(), {"url": ic.url, "username": "ttywall-ro"}, {"password": PASSWORD}, interval=0.2)
    with pytest.raises(ConnectionError, match="502"):
        await asyncio.wait_for(h.plugin.run(h.ctx), 5)
    await h.sessions.close()


async def test_polling_mode_without_the_stream(ic):
    async with Run(ic, stream=False) as r:
        ic.set_state(WEB, "http", 2, event=False)
        await r.h.until(lambda: r.h.item(f"service/{WEB}!http") is None)  # nothing yet: not due
        r.clock.advance(31)  # the interval: a full read
        await r.sees(f"service/{WEB}!http", Severity.CRIT)
    assert ic.stream_requests == [] and ic.violations == []


async def test_severity_override(ic):
    ic.set_state(WEB, "http", 1, event=False)
    ic.set_state(CORE, None, 1, event=False)
    async with Run(ic, severity={"service_warning": "info", "host_down": "warn"}) as r:
        assert r.h.item(f"service/{WEB}!http").severity is Severity.INFO and r.h.item(f"host/{CORE}").severity is Severity.WARN


async def test_only_reads_and_secret_never_leaks(ic, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-icinga-4242"
    ic.password = marker
    ic.set_state(WEB, "http", 2, event=False)
    async with Run(ic, password=marker) as r:
        await r.h.until(lambda: ic.streams)
        ic.set_state(CORE, None, 1)
        await r.sees(f"host/{CORE}")
        blob = json.dumps([[i.__dict__ for i in r.h.last.items], dict(r.h.last.facts)], default=str)
        blob += json.dumps([str(s) for s in r.h.statuses]) + caplog.text + json.dumps(ic.stream_requests)
    assert marker not in blob
    assert ic.violations == [] and {(m, p) for m, p in ic.requests if m != "GET"} == {("POST", "/v1/events")}


async def test_test_method(ic):
    h = Harness(IcingaPlugin(), {"url": ic.url, "username": "ttywall-ro"}, {"password": PASSWORD})
    try:
        assert await h.plugin.test(h.ctx) == "connected; 3 hosts, 3 services"
    finally:
        await h.sessions.close()


# ---- widgets -----------------------------------------------------------------------------------------------------


async def test_widget_golden_frames(ic):
    ic.set_state(CORE, None, 1, output="PING CRITICAL - Packet loss = 100%", event=False)
    ic.set_state(NAS, "disk /volume1", 2, output="DISK CRITICAL - free space: 3 GB", event=False)
    ic.set_state(WEB, "http", 1, output="HTTP WARNING: 301", event=False)
    ic.set_state(WEB, "load", 3, output="LOAD UNKNOWN - no data", event=False)
    ic.ack(WEB, "http")
    async with Run(ic) as r:
        snap = r.h.last
    items = tuple(dataclasses.replace(i, since=1796000000 + 3600 * n) for n, i in enumerate(sorted(snap.items, key=lambda i: i.key)))
    view = view_of(Snapshot(items=items, facts=snap.facts), now=1796000000 + 7200)
    for name in ("status", "summary", "alerts", "problems"):
        check_golden(f"icinga_{name}", IcingaPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(ic):
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    async with Run(ic) as r:
        healthy = view_of(r.h.last)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300), healthy):
        for w in IcingaPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)



async def test_all_up_is_icingas_404_no_objects_found_not_an_error(ic):
    """Icinga answers a filter that matches nothing with 404 "No objects found." (the fake does too)."""
    async with Run(ic) as r:
        assert r.h.last.items == () and not r.h.statuses
    assert any(m == "GET" and p.startswith("/v1/objects/hosts?") for m, p in ic.requests)


async def test_a_404_for_a_wrong_url_is_still_an_error(ic):
    h = Harness(IcingaPlugin(), {"url": ic.url + "/wrong", "username": "ttywall-ro"}, {"password": PASSWORD})
    with pytest.raises(ConnectionError, match="404"):
        await h.plugin.run(h.ctx)


async def test_a_host_down_reads_without_service_only_fields(ic):
    """host_name exists on services only; asked of hosts, Icinga 2 answers an error row per host (the fake does too)."""
    ic.set_state(CORE, None, 1, output="PING CRITICAL", event=False)
    async with Run(ic) as r:
        assert any(i.key.endswith(CORE) or CORE in i.key for i in r.h.last.items)
    q = [p for m, p in ic.requests if p.startswith("/v1/objects/hosts?")]
    assert q and all("host_name" not in p for p in q)


async def test_an_error_row_is_reported_with_icingas_reason(ic):
    ic.raw = json.dumps({"results": [{"code": 400, "name": "x", "status": "Invalid field specified: foo", "type": "Host"}]})
    h = Harness(IcingaPlugin(), {"url": ic.url, "username": "ttywall-ro"}, {"password": PASSWORD}, interval=0.2)
    with pytest.raises(ValueError, match="Invalid field specified: foo"):
        await asyncio.wait_for(h.plugin.run(h.ctx), 5)
    await h.sessions.close()


# ---- what the Icinga page needs (#832) -------------------------------------------------------------------------------


def labels(r: Run, key: str) -> dict:
    return dict(r.h.item(key).labels)


async def test_the_page_reads_health_late_checks_and_the_cluster(ic):
    ic.notifications, ic.endpoints, ic.late = False, (3, 2, ["sat-b"]), {"host": 1, "service": 4}
    async with Run(ic) as r:
        f = r.h.last.facts
        assert f["notifications"] is False and f["late_checks"] == 5 and f["stream"] in ("connected", "lost")
        assert (f["endpoints"], f["endpoints_connected"], f["endpoints_missing"]) == (3, 2, "sat-b")
        assert f["read_every"] == 300 and len(f["history"]) == 1
    assert ic.violations == [] and {(m, p) for m, p in ic.requests if m != "GET"} == {("POST", "/v1/events")}
    # nothing handled and no host down: these lists are not asked for
    assert not [p for _, p in ic.requests if p.startswith(("/v1/objects/comments", "/v1/objects/downtimes",
                                                           "/v1/objects/dependencies"))]


async def test_handled_problems_say_how_until_when_and_why_without_the_author(ic):
    now = time.time()
    ic.set_state(NAS, "disk /volume1", 2, event=False)
    ic.set_state(WEB, "http", 2, event=False)
    ic.services[f"{NAS}!disk /volume1"].update(acknowledgement=1, acknowledgement_expiry=now + 7200)
    ic.services[f"{WEB}!http"]["downtime_depth"] = 1
    ic.comments = [{"host_name": NAS, "service_name": "disk /volume1", "entry_type": 4, "entry_time": now - 3600,
                    "text": "disk\nordered", "author": "author-marker"}]
    ic.downtime_rows = [{"host_name": WEB, "service_name": "http", "start_time": now - 60, "end_time": now + 600,
                         "comment": "upgrade", "author": "author-marker"},
                        {"host_name": WEB, "service_name": "http", "start_time": now + 3600, "end_time": now + 7200,
                         "comment": "next week", "author": "author-marker"}]
    async with Run(ic) as r:
        a = labels(r, f"service/{NAS}!disk /volume1")
        assert (a["handled"], a["comment"]) == ("ack", "disk ordered")
        assert int(a["handled_since"]) == int(now - 3600) and int(a["until"]) == int(now + 7200)
        d = labels(r, f"service/{WEB}!http")
        assert (d["handled"], d["comment"], int(d["until"])) == ("downtime", "upgrade", int(now + 600))
        assert "author-marker" not in json.dumps([dict(i.labels) for i in r.h.last.items])
    async with Run(ic, comment_authors=True) as r:
        assert labels(r, f"service/{NAS}!disk /volume1")["comment"] == "author-marker: disk ordered"


async def test_events_carry_the_comment_of_a_new_acknowledgement(ic):
    async with Run(ic) as r:
        await r.h.until(lambda: ic.streams)
        ic.set_state(WEB, "http", 2)
        await r.sees(f"service/{WEB}!http")
        ic.emit({"type": "AcknowledgementSet", "timestamp": time.time(), "host": WEB, "service": "http",
                 "comment": "looking", "author": "x", "expiry": 0})
        await r.sees(f"service/{WEB}!http", ack=True)
        assert labels(r, f"service/{WEB}!http")["comment"] == "looking"
        assert r.h.last.facts["last_event"] > 0


async def test_hosts_behind_a_down_parent_point_at_it(ic):
    ic.depends((NAS, None), (CORE, None))
    ic.depends((WEB, None), (NAS, None))
    for h in (CORE, NAS, WEB):
        ic.set_state(h, None, 1, event=False)
    async with Run(ic) as r:
        assert "parent" not in labels(r, f"host/{CORE}")
        assert labels(r, f"host/{NAS}")["parent"] == f"host/{CORE}"
        assert labels(r, f"host/{WEB}")["parent"] == f"host/{CORE}"  # the one furthest up


async def test_dependencies_are_read_when_a_host_goes_down_and_two_parents_must_both_be_down(ic):
    ic.depends((WEB, None), (CORE, None))
    ic.depends((WEB, None), (NAS, None))
    async with Run(ic) as r:
        await r.h.until(lambda: ic.streams)
        ic.set_state(WEB, None, 1)
        ic.set_state(CORE, None, 1)
        await r.sees(f"host/{CORE}")
        await r.h.until(lambda: any(p.startswith("/v1/objects/dependencies") for _, p in ic.requests))
        assert "parent" not in labels(r, f"host/{WEB}")  # nas1 is still up
        ic.set_state(NAS, None, 1)
        await r.h.until(lambda: "parent" in labels(r, f"host/{WEB}"))


@pytest.mark.parametrize("status", [403, 404, 500])
@pytest.mark.parametrize("path,gone", [("/v1/status/IcingaApplication", "notifications"),
                                       ("/v1/status/ApiListener", "endpoints"),
                                       ("/v1/objects/comments", None), ("/v1/objects/downtimes", None),
                                       ("/v1/objects/dependencies", None)])
async def test_a_missing_permission_leaves_out_only_its_own_part(ic, path, gone, status):
    ic.endpoints = (2, 2, [])
    ic.refused[path] = status
    ic.set_state(CORE, None, 1, event=False)
    ic.ack(CORE, None)
    async with Run(ic) as r:
        f = r.h.last.facts
        assert r.h.item(f"host/{CORE}").labels["handled"] == "ack" and f["hosts_down"] == 1 and f["late_checks"] == 0
        for key in ("notifications", "endpoints"):
            assert (key in f) is (key != gone)
    assert ic.violations == []


async def test_the_history_survives_a_restart_and_marks_what_began_and_recovered(ic):
    now = [1_800_000_000.0]
    ic.set_state(NAS, "disk /volume1", 2, event=False)
    h = Harness(IcingaPlugin(now=lambda: now[0]), {"url": ic.url, "username": "ttywall-ro"}, {"password": PASSWORD},
                interval=0.2)
    h.start()
    try:
        await h.until(lambda: h.snaps and ic.streams)
        assert h.last.facts["history"][-1][1:] == (1, 0, 0, 0, 0)  # the first picture is no "began"
        now[0] += 300
        ic.set_state(WEB, "http", 1)
        await h.until(lambda: len(h.last.facts["history"]) == 2 and h.last.facts["history"][-1][4] == 2)
        ic.set_state(WEB, "http", 0)
        await h.until(lambda: h.last.facts.get("last_recovered"))
        title, word, at, lasted = h.last.facts["last_recovered"]
        assert (title, word, at) == (f"{WEB} / http", "WARNING", now[0]) and lasted >= 0
        now[0] += 61  # saved at most once a minute
        await h.until(lambda: (h.ctx.load_state() or {}).get("r"))
    finally:
        await h.stop()
    saved = h.ctx.load_state()
    assert saved and len(json.dumps(saved)) < 65536
    now[0] += 539
    h2 = Harness(IcingaPlugin(now=lambda: now[0]), {"url": ic.url, "username": "ttywall-ro"}, {"password": PASSWORD},
                 interval=0.2)
    h2.ctx.save_state(saved)
    h2.start()
    try:
        await h2.until(lambda: h2.snaps)
        rows = h2.last.facts["history"]
        assert [r[0] for r in rows] == [1_800_000_000, 1_800_000_300, 1_800_000_900]  # the gap stays a gap
        assert h2.last.facts["last_recovered"][0] == f"{WEB} / http"
    finally:
        await h2.stop()


def test_a_problem_that_begins_in_a_downtime_is_not_marked():
    from ttywall.plugins._problem_day import ProblemDay

    day = ProblemDay()
    day.sample(3000.0, {})
    day.sample(3001.0, {"a": ("crit", True, "a", "CRITICAL", 3000.0)})
    assert day.rows() == ((3000, 0, 0, 1, 0, 0),)
    day.sample(3002.0, {"b": ("warn", False, "b", "WARNING", 3000.0)})
    assert day.rows() == ((3000, 0, 1, 1, 2, 1),)


async def test_polling_does_not_read_the_dependencies_every_time(ic):
    ic.depends((NAS, None), (CORE, None))
    ic.set_state(CORE, None, 1, event=False)
    async with Run(ic, stream=False) as r:
        count = lambda path: sum(p.startswith(path) for _, p in ic.requests)  # noqa: E731
        await r.h.until(lambda: count("/v1/status/CIB") >= 4)
        assert count("/v1/objects/dependencies") == 1
        ic.set_state(NAS, None, 1, event=False)
        await r.h.until(lambda: f"host/{NAS}" in {i.key for i in r.h.last.items} and "parent" in labels(r, f"host/{NAS}"))


async def test_agent_failures_are_labelled_from_the_whole_output_by_read_and_event(ic):
    long = ("Remote command execution failed: ssh: connect to host a-rather-long-host-name.site.example.com "
            "port 22: Connection refused")
    ic.set_state(WEB, "http", 2, output=long, event=False)
    async with Run(ic) as r:
        await r.h.until(lambda: ic.streams)
        assert r.h.item(f"service/{WEB}!http").labels["agent"] == "ssh connection refused"
        ic.set_state(WEB, "load", 3, output="CHECK_NRPE STATE CRITICAL: Socket timeout after 10 seconds.")
        await r.sees(f"service/{WEB}!load", Severity.WARN)
        assert r.h.item(f"service/{WEB}!load").labels["agent"] == "nrpe timeout"
        ic.set_state(WEB, "load", 2, output="LOAD CRITICAL - load average: 31.0")
        await r.sees(f"service/{WEB}!load", Severity.CRIT)
        assert "agent" not in r.h.item(f"service/{WEB}!load").labels
    assert ic.violations == []
