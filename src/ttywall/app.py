"""Process entry point: ``ttywall --config /config/ttywall.yaml``.

Wires config, store, scheduler, viewers, sshd, http and mqtt together.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import shutil
import signal
import sys
import time
from typing import Any, Sequence

from ttywall import __version__
from ttywall.config import Config, ConfigError, load_config_or_exit, plugins_with_builtin
from ttywall.control.controller import StoreController
from ttywall.control.metrics import Metrics
from ttywall.core.renamestate import move_renamed
from ttywall.core.state import Store

log = logging.getLogger("ttywall")


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="ttywall", description="Text-mode status dashboard for display devices")
    p.add_argument("--config", "-c", default=None,
                   help="optional bootstrap YAML (default: $TTYWALL_CONFIG, else /config/ttywall.yaml if present)")
    p.add_argument("--data-dir", default=None, help="data directory (default: $TTYWALL_DATA_DIR, else /data)")
    p.add_argument("--check", action="store_true", help="validate the config and exit")
    p.add_argument("--log-format", default=None, choices=["text", "json"],
                   help="text (default) or json: one JSON object per line (default: $TTYWALL_LOG_FORMAT)")
    p.add_argument("--log-level", default=None, help="DEBUG|INFO|WARNING|ERROR (default: $TTYWALL_LOG_LEVEL, "
                   "the app option log_level in Home Assistant, else INFO)")
    p.add_argument("--version", action="version", version=f"ttywall {__version__}")
    return p.parse_args(argv)


async def _schedule_loop(engine: Any) -> None:
    """Time schedules (17.5): the first pass at start applies the last boundary of each property unless a later
    command exists (the restart rule); then once a second."""
    while True:
        try:
            engine.evaluate()
        except Exception:  # never let the schedules die
            log.exception("schedule evaluation failed")
        await asyncio.sleep(1.0)


async def _tick_loop(store: Store) -> None:
    while True:
        try:
            store.tick()
        except Exception:  # never let the housekeeping task die
            log.exception("store.tick failed")
        await asyncio.sleep(1.0)


RESTORE_EXIT = 75  # exit status after a restore: a restart is wanted (the platform's restart policy applies)
FILE_WATCH_INTERVAL = 3.0  # seconds between looks at the bootstrap file's mtime and size (no inotify)
WATCH_INTERVAL = 2.0  # seconds between looks at the settings revision (changes by ``ttywall config``)

# Settings that only apply at start; a reload that changes them logs a warning.
RESTART_FIELDS = ("ssh_enabled", "ssh_host", "ssh_port", "host_key_file", "http_host", "http_port",
                  "https_host", "https_port", "state_file", "plugin_dirs", "theme")


def _file_signature(path: str) -> tuple[int, int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns, st.st_size)  # follows symlinks: a ConfigMap ``..data`` swap changes all three


async def watch_file(path: str, reload_cb: Any, interval: float = FILE_WATCH_INTERVAL,
                     initial: tuple[int, int, int] | None = ...) -> None:  # type: ignore[assignment]
    """Call ``await reload_cb()`` when the file's (inode, mtime, size) changed and has stayed the same for one more
    look (debounce: an editor or a ConfigMap swap writes in several steps). ``reload_cb`` returns False for an
    invalid file: that version is not tried again until the file changes (so the error is logged once). A missing
    file is ignored (the old configuration stays)."""
    seen = _file_signature(path) if initial is ... else initial
    pending: tuple[int, int, int] | None = None
    while True:
        await asyncio.sleep(interval)
        try:
            sig = _file_signature(path)
            if sig is None or sig == seen:
                pending = None
                continue
            if sig != pending:
                pending = sig  # changed: wait until it is stable
                continue
            pending = None
            seen = sig
            await reload_cb()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("watching %s failed", path)


async def apply_config(new: Config, old: Config, *, store: Store, registry: Any, scheduler: Any,
                       ssh_ctx: Any = None, bridge: Any = None) -> tuple[list[str], list[str]]:
    """Apply a reloaded config to the running parts. Returns (applied, needs
    restart) as short human-readable labels for the log."""
    from ttywall.core.rules import RuleSet

    applied: list[str] = []
    restart = [f for f in RESTART_FIELDS if getattr(old, f) != getattr(new, f)]
    if bridge is None and new.mqtt is not None:
        restart.append("mqtt connection")  # only when the app was built without a bridge (tests)
    if new.pages != old.pages:
        applied.append("pages")
    store.pages = new.pages
    store.timezone = new.timezone or "UTC"
    store.messages.timezone = store.timezone
    from ttywall.core import timers as timer_core

    timer_core.engine().default_tz = store.timezone
    if new.problems != old.problems:
        store.policy = new.problems
        if new.problems.flashing != old.problems.flashing:
            store.set_flashing_enabled(new.problems.flashing)
        store._bump()  # the next render pass shows the new alert behaviour (no restart, no reconnect)
        applied.append("problems policy")
    if list(new.rules) != list(old.rules):
        scheduler.rules = RuleSet(new.rules)
        applied.append("rules")
    if new.displays != old.displays or new.max_viewers != old.max_viewers or new.timezone != old.timezone:
        applied.append("displays")
    if new.dashboards != old.dashboards:
        applied.append("dashboards")
    if dict(new.themes) != dict(old.themes):
        applied.append("themes")
    if new.schedules != old.schedules:
        applied.append("schedules")
    moved = registry.reconfigure(new)
    if moved:
        applied.append("viewers moved/closed: " + ", ".join(moved))
    if ssh_ctx is not None:
        ssh_ctx.reconfigure(new)
    scheduler.server_mqtt = lambda: (new.mqtt, new.secret_lookup("settings", "mqtt"))
    changes = await scheduler.reconfigure(plugins_with_builtin(new))
    from ttywall.control.mqtt import MqttBridge as _Bridge

    if _Bridge.connection_signature(new) != _Bridge.connection_signature(old):
        fresh = set(changes.get("restarted", [])) | set(changes.get("started", []))
        for sid in await scheduler.restart_server_mqtt_users(skip=fresh):
            applied.append(f"plugin {sid} restarted (the MQTT broker changed)")
    for k, ids in changes.items():
        if ids:
            applied.append(f"plugins {k}: {', '.join(ids)}")
    if bridge is not None:
        from ttywall.control.mqtt import MqttBridge

        if MqttBridge.connection_signature(new) != MqttBridge.connection_signature(old):
            applied.append("mqtt connection")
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


def _ssh_host_key(config: Config, settings: Any) -> str | None:
    """The viewer's host key: the configured file, else ``ssh_host_key`` in the data directory (made once)."""
    if config.host_key_file:
        return config.host_key_file
    dd = getattr(getattr(settings, "process", None), "data_dir", None)
    if not dd:
        return None
    path = os.path.join(dd, "ssh_host_key")
    if not os.path.exists(path):
        import asyncssh

        key = asyncssh.generate_private_key("ssh-ed25519")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(key.export_private_key())
    return path


