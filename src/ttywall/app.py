"""Process entry point: ``ttywall --config /config/ttywall.yaml``.

Wires config, store, scheduler, viewers, sshd, http and mqtt together.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from typing import Any, Sequence

from ttywall import __version__
from ttywall.config import Config, ConfigError, load_config, load_config_or_exit
from ttywall.control.controller import StoreController
from ttywall.control.metrics import Metrics
from ttywall.core.state import Store

log = logging.getLogger("ttywall")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="ttywall", description="Text-mode status dashboard over SSH")
    p.add_argument("--config", "-c", default="/config/ttywall.yaml", help="path to the YAML config")
    p.add_argument("--check", action="store_true", help="validate the config and exit")
    p.add_argument("--log-level", default="INFO")
    p.add_argument("--version", action="version", version=f"ttywall {__version__}")
    return p.parse_args(argv)


async def _tick_loop(store: Store) -> None:
    while True:
        try:
            store.tick()
        except Exception:  # never let the housekeeping task die
            log.exception("store.tick failed")
        await asyncio.sleep(1.0)


# Settings that only apply at start; a reload that changes them logs a warning.
RESTART_FIELDS = ("ssh_host", "ssh_port", "host_key_file", "http_host", "http_port",
                  "state_file", "plugin_dirs", "theme")


async def apply_config(new: Config, old: Config, *, store: Store, registry: Any, scheduler: Any,
                       ssh_ctx: Any = None, bridge: Any = None) -> tuple[list[str], list[str]]:
    """Apply a reloaded config to the running parts. Returns (applied, needs
    restart) as short human-readable labels for the log."""
    from ttywall.core.rules import RuleSet

    applied: list[str] = []
    restart = [f for f in RESTART_FIELDS if getattr(old, f) != getattr(new, f)]
    if (old.mqtt is None) != (new.mqtt is None) or (bridge is not None and bridge.restart_needed(new)):
        restart.append("mqtt connection")
    if new.pages != old.pages:
        applied.append("pages")
    store.pages = new.pages
    if new.problems != old.problems:
        store.policy = new.problems
        applied.append("problems policy")
    if list(new.rules) != list(old.rules):
        scheduler.rules = RuleSet(new.rules)
        applied.append("rules")
    if new.displays != old.displays or new.max_viewers != old.max_viewers or new.timezone != old.timezone:
        applied.append("displays")
    moved = registry.reconfigure(new)
    if moved:
        applied.append("viewers moved/closed: " + ", ".join(moved))
    if ssh_ctx is not None:
        ssh_ctx.reconfigure(new)
    changes = await scheduler.reconfigure(new.plugins)
    for k, ids in changes.items():
        if ids:
            applied.append(f"plugins {k}: {', '.join(ids)}")
    if bridge is not None:
        await bridge.reconfigure(new)
    return applied, restart


def _supervise(task: asyncio.Task, stop: asyncio.Event) -> None:
    """A core task must never end on its own: log it and stop the process
    (Kubernetes restarts the pod) instead of leaving a frozen dashboard."""

    def done(t: asyncio.Task) -> None:
        if t.cancelled() or stop.is_set():
            return
        exc = t.exception()
        if exc is not None:
            log.critical("core task %s died: %s", t.get_name(), type(exc).__name__,
                         exc_info=(type(exc), exc, exc.__traceback__))
        else:
            log.critical("core task %s ended unexpectedly", t.get_name())
        stop.set()

    task.add_done_callback(done)


async def run(config: Config, config_path: str | None = None) -> None:
    from ttywall.control.http import start_http
    from ttywall.control.mqtt import MqttBridge
    from ttywall.core.httpclient import HttpSessions
    from ttywall.core.rules import RuleSet
    from ttywall.core.scheduler import Scheduler
    from ttywall.plugins.base import load_registry
    from ttywall.transport.sshd import SshContext, start_ssh_server
    from ttywall.transport.viewers import ViewerRegistry

    store = Store(path=config.state_file, policy=config.problems)
    store.pages = config.pages
    metrics = Metrics()
    registry = ViewerRegistry(store, config, metrics)
    controller = StoreController(store, registry)
    plugin_registry = load_registry(config.plugin_dirs)
    http_sessions = HttpSessions(metrics)
    scheduler = Scheduler(store, plugin_registry, RuleSet(config.rules), metrics, http_factory=http_sessions)
    ssh_ctx = SshContext(config, registry, store)
    bridge = MqttBridge(config, store, registry, controller, metrics=metrics) if config.mqtt else None

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    current = {"config": config}
    reloading: dict[str, asyncio.Task | None] = {"task": None}

    async def do_reload() -> None:
        assert config_path
        try:
            new = load_config(config_path)
        except ConfigError as e:
            log.error("SIGHUP: new configuration is invalid, keeping the old one: %s", e)
            return
        try:
            applied, restart = await apply_config(new, current["config"], store=store, registry=registry,
                                                  scheduler=scheduler, ssh_ctx=ssh_ctx, bridge=bridge)
        except Exception:
            log.exception("SIGHUP: applying the new configuration failed")
            return
        current["config"] = new
        log.info("SIGHUP: applied: %s", "; ".join(applied) or "nothing changed")
        if restart:
            log.warning("SIGHUP: changed but needs a restart: %s", ", ".join(restart))

    def reload() -> None:
        if not config_path:
            return
        t = reloading["task"]
        if t is not None and not t.done():
            log.warning("SIGHUP: a reload is already running")
            return
        reloading["task"] = asyncio.create_task(do_reload(), name="reload")

    loop.add_signal_handler(signal.SIGHUP, reload)

    tasks: list[asyncio.Task] = [
        asyncio.create_task(_tick_loop(store), name="tick"),
        asyncio.create_task(registry.run(), name="viewers"),
    ]
    scheduler.start(config.plugins)
    ssh = await start_ssh_server(config, registry, store, ssh_ctx)
    http = await start_http(config, store, registry, metrics,
                            ready=lambda: None, alive=registry.render_stalled)
    if bridge is not None:
        tasks.append(asyncio.create_task(bridge.run(), name="mqtt"))
    for t in tasks:
        _supervise(t, stop)
    log.info("ttywall %s running (ssh %s:%s, http %s:%s)", __version__,
             config.ssh_host, config.ssh_port, config.http_host, config.http_port)
    try:
        await stop.wait()
    finally:
        log.info("shutting down")
        for t in tasks:
            t.cancel()
        # the mqtt task publishes 'offline' before it disconnects
        await asyncio.gather(*tasks, return_exceptions=True)
        await scheduler.stop()
        await http_sessions.close()
        ssh.close()
        try:
            await asyncio.wait_for(ssh.wait_closed(), 3)
        except Exception:
            pass
        await http.cleanup()
        try:
            store.save()
        except Exception:
            log.exception("final state save failed")


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config = load_config_or_exit(args.config)
    if args.check:
        print("configuration OK")
        return 0
    try:
        asyncio.run(run(config, args.config))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
