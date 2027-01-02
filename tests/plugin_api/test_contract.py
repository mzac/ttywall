"""Pins the public surface of ``ttywall.plugin_api``. A failure here means the plugin
contract changed: bump ``API_VERSION`` (minor for additions, major otherwise), update
docs/plugins.md and then this file."""

from __future__ import annotations

import dataclasses
import inspect
import logging

import pytest

import ttywall.plugin_api as api

PUBLIC_NAMES = ["API_VERSION", "AuthError", "CATEGORIES", "Canvas", "Column", "Context", "GraphWidget", "Item", "Photo", "PixelBox", "PixelCanvas", "PixelEnv", "Plugin", "SaverContext", "Screensaver", "Series", "Severity",
                "SizeHints", "Snapshot", "SourceHealth", "SourceView", "TermProfile", "big_number", "big_size", "fit_scale"]


def test_version_and_names():
    assert api.API_VERSION == (1, 20)
    assert sorted(api.__all__) == PUBLIC_NAMES
    for n in PUBLIC_NAMES:
        assert hasattr(api, n)


def test_plugin_attributes_and_methods():
    P = api.Plugin
    assert P.page_scenes == ()
    assert P.api is None and P.name == "" and P.title == "" and P.default_interval == 30.0
    assert dict(P.secrets) == {} and dict(P.widgets) == {} and dict(P.config_schema) == {"type": "object"}
    sigs = {n: str(inspect.signature(getattr(P, n))) for n in ("run", "collect", "poll", "test")}
    assert sigs == {
        "run": "(self, ctx: 'Context') -> 'None'",
        "collect": "(self, ctx: 'Context') -> 'AsyncIterator[Snapshot]'",
        "poll": "(self, ctx: 'Context') -> 'Snapshot'",
        "test": "(self, ctx: 'Context') -> 'str'",
    }


def test_photo_surface():
    from dataclasses import fields

    assert [f.name for f in fields(api.Photo)] == ["id", "width", "height", "taken", "added", "place", "people"]
    P = api.Plugin
    assert str(inspect.signature(P.photos)) == "(self, ctx: 'Context') -> 'Sequence[Photo] | None'"
    assert str(inspect.signature(P.picture)) == "(self, ctx: 'Context', photo_id: 'str') -> 'bytes'"
    assert P().photos(None) is None and not P.has_photos()


def test_screensaver_surface():
    S = api.Screensaver
    assert S.api == 0 and S.name == "" and S.title == "" and S.heavy is False
    assert {n: str(inspect.signature(getattr(S, n))) for n in ("start", "step", "draw")} == {
        "start": "(self, ctx: 'SaverContext') -> 'None'", "step": "(self) -> 'None'",
        "draw": "(self, canvas: 'Canvas') -> 'None'"}
    assert [f.name for f in dataclasses.fields(api.SaverContext)] == ["cols", "rows", "glyphs", "ascii", "rng", "density", "options"]


def test_context_surface():
    C = api.Context
    assert str(inspect.signature(C.secret)) == "(self, name: 'str', *, required: 'bool' = False) -> 'str | None'"
    assert str(inspect.signature(C.value)) == "(self, name: 'str', default: 'str | None' = None) -> 'str | None'"
    assert str(inspect.signature(C.http)) == "(self, **options: 'Any') -> 'Any'"
    assert str(inspect.signature(C.publish)) == "(self, snapshot: 'Snapshot') -> 'None'"
    assert str(inspect.signature(C.set_status)) == (
        "(self, state: 'SourceState | str', error: 'str | None' = None) -> 'None'")
    ctx = C("x", {"a": 1}, publish=lambda s: None, set_status=lambda *a: None, interval=5.0)
    assert ctx.id == "x" and ctx.config == {"a": 1} and ctx.interval == 5.0
    assert isinstance(ctx.logger, logging.Logger)
    with pytest.raises(TypeError):
        ctx.config["a"] = 2  # read-only mapping


