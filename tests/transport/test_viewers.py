from __future__ import annotations

import asyncio

from tests.transport.conftest import fake_diff, fake_render, make_config
from ttywall.core.state import Store
from ttywall.render.term import XTERM
from ttywall.transport.viewers import Viewer, ViewerRegistry


def mk(keys, clock, **kw):
    store = Store(clock=clock)
    cfg = make_config(keys, **kw)
    cfg.displays["d1"] = type(cfg.displays["d1"])("d1", (), 10.0)
    reg = ViewerRegistry(store, cfg, clock=clock, render=fake_render, differ=fake_diff, attach=lambda p: b"A")
    return store, cfg, reg


def viewer(did="d1", out=None, ctl=None):
    out = out if out is not None else []
    return Viewer(did, 40, 10, XTERM, "", out.append, ctl.append if ctl is not None else None), out


def test_add_remove_max_replace(keys, clock):
    store, cfg, reg = mk(keys, clock, max_viewers=1)
    a, _ = viewer("d1")
    closed = []
    a.close = lambda: closed.append(1)
    assert reg.add(a) and a.page == "p1"
    b, _ = viewer("d2")
    assert not reg.add(b)
    a2, _ = viewer("d1")
    assert reg.add(a2) and closed == [1] and reg.get("d1") is a2
    reg.remove(a)  # stale: must not evict a2
    assert reg.get("d1") is a2
    reg.remove(a2)
    reg.remove(a2)
    assert reg.viewers() == []
    assert reg.metrics.gauge("ttywall_viewers").value() == 0


def test_pages_commands_and_persistence(keys, clock):
    store, cfg, reg = mk(keys, clock)
    v, out = viewer()
    assert out == [] and reg.add(v) and out == [b"A"]
    assert reg.command_page("d1", "p3") and v.page == "p3"
    assert store.display_state("d1")["page"] == "p3"
    assert not reg.command_page("d1", "nope")
    assert reg.command_next_page("d1") and v.page == "p1"
    pages = reg.pages_for("d1")
    assert reg.command_prev_page("d1") and v.page == pages[-1]  # wraps backwards
    assert reg.command_prev_page("d1") and v.page == pages[-2]
    assert reg.command_next_page("d1") and v.page == pages[-1]
    assert not reg.command_prev_page("zzz")
    assert reg.command_page("d1", "p1") and v.page == "p1"
    assert not reg.command_next_page("zzz") and not reg.command_screen("zzz", True)
    v2, _ = viewer("d1")
    reg.remove(v)
    reg.add(v2)
    assert v2.page == "p1"  # restored from the store
    store.set_display_state("d1", page="p2")
    v3, _ = viewer("d1")
    reg.add(v3)
    assert v3.page == "p2"


def test_render_pass_diffs_and_repaints(keys, clock):
    store, cfg, reg = mk(keys, clock)
    v, out = viewer()
    reg.add(v)
    reg.render_pass()
    assert len(out) == 2 and out[1].startswith(b"[d1:p1")
    reg.render_pass()
    assert len(out) == 2  # unchanged, nothing sent
    reg.resize(v, 50, 12)
    reg.render_pass()
    assert out[-1].endswith(b"50x12]")
    n = len(out)
    reg.request_repaint(v)
    reg.render_pass()
    assert len(out) == n + 1
    clock.advance(301)
    reg.render_pass()
    assert len(out) == n + 2
    assert reg.metrics.counter("ttywall_tx_bytes_total", labelnames=["display"]).value(display="d1") > 0


def test_rotation_and_identify(keys, clock):
    store, cfg, reg = mk(keys, clock)
    v, _ = viewer()
    reg.add(v)
    assert v.rotating
    clock.advance(11)
    reg.render_pass()
    assert v.page == "p2"
    assert reg.command_rotate("d1", False) and not v.rotating
    clock.advance(100)
    reg.render_pass()
    assert v.page == "p2"
    ctl = []
    v.send_control = ctl.append
    assert reg.command_identify("d1") and ctl == [{"identify": True}]


def test_screen_off_framed_skips_render(keys, clock):
    store, cfg, reg = mk(keys, clock)
    ctl = []
    v, out = viewer(ctl=ctl)
    v.framed = True
    reg.add(v)
    assert ctl == [{"screen": "on"}]  # sent on attach, before the attach bytes
    reg.command_screen("d1", False)
    assert ctl == [{"screen": "on"}, {"screen": "off"}]
    reg.render_pass()
    assert out == [b"A"]
    reg.command_screen("d1", True)
    reg.render_pass()
    assert len(out) == 2


def test_render_error_isolated(keys, clock):
    store, cfg, reg = mk(keys, clock)
    reg._render = lambda *a: (_ for _ in ()).throw(RuntimeError("boom"))
    v, out = viewer()
    reg.add(v)
    reg.render_pass()
    assert reg.passes == 1


