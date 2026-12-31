"""What the web handlers share (one object per server, ``request.app[CTX]``)."""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from aiohttp import web

from ttywall.web.auth import AuthService


@dataclass
class WebContext:
    settings: Any  # ttywall.settings.SettingsStore
    auth: AuthService
    store: Any  # core.state.Store
    controller: Any  # control.controller.Controller (the single command surface, also used by MQTT)
    config_getter: Callable[[], Any]  # the CURRENT Config (changes on reload)
    registry: Any = None  # transport.viewers.ViewerRegistry (live displays) or None
    plugin_registry: Any = None
    started: float = field(default_factory=time.time)
    # (store version, time.monotonic(), encoded state document) shared by the event streams
    state_cache: tuple[int, float, str] | None = None
    readonly: bool = False  # TTYWALL_CONFIG_READONLY
    listeners: dict[str, Any] = field(default_factory=dict)  # name -> "host:port" (informational)
    # set when the HTTP server shuts down (app.on_shutdown, which runs BEFORE aiohttp waits for running
    # handlers): every long-lived handler (event stream, M8 display WebSocket) must end when it is set
    closing: asyncio.Event = field(default_factory=asyncio.Event)
    # M8: displays, pairing and the live display sessions (created from ``settings`` when not given)
    displays: Any = None  # transport.pairing.DisplayService
    pairing: Any = None  # transport.pairing.Pairing
    hub: Any = None  # transport.displayws.DisplayHub
    tls: Any = None  # web.tls.TlsMaterial of the https listener, or None
    tls_context: Any = None  # the ssl.SSLContext of the https listener (reloaded when a staged certificate goes live)
    client_pack: Any = None  # web.clientpack.ClientPack (the installer and client this server serves)
    # M10: ``await reapply("web")`` makes the server apply the stored configuration now (app.py sets it)
    reapply: Callable[[str], Any] | None = None
    # a passing Test of a saved source (#917): ``retry_source(id)`` ends its wait after a failure; True if it was waiting
    retry_source: Callable[[str], bool] | None = None
    mqtt_status: Callable[[], dict[str, Any]] | None = None  # connection state of the MQTT bridge, or None

    webhooks: Any = None  # core.webhooks.WebhookHub (made on first use, #151)
    schedule_engine: Any = None  # core.schedules.ScheduleEngine (the Schedules page asks it "why")
    preview: Any = None  # web.gfxpreview.PreviewService (made on first use, #243)

    # M12: backups. ``restart()`` makes the server stop (the platform starts it again) after a restore was staged
    restart: Callable[[], Any] | None = None
    restore_staged: bool = False

    @property
    def data_dir(self) -> str | None:
        return getattr(getattr(self.settings, "process", None), "data_dir", None)

    def __post_init__(self) -> None:
        from ttywall.transport.displayws import DisplayHub
        from ttywall.transport.pairing import DisplayService, Pairing

        if self.displays is None:
            self.displays = DisplayService(self.settings, clock=self.auth.clock)
        if self.pairing is None:
            self.pairing = Pairing(self.displays, clock=self.auth.clock)
        if self.client_pack is None:
            from ttywall.web.clientpack import default_pack

            self.client_pack = default_pack()
        if self.hub is None:
            self.hub = DisplayHub()


CTX = web.AppKey("web_ctx", WebContext)
JINJA = web.AppKey("jinja", object)

_C0 = {i: chr(0x2400 + i) for i in range(32) if i not in (9,)}  # Control Pictures: ESC -> U+241B
_C0[0x7F] = "\u2421"
_BIDI = {c: "\u00b7" for c in (*range(0x202A, 0x202F), *range(0x2066, 0x206A), 0x200E, 0x200F)}
_C1 = {i: "\ufffd" for i in range(0x80, 0xA0)}
_VISIBLE = {**_C0, **_BIDI, **_C1}


def visible(s: str) -> str:
    """Untrusted text made safe to show: control characters (ESC included) become visible symbols
    (ESC -> U+241B), bidi overrides become a dot. HTML escaping is done by the template engine on top."""
    return s.translate(_VISIBLE)


_SECRETISH = re.compile(r"(^|_)(password|passwd|pass|passphrase|token|secret|key|credential|credentials|auth|cookie)s?$",
                        re.I)
_URL_AUTHORITY = re.compile(r"://([^/@\s]*)@")  # user info of a URL; linear: each match ends at the next "/"


def _mask_url_creds(s: str) -> str:
    """``scheme://user:password@host`` -> ``scheme://(hidden)@host``; user info without a colon stays."""
    return _URL_AUTHORITY.sub(lambda m: "://(hidden)@" if ":" in m.group(1) else m.group(0), s)


def redact(doc: Any, hidden: frozenset[str] = frozenset()) -> Any:
    """A copy of a configuration document that is safe to show: values of secret-looking keys and of the
    plugin's declared secrets are hidden, ``*_file`` / ``*_env`` are reduced to where the value comes from,
    credentials inside URLs are masked."""
    if isinstance(doc, Mapping):
        out: dict[str, Any] = {}
        for k, v in doc.items():
            ks = str(k)
            if ks.endswith("_file") or ks.endswith("_env"):
                out[ks] = "(from file)" if ks.endswith("_file") else "(from environment)"
            elif ks in hidden or _SECRETISH.search(ks):
                out[ks] = "(hidden)"
            else:
                out[ks] = redact(v, hidden)
        return out
    if isinstance(doc, (list, tuple)):
        return [redact(v, hidden) for v in doc]
    if isinstance(doc, str):
        return _mask_url_creds(doc)
    return doc


def redact_urls(doc: Any) -> Any:
    """A copy with credentials inside URL strings masked (everything else untouched): for option values shown in forms."""
    if isinstance(doc, Mapping):
        return {k: redact_urls(v) for k, v in doc.items()}
    if isinstance(doc, (list, tuple)):
        return [redact_urls(v) for v in doc]
    if isinstance(doc, str):
        return _mask_url_creds(doc)
    return doc
