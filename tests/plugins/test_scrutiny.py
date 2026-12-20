"""scrutiny plugin against the fake Scrutiny API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.scrutiny import FakeScrutiny, disk
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.state import SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.scrutiny import ScrutinyPlugin

TOKEN = "synthetic-scrutiny-token-0001"
NOW = 1_800_000_000.0
A, B, C = "0x5000c500aaaa0001", "0x5000c500aaaa0002", "0x5000c500aaaa0003"


@pytest.fixture
async def sc():
    f = FakeScrutiny()
    await f.start()
    yield f
    await f.stop()


async def poll(sc: FakeScrutiny, token: str | None = None, **config):
    h = Harness(ScrutinyPlugin(), {"url": sc.url, **config}, {"token": token} if token else {})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(ScrutinyPlugin.config_schema)
    validate_options(ScrutinyPlugin, {"id": "s", "type": "scrutiny", "url": "http://node1.example.net:8080",
                                      "temp_warn": 50, "token_env": "SC", "interval": 900})
    for bad in ({"id": "s", "type": "scrutiny"}, {"id": "s", "type": "scrutiny", "url": "http://x", "token": "clear"},
                {"id": "s", "type": "scrutiny", "url": "http://x", "severity": {"failed": "boom"}}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(ScrutinyPlugin, bad)
    assert ScrutinyPlugin.api == 1 and set(ScrutinyPlugin.secrets) == {"token"}


async def test_healthy_then_each_problem_appears_and_clears(sc):
    snap = await poll(sc)
    assert snap.items[0].severity is Severity.OK and snap.facts["disk_count"] == 1
    sc.disks[A] = disk(A, status=1)
    sc.disks[B] = disk(B, "sdb", status=2)
    sc.disks[C] = disk(C, "sdc", temp=60)
    k = by_key(await poll(sc))
    assert k[f"disk/{A}"].severity is Severity.CRIT and "SMART failed" in k[f"disk/{A}"].detail
    assert k[f"disk/{B}"].severity is Severity.WARN and "SMART warning" in k[f"disk/{B}"].detail
    assert k[f"disk/{C}"].severity is Severity.WARN and "60 C" in k[f"disk/{C}"].detail
    snap = await poll(sc)
    assert snap.facts["failed"] == 1 and snap.facts["warning"] == 1 and snap.facts["temp_max"] == 60
    sc.disks = {A: disk(A)}
    assert all(i.severity is Severity.OK for i in (await poll(sc)).items)


async def test_both_bits_is_the_worst_and_options(sc):
    sc.disks[A] = disk(A, status=3, temp=70)
    sc.disks[B] = disk(B, "sdb", temp=70)
    sc.disks[C] = disk(C, "sdc", status=1)
    k = by_key(await poll(sc, temp_warn=0, ignore=["SDC"], severity={"failed": "warn"}))
    assert k[f"disk/{A}"].severity is Severity.WARN and k[f"disk/{B}"].severity is Severity.OK
    assert f"disk/{C}" not in k
    k = by_key(await poll(sc, temp_warn=80))
    assert k[f"disk/{B}"].severity is Severity.OK and k[f"disk/{A}"].severity is Severity.CRIT


async def test_empty_ignore_line_archived_and_muted(sc):
    sc.disks[A] = disk(A, status=1, muted=True)
    sc.disks[B] = disk(B, "sdb", status=1, archived=True)
    sc.disks[C] = disk(C, "sdc", status=2, label="backup")
    k = by_key(await poll(sc, ignore=["", "  "]))
    assert k[f"disk/{A}"].severity is Severity.CRIT and k[f"disk/{A}"].upstream_ack
    assert f"disk/{B}" not in k and k[f"disk/{C}"].severity is Severity.WARN and not k[f"disk/{C}"].upstream_ack
    k = by_key(await poll(sc, ignore=["/dev/sda", "Backup"]))
    assert set(k) == set()


async def test_bearer_token_and_wrong_token_is_auth_error_without_the_secret(sc, caplog):
    caplog.set_level(logging.DEBUG)
    sc.token = TOKEN
    assert (await poll(sc, token=TOKEN)).facts["disk_count"] == 1
    with pytest.raises(AuthError) as e:
        await poll(sc, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text and "401" in str(e.value)


async def test_scheduler_shows_auth_failed(sc, caplog):
    caplog.set_level(logging.DEBUG)
    sc.token = TOKEN
    cfg = {"id": "sc", "type": "scrutiny", "url": sc.url, "token_env": "SC_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"SC_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "sc", SourceState.AUTH_FAILED)
        assert "wrong-marker-token-9999" not in (store.view("sc").status.last_error or "") + caplog.text


async def test_unreachable_is_failed(sc):
    url = sc.url
    await sc.stop()
    async with scheduled(Clock(), {"id": "sc", "type": "scrutiny", "url": url}, {}) as store:
        await wait_state(store, "sc", SourceState.FAILED)
        assert store.view("sc").status.last_error and not store.view("sc").items


async def test_malformed_answer_raises_nothing_invented(sc):
    for raw in ("<html>oops</html>", "[1, 2]", "{}", '{"data": {"summary": []}}', '{"data": {"summary": {"a": 5}}}',
                '{"data": {"summary": {"a": {"device": {"device_status": "x"}}}}}'):
        sc.raw = raw
        with pytest.raises(ValueError):
            await poll(sc)
    sc.raw = None
    sc.status_override = 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(sc)


async def test_only_reads_and_secret_never_leaks(sc, caplog):
    caplog.set_level(logging.DEBUG)
    marker = "marker-secret-sc-4242"
    sc.token = marker
    snap = await poll(sc, token=marker)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert marker not in blob
    assert sc.violations == [] and {m for m, _ in sc.requests} == {"GET"}
    assert {p for _, p in sc.requests} == {"/api/summary"}


async def test_test_method(sc):
    h = Harness(ScrutinyPlugin(), {"url": sc.url})
    try:
        assert await h.plugin.test(h.ctx) == "connected; 1 disk"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(sc):
    sc.disks[B] = disk(B, "sdb", "EXAMPLE SSD 1TB", status=1, temp=41, hours=19_000, capacity=1_000_204_886_016)
    sc.disks[C] = disk(C, "nvme0n1", "EXAMPLE NVME 500GB", temp=62, hours=1_200, capacity=500_107_862_016)
    view = view_of(await poll(sc), now=NOW)
    for name in ("disks", "problems"):
        check_golden(f"scrutiny_{name}", ScrutinyPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(sc):
    from ttywall.core.state import Snapshot
    from ttywall.render.term import LINUX

    snap = await poll(sc)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in ScrutinyPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
