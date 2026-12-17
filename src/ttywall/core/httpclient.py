"""Shared aiohttp sessions for plugins (``ctx.http(...)``), docs/architecture.md 3.4.

One session per source instance, created lazily on first use and closed when
the instance stops. TLS per source: ``ca_file`` (private CA), ``fingerprint``
(pinned SHA-256 of the server certificate, hex, colons allowed) or
``verify: false`` (logs a warning once per source and start). Concurrency is
capped per source through the connector's connection limit. Request durations
go to ``ttywall_source_request_seconds{source}``.

Options come from the ``ctx.http(...)`` call first, then from the plugin's
config entry (same names). Error messages are redacted by the scheduler
(``scheduler.redact``) before they reach the store, logs or ``/api/state``;
this module never logs URLs, headers or bodies.
"""

from __future__ import annotations

import logging
import ssl
import time
from types import SimpleNamespace
from typing import Any, Mapping

import aiohttp

from ttywall.control.metrics import Metrics

log = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 15.0
MAX_CONCURRENT = 4
REQUEST_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)


def _opt(options: Mapping[str, Any], cfg: Mapping[str, Any], name: str, default: Any = None) -> Any:
    if name in options:
        return options[name]
    return cfg.get(name, default)


def ssl_for(source_id: str, options: Mapping[str, Any], cfg: Mapping[str, Any]) -> Any:
    """The ``ssl=`` argument for aiohttp's connector (None = default verification)."""
    fingerprint = _opt(options, cfg, "fingerprint")
    ca_file = _opt(options, cfg, "ca_file")
    verify = _opt(options, cfg, "verify", True)
    client_cert, client_key = _opt(options, cfg, "client_cert"), _opt(options, cfg, "client_key")
    if fingerprint and client_cert:
        raise ValueError("a fingerprint cannot be combined with a client certificate: use ca_file instead")
    if fingerprint:
        digest = bytes.fromhex(str(fingerprint).replace(":", "").strip())
        if len(digest) != 32:
            raise ValueError("fingerprint must be a SHA-256 digest (64 hex digits)")
        return aiohttp.Fingerprint(digest)
    if client_cert and client_key:  # a client certificate needs an SSLContext of its own
        sc = ssl.create_default_context(cafile=str(ca_file) if ca_file and verify is not False else None)
        if verify is False:
            sc.check_hostname = False
            sc.verify_mode = ssl.CERT_NONE
        sc.load_cert_chain(str(client_cert), str(client_key))
        return sc
    if ca_file:
        return ssl.create_default_context(cafile=str(ca_file))
    if verify is False:
        return False
    return None


class HttpSessions:
    """Callable used as the scheduler's ``http_factory``."""

    def __init__(self, metrics: Metrics | None = None, max_concurrent: int = MAX_CONCURRENT) -> None:
        self.max_concurrent = max_concurrent
        self._sessions: dict[str, aiohttp.ClientSession] = {}
        self._warned: set[str] = set()
        self._hist = (
            metrics.histogram("ttywall_source_request_seconds", "Plugin HTTP request duration",
                              ("source",), buckets=REQUEST_BUCKETS)
            if metrics is not None else None
        )

    def __call__(self, ctx: Any, **options: Any) -> aiohttp.ClientSession:
        sid = str(getattr(ctx, "id", "?"))
        s = self._sessions.get(sid)
        if s is not None and not s.closed:
            return s
        cfg = getattr(ctx, "config", None) or {}
        ssl_arg = ssl_for(sid, options, cfg)
        if (ssl_arg is False or _opt(options, cfg, "verify", True) is False) and sid not in self._warned:
            self._warned.add(sid)
            log.warning("source %s: TLS certificate verification is DISABLED (verify: false)", sid)
        timeout = float(_opt(options, cfg, "timeout", DEFAULT_TIMEOUT))
        connector = aiohttp.TCPConnector(ssl=ssl_arg, limit=self.max_concurrent, limit_per_host=self.max_concurrent)
        s = aiohttp.ClientSession(
            connector=connector,
            timeout=aiohttp.ClientTimeout(total=timeout),
            trace_configs=[self._trace(sid)] if self._hist is not None else None,
            raise_for_status=False,
        )
        self._sessions[sid] = s
        return s

    def _trace(self, sid: str) -> aiohttp.TraceConfig:
        tc = aiohttp.TraceConfig()
        hist = self._hist

        async def start(_s: Any, ctx: SimpleNamespace, _p: Any) -> None:
            ctx.t0 = time.perf_counter()

        async def end(_s: Any, ctx: SimpleNamespace, _p: Any) -> None:
            t0 = getattr(ctx, "t0", None)
            if t0 is not None and hist is not None:
                hist.observe(time.perf_counter() - t0, source=sid)

        tc.on_request_start.append(start)
        tc.on_request_end.append(end)
        tc.on_request_exception.append(end)
        return tc

    async def close(self, source_id: str | None = None) -> None:
        """Close one source's session (instance stopped) or all of them."""
        ids = [source_id] if source_id is not None else list(self._sessions)
        for sid in ids:
            s = self._sessions.pop(sid, None)
            if s is not None and not s.closed:
                try:
                    await s.close()
                except Exception:  # noqa: BLE001 closing must never raise
                    log.debug("closing http session of %s failed", sid)
            self._warned.discard(sid)