async def test_run_loop_wakes_on_store_change(keys, clock):
    from ttywall.core.severity import Severity
    from ttywall.core.state import Item, Snapshot

    store, cfg, reg = mk(keys, clock)
    reg.min_pass_interval = 0.01
    v, out = viewer()
    reg.add(v)
    t = asyncio.ensure_future(reg.run())
    await asyncio.sleep(0.1)
    p = reg.passes
    assert p >= 1
    store.publish("s", Snapshot(items=[Item("k", "t", Severity.WARN)]))
    await asyncio.sleep(0.1)
    assert reg.passes > p
    t.cancel()


def test_client_update_metric_and_status(keys, clock):
    """#154: ``ttywall_display_client_outdated`` follows the connected client's hello; web views have none."""
    from ttywall.web.clientpack import server_info

    info = server_info()
    store, cfg, reg = mk(keys, clock)
    a, _ = viewer("d1")
    a.client_hello = {"client": "ttywall-tty/0.1.0", "caps": ["blank"]}   # no sha256: an old client
    reg.add(a)
    assert reg.client_update("d1")["status"] == "unknown"
    assert reg.metrics.gauge("ttywall_display_client_outdated", "", ["display"]).value(display="d1") == 1
    reg.remove(a)
    assert 'ttywall_display_client_outdated{display="d1"}' not in reg.metrics.exposition()
    b, _ = viewer("d1")
    b.client_hello = {"client": "ttywall-tty/" + info["version"], "sha256": info["sha256"], "caps": ["blank", "keys", "vtlock"],
                      "gfx_error": "no framebuffer"}
    reg.add(b)
    assert reg.client_update("d1")["status"] == "up_to_date"
    assert reg.metrics.gauge("ttywall_display_client_outdated", "", ["display"]).value(display="d1") == 0
    c, _ = viewer("viewer:x")
    reg.add(c)
    assert reg.client_update("viewer:x") is None and reg.client_update("nobody") is None


def test_unchanged_page_is_not_rendered_again(keys, clock):
    """Same page, size, second and store version: the pass skips the viewer (no render, no diff)."""
    store, cfg, reg = mk(keys, clock)
    renders, diffs = [], []
    reg._render = lambda *a, **k: (renders.append(1), fake_render(*a, **k))[1]
    reg._diff = lambda *a, **k: (diffs.append(1), fake_diff(*a, **k))[1]
    v, out = viewer()
    reg.add(v)
    reg.render_pass()
    n, d = len(renders), len(diffs)
    reg.render_pass()
    reg.render_pass()
    assert (len(renders), len(diffs)) == (n, d)
    store.notify()                         # the store moved on: look again
    reg.render_pass()
    assert len(renders) == n + 1
    clock.advance(1.5)                     # a new second always renders
    reg.render_pass()
    assert len(renders) == n + 2
    reg.request_repaint(v)                 # a repaint request is honoured
    reg.render_pass()
    assert len(renders) == n + 3


def test_rtt_gauge_follows_status_and_goes_on_disconnect(keys, clock):  # #427
    store, cfg, reg = mk(keys, clock)
    v, out = viewer("d1")
    reg.add(v)
    g = reg.metrics.gauge("ttywall_display_rtt_seconds", "", ["display"])
    reg.set_status(v, {"rtt_ms": 25})
    assert g.value(display="d1") == 0.025
    reg.set_status(v, {"rtt_ms": True})       # not a number: the last value stays
    assert g.value(display="d1") == 0.025
    reg.remove(v)
    assert 'ttywall_display_rtt_seconds{display="d1"}' not in reg.metrics.exposition()


def test_removed_display_loses_its_metric_series(keys, clock):
    store, cfg, reg = mk(keys, clock)
    v, out = viewer()
    reg.add(v)
    reg.render_pass()
    assert 'display="d1"' in reg.metrics.exposition()
    cfg2 = make_config(keys)
    cfg2.displays.pop("d1")
    reg.reconfigure(cfg2)
    text = "\n".join(l for l in reg.metrics.exposition().splitlines()
                     if l.startswith(("ttywall_tx_bytes_total", "ttywall_full_repaints_total", "ttywall_display_screen_on")))
    assert 'display="d1"' not in text


def test_forget_metrics_drops_every_series_incl_key_counter(keys, clock):
    store, cfg, reg = mk(keys, clock)
    v, out = viewer()
    reg.add(v)
    reg.render_pass()
    reg.keyboard._m_keys.inc(display="d1", result="ok")
    reg.keyboard._m_keys.inc(display="d1", result="ignored")
    assert 'ttywall_display_keys_total{display="d1"' in reg.metrics.exposition()
    reg.remove(v)
    reg.forget_metrics("d1")
    assert 'display="d1"' not in reg.metrics.exposition()


