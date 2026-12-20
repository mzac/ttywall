"""http_snapshot plugin against a fake endpoint (synthetic data only)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import textwrap
from pathlib import Path

import jsonschema
import pytest

from tests.plugins.fakes.snapshot_http import GOOD, FakeSnapshotHttp
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins import _snapshot as S
from ttywall.plugins.base import validate_options
from ttywall.plugins.exec import ExecPlugin
from ttywall.plugins.http_snapshot import HttpSnapshotPlugin

ROOT = Path(__file__).resolve().parents[2]
TOKEN = "synthetic-snap-token-0001"


# ---- http_snapshot -----------------------------------------------------------------------------------------------


@pytest.fixture
async def svc():
    f = FakeSnapshotHttp(TOKEN)
    await f.start()
    yield f
    await f.stop()


async def poll(svc, token=TOKEN, **cfg):
    h = Harness(HttpSnapshotPlugin(), {"url": svc.url + "/snapshot", "auth": "bearer", **cfg}, {"token": token})
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def test_http_snapshot_schema():
    jsonschema.Draft202012Validator.check_schema(HttpSnapshotPlugin.config_schema)
    validate_options(HttpSnapshotPlugin, {"id": "s", "type": "http_snapshot", "url": "http://svc.example.net/s",
                                          "auth": "bearer", "token_env": "S_TOKEN"})
    u = {"id": "s", "type": "http_snapshot", "url": "http://x.example.net"}
    validate_options(HttpSnapshotPlugin, {**u, "auth": "header", "header_name": "X-Api-Key"})
    for bad in ({"id": "s", "type": "http_snapshot"}, {**u, "token": "clear"}, {**u, "auth": "header"},
                {**u, "auth": "header", "header_name": "Bad Header:"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(HttpSnapshotPlugin, bad)


async def test_http_snapshot_healthy(svc):
    snap = await poll(svc)
    k = {i.key: i for i in snap.items}
    assert k["disk/node1"].severity is Severity.WARN and k["job/backup"].severity is Severity.CRIT
    assert k["job/sync"].upstream_ack and snap.facts["load"] == [0.5, 0.7, 0.6]
    assert svc.violations == [] and [m for m, _ in svc.requests] == ["GET"]


async def test_http_snapshot_problems_appear_and_clear(svc):
    svc.doc = {"items": [{"key": "a/b", "severity": "crit"}]}
    assert (await poll(svc)).items[0].severity is Severity.CRIT
    svc.doc = {"items": [{"key": "a/b", "severity": "ok"}]}
    assert (await poll(svc)).items[0].severity is Severity.OK


async def test_http_snapshot_errors(svc, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(svc, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text
    svc.raw = "<html>"
    with pytest.raises(ValueError, match="non-JSON"):
        await poll(svc)
    svc.raw = json.dumps({"items": [{"key": "a/b", "severity": "nope"}]})
    with pytest.raises(ValueError, match="severity"):
        await poll(svc)
    svc.raw = "[]"
    with pytest.raises(ValueError):
        await poll(svc)
    svc.raw = None
    svc.status = 503
    with pytest.raises(ConnectionError, match="503"):
        await poll(svc)
    svc.raw = " " * (S.MAX_LINE + 10)
    svc.status = 200
    with pytest.raises(ValueError, match="too large"):
        await poll(svc)


async def test_http_snapshot_unreachable(svc):
    await svc.stop()
    with pytest.raises(Exception):
        await poll(svc)


async def test_http_snapshot_test_button(svc):
    h = Harness(HttpSnapshotPlugin(), {"url": svc.url + "/s", "auth": "bearer"}, {"token": TOKEN})
    try:
        assert "4 items" in await h.plugin.test(h.ctx)
    finally:
        await h.sessions.close()




def test_http_snapshot_widget_goldens():
    snap = S.parse_snapshot(GOOD)
    cls = HttpSnapshotPlugin
    check_golden("http_snapshot_table", cls.widgets["table"]({"labels": ["host"]}), view_of(snap))
    check_golden("http_snapshot_problems", cls.widgets["problems"]({"max": 5}), view_of(snap))
