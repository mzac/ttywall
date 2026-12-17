"""HTTP listener: health probes and metrics (unauthenticated), plus the web interface and ``/api/v1``
(``ttywall.web``, behind sign-in) when a web context is given."""

from __future__ import annotations

import logging
from typing import Any, Callable

from aiohttp import web

from ttywall import __version__
from ttywall.config import Config
from ttywall.control.metrics import Metrics
from ttywall.core.state import SourceState, Store

log = logging.getLogger("ttywall.http")

_STORE = web.AppKey("store", Store)
_CONFIG = web.AppKey("config", Config)
_METRICS = web.AppKey("metrics", Metrics)


def starting_sources(store: Store) -> list[str]:
    """Sources that have not reported (nor failed) yet and are still inside the
    startup grace. Informational only (``/api/state``); never a probe input:
    readiness is config loaded + SSH listening (docs/architecture.md 3.8)."""
    now = store.clock()
    out = []
    for sid in store.source_ids():
        st = store.view(sid).status
        if st.last_ok is None and st.last_error is None and now - st.since < store.policy.startup_grace:
            out.append(sid)
    return out


def build_state(config: Config, store: Store, registry: Any) -> dict[str, Any]:
    """The /api/state document. Contains no config values and no secrets."""
    now = store.clock()
    sources = []
    for sid in store.source_ids():
        v = store.view(sid)
        sources.append({
            "id": sid,
            "state": v.status.state.value,
            "last_ok": v.status.last_ok,
            "age": v.age,
            "items": len(v.items),
        })
    problems = [
        {"key": p.key, "source": p.source_id, "title": p.title, "severity": p.severity.label,
         "detail": p.detail, "since": p.since, "acked": p.acked, "synthetic": p.synthetic}
        for p in store.problems()
    ]
    displays = []
    for d in config.displays:
        v = registry.get(d) if registry is not None else None
        ds = store.display_state(d)
        status = (getattr(v, "status", None) or {}) if v is not None else {}
        screen = status.get("screen")
        if isinstance(screen, str):
            screen_on = screen.lower() == "on"
        elif isinstance(screen, bool):
            screen_on = screen
        elif v is not None:
            screen_on = bool(getattr(v, "screen_on", True))
        else:
            screen_on = bool(ds.get("screen", True))
        displays.append({
            "id": d,
            "connected": v is not None,
            "size": [v.cols, v.rows] if v is not None else None,
            "page": getattr(v, "page", None) if v is not None else ds.get("page"),
            "screen_on": screen_on,
        })
    return {
        "version": store.version,
        "now": now,
        "starting_sources": starting_sources(store),
        "counts": store.counts(),
        "muted_until": store.muted_until,
        "flashing_enabled": store.flashing_enabled,
        "sources": sources,
        "problems": problems,
        "displays": displays,
    }


def _refresh_metrics(store: Store, metrics: Metrics) -> None:
    """Derive scrape-time gauges from the store. Skipped silently if another
    module registered the same name with different labels."""
    try:
        metrics.gauge("ttywall_build_info", "Build information", ("version",)).set(1, version=__version__)
        up = metrics.gauge("ttywall_source_up", "1 when the source is fresh", ("source",))
        last = metrics.gauge("ttywall_source_last_success_timestamp_seconds", "Last successful poll", ("source",))
        for sid in store.source_ids():
            st = store.view(sid).status
            up.set(1 if st.state is SourceState.FRESH else 0, source=sid)
            if st.last_ok is not None:
                last.set(st.last_ok, source=sid)
        pg = metrics.gauge("ttywall_problems", "Open problems", ("severity", "acked"))
        pg.clear()
        tally: dict[tuple[str, str], int] = {}
        for p in store.problems():
            k = (p.severity.label, "true" if p.acked else "false")
            tally[k] = tally.get(k, 0) + 1
        for (sev, acked), n in tally.items():
            pg.set(n, severity=sev, acked=acked)
    except ValueError:
        log.debug("metric registered with different labels elsewhere; skipping derived gauges")


Probe = Callable[[], "str | None"]  # None = healthy, else a short reason


def make_app(config: Config, store: Store, registry: Any, metrics: Metrics,
             *, ready: Probe | None = None, alive: Probe | None = None, web_ctx: Any = None) -> web.Application:
    """``ready``: None once SSH listens (the config is loaded by then).
    ``alive``: None while the core loops (render, housekeeping) are running.
    ``web_ctx``: a ``ttywall.web.context.WebContext``; mounts the sign-in protected web interface and
    ``/api/v1`` (and the ``/api/state`` alias). Without it only the probes and metrics are served."""

    async def livez(_: web.Request) -> web.Response:
        why = alive() if alive else None
        if why:
            return web.Response(status=503, text=f"not alive: {why}\n")
        return web.Response(text="ok\n")

    async def readyz(_: web.Request) -> web.Response:
        why = ready() if ready else None
        if why:
            return web.Response(status=503, text=f"not ready: {why}\n")
        return web.Response(text="ready\n")

    async def metrics_h(_: web.Request) -> web.Response:
        _refresh_metrics(store, metrics)
        return web.Response(body=metrics.exposition().encode(),
                            headers={"Content-Type": "text/plain; version=0.0.4; charset=utf-8"})

    from ttywall.web.auth import MAX_BODY

    app = web.Application(client_max_size=MAX_BODY)
    app[_STORE], app[_CONFIG], app[_METRICS] = store, config, metrics
    app.router.add_get("/livez", livez)
    app.router.add_get("/readyz", readyz)
    app.router.add_get("/metrics", metrics_h)
    if web_ctx is not None:
        from ttywall.web.app import mount_web

        mount_web(app, web_ctx)
    return app


async def start_http(config: Config, store: Store, registry: Any, metrics: Metrics,
                     *, ready: Probe | None = None, alive: Probe | None = None,
                     web_ctx: Any = None, tls: Any = None) -> web.AppRunner:
    """The plain HTTP listener and, given ``tls`` (a ``web.tls.TlsMaterial``) and ``config.https_port``, the TLS
    listener: the same application on both."""
    # shutdown_timeout: how long a stop waits for running requests (long-lived streams end on app.on_shutdown)
    runner = web.AppRunner(make_app(config, store, registry, metrics, ready=ready, alive=alive, web_ctx=web_ctx),
                           access_log=None, shutdown_timeout=5.0)
    await runner.setup()
    await web.TCPSite(runner, config.http_host, config.http_port).start()
    log.info("http listening on %s:%s", config.http_host, config.http_port)
    if tls is not None and config.https_port:
        await web.TCPSite(runner, config.https_host, config.https_port, ssl_context=tls.context()).start()
        log.info("https listening on %s:%s (certificate %s)", config.https_host, config.https_port,
                 tls.pin[:23] + "...")
    return runner