def _restart_in_place() -> None:
    """After a web restore in the Home Assistant app: the Supervisor starts an app that exited again only when its
    watchdog is on, so the process replaces itself instead (same arguments and environment; the swap is done)."""
    argv = [sys.executable, *(getattr(sys, "orig_argv", None) or [sys.executable, "-m", "ttywall"])[1:]]
    log.warning("restore applied: starting again in place (Home Assistant app)")
    logging.shutdown()
    sys.stdout.flush()
    sys.stderr.flush()
    os.execv(sys.executable, argv)


def _apply_staged_restore(data_dir: str) -> None:
    """A restore the web interface staged is swapped in before the database is opened (16.4)."""
    from ttywall.settings import backup

    try:
        done = backup.apply_staged(data_dir)
    except Exception as e:  # noqa: BLE001  roll-back already happened: start with the previous state
        log.error("a staged restore could not be applied, the previous state is kept (%s)", type(e).__name__)
        shutil.rmtree(os.path.join(data_dir, backup.STAGED), ignore_errors=True)
        return
    if done:
        log.warning("restore applied: database%s replaced from the backup", " and keys" if done["keys"] else "")


def open_settings(config_path: str | None, data_dir: str | None = None):
    """Process settings -> open store -> import bootstrap file -> snapshot.
    Returns (settings store, Config). Raises ConfigError / SchemaTooNew / MasterKeyError."""
    from ttywall.settings import SettingsStore
    from ttywall.settings.process import process_settings, read_bootstrap

    data = read_bootstrap(config_path)
    proc = process_settings(data, config_path, data_dir_flag=data_dir)
    if proc.data_dir:
        _apply_staged_restore(proc.data_dir)
    st = SettingsStore.open(proc)
    try:
        from ttywall import hamode

        ha = hamode.load()
        if ha.enabled:  # Home Assistant app: MQTT from the Supervisor unless set by hand; used in memory only
            st.mqtt_auto = hamode.fetch_mqtt(ha)
            if st.mqtt_auto:
                log.info("MQTT broker from the Supervisor: %s:%s", st.mqtt_auto["host"], st.mqtt_auto["port"])
        if proc.data_dir:
            legacy = proc.legacy_state_file or os.path.join(proc.data_dir, "state.json")
            st.import_state_json(legacy)
        if data is not None:
            rep = st.import_bootstrap(data)
            if rep.changed:
                log.info("bootstrap file applied: %s", "; ".join(
                    rep.added + rep.updated + rep.overridden + rep.removed))
        return st, st.snapshot()
    except BaseException:
        st.close()
        raise


