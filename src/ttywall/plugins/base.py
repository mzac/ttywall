"""Plugin base class, runtime Context, Widget protocol and plugin registry."""

from __future__ import annotations

import asyncio
import importlib
import importlib.metadata
import importlib.util
import inspect
import logging
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Mapping, Protocol, runtime_checkable

from ttywall.config import get_secret, get_value
from ttywall.core.state import Snapshot, SourceState, SourceView
from ttywall.render.cells import Canvas
from ttywall.render.term import TermProfile

ENTRY_POINT_GROUP = "ttywall.plugins"

# type name -> "module:Class". Modules that do not exist (yet) are skipped.
BUILTIN_PLUGINS: dict[str, str] = {
    "clock": "ttywall.plugins.clock:ClockPlugin",
    "selftest": "ttywall.plugins.selftest:SelfTestPlugin",
    "kubernetes": "ttywall.plugins.kubernetes:KubernetesPlugin",
    "talos": "ttywall.plugins.talos:TalosPlugin",
    "icinga": "ttywall.plugins.icinga:IcingaPlugin",
    "librenms": "ttywall.plugins.librenms:LibreNMSPlugin",
    "unifi": "ttywall.plugins.unifi:UnifiPlugin",
    "tailscale": "ttywall.plugins.tailscale:TailscalePlugin",
    "homeassistant": "ttywall.plugins.homeassistant:HomeAssistantPlugin",
}

log = logging.getLogger(__name__)


class AuthError(Exception):
    """Raise from a plugin when credentials are rejected. The source becomes
    ``auth_failed`` and is NOT retried quickly (avoids account lock-outs).
    The message must not contain secrets."""


@runtime_checkable
class Widget(Protocol):
    """A named renderable. Must render sensibly from 40x8 cells upward."""

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None: ...


WidgetFactory = Callable[[Mapping[str, Any]], Widget]
"""Plugin.widgets values: ``factory(options) -> Widget``; a Widget class whose
``__init__`` accepts the options mapping qualifies. ``options`` is the box's
``options:`` mapping from the page config (empty when absent)."""


class Context:
    """What the scheduler hands to ``Plugin.run``."""

    def __init__(
        self,
        id: str,
        config: Mapping[str, Any],
        *,
        publish: Callable[[Snapshot], None],
        set_status: Callable[..., None],
        interval: float = 30.0,
        logger: logging.Logger | None = None,
        http_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.id = id
        self.config = config
        self.interval = interval
        self.logger = logger or logging.getLogger(f"ttywall.plugin.{id}")
        self._publish = publish
        self._set_status = set_status
        self._http_factory = http_factory

    def secret(self, name: str, *, required: bool = False) -> str | None:
        """Resolve ``<name>_file`` / ``<name>_env`` lazily (see config.get_secret)."""
        return get_secret(self.config, name, required=required)

    def value(self, name: str, default: str | None = None) -> str | None:
        """Non-secret option that may also come from ``_file``/``_env``."""
        return get_value(self.config, name, default)

    def http(self, **options: Any) -> Any:
        """The source's shared ``aiohttp.ClientSession`` (see core/httpclient.py):
        options ``verify``, ``ca_file``, ``fingerprint``, ``timeout`` (call
        arguments first, then the config entry). Do not close it."""
        if self._http_factory is None:
            raise RuntimeError("http session factory is not wired yet")
        return self._http_factory(self, **options)

    def publish(self, snapshot: Snapshot) -> None:
        """Replace (or with ``partial=True`` merge into) this instance's items."""
        self._publish(snapshot)

    def set_status(self, state: SourceState, error: str | None = None) -> None:
        """Report source health. Normally the scheduler does this."""
        self._set_status(state, error)


class Plugin:
    """Base class for source plugins. One instance per configured entry."""

    name: str = ""  # type name used in the config
    config_schema: Mapping[str, Any] = {"type": "object"}  # extra keys of the entry
    secrets: Mapping[str, str] = {}  # secret name -> description (names only)
    default_interval: float = 30.0
    widgets: Mapping[str, WidgetFactory] = {}

    async def run(self, ctx: Context) -> None:
        """Long-running. Default: publish everything ``collect`` yields."""
        async for snapshot in self.collect(ctx):
            ctx.publish(snapshot)

    async def collect(self, ctx: Context) -> AsyncIterator[Snapshot]:
        """Default poll loop: ``poll`` every ``ctx.interval`` seconds."""
        while True:
            yield await self.poll(ctx)
            await asyncio.sleep(ctx.interval)

    async def poll(self, ctx: Context) -> Snapshot:
        raise NotImplementedError(f"plugin {self.name!r} implements neither run, collect nor poll")


# ---- registry ----------------------------------------------------------------------


class PluginRegistry:
    """Maps plugin type names to Plugin subclasses."""

    def __init__(self) -> None:
        self._classes: dict[str, type[Plugin]] = {}

    def register(self, cls: type[Plugin], name: str | None = None) -> None:
        n = name or cls.name
        if not n:
            raise ValueError(f"{cls!r} has no name")
        self._classes[n] = cls

    def get(self, type_name: str) -> type[Plugin]:
        try:
            return self._classes[type_name]
        except KeyError:
            raise KeyError(
                f"unknown plugin type {type_name!r} (known: {', '.join(sorted(self._classes)) or 'none'})"
            ) from None

    def names(self) -> list[str]:
        return sorted(self._classes)

    def load_builtins(self) -> None:
        for type_name, target in BUILTIN_PLUGINS.items():
            mod_name, _, attr = target.partition(":")
            try:
                mod = importlib.import_module(mod_name)
            except ModuleNotFoundError as e:
                if e.name == mod_name:
                    continue  # not written yet
                log.error("built-in plugin %s failed to import: %s", type_name, e)
                continue
            except Exception as e:  # noqa: BLE001
                log.error("built-in plugin %s failed to import: %s", type_name, e)
                continue
            cls = getattr(mod, attr, None)
            if inspect.isclass(cls) and issubclass(cls, Plugin):
                self.register(cls, type_name)

    def load_entry_points(self) -> None:
        for ep in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
            if ep.name in self._classes:
                continue  # built-ins win
            try:
                cls = ep.load()
            except Exception as e:  # noqa: BLE001
                log.error("plugin entry point %s failed to load: %s", ep.name, e)
                continue
            if inspect.isclass(cls) and issubclass(cls, Plugin):
                self.register(cls, ep.name)

    def load_dirs(self, dirs: list[str] | tuple[str, ...]) -> None:
        """Import every ``*.py`` in each directory; register the Plugin
        subclasses defined there (by their ``name``)."""
        for d in dirs:
            for f in sorted(Path(d).glob("*.py")):
                if f.name.startswith("_"):
                    continue
                spec = importlib.util.spec_from_file_location(f"ttywall_ext_{f.stem}", f)
                if spec is None or spec.loader is None:
                    continue
                try:
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                except Exception as e:  # noqa: BLE001
                    log.error("plugin file %s failed to load: %s", f, e)
                    continue
                for obj in vars(mod).values():
                    if (
                        inspect.isclass(obj)
                        and issubclass(obj, Plugin)
                        and obj is not Plugin
                        and obj.__module__ == mod.__name__
                        and obj.name
                    ):
                        self.register(obj)


def load_registry(plugin_dirs: list[str] | tuple[str, ...] = ()) -> PluginRegistry:
    """Built-ins, then entry points, then ``plugin_dirs`` (later wins on dirs)."""
    reg = PluginRegistry()
    reg.load_builtins()
    reg.load_entry_points()
    reg.load_dirs(plugin_dirs)
    return reg
