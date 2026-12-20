"""syncthing plugin against the fake Syncthing REST API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.syncthing import ME, PEER1, PEER2, FakeSyncthing, db
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.syncthing import SyncthingPlugin

KEY = "synthetic-syncthing-key-0001"
NOW = 1_800_000_000.0


@pytest.fixture
async def st():
    f = FakeSyncthing()
    await f.start()
    yield f
    await f.stop()


class Run:
    """One plugin instance with a clock the test moves, polled several times."""

    def __init__(self, st, key=None, **config):
        self.clock = Clock(NOW)
        self.h = Harness(SyncthingPlugin(now=self.clock), {"url": st.url, **config}, {"api_key": key or KEY})

    async def poll(self):
        return await self.h.plugin.poll(self.h.ctx)

    async def close(self):
        await self.h.sessions.close()


@pytest.fixture
async def run(st):
    made = []

    def make(**config):
        r = Run(st, **config)
        made.append(r)
        return r

    yield make
    for r in made:
        await r.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(SyncthingPlugin.config_schema)
    validate_options(SyncthingPlugin, {"id": "s", "type": "syncthing", "url": "http://node1.example.net:8384",
                                       "api_key_env": "ST", "device_hours": 6, "interval": 60})
    for bad in ({"id": "s", "type": "syncthing"}, {"id": "s", "type": "syncthing", "url": "http://x", "api_key": "clear"},
                {"id": "s", "type": "syncthing", "url": "http://x", "device_hours": -1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(SyncthingPlugin, bad)
    assert set(SyncthingPlugin.secrets) == {"api_key"}


async def test_healthy(st, run):
    snap = await run().poll()
    k = by_key(snap)
    assert set(k) == {"folder/docs-1", f"device/{PEER1}"} and all(i.severity is Severity.OK for i in snap.items)
    assert snap.facts["folder_count"] == 1 and snap.facts["device_count"] == 1  # this device is not listed


async def test_folder_out_of_sync_only_after_the_grace_time_and_clears(st, run):
    r = run(out_of_sync_minutes=30)
    st.dbs["docs-1"] = db("syncing", 12, 3_000_000)
    k = by_key(await r.poll())["folder/docs-1"]
    assert k.severity is Severity.OK and "12 files" in k.detail
    r.clock.advance(29 * 60)
    assert by_key(await r.poll())["folder/docs-1"].severity is Severity.OK
    r.clock.advance(2 * 60)
    snap = await r.poll()
    i = by_key(snap)["folder/docs-1"]
    assert i.severity is Severity.WARN and i.since == NOW and snap.facts["folders_out_of_sync"] == 1
    st.dbs["docs-1"] = db()
    assert by_key(await r.poll())["folder/docs-1"].severity is Severity.OK
    st.dbs["docs-1"] = db("syncing", 1, 10)  # behind again: the clock starts anew
    assert by_key(await r.poll())["folder/docs-1"].severity is Severity.OK


async def test_folder_errors_are_a_warning_at_once(st, run):
    st.dbs["docs-1"] = db("error", errors=3)
    i = by_key(await run().poll())["folder/docs-1"]
    assert i.severity is Severity.WARN and "3 errors" in i.detail
    st.dbs["docs-1"] = {**db(), "pullErrors": 1}
    assert by_key(await run().poll())["folder/docs-1"].severity is Severity.WARN


async def test_folder_error_keeps_its_start_time(st, run):
    st.dbs["docs-1"] = db("error", errors=1)
    r = run()
    first = by_key(await r.poll())["folder/docs-1"]
    r.clock.advance(600)
    again = by_key(await r.poll())["folder/docs-1"]
    assert first.since == again.since == NOW and again.detail == "1 error"
    st.dbs["docs-1"] = db()
    assert by_key(await r.poll())["folder/docs-1"].since is None
    st.dbs["docs-1"] = db("error", errors=1)
    assert by_key(await r.poll())["folder/docs-1"].since == NOW + 600


async def test_folder_status_requests_are_limited(st, run):
    import asyncio
    from ttywall.plugins import syncthing
    st.folders = [{"id": f"f{n}", "label": f"F{n}", "paused": False} for n in range(12)]
    st.dbs = {f"f{n}": db() for n in range(12)}
    busy = peak = 0
    handle = st.handle

    async def slow(request):
        nonlocal busy, peak
        if request.path != "/rest/db/status":
            return await handle(request)
        busy += 1
        peak = max(peak, busy)
        await asyncio.sleep(0.01)
        busy -= 1
        return await handle(request)

    st.handle = slow
    snap = await run().poll()
    assert len([i for i in snap.items if i.key.startswith("folder/")]) == 12
    assert 1 < peak <= syncthing.DB_PARALLEL


async def test_paused_folder_is_info_and_not_asked(st, run):
    st.folders[0]["paused"] = True
    st.dbs.clear()
    snap = await run().poll()
    assert by_key(snap)["folder/docs-1"].severity is Severity.INFO
    assert not [p for m, p in st.requests if p.startswith("/rest/db/status")]


async def test_device_not_seen_for_hours(st, run):
    r = run(device_hours=12)
    st.connections.clear()
    st.stats[PEER1] = {"lastSeen": "2027-01-15T07:59:00Z"}  # 2027-01-15 is after NOW (2027-01-15T08:00:00Z)
    st.stats[PEER1] = {"lastSeen": "2027-01-15T07:00:00Z"}
    r.clock.t = 1_800_000_000.0  # 2027-01-15T08:00:00Z
    i = by_key(await r.poll())[f"device/{PEER1}"]
    assert i.severity is Severity.OK and "offline" in i.detail
    st.stats[PEER1] = {"lastSeen": "2027-01-14T10:00:00Z"}  # 22 h ago
    i = by_key(await r.poll())[f"device/{PEER1}"]
    assert i.severity is Severity.WARN and "22h" in i.detail.replace(" ", "")
    st.connections[PEER1] = {"connected": True, "paused": False}
    assert by_key(await r.poll())[f"device/{PEER1}"].severity is Severity.OK  # back


async def test_device_never_seen_counts_from_first_poll(st, run):
    r = run(device_hours=1)
    st.devices.append({"deviceID": PEER2, "name": "node3", "paused": False})
    k = by_key(await r.poll())[f"device/{PEER2}"]
    assert k.severity is Severity.OK
    r.clock.advance(3700)
    assert by_key(await r.poll())[f"device/{PEER2}"].severity is Severity.WARN


async def test_paused_device_and_ignore(st, run):
    st.devices[1]["paused"] = True
    st.connections.clear()
    assert by_key(await run().poll())[f"device/{PEER1}"].severity is Severity.INFO
    snap = await run(ignore=["node2", "DOCUMENTS"]).poll()
    assert not snap.items


async def test_rates_from_counter_change(st, run):
    r = run()
    assert (await r.poll()).facts["in_rate"] == 0
    st.total = {"inBytesTotal": 7000, "outBytesTotal": 2500}
    r.clock.advance(60)
    f = (await r.poll()).facts
    assert f["in_rate"] == 100 and f["out_rate"] == pytest.approx(2000 / 60)


async def test_untrusted_text_is_cleaned(st, run):
    st.folders[0]["label"] = "Docs\x1b[31m" + "x" * 200
    st.devices[1]["name"] = "n\x07ode"
    snap = await run().poll()
    titles = [i.title for i in snap.items]
    assert all(t.isprintable() and len(t) < 80 for t in titles)


async def test_wrong_key_is_auth_error_without_the_secret(st, caplog):
    caplog.set_level(logging.DEBUG)
    st.key = KEY
    h = Harness(SyncthingPlugin(), {"url": st.url}, {"api_key": "wrong-marker-key-9999"})
    try:
        with pytest.raises(AuthError) as e:
            await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert "wrong-marker-key-9999" not in str(e.value) + caplog.text and "403" in str(e.value)
    h = Harness(SyncthingPlugin(), {"url": st.url}, {"api_key": KEY})
    try:
        assert (await h.plugin.poll(h.ctx)).facts["folder_count"] == 1
    finally:
        await h.sessions.close()


async def test_scheduler_shows_auth_failed(st):
    st.key = KEY
    cfg = {"id": "sy", "type": "syncthing", "url": st.url, "api_key_env": "ST_TEST_KEY"}
    async with scheduled(Clock(), cfg, {"ST_TEST_KEY": "wrong-marker-key-9999"}) as store:
        await wait_state(store, "sy", SourceState.AUTH_FAILED)


async def test_unreachable_is_failed(st):
    url = st.url
    await st.stop()
    cfg = {"id": "sy", "type": "syncthing", "url": url, "api_key_env": "ST_TEST_KEY"}
    async with scheduled(Clock(), cfg, {"ST_TEST_KEY": KEY}) as store:
        await wait_state(store, "sy", SourceState.FAILED)
        assert not store.view("sy").items


async def test_malformed_answers_raise_nothing_invented(st, run):
    for raw in ("<html>oops</html>", "{}", "[1]", '"x"', "null"):
        st.raw = raw
        with pytest.raises(ValueError):
            await run().poll()
    st.raw = None
    st.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await run().poll()


async def test_only_reads_and_secret_never_leaks(st, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-st-4242"
    st.key = marker
    st.dbs["docs-1"] = db("syncing", 2, 9)
    h = Harness(SyncthingPlugin(), {"url": st.url}, {"api_key": marker})
    try:
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert st.violations == [] and {m for m, _ in st.requests} == {"GET"}


async def test_test_method(st):
    h = Harness(SyncthingPlugin(), {"url": st.url}, {"api_key": KEY})
    try:
        assert await h.plugin.test(h.ctx) == "connected; 1 folder"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(st):
    st.folders += [{"id": "photos", "label": "Photos", "paused": False}, {"id": "old", "label": "Archive", "paused": True}]
    st.dbs["photos"] = db("error", errors=2)
    st.devices += [{"deviceID": PEER2, "name": "node3", "paused": False}]
    st.dbs["docs-1"] = db("syncing", 12, 3_400_000)
    st.stats[PEER2] = {"lastSeen": "2027-01-13T08:00:00Z"}
    r = Harness(SyncthingPlugin(now=lambda: NOW), {"url": st.url, "out_of_sync_minutes": 0}, {"api_key": KEY})
    try:
        await r.plugin.poll(r.ctx)
        st.total = {"inBytesTotal": 61000, "outBytesTotal": 12000}
        r.plugin._now = lambda: NOW + 60
        snap = await r.plugin.poll(r.ctx)
    finally:
        await r.sessions.close()
    view = view_of(snap, now=NOW + 60)
    for name in ("folders", "devices", "problems"):
        check_golden(f"syncthing_{name}", SyncthingPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(st, run):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    st.dbs["docs-1"] = db("error", errors=1)
    snap = await run().poll()
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in SyncthingPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)


async def test_clocks_survive_a_restart(st):
    t = [NOW]
    st.dbs["docs-1"] = db("syncing", 12, 3_000_000)
    st.connections.clear()

    def mk():
        return Harness(SyncthingPlugin(now=lambda: t[0]), {"url": st.url, "out_of_sync_minutes": 30, "device_hours": 1},
                       {"api_key": KEY})

    h1 = mk()
    try:
        await h1.plugin.poll(h1.ctx)
        saved = h1.ctx.load_state()
    finally:
        await h1.sessions.close()
    assert saved["need_since"] == {"docs-1": NOW} and saved["off_since"]
    t[0] += 4000  # restarted later: the new object resumes the old clocks
    h2 = mk()
    h2.ctx.save_state(saved)
    try:
        k = by_key(await h2.plugin.poll(h2.ctx))
        assert k["folder/docs-1"].severity is Severity.WARN and k["folder/docs-1"].since == NOW
        assert k[f"device/{PEER1}"].severity is Severity.WARN
        st.dbs["docs-1"] = db()
        await h2.plugin.poll(h2.ctx)
        assert h2.ctx.load_state()["need_since"] == {}
    finally:
        await h2.sessions.close()


async def test_damaged_saved_state_is_ignored(st):
    h = Harness(SyncthingPlugin(now=lambda: NOW), {"url": st.url}, {"api_key": KEY})
    h.ctx.save_state({"need_since": {"docs-1": "x", "a": NOW + 99, "b": True}, "off_since": [1]})
    try:
        snap = await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()
    assert all(i.severity is Severity.OK for i in snap.items)


async def test_per_device_rates(st, run):
    r = run()
    assert (await r.poll()).facts["devices"][0]["in_rate"] == 0
    st.connections[PEER1]["inBytesTotal"] = 7000
    st.connections[PEER1]["outBytesTotal"] = 2500
    r.clock.advance(60)
    d = (await r.poll()).facts["devices"][0]
    assert d["in_rate"] == 100 and d["out_rate"] == pytest.approx(2000 / 60)


def test_devices_widget_shows_the_rate_per_device_at_40x8():
    from ttywall.plugin_api import Snapshot
    from ttywall.render.term import LINUX
    rows = [{"id": "AAA", "name": "node1", "connected": True, "paused": False, "in_rate": 1_234_567.0,
             "out_rate": 34_000.0, "last_seen": NOW, "address": "", "severity": "ok"},
            {"id": "BBB", "name": "ups-rack", "connected": False, "paused": False, "in_rate": 0, "out_rate": 0,
             "last_seen": NOW - 90000, "address": "", "severity": "warn"}]
    view = view_of(Snapshot([], {"devices": rows}), now=NOW)
    text = render(SyncthingPlugin.widgets["devices"]({}), view, 40, 8, LINUX)
    assert "IN OUT/s" in text and "1.2 MB 34 kB" in text