async def run(config: Config, config_path: str | None = None, settings: Any = None) -> int:
    from ttywall.control.http import start_http
    from ttywall.control.mqtt import MqttBridge
    from ttywall.core.httpclient import HttpSessions
    from ttywall.core.rules import RuleSet
    from ttywall.core.scheduler import Scheduler
    from ttywall.plugins.base import load_registry
    from ttywall.transport.sshd import (
        SshContext, close_removed_viewers, start_ssh_server, viewer_keys, viewer_modes)
    from ttywall.transport.viewers import ViewerRegistry

    store = Store(runtime=settings, policy=config.problems) if settings is not None \
        else Store(path=config.state_file, policy=config.problems)
    store.pages = config.pages
    if settings is not None:
        from ttywall.render import qrwidget

        qrwidget.set_secret_lookup(settings.page_secret)  # write-only Wi-Fi passwords of qr boxes (#228)
    store.timezone = config.timezone or "UTC"
    store.messages.timezone = store.timezone
    metrics = Metrics()
    registry = ViewerRegistry(store, config, metrics)
    from ttywall.core import timers as timer_core
    from ttywall.plugins import timer as timer_plugin

    timer_engine = timer_core.TimerEngine(store.clock, state=store.timers_state, save=store.save_timers,
                                          default_tz=store.timezone)
    timer_core.install(timer_engine)
    timer_plugin.set_store(store)
    from ttywall.core import boards as board_core

    board_engine = board_core.BoardEngine(store.clock, state=store.boards_state, save=store.save_boards)
    board_core.install(board_engine)
    controller = StoreController(store, registry)
    controller.timers = timer_engine
    controller.boards = board_engine
    board_engine.add_listener(registry.on_timer_event)  # the horn of a scoreboard with horn: true (#813)
    timer_engine.add_listener(registry.on_timer_event)  # a finished timer with bell: true rings (#256)
    from ttywall.plugins import homeassistant as ha_plugin

    ha_plugin.TIMER_BELL_HOOK = registry.on_timer_event  # a Home Assistant timer that ran out, with timer_bell (#442)
    registry.controller = controller  # keyboard commands (17.8) go through the same controller
    if settings is not None:
        registry.audit = lambda actor, action, target: settings.audit(actor, action, target)
        controller.audit = registry.audit   # message posts from MQTT are audited too
    plugin_registry = load_registry(config.plugin_dirs)
    from ttywall.plugins import _aircraftdb
    _aircraftdb.set_cache_root(os.path.join(config.data_dir, "cache") if config.data_dir else None)  # not in backups
    from ttywall import hamode
    from ttywall.render.gfx import userfonts
    # the user's font files for the word wall (#984): fixed folders only; read in a thread, not here
    font_dirs = [os.path.join(config.data_dir, "fonts")] if config.data_dir else []
    userfonts.configure([*font_dirs, hamode.HA_FONT_DIR] if hamode.load().enabled else font_dirs,
                        work=os.path.join(config.data_dir, "cache") if config.data_dir else None)
    if settings is not None:
        settings.use_plugin_registry(plugin_registry)
    http_sessions = HttpSessions(metrics)
    scheduler = Scheduler(store, plugin_registry, RuleSet(config.rules), metrics, http_factory=http_sessions,
                          secret_factory=config.secret_lookup_factory)
    from ttywall.core.cameras import CameraHub

    from ttywall.core import pictures as stills

    store.pictures = stills.PictureStore(settings.db) if settings is not None else None   # uploaded pictures (#283)
    cameras = CameraHub(stills.provider(store.pictures, scheduler.frame_source), metrics,
                        on_frame=registry.poke)   # camera pictures, on demand (#150)
    registry.cameras = cameras
    from ttywall.core.photos import PhotoHub

    # photos of a source, on demand (#905); which were shown stays in the runtime state
    photos = PhotoHub(scheduler.photo_source, on_frame=registry.poke, state=store)
    registry.photos = store.photos = photos   # the text version asks it too (never causes a fetch)
    from ttywall.plugins._ffmpeg import find_ffmpeg

    log.info("ffmpeg for RTSP cameras: %s", "found" if find_ffmpeg() else "not installed (snapshot cameras still work)")
    store.cameras = cameras  # the text version of a camera page asks it what it has (never causes a fetch)
    ssh_ctx = SshContext(config, registry, store, keys=(lambda: viewer_keys(settings.db)) if settings else None,
                         modes=(lambda: viewer_modes(settings.db)) if settings else None) \
        if config.ssh_enabled else None
    bridge = MqttBridge(config, store, registry, controller, metrics=metrics)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    current = {"config": config}
    moved = {"rev": config.revision}  # runtime state follows the renames up to this revision (#230)
    failed_rev: dict[str, Any] = {"rev": None}  # last revision whose snapshot was invalid (log once)
    reloading: dict[str, asyncio.Task | None] = {"task": None}
    apply_lock = asyncio.Lock()
    reload_lock = asyncio.Lock()

    async def reapply(origin: str) -> None:
        """Build a snapshot from the store and hand it to the apply path."""
        async with apply_lock:
            rev = (settings.revision, settings.displays_revision)
            try:
                with settings.db.read():  # one view: a rename and the configuration that has it belong together
                    new = settings.snapshot()
                    renames = settings.renames_since(moved["rev"])
            except ConfigError as e:
                if failed_rev["rev"] != rev:
                    log.error("%s: stored configuration is invalid, keeping the old one: %s", origin, e)
                failed_rev["rev"] = rev
                return
            try:
                # acks, history, timers ... move first: applying drops what belongs to a source that is gone (#230)
                move_renamed(renames, store=store, webhooks=web_ctx.webhooks if web_ctx is not None else None)
                moved["rev"] = new.revision  # once only, also when applying fails: a repeated swap would undo itself
                applied, restart = await apply_config(new, current["config"], store=store, registry=registry,
                                                      scheduler=scheduler, ssh_ctx=ssh_ctx, bridge=bridge)
            except Exception:
                log.exception("%s: applying the new configuration failed", origin)
                return
            current["config"] = new
            log.info("%s: applied: %s", origin, "; ".join(applied) or "nothing changed")
            if restart:
                log.warning("%s: changed but needs a restart: %s", origin, ", ".join(restart))

    async def do_reload(origin: str = "SIGHUP") -> bool:
        from ttywall.settings.process import process_settings, read_bootstrap

        assert config_path and settings is not None
        try:
            data = read_bootstrap(config_path)
            settings.import_bootstrap(data or {})
        except ConfigError as e:
            log.error("%s: new configuration is invalid, keeping the old one: %s", origin, e)
            return False
        # process settings from the file's server: block (changes need a restart)
        proc = process_settings(data, config_path, data_dir_flag=settings.process.data_dir)
        settings.process.server = proc.server
        settings.process.plugin_dirs = proc.plugin_dirs
        await reapply(origin)
        return True

    async def file_changed() -> bool:
        async with reload_lock:
            log.info("the configuration file %s changed: reloading", config_path)
            return await do_reload("file change")

    async def watch_revision() -> None:
        """Another process (``ttywall config``) changed the database: apply it."""
        while True:
            await asyncio.sleep(WATCH_INTERVAL)
            try:
                rev = (settings.revision, settings.displays_revision)
                cur = current["config"]
                if rev != (cur.revision, cur.displays_revision) and rev != failed_rev["rev"]:
                    await reapply("settings change")
            except Exception:  # noqa: BLE001
                log.exception("settings watcher failed")

    async def watch_viewer_keys() -> None:
        """A viewer key deleted by another process (``ttywall config viewer-key delete``) ends its attached SSH
        session, like the API delete does."""
        while True:
            await asyncio.sleep(WATCH_INTERVAL)
            try:
                close_removed_viewers(registry, settings.db)
            except Exception:  # noqa: BLE001
                log.exception("viewer key watcher failed")

    def reload() -> None:
        if not config_path or settings is None:
            return
        t = reloading["task"]
        if t is not None and not t.done():
            log.warning("SIGHUP: a reload is already running")
            return
        async def locked() -> None:
            async with reload_lock:
                await do_reload()

        reloading["task"] = asyncio.create_task(locked(), name="reload")

    loop.add_signal_handler(signal.SIGHUP, reload)

    web_ctx = None
    run_state: dict[str, Any] = {}
    if settings is not None:
        from ttywall.web.auth import AuthService
        from ttywall.web.context import WebContext
        from ttywall.web.tls import ensure_certificate

        proc = settings.process
        from ttywall import hamode

        auth = AuthService(settings, trusted_proxies=proc.trusted_proxies, allowed_hosts=proc.allowed_hosts,
                           ha=hamode.load())
        auth.bootstrap(admin_password=proc.admin_password, admin_password_file=proc.admin_password_file)
        auth.proxy_signin_getter = lambda: ((current["config"].raw.get("general") or {}).get("proxy_signin"))
        auth.oidc.conf_getter = lambda: ((current["config"].raw.get("general") or {}).get("oidc"))
        auth.timeouts_getter = lambda: (current["config"].session_idle_timeout,
                                        current["config"].session_absolute_timeout)
        tls = None
        if config.https_port:
            try:
                tls = ensure_certificate(proc.data_dir, proc.tls_cert_file, proc.tls_key_file)
            except (OSError, ValueError) as e:
                log.error("no TLS certificate (%s): the https listener stays off", e)
            if tls is None:
                log.warning("no data directory and no TLS_CERT_FILE: the https listener is off, displays can only "
                            "connect through a TLS-terminating proxy")
        web_ctx = WebContext(settings=settings, auth=auth, store=store, controller=controller,
                             config_getter=lambda: current["config"], registry=registry,
                             plugin_registry=plugin_registry, readonly=proc.readonly, tls=tls)
        web_ctx.reapply = reapply
        web_ctx.retry_source = scheduler.retry_now
        from ttywall.web.api_webhooks import make_hub

        web_ctx.webhooks = make_hub(web_ctx, metrics)  # now, not on the first delivery: pending `for:` returns resume (#525)
        if tls is not None:  # a planned certificate change survives a restart: announce its pin again (3.7)
            from ttywall.web.tls import resume_staged

            nxt = resume_staged(proc.data_dir, tls)
            if nxt is not None:
                web_ctx.hub.announce_pin(nxt.pin)
                log.info("a staged TLS certificate (%s...) is announced to the displays", nxt.pin[:23])
        restoring = {"on": False}

        def restart_for_restore() -> None:
            restoring["on"] = True
            log.warning("a restore is staged: stopping so that it can be applied (the platform restarts ttywall)")
            stop.set()

        web_ctx.restart = restart_for_restore
        run_state["restoring"] = restoring
        if bridge is not None:
            web_ctx.mqtt_status = lambda: {"configured": current["config"].mqtt is not None, "connected": bridge.connected,
                                           "host": (current["config"].mqtt or {}).get("host"),
                                           "last_error": bridge.last_error}
        from ttywall.plugins import displays as displays_plugin

        displays_plugin.set_provider(lambda: [
            {"id": r.id, "name": r.name, "enabled": r.enabled, "last_seen": r.last_seen, "status": r.status}
            for r in web_ctx.displays.list()])
        loop_ref = asyncio.get_running_loop()
        # a display paired, revoked or deleted changes the configuration snapshot (it lists the displays)
        web_ctx.displays.on_change(lambda _id: loop_ref.call_soon_threadsafe(
            lambda: asyncio.ensure_future(reapply("displays changed"))))

    from ttywall.core.schedules import ScheduleEngine

    engine = ScheduleEngine(store, controller, lambda: current["config"])
    if web_ctx is not None:
        web_ctx.schedule_engine = engine
    try:
        engine.evaluate()  # before any display attaches: a restart inside a window restores the scheduled state
    except Exception:
        log.exception("schedule evaluation at start failed")
    tasks: list[asyncio.Task] = [
        asyncio.create_task(_tick_loop(store), name="tick"),
        asyncio.create_task(_schedule_loop(engine), name="schedules"),
        asyncio.create_task(registry.run(), name="viewers"),
    ]
    if settings is not None:
        tasks.append(asyncio.create_task(watch_revision(), name="settings-watch"))
        if ssh_ctx is not None:
            tasks.append(asyncio.create_task(watch_viewer_keys(), name="viewer-key-watch"))
        if config_path:
            tasks.append(asyncio.create_task(watch_file(config_path, file_changed), name="config-file-watch"))
        if settings.process.data_dir:
            from ttywall.settings import backup as backup_mod

            def tz_name() -> str | None:  # the zone the displays use (general.timezone, else the fallback)
                return current["config"].timezone

            tasks.append(asyncio.create_task(
                backup_mod.scheduler_loop(settings.db, settings.process.data_dir, tz_name, settings.box),
                name="backups"))
    scheduler.server_mqtt = lambda: (current["config"].mqtt, current["config"].secret_lookup("settings", "mqtt"))

    def server_tls() -> tuple[str, str] | None:     # for a source that serves TLS itself (syslog)
        from ttywall.web.tls import ensure_certificate

        if settings is None:
            return None
        proc = settings.process
        try:
            material = ensure_certificate(proc.data_dir, proc.tls_cert_file, proc.tls_key_file)
        except (OSError, ValueError):
            return None
        return (material.cert_file, material.key_file) if material else None

    scheduler.server_tls = server_tls
    from ttywall.plugins import self_health as self_plugin

    started_at = time.time()
    self_plugin.set_provider(lambda: {
        "sources": scheduler.collector_rows(), "viewers": len(registry.viewers()), "started": started_at,
        "version": __version__,
        "mqtt": {"configured": current["config"].mqtt is not None, "connected": bool(bridge.connected) if bridge else False,
                 "last_error": bridge.last_error if bridge else None}})
    scheduler.start(plugins_with_builtin(config))
    ssh = None
    if ssh_ctx is not None:
        ssh = await start_ssh_server(config, registry, store, ssh_ctx,
                                     host_key_file=_ssh_host_key(config, settings))
    http = await start_http(config, store, registry, metrics, ready=lambda: None, alive=registry.render_stalled,
                            web_ctx=web_ctx, tls=web_ctx.tls if web_ctx else None)
    mdns_responder = None
    if config.mdns and web_ctx is not None and web_ctx.tls is not None and config.https_port:
        from ttywall import mdns

        mdns_responder = await mdns.start(config.https_port, config.mdns.get("name"), config.mdns.get("interface"))
    if bridge is not None:
        tasks.append(asyncio.create_task(bridge.run(), name="mqtt"))
    for t in tasks:
        _supervise(t, stop)
    log.info("ttywall %s running (http %s:%s, https %s, ssh viewer %s)", __version__, config.http_host,
             config.http_port, f"{config.https_host}:{config.https_port}" if web_ctx and web_ctx.tls else "off",
             f"{config.ssh_host}:{config.ssh_port}" if ssh else "off")
    try:
        await stop.wait()
    finally:
        log.info("shutting down")
        if mdns_responder is not None:
            from ttywall import mdns

            mdns.stop(mdns_responder)
        if reloading["task"] is not None:
            tasks.append(reloading["task"])
        for t in tasks:
            t.cancel()
        # the mqtt task publishes 'offline' before it disconnects
        await asyncio.gather(*tasks, return_exceptions=True)
        await cameras.close()
        await photos.close()
        await scheduler.stop()
        await http_sessions.close()
        if ssh is not None:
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
        if settings is not None:
            settings.close()
            dd = settings.process.data_dir
            if dd and web_ctx is not None and web_ctx.restore_staged:
                _apply_staged_restore(dd)  # after the last write to the database
    return RESTORE_EXIT if run_state.get("restoring", {}).get("on") else 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "relay":
        from ttywall.relay import main as relay_main

        return relay_main(argv[1:])
    if argv and argv[0] in ("config", "backup", "users", "secrets", "tokens"):
        # Import the command first: after the switch to the data directory's owner the source tree may no
        # longer be readable (a checkout under /root), and imports would fail half-way.
        if argv[0] == "config":
            from ttywall.settings.cli import main as cli_main

            cli_argv = argv[1:]
        elif argv[0] == "backup":
            from ttywall.backup_cli import main as cli_main

            cli_argv = argv[1:]
        else:
            from ttywall.admin_cli import main as cli_main

            cli_argv = argv
        from ttywall.entrypoint import cli_as_data_owner

        cli_as_data_owner(argv[1:])  # as root: act as the data directory's owner (docs/architecture.md 3.8)
        return cli_main(cli_argv)
    args = parse_args(argv)
    from ttywall import hamode

    level = args.log_level or os.environ.get("TTYWALL_LOG_LEVEL") or hamode.load().log_level or "INFO"
    from ttywall import logfmt

    logfmt.setup(level.upper(), args.log_format or os.environ.get("TTYWALL_LOG_FORMAT") or hamode.load().log_format)
    from ttywall import logtail

    logtail.install()
    from ttywall.settings import MasterKeyError, StoreUnusable
    from ttywall.settings.process import resolve_config_path

    config_path = resolve_config_path(args.config)
    if args.check:
        if config_path:
            load_config_or_exit(config_path)
        print("configuration OK")
        return 0
    try:
        settings, config = open_settings(config_path, args.data_dir)
    except (ConfigError, StoreUnusable, MasterKeyError) as e:
        print(f"ttywall: {e}", file=sys.stderr)
        return 2
    try:
        rc = asyncio.run(run(config, config_path, settings)) or 0
        if rc == RESTORE_EXIT and hamode.load().enabled:
            _restart_in_place()
        return rc
    except KeyboardInterrupt:
        pass
    except ConfigError as e:  # e.g. an unreadable TTYWALL_ADMIN_PASSWORD_FILE
        print(f"ttywall: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
