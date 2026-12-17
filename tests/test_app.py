import pytest

from ttywall import app


def test_check_ok(tmp_path, capsys):
    p = tmp_path / "c.yaml"
    p.write_text("{}\n")
    assert app.main(["--config", str(p), "--check"]) == 0
    assert "OK" in capsys.readouterr().out


def test_check_bad(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("bogus: 1\n")
    with pytest.raises(SystemExit) as ei:
        app.main(["--config", str(p), "--check"])
    assert ei.value.code == 2


# ---- SIGHUP reload ---------------------------------------------------------------

import asyncio  # noqa: E402

from ttywall.config import build_config  # noqa: E402
from ttywall.core.rules import RuleSet  # noqa: E402
from ttywall.core.scheduler import Scheduler  # noqa: E402
from ttywall.core.severity import Severity  # noqa: E402
from ttywall.core.state import Item, Snapshot, Store  # noqa: E402
from ttywall.plugins.base import Plugin, PluginRegistry  # noqa: E402
from ttywall.render.term import XTERM  # noqa: E402
from ttywall.transport.viewers import Viewer, ViewerRegistry  # noqa: E402

KEY1 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample1"
KEY2 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample2"


class _Crit(Plugin):
    name = "crit"

    async def run(self, ctx):
        ctx.publish(Snapshot(items=[Item("k", "disk", Severity.CRIT)]))
        await asyncio.Event().wait()


def _cfg(pages, plugins, problems=None, rules=(), displays=None):
    raw = {
        "displays": displays or {"d1": {"pages": list(pages)}},
        "pages": {p: {"grid": {"cols": 1, "rows": 1}, "boxes": []} for p in pages},
        "plugins": [{"id": i, "type": "crit"} for i in plugins],
        "rules": list(rules),
    }
    if problems:
        raw["problems"] = problems
    return build_config(raw)


class _Bridge:
    def __init__(self):
        self.configs = []

    def restart_needed(self, new):
        return False

    async def reconfigure(self, config):
        self.configs.append(config)


async def test_reload_applies_pages_policy_rules_plugins_and_bridge():
    old = _cfg(["main", "net"], ["a", "b"])
    store = Store()
    store.pages = old.pages
    reg = ViewerRegistry(store, old)
    preg = PluginRegistry()
    preg.register(_Crit)
    sched = Scheduler(store, preg, RuleSet(old.rules))
    sched.start(old.plugins)
    for _ in range(20):
        await asyncio.sleep(0)
    out = []
    v = Viewer("d1", 80, 24, XTERM, "net", out.append)
    assert reg.add(v)
    bridge = _Bridge()
    new = _cfg(["main", "storage"], ["a"], problems={"ack_ttl": "1h"},
               rules=[{"match": {"source": "a"}, "cap": "warn"}])
    applied, restart = await app.apply_config(new, old, store=store, registry=reg, scheduler=sched, bridge=bridge)
    text = "; ".join(applied)
    assert "pages" in text and "problems policy" in text and "rules" in text and "plugins removed: b" in text
    assert restart == []
    assert store.pages is new.pages and store.policy.ack_ttl == 3600
    assert reg.config is new and reg.pages_for("d1") == ["main", "storage"]
    assert v.page == "main"  # its page vanished: clamped to the first page
    assert "b" not in store.source_ids()
    assert bridge.configs == [new]
    assert isinstance(sched.rules, RuleSet) and sched.rules
    await sched.stop()


async def test_reload_reports_restart_only_settings():
    old = _cfg(["main"], [])
    new = build_config({**dict(old.raw), "server": {"ssh": {"listen": "0.0.0.0:2200"}}})
    store = Store()
    reg = ViewerRegistry(store, old)
    sched = Scheduler(store, PluginRegistry(), RuleSet([]))
    applied, restart = await app.apply_config(new, old, store=store, registry=reg, scheduler=sched)
    assert restart == ["ssh_enabled", "ssh_port"]
    await sched.stop()


async def test_reload_closes_viewer_of_removed_display_and_inits_metrics():
    old = _cfg(["main"], [], displays={"d1": {}, "d2": {}})
    store = Store()
    reg = ViewerRegistry(store, old)
    g = reg.metrics.gauge("ttywall_display_connected", labelnames=["display"])
    assert g.value(display="d1") == 0 and 'display="d2"' in reg.metrics.exposition()
    closed = []
    v = Viewer("d2", 80, 24, XTERM, "", lambda b: None, close=lambda: closed.append(1))
    reg.add(v)
    new = _cfg(["main"], [], displays={"d1": {}})
    sched = Scheduler(store, PluginRegistry(), RuleSet([]))
    applied, _ = await app.apply_config(new, old, store=store, registry=reg, scheduler=sched)
    assert reg.get("d2") is None and closed == [1]
    assert 'display="d2"' not in reg.metrics.exposition().split("ttywall_display_connected")[-1].split("# HELP")[0]
    await sched.stop()


async def test_core_task_death_stops_the_process():
    stop = asyncio.Event()

    async def boom():
        raise RuntimeError("x")

    t = asyncio.create_task(boom(), name="viewers")
    app._supervise(t, stop)
    await asyncio.wait_for(stop.wait(), 1)


async def test_watch_file_reloads_once_after_a_stable_change_and_not_an_invalid_one_twice(tmp_path):
    from ttywall.app import watch_file

    f = tmp_path / "ttywall.yaml"
    f.write_text("a: 1\n")
    calls = []

    async def cb():
        calls.append(f.read_text())
        return False  # pretend invalid: must not be retried until the file changes again

    t = asyncio.create_task(watch_file(str(f), cb, interval=0.02))
    await asyncio.sleep(0.15)
    assert calls == []  # unchanged since the start
    f.write_text("a: 22\n")
    await asyncio.sleep(0.3)
    assert calls == ["a: 22\n"]  # one reload, no retry of the same version
    f.write_text("a: 333\n")
    await asyncio.sleep(0.3)
    assert calls == ["a: 22\n", "a: 333\n"]
    f.unlink()  # a missing file keeps the old configuration
    await asyncio.sleep(0.15)
    assert len(calls) == 2
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)