def test_set_status_accepts_state_names():
    seen = []
    ctx = api.Context("x", {}, publish=lambda s: None, set_status=lambda st, err=None: seen.append(st))
    ctx.set_status("fresh")
    from ttywall.core.state import SourceState

    assert seen == [SourceState.FRESH] and seen[0] is SourceState.FRESH
    with pytest.raises(ValueError):
        ctx.set_status("green")


def test_needs_reentry_becomes_auth_error():
    from ttywall.settings.secrets import NeedsReentry

    def lookup(cfg, name):
        raise NeedsReentry("secret 'password' of plugins/x needs re-entry")

    ctx = api.Context("x", {}, publish=lambda s: None, set_status=lambda *a: None, secret_lookup=lookup)
    with pytest.raises(api.AuthError, match="needs re-entry"):
        ctx.secret("password")


def test_data_classes():
    assert [f.name for f in dataclasses.fields(api.Item)] == [
        "key", "title", "severity", "detail", "since", "upstream_ack", "labels"]
    assert [f.name for f in dataclasses.fields(api.Snapshot)] == ["items", "facts", "partial", "removed", "series"]
    assert [(m.name, m.value) for m in api.Severity] == [("OK", 0), ("INFO", 1), ("WARN", 2), ("UNKNOWN", 3), ("CRIT", 4)]
    assert issubclass(api.AuthError, Exception)
    assert [f.name for f in dataclasses.fields(api.SizeHints)] == ["min", "preferred", "max", "grow"]
    with pytest.raises(ValueError):
        api.SizeHints((1, 1), (2, 2), grow="diagonal")
    assert [f.name for f in dataclasses.fields(api.Column)] == ["title", "min_width", "priority", "align", "max_width"]


def test_snapshot_item_behaviour():
    it = api.Item("pod/a", "a", api.Severity.WARN)
    snap = api.Snapshot(items=[it], facts={"n": 1})
    assert snap.partial is False and tuple(snap.items) == (it,)


def test_secret_resolution_contract():
    ctx = api.Context("x", {"password_env": "NOPE_NOT_SET_ENV"}, publish=lambda s: None, set_status=lambda *a: None,
                      secret_lookup=lambda cfg, name: {"token": "t"}.get(name))
    assert ctx.secret("token") == "t" and ctx.secret("other") is None
    from ttywall.config import ConfigError

    with pytest.raises(ConfigError):
        ctx.secret("other", required=True)


def test_runtime_refuses_other_major_but_keeps_running():
    from ttywall.plugins.base import PluginRegistry

    class Ok(api.Plugin):
        name = "ok"
        api = 1

    class Future(api.Plugin):
        name = "future"
        api = 2

    class Old(api.Plugin):
        name = "old"
        api = 0

    class Undeclared(api.Plugin):  # written before versioning: taken as api 1, never as "current"
        name = "undeclared"

    reg = PluginRegistry()
    for c in (Ok, Future, Old, Undeclared):
        reg.register(c)
    assert reg.names() == ["ok", "undeclared"] and set(reg.refused) == {"future", "old"}
    with pytest.raises(KeyError, match="written for plugin API 2"):
        reg.get("future")
    assert reg.get("ok") is Ok


def test_builtins_declare_api_1():
    from ttywall.plugins.base import load_registry

    reg = load_registry()
    assert {"clock", "selftest"} <= set(reg.names())
    assert all(reg.get(n).api == 1 for n in reg.names())


def test_check_config_gets_the_interval_only_when_it_asks():
    from ttywall.plugins.base import Plugin, _run_check_config

    class Old(Plugin):
        @classmethod
        def check_config(cls, options):
            return None

    class New(Plugin):
        default_interval = 45.0

        @classmethod
        def check_config(cls, options, *, interval=None):
            return (["interval"], f"{interval:g}")

    assert _run_check_config(Old, {}, {}) is None
    assert _run_check_config(New, {}, {}) == (["interval"], "45")
    assert _run_check_config(New, {}, {"interval": "2m"}) == (["interval"], "120")
