"""Per-source store versions (#543): a page skips its render when only sources it does not show changed."""
from __future__ import annotations

from ttywall.config import build_config
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store
from ttywall.render.term import XTERM
from ttywall.transport.viewers import Viewer, ViewerRegistry

from tests.transport.conftest import fake_diff


def setup(clock):
    store = Store(clock=clock)
    for sid in ("a", "b"):
        store.register_source(sid, 30.0, widgets={"w": lambda *x, **k: None})
        store.publish(sid, Snapshot(items=(Item("i", "one", Severity.OK),), facts={"n": 1}))
    cfg = build_config({
        "displays": {"d1": {}},
        "pages": {"pa": {"boxes": [{"widget": "a.w", "at": [0, 0, 1, 1]}]},
                  "pall": {"boxes": [{"widget": "problems", "at": [0, 0, 1, 1]}]}},
    })
    calls = []

    def render(store, page, cols, rows, profile, phase, info, **kw):
        calls.append(page)
        from ttywall.render.cells import Grid
        g = Grid(cols, rows)
        for i, ch in enumerate(f"{page}:{store.fact('a', 'n')}"):
            g.set(i, 0, ord(ch), 7, 0, 0)
        return g

    reg = ViewerRegistry(store, cfg, clock=clock, render=render, differ=fake_diff, attach=lambda p: b"A")
    v = Viewer("d1", 40, 10, XTERM, "", [].append, None)
    assert reg.add(v)
    return store, reg, v, calls


def test_other_source_change_skips_render(keys, clock):
    store, reg, v, calls = setup(clock)
    reg.command_page("d1", "pa")
    reg.render_pass()
    n = len(calls)
    store.publish("b", Snapshot(items=(Item("i", "one", Severity.OK),), facts={"n": 2}))  # not shown, no problem change
    reg.render_pass()
    assert len(calls) == n  # skipped
    store.publish("a", Snapshot(items=(Item("i", "one", Severity.OK),), facts={"n": 5}))
    reg.render_pass()
    assert len(calls) == n + 1  # its own source changed
    store.publish("b", Snapshot(items=(Item("i", "one", Severity.CRIT),), facts={"n": 2}))
    reg.render_pass()
    assert len(calls) == n + 2  # a problem anywhere changes the header counts


def test_page_with_problems_box_uses_whole_store(keys, clock):
    store, reg, v, calls = setup(clock)
    assert reg._page_sources("pall") is None and reg._page_sources("pa") == {"a"}
    reg.command_page("d1", "pall")
    reg.render_pass()
    n = len(calls)
    store.publish("b", Snapshot(items=(Item("i", "one", Severity.OK),), facts={"n": 3}))
    reg.render_pass()
    assert len(calls) == n + 1


def test_ok_count_elsewhere_renders(keys, clock):
    """The header counts OK items over every source: a new OK item in a source the page does not show is drawn."""
    store, reg, v, calls = setup(clock)
    reg.command_page("d1", "pa")
    reg.render_pass()
    n = len(calls)
    store.publish("b", Snapshot(items=(Item("i", "one", Severity.OK), Item("j", "two", Severity.INFO)), facts={"n": 1}))
    reg.render_pass()
    assert len(calls) == n + 1


def test_group_widget_uses_whole_store(keys, clock):
    store, reg, v, calls = setup(clock)

    class Group:
        def render_group(self, views, canvas, caps):  # pragma: no cover - never drawn here
            pass

    store.register_source("a", 30.0, widgets={"w": Group})
    assert reg._page_sources("pa") is None
