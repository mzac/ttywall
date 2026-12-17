from __future__ import annotations

import asyncio
import textwrap

import pytest

from ttywall.core.state import Item, Snapshot, SourceState
from ttywall.core.severity import Severity
from ttywall.plugins.base import Context, Plugin, PluginRegistry, Widget, load_registry


class Echo(Plugin):
    name = "echo"
    default_interval = 0.01

    async def poll(self, ctx):
        return Snapshot(items=[Item("k", "t", Severity.WARN)])


def make_ctx(config=None, **kw):
    got = []
    statuses = []
    ctx = Context(
        "e1",
        config or {},
        publish=got.append,
        set_status=lambda s, e: statuses.append((s, e)),
        interval=0.01,
        **kw,
    )
    return ctx, got, statuses


async def test_default_run_publishes():
    ctx, got, _ = make_ctx()
    task = asyncio.create_task(Echo().run(ctx))
    await asyncio.sleep(0.05)
    task.cancel()
    assert len(got) >= 2 and got[0].items[0].key == "k"


async def test_poll_not_implemented():
    ctx, _, _ = make_ctx()
    with pytest.raises(NotImplementedError):
        await Plugin().run(ctx)


def test_context_secrets_and_http(tmp_path):
    f = tmp_path / "s"
    f.write_text("tok\n")
    ctx, _, st = make_ctx({"token_file": str(f), "username": "u"})
    assert ctx.secret("token") == "tok" and ctx.value("username") == "u"
    with pytest.raises(RuntimeError):
        ctx.http()
    ctx.set_status(SourceState.FAILED, "x")
    assert st == [(SourceState.FAILED, "x")]
    ctx2, _, _ = make_ctx(http_factory=lambda c, **o: ("sess", c.id, o))
    assert ctx2.http(verify=False) == ("sess", "e1", {"verify": False})


def test_registry_register_get():
    reg = PluginRegistry()
    reg.register(Echo)
    assert reg.get("echo") is Echo and reg.names() == ["echo"]
    with pytest.raises(KeyError, match="unknown plugin type"):
        reg.get("nope")
    with pytest.raises(ValueError):
        reg.register(Plugin)


def test_load_dirs(tmp_path):
    (tmp_path / "mine.py").write_text(
        textwrap.dedent(
            """
            from ttywall.plugins.base import Plugin
            class Mine(Plugin):
                name = "mine"
            """
        )
    )
    (tmp_path / "broken.py").write_text("raise RuntimeError('x')")
    reg = load_registry([str(tmp_path)])
    assert reg.get("mine").name == "mine"


def test_widget_protocol():
    class W:
        def __init__(self, options):
            pass

        def render(self, view, canvas, caps):
            pass

    assert isinstance(W({}), Widget)