def test_forget_metrics_while_attached_leaves_no_series_after_the_session_ends(keys, clock):
    store, cfg, reg = mk(keys, clock)
    v, out = viewer()
    reg.add(v)
    reg.render_pass()
    reg.forget_metrics("d1")               # deleted while connected: the session closes later
    reg.remove(v)                          # the session's own detach on its way out
    reg.render_pass()
    assert 'display="d1"' not in reg.metrics.exposition()


def test_ssh_viewer_series_dropped_when_session_ends(keys, clock):
    store, cfg, reg = mk(keys, clock)
    v, out = viewer("viewer:alice")
    reg.add(v)
    reg.render_pass()
    assert 'display="viewer:alice"' in reg.metrics.exposition()
    reg.remove(v)
    assert 'display="viewer:alice"' not in reg.metrics.exposition()


def test_removed_display_drops_series_and_state_after_grace(keys, clock):
    from ttywall.transport.viewers import PRUNE_GRACE
    store, cfg, reg = mk(keys, clock)
    reg._m_conn.set(0, display="gone")
    reg._m_screen.set(1, display="gone")
    store._display["gone"] = {"screen": True}
    reg.prune_unknown_displays()
    text = reg.metrics.exposition()
    assert 'display="gone"' not in text and 'display="d1"' in text
    assert store.display_state("gone") == {"screen": True}  # inside the grace: kept
    now = clock()
    reg.clock = lambda: now + PRUNE_GRACE + 1
    reg.prune_unknown_displays()
    assert store.display_state("gone") == {}


def test_prune_grace_survives_restart(keys, clock, tmp_path):
    from ttywall.transport.viewers import PRUNE_GRACE
    path = str(tmp_path / "state.json")
    store = Store(clock=clock, path=path)
    cfg = make_config(keys)
    store._display["gone"] = {"screen": True}
    reg = ViewerRegistry(store, cfg, clock=clock, render=fake_render, differ=fake_diff, attach=lambda p: b"A")
    reg.prune_unknown_displays()
    now = clock()
    # server restart inside the grace: the state stays and the first-missing time is not reset
    store1 = Store(clock=clock, path=path)
    assert store1.display_missing == {"gone": now}
    ViewerRegistry(store1, cfg, clock=lambda: now + PRUNE_GRACE / 2, render=fake_render, differ=fake_diff,
                   attach=lambda p: b"A")
    assert store1.display_state("gone") == {"screen": True}
    assert store1.display_missing == {"gone": now}
    # server restart after the grace: new store and registry read the saved first-missing time
    store2 = Store(clock=clock, path=path)
    reg2 = ViewerRegistry(store2, cfg, clock=lambda: now + PRUNE_GRACE + 1, render=fake_render, differ=fake_diff,
                          attach=lambda p: b"A")
    reg2.prune_unknown_displays()
    assert store2.display_state("gone") == {}
    assert store2.display_missing == {}


def test_disabled_display_keeps_state(keys, clock):
    from ttywall.transport.viewers import PRUNE_GRACE
    store, cfg, reg = mk(keys, clock)
    cfg.disabled_displays = frozenset({"off1"})
    store._display["off1"] = {"screen": True}
    reg.clock = lambda: clock() + 10 * PRUNE_GRACE
    reg.prune_unknown_displays()
    assert store.display_state("off1") == {"screen": True}


def test_disabled_display_drops_metric_series(keys, clock):
    store, cfg, reg = mk(keys, clock)
    reg._m_conn.set(0, display="off1")
    cfg.disabled_displays = frozenset({"off1"})
    reg.prune_unknown_displays()
    assert not any("off1" in k for k in reg._m_conn._children)


def test_bad_display_missing_entry_is_skipped(tmp_path, clock):
    import json
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"version": 1, "displays": {"d1": {"screen": True}},
                                "display_missing": {"d1": "soon", "d2": 5.0}}))
    store = Store(clock=clock, path=str(path))
    assert store.display_missing == {"d2": 5.0}
    assert store.display_state("d1") == {"screen": True}


def test_console_rotate_only_reaches_a_client_that_offers_it(keys, clock):
    """#543: ``C {"rotate"}`` goes to a client with the capability; its hello says how it lies now."""
    store, cfg, reg = mk(keys, clock)
    ctl: list = []
    v, _ = viewer(ctl=ctl)
    assert reg.command_console_rotate("d1", 1) == "not_connected"
    reg.add(v)
    assert reg.command_console_rotate("d1", 1) == "not_supported" and reg.console_rotation_of("d1") is None
    assert not [c for c in ctl if "rotate" in c]
    v.caps = ("rotate",)
    assert reg.console_rotation_of("d1") == 0
    v.client_hello = {"rotate": 3}
    assert reg.console_rotation_of("d1") == 3
    assert reg.command_console_rotate("d1", 1) == "requested" and ctl[-1] == {"rotate": 1}