async def test_watch_file_debounces_a_file_that_is_still_changing(tmp_path):
    from ttywall.app import watch_file

    f = tmp_path / "c.yaml"
    f.write_text("x\n")
    calls = []

    async def cb():
        calls.append(1)
        return True

    t = asyncio.create_task(watch_file(str(f), cb, interval=0.05))
    for i in range(6):  # a change at every look: never stable
        f.write_text("x" * (i + 5))
        await asyncio.sleep(0.04)
    assert calls == []
    await asyncio.sleep(0.3)
    assert calls == [1]
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)


async def test_watch_file_follows_a_configmap_data_symlink_swap(tmp_path):
    """Kubernetes mounts a ConfigMap as ttywall.yaml -> ..data/ttywall.yaml, ..data -> ..<timestamp>; an update
    writes a new timestamped directory and swaps ..data atomically."""
    import os

    from ttywall.app import watch_file

    mnt = tmp_path / "config"
    mnt.mkdir()
    v1 = mnt / "..2026_01_01_v1"
    v1.mkdir()
    (v1 / "ttywall.yaml").write_text("a: 1\n")
    os.symlink(v1.name, mnt / "..data")
    os.symlink("..data/ttywall.yaml", mnt / "ttywall.yaml")
    st = os.stat(v1 / "ttywall.yaml")
    calls = []

    async def cb():
        calls.append((mnt / "ttywall.yaml").read_text())
        return True

    t = asyncio.create_task(watch_file(str(mnt / "ttywall.yaml"), cb, interval=0.02))
    await asyncio.sleep(0.1)
    v2 = mnt / "..2026_01_01_v2"
    v2.mkdir()
    (v2 / "ttywall.yaml").write_text("a: 2\n")  # same size; force the same mtime: only the inode differs
    os.utime(v2 / "ttywall.yaml", ns=(st.st_atime_ns, st.st_mtime_ns))
    os.symlink(v2.name, mnt / "..data_tmp")
    os.replace(mnt / "..data_tmp", mnt / "..data")
    await asyncio.sleep(0.3)
    assert calls == ["a: 2\n"]
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
