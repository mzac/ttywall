"""Runs one task per plugin instance with restart/back-off and stale sweeping."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Callable, Mapping, Sequence

import jsonschema

from ttywall.config import ConfigError, PluginConfig, get_secret, parse_duration
from ttywall.control.metrics import Metrics
from ttywall.core import boards
from ttywall.core.rules import RuleSet
from ttywall.core.state import Snapshot, SourceState, Store
from ttywall.plugins.base import (AuthError, Context, Plugin, PluginRegistry, describe_invalid, inherit_server_mqtt,
                                  source_health_lookup, validate_options)

log = logging.getLogger(__name__)

BACKOFF_START = 1.0
BACKOFF_MAX = 300.0
AUTH_RETRY = 900.0  # 15 min: no fast retry, avoids lock-outs
HEALTHY_AFTER = 60.0  # a run that published this long resets the back-off
SWEEP_EVERY = 5.0
BUILTIN_SOURCES = frozenset({"webhooks"})  # sources the server feeds itself (#525): never removed as "gone"
MAX_ERROR_LEN = 200

_URL_CRED = re.compile(r"(://)[^/\s:@]+(:[^/\s@]*)?@")
_HEADER = re.compile(
    r"(?i)\b(authorization|x-api-key|api[-_]?key|token|password|passwd|secret)\b(\s*[:=]\s*)(?:bearer\s+|basic\s+)?\S+"
)
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{6,}")
_QUERY = re.compile(r"(?i)([?&](?:token|key|apikey|api_key|password|passwd|pwd|secret|access_token|auth)=)[^&\s]+")


def redact(text: str, secrets: Sequence[str] = (), limit: int | None = MAX_ERROR_LEN) -> str:
    """Strip anything that looks like a credential from an error message."""
    from urllib.parse import quote, quote_plus

    for s in secrets:
        if s and len(s) >= 4:
            # also the forms a secret takes inside a URL (camera placeholders are filled percent-encoded)
            for form in {s, quote(s, safe=""), quote(s), quote_plus(s)}:
                text = text.replace(form, "***")
    text = _URL_CRED.sub(r"\1***@", text)
    text = _QUERY.sub(r"\1***", text)
    text = _HEADER.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)
    text = _BEARER.sub(r"\1 ***", text)
    return text if limit is None else text[:limit]


def _secret_values(plugin: Plugin, raw: Mapping[str, Any], lookup: Callable[..., Any] | None = None) -> list[str]:
    """Current secret values of an instance (for redaction of its error messages)."""
    out: list[str] = []
    for name in plugin.secrets:
        try:
            v = lookup(raw, name) if lookup is not None else get_secret(raw, name)
        except Exception:  # noqa: BLE001 ConfigError, NeedsReentry: nothing to redact
            continue
        if v:
            out.append(v)
    return out


class _Instance:
    def __init__(self, cfg: PluginConfig, task: asyncio.Task) -> None:
        self.cfg = cfg
        self.task = task
        self.plugin: Plugin | None = None  # set when the instance has started (camera pictures: ``frame_source``)
        self.ctx: Context | None = None
        self.secrets: list[str] = []
        self.wake: asyncio.Event | None = None  # set only while waiting after a failure (``Scheduler.retry_now``)


class FrameSource:
    """What the camera hub needs of a running instance: its plugin, its context and a redactor that knows the
    instance's current secret values."""

    def __init__(self, plugin: Plugin, ctx: Context, secrets: Callable[[], list[str]]) -> None:
        self.plugin, self.ctx, self._secrets = plugin, ctx, secrets

    def redact(self, text: str) -> str:
        return redact(text, self._secrets())


class PhotoSource:
    """What the photo hub needs of a running instance: its plugin, its context and its configuration (``token``: after
    a change of the source's options the old pictures are forgotten)."""

    def __init__(self, plugin: Plugin, ctx: Context, token: Any) -> None:
        self.plugin, self.ctx, self.token = plugin, ctx, token


