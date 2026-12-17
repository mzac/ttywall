"""Tests of the template plugin against its fake server. Copy this file next to your plugin and adapt.

Every plugin needs: a healthy answer, each problem condition it claims, wrong credentials (auth_failed),
an unreachable source (failed), a malformed answer, a read-only check, a secret-leak check, and golden
frames of each widget. Run with ``scripts/plugin-check example --template``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from pathlib import Path

import jsonschema
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from example import ExamplePlugin  # noqa: E402
from fake_server import FakeExampled  # noqa: E402

from ttywall.core.httpclient import HttpSessions  # noqa: E402
from ttywall.core.state import SourceState, SourceStatus, SourceView  # noqa: E402
from ttywall.plugin_api import AuthError, Canvas, Context, Severity  # noqa: E402
from ttywall.plugins.base import validate_options  # noqa: E402  (test only: what the runtime applies)
from ttywall.render.cells import Grid  # noqa: E402
from ttywall.render.term import LINUX, XTERM  # noqa: E402

KEY = "synthetic-key-0001"


@pytest.fixture
async def server():
    s = FakeExampled(KEY)
    s.url = await s.start()
    yield s
    await s.stop()


def make_ctx(url: str, key: str = KEY, **config):
    """A Context like the scheduler builds it: shared HTTP session, secret lookup, publish/status sinks."""
    published, statuses = [], []
    sessions = HttpSessions()
    ctx = Context("ex1", {"id": "ex1", "type": "example", "url": url, **config}, publish=published.append,
                  set_status=lambda s, e=None: statuses.append((s, e)), interval=1.0, http_factory=sessions,
                  secret_lookup=lambda cfg, name: key if name == "api_key" else None)
    return ctx, sessions


async def poll(server, **config):
    ctx, sessions = make_ctx(server.url, **config)
    try:
        return await ExamplePlugin().poll(ctx)
    finally:
        await sessions.close()


def test_schema_is_valid_and_strict():
    # validate_options is what the runtime applies: the common options (id, type, interval, verify, ...) and
    # the api_key_file / api_key_env references are removed, the rest must match config_schema
    jsonschema.Draft202012Validator.check_schema(ExamplePlugin.config_schema)
    validate_options(ExamplePlugin, {"id": "a", "type": "example", "interval": 30, "verify": True,
                                     "api_key_file": "/run/secrets/exampled", "url": "https://x.example.com"})
    for bad in ({"id": "a", "type": "example"},  # url required
                {"id": "a", "type": "example", "url": "https://x", "api_key": "clear text secret"},
                {"id": "a", "type": "example", "url": "https://x", "severity": {"down": "boom"}},
                {"id": "a", "type": "example", "url": "https://x", "verify": "no"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(ExamplePlugin, bad)
    assert ExamplePlugin.api == 1 and ExamplePlugin.secrets == {"api_key": "API key of a read-only exampled user"}


async def test_healthy(server):
    snap = await poll(server)
    assert [i.severity for i in snap.items] == [Severity.OK] * 3
    assert snap.facts == {"version": "1.4.2", "services": 3}
    assert server.violations == []


async def test_each_problem_condition_and_the_severity_override(server):
    server.set_state("db", "down", "connection refused")
    server.set_state("queue", "degraded", "lag 90s")
    by_key = {i.key: i for i in (await poll(server)).items}
    assert by_key["service/db"].severity is Severity.CRIT and by_key["service/db"].detail == "connection refused"
    assert by_key["service/queue"].severity is Severity.WARN
    by_key = {i.key: i for i in (await poll(server, severity={"down": "warn", "degraded": "info"})).items}
    assert by_key["service/db"].severity is Severity.WARN and by_key["service/queue"].severity is Severity.INFO
    server.set_state("db", "ok")  # the problem clears
    assert {i.key: i.severity for i in (await poll(server)).items}["service/db"] is Severity.OK


async def test_wrong_credentials_are_an_auth_error_without_the_secret(server, caplog):
    caplog.set_level(logging.DEBUG)
    ctx, sessions = make_ctx(server.url, key="wrong-marker-key-9999")
    with pytest.raises(AuthError) as e:
        await ExamplePlugin().poll(ctx)
    await sessions.close()
    assert "wrong-marker-key-9999" not in str(e.value) + caplog.text


async def test_unreachable_source_raises(server):
    await server.stop()
    ctx, sessions = make_ctx(server.url)
    with pytest.raises(Exception) as e:  # the scheduler turns this into state "failed" with back-off
        await ExamplePlugin().poll(ctx)
    await sessions.close()
    assert not isinstance(e.value, AuthError)


async def test_malformed_answer_raises(server):
    for raw in ('{"version": "1"}', "[1, 2]", '{"services": [{"name": "x", "state": "weird"}]}'):
        server.raw = raw
        with pytest.raises((ValueError, KeyError)):
            await poll(server)


async def test_secret_never_leaks(server, caplog):
    caplog.set_level(logging.DEBUG)
    server.set_state("db", "down", "x")
    snap = await poll(server)
    blob = json.dumps([[i.__dict__ for i in snap.items], dict(snap.facts)], default=str) + caplog.text
    assert KEY not in blob


async def test_test_method(server):
    ctx, sessions = make_ctx(server.url)
    assert await ExamplePlugin().test(ctx) == "connected; exampled 1.4.2, 3 services"
    await sessions.close()


# ---- golden frames: 40x8 and 80x24, both glyph profiles ---------------------------------------------------------


def render(view, w, h, profile) -> str:
    g = Grid(w, h)
    ExamplePlugin.widgets["services"]({}).render(view, Canvas(g, 0, 0, w, h, profile.glyphs), profile)
    out = [line.rstrip() for line in g.text_lines()] + ["--- fg"]
    out += ["".join(f"{g.fg[y * g.cols + x]:x}" for x in range(g.cols)) for y in range(g.rows)]
    return "\n".join(out) + "\n"


async def test_widget_golden_frames(server):
    server.set_state("db", "down", "connection refused")
    server.set_state("queue", "degraded", "lag 90s")
    snap = await poll(server)
    view = SourceView("ex1", snap.items, snap.facts, SourceStatus(state=SourceState.FRESH, last_ok=100.0), 100.0)
    got = "".join(f"=== {w}x{h} {p.name} ===\n{render(view, w, h, p)}"
                  for w, h in ((40, 8), (80, 24)) for p in (LINUX, XTERM))
    path = HERE / "golden" / "example_services.txt"
    if os.environ.get("UPDATE_GOLDEN") or not path.exists():
        path.write_text(got, encoding="utf-8")
        if not os.environ.get("UPDATE_GOLDEN"):
            pytest.fail("golden did not exist; created, review it and re-run")
    assert got == path.read_text(encoding="utf-8")


def test_widget_survives_tiny_and_empty_views():
    for w, h in ((40, 8), (1, 1), (0, 0)):
        view = SourceView("ex1", (), {}, SourceStatus(state=SourceState.STALE, last_ok=None), 0.0)
        render(view, w, h, LINUX)