class Scheduler:
    def __init__(
        self,
        store: Store,
        registry: PluginRegistry,
        rules: RuleSet,
        metrics: Metrics | None = None,
        http_factory: Callable[..., Any] | None = None,
        sleep: Callable[[float], Any] = asyncio.sleep,
        clock: Callable[[], float] = time.time,
        secret_factory: Callable[[str, str], Any] | None = None,
    ) -> None:
        # secret_factory(kind, owner) -> lookup(config, name): the settings store's resolver
        self.secret_factory = secret_factory
        # () -> (mqtt section, its secret lookup) of the broker ttywall itself uses: for a source such as
        # ``mqtt_topic`` that names no broker (set by app.py, refreshed on a configuration reload)
        self.server_mqtt: Callable[[], tuple[Any, Any]] | None = None
        self.server_tls: Callable[[], tuple[str, str] | None] | None = None  # the server's own certificate files
        self.store = store
        self.registry = registry
        self.rules = rules
        self.metrics = metrics
        self.http_factory = http_factory
        self._sleep = sleep
        self._clock = clock
        self._instances: dict[str, _Instance] = {}
        self._durations: dict[str, float] = {}  # seconds the last successful poll took, by source id (``self`` source)
        self._sweeper: asyncio.Task | None = None
        if metrics is not None:
            self._m_up = metrics.gauge("ttywall_source_up", "1 if the source is fresh", ["source"])
            self._m_ok = metrics.gauge(
                "ttywall_source_last_success_timestamp_seconds", "Last successful poll", ("source",)
            )
            self._m_err = metrics.counter(
                "ttywall_plugin_errors_total", "plugin errors", ["source", "kind"]
            )

    # ---- lifecycle ---------------------------------------------------------------

    def start(self, plugins: Sequence[PluginConfig]) -> None:
        for cfg in plugins:
            self._start_one(cfg)
        if self._sweeper is None:
            self._sweeper = asyncio.get_running_loop().create_task(self._sweep_loop(), name="sweeper")

    async def stop(self) -> None:
        tasks = [i.task for i in self._instances.values()]
        if self._sweeper is not None:
            tasks.append(self._sweeper)
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._instances.clear()
        self._sweeper = None

    async def reconfigure(self, plugins: Sequence[PluginConfig]) -> dict[str, list[str]]:
        """Apply a new plugin list. Removed or retyped instances are cancelled
        (and awaited) and their source is dropped from the store; changed ones
        restart (their source, items and acks stay). Returns what changed:
        ``{"removed": [...], "restarted": [...], "started": [...]}`` (a retyped
        id appears in both "removed" and "started")."""
        wanted = {c.id: c for c in plugins}
        removed: list[str] = []
        restarted: list[str] = []
        stopping: list[asyncio.Task] = []
        for sid in list(self._instances):
            inst = self._instances[sid]
            new = wanted.get(sid)
            if new is None or inst.cfg.type != new.type:
                removed.append(sid)
            elif inst.cfg.raw != new.raw or inst.cfg.secret_rev != new.secret_rev or inst.cfg.origin != new.origin:
                restarted.append(sid)
            else:
                continue
            inst.task.cancel()
            stopping.append(inst.task)
            del self._instances[sid]
        await asyncio.gather(*stopping, return_exceptions=True)
        for sid in removed:
            self.store.remove_source(sid)
            boards.engine().forget_source(sid)  # a board a failing source left behind (#994)
            self.rules.forget(sid)
            self._durations.pop(sid, None)
            if self.metrics is not None:
                for m in (self._m_up, self._m_ok):
                    m.remove(source=sid)
        # store-only sources (e.g. a plugin that never started) that are gone
        for sid in self.store.source_ids():
            if sid not in wanted and sid not in removed and sid not in BUILTIN_SOURCES:
                self.store.remove_source(sid)
                removed.append(sid)
        started: list[str] = []
        for sid, cfg in wanted.items():
            if sid not in self._instances:
                self._start_one(cfg)
                if sid not in restarted:
                    started.append(sid)
        return {"removed": removed, "restarted": restarted, "started": started}

    async def restart_server_mqtt_users(self, skip: Any = ()) -> list[str]:
        """Restart the instances that use the server's own MQTT broker (it changed); ``skip``: ids that were just
        (re)started anyway."""
        from ttywall.plugins.base import inherits_server_mqtt

        ids: list[str] = []
        cfgs: list[PluginConfig] = []
        stopping: list[asyncio.Task] = []
        for sid, inst in list(self._instances.items()):
            if sid in skip:
                continue
            try:
                cls = self.registry.get(inst.cfg.type)
            except Exception:  # noqa: BLE001 unknown type: nothing to restart
                continue
            if inherits_server_mqtt(cls, inst.cfg.raw):
                inst.task.cancel()
                stopping.append(inst.task)
                del self._instances[sid]
                ids.append(sid)
                cfgs.append(inst.cfg)
        await asyncio.gather(*stopping, return_exceptions=True)
        for cfg in cfgs:
            self._start_one(cfg)
        return ids

    def retry_now(self, sid: str) -> bool:
        """End the wait of ``sid`` after a failure (auth failed or back-off) so it runs again at once; False when it is
        not waiting. Only for a passing Test of the saved configuration: the slow retry protects accounts."""
        inst = self._instances.get(sid)
        if inst is None or inst.wake is None or inst.wake.is_set():
            return False
        inst.wake.set()
        return True

    async def _retry_wait(self, sid: str, seconds: float) -> bool:
        """Wait ``seconds`` before the next try; True when ``retry_now`` ended the wait."""
        inst = self._instances.get(sid)
        wake = asyncio.Event()
        if inst is not None:
            inst.wake = wake
        tasks = [asyncio.ensure_future(self._sleep(seconds)), asyncio.ensure_future(wake.wait())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if inst is not None:
                inst.wake = None
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return wake.is_set()

    def instance_ids(self) -> list[str]:
        return list(self._instances)

    def frame_source(self, sid: str) -> FrameSource | None:
        """The running instance ``sid`` when its plugin can deliver camera pictures (``Plugin.frames``), else None."""
        inst = self._instances.get(sid)
        if inst is None or inst.plugin is None or inst.ctx is None or not inst.plugin.has_frames():
            return None
        return FrameSource(inst.plugin, inst.ctx, lambda: _secret_values(inst.plugin, inst.cfg.raw, self._lookup(sid)))

    def photo_source(self, sid: str) -> PhotoSource | None:
        """The running instance ``sid`` when its plugin has photos (``Plugin.picture``), else None."""
        inst = self._instances.get(sid)
        if inst is None or inst.plugin is None or inst.ctx is None or not inst.plugin.has_photos():
            return None
        return PhotoSource(inst.plugin, inst.ctx, (inst.cfg.raw, inst.cfg.secret_rev))   # another key: another library

    def _lookup(self, sid: str) -> Callable[..., Any] | None:
        return self.secret_factory("plugins", sid) if self.secret_factory else None

    def _start_one(self, cfg: PluginConfig) -> None:
        if cfg.id in self._instances:
            return
        task = asyncio.get_running_loop().create_task(self._run_instance(cfg), name=f"plugin:{cfg.id}")
        self._instances[cfg.id] = _Instance(cfg, task)

    # ---- helpers -------------------------------------------------------------------

    def collector_rows(self) -> list[dict[str, Any]]:
        """What the ``self`` source shows: one row per configured source (state, last success, last error as the store
        holds it (already redacted), interval, duration of the last poll). No option values, no URLs."""
        rows = []
        for sid, inst in sorted(self._instances.items()):
            try:
                st = self.store.view(sid).status
            except KeyError:
                continue
            rows.append({"id": sid, "type": inst.cfg.type, "state": st.state.value, "last_ok": st.last_ok,
                         "last_error": st.last_error, "interval": st.interval, "duration": self._durations.get(sid)})
        return rows

    def _time_polls(self, sid: str, plugin: Plugin) -> None:
        """Measure ``poll`` (the default poll loop calls it); plugins with their own ``run`` just show no duration."""
        poll = plugin.poll

        async def timed(ctx: Any) -> Snapshot:
            t0 = time.monotonic()
            out = await poll(ctx)
            self._durations[sid] = time.monotonic() - t0
            return out

        plugin.poll = timed  # type: ignore[method-assign]

    def _count_error(self, sid: str, kind: str) -> None:
        if self.metrics is not None:
            self._m_err.inc(source=sid, kind=kind)

    def _set_up(self, sid: str, up: bool) -> None:
        if self.metrics is not None:
            self._m_up.set(1.0 if up else 0.0, source=sid)

    def _fail(self, sid: str, state: SourceState, msg: str, kind: str) -> None:
        self.store.set_source_status(sid, state, last_error=msg)
        self._count_error(sid, kind)
        self._set_up(sid, False)

    def promote_holds(self) -> None:
        """Re-apply rules to items whose ``for:`` hold ran out (see
        ``RuleSet.matured``) without counting it as a source update."""
        for sid, items in self.rules.matured().items():
            if sid not in self._instances:
                continue
            try:
                out = self.rules.apply(sid, Snapshot(items=tuple(items), partial=True))
            except Exception as e:  # noqa: BLE001
                log.error("rules failed for %s: %s", sid, type(e).__name__)
                continue
            self.store.publish(sid, out, refresh=False)

    async def _sweep_loop(self) -> None:
        while True:
            await self._sleep(SWEEP_EVERY)
            self.promote_holds()
            self.store.sweep_stale()
            if self.metrics is not None:
                for sid in self.store.source_ids():
                    self._set_up(sid, self.store.view(sid).status.state is SourceState.FRESH)

    # ---- per-instance task ---------------------------------------------------------

    async def _run_instance(self, cfg: PluginConfig) -> None:
        # every log line of this task (and of tasks it starts) carries the instance id in the JSON log format
        from ttywall.logfmt import current_source

        current_source.set(cfg.id)
        try:
            await self._run_instance_inner(cfg)
        finally:
            close = getattr(self.http_factory, "close", None)
            if close is not None:
                try:
                    await close(cfg.id)
                except Exception:  # noqa: BLE001
                    log.debug("closing http session of %s failed", cfg.id)

    async def _run_instance_inner(self, cfg: PluginConfig) -> None:
        sid = cfg.id
        raw = cfg.raw
        try:
            plugin = self.registry.get(cfg.type)()
            if getattr(plugin, "uses_server_tls", False) and self.server_tls is not None:
                plugin.server_tls = self.server_tls()
            interval = (
                parse_duration(raw["interval"]) if "interval" in raw else float(plugin.default_interval)
            )
            self.store.register_source(sid, interval, widgets=plugin.widgets)
            clear = [n for n in plugin.secrets if n in raw]
            if clear:
                # never use (or echo) a secret written in clear into the configuration
                raise ConfigError(f"secret option {clear[0]!r} given in clear: store it encrypted "
                                  f"or use {clear[0]}_file / {clear[0]}_env")
            validate_options(type(plugin), raw)
            lookup = self.secret_factory("plugins", sid) if self.secret_factory else None
            raw, lookup = inherit_server_mqtt(type(plugin), raw, lookup, self.server_mqtt() if self.server_mqtt else None)
        except asyncio.CancelledError:
            raise
        except jsonschema.ValidationError as e:
            # the message may quote values: report the location and rule only
            where = describe_invalid(e)
            self._fail(sid, SourceState.FAILED, f"invalid config {where}", "config")
            log.error("plugin %s: invalid config %s", sid, where)
            return
        except Exception as e:  # noqa: BLE001 unknown type, bad interval, ...
            msg = redact(f"{type(e).__name__}: {e}")
            self.store.register_source(sid, 30.0)
            self._fail(sid, SourceState.FAILED, msg, "config")
            log.error("plugin %s: cannot start: %s", sid, msg)
            return

        secrets = _secret_values(plugin, raw, lookup)
        self._time_polls(sid, plugin)
        first_publish: list[float] = []  # mutable cell: time of first publish of this run

        def publish(snap: Snapshot) -> None:
            try:
                out = self.rules.apply(sid, snap)
            except Exception as e:  # noqa: BLE001 never lose data to a rules bug
                log.error("rules failed for %s: %s", sid, type(e).__name__)
                out = snap
            self.store.publish(sid, out)
            if not first_publish:
                first_publish.append(self._clock())
            self._set_up(sid, True)
            if self.metrics is not None:
                self._m_ok.set(self._clock(), source=sid)

        def set_status(state: SourceState, error: str | None = None) -> None:
            self.store.set_source_status(sid, state, last_error=redact(error, secrets) if error else None)

        ctx = Context(
            sid,
            raw,
            publish=publish,
            set_status=set_status,
            interval=interval,
            http_factory=self.http_factory,
            secret_lookup=lookup,
            state_load=lambda: self.store.get_plugin_state(sid),
            state_save=lambda data: self.store.set_plugin_state(sid, data),
            fact_lookup=self.store.fact,
            source_lookup=source_health_lookup(self.store),
            origin=cfg.origin,
        )
        inst = self._instances.get(sid)
        if inst is not None:
            inst.plugin, inst.ctx = plugin, ctx
        backoff = BACKOFF_START
        while True:
            first_publish.clear()
            try:
                await plugin.run(ctx)
            except asyncio.CancelledError:
                raise
            except AuthError as e:
                msg = redact(str(e) or "authentication failed", secrets)
                self._fail(sid, SourceState.AUTH_FAILED, msg, "auth")
                log.error("plugin %s: auth failed: %s (retry in %ds)", sid, msg, AUTH_RETRY)
                if await self._retry_wait(sid, AUTH_RETRY):
                    backoff = BACKOFF_START
                continue
            except Exception as e:  # noqa: BLE001
                msg = f"{type(e).__name__}: {redact(str(e), secrets)}".rstrip(": ")
                self._fail(sid, SourceState.FAILED, msg, "error")
                log.warning("plugin %s failed: %s (retry in %ds)", sid, msg, backoff)  # no traceback: may hold secrets
                if first_publish and self._clock() - first_publish[0] >= HEALTHY_AFTER:
                    backoff = BACKOFF_START
                if await self._retry_wait(sid, backoff):
                    backoff = BACKOFF_START
                else:
                    backoff = min(backoff * 2, BACKOFF_MAX)
                continue
            # run() returned normally: restart after one interval
            if first_publish:
                backoff = BACKOFF_START
            await self._sleep(interval)
