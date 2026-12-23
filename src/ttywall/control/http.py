"""HTTP listener: health probes and metrics (unauthenticated), plus the web interface and ``/api/v1``
(``ttywall.web``, behind sign-in) when a web context is given."""

from __future__ import annotations

import hmac
import logging
import os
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


def problem_docs(store: Store) -> list[dict[str, Any]]:
    return [
        {"key": p.key, "source": p.source_id, "title": p.title, "severity": p.severity.label,
         "detail": p.detail, "since": p.since, "acked": p.acked, "synthetic": p.synthetic}
        for p in store.problems()
    ]


def build_problems(store: Store) -> dict[str, Any]:
    """The /api/v1/problems document: only what it returns is built (no sources, no displays)."""
    return {
        "problems": problem_docs(store),
        "counts": store.counts(),
        "muted_until": store.muted_until,
        "flashing_enabled": store.flashing_enabled,
        "now": store.clock(),
    }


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
    problems = problem_docs(store)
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
        _syslog_metrics(store, metrics)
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


_SYSLOG_REASONS = ("not_allowed", "rate_sender", "rate_total", "filtered", "too_big", "invalid", "connections", "tls")


def _syslog_metrics(store: Store, metrics: Metrics) -> None:
    """Counters of the ``syslog`` sources, from their facts. The labels are the source's name and fixed words:
    nothing a sender controls (no host or program name, no address)."""
    got = metrics.counter("ttywall_syslog_received_total", "Syslog messages kept", ("source", "transport"))
    lost = metrics.counter("ttywall_syslog_dropped_total", "Syslog messages dropped or refused", ("source", "reason"))
    held = metrics.gauge("ttywall_syslog_buffered_lines", "Lines held in memory", ("source",))
    conns = metrics.gauge("ttywall_syslog_connections", "Open TCP and TLS connections", ("source",))
    for series in (got, lost, held, conns):
        series.clear()
    for sid in store.source_ids():
        if "tail" not in (factories := store.widget_factories(sid)) or "senders" not in factories:
            continue
        # numbers only: another source may use the same names for facts of any type
        facts = {k: v for k, v in store.view(sid).facts.items() if type(v) in (int, float)}
        if "accepted_udp" not in facts or "dropped_not_allowed" not in facts:
            continue
        for transport in ("udp", "tcp", "tls"):
            got.set_total(facts.get(f"accepted_{transport}", 0), source=sid, transport=transport)
        for reason in _SYSLOG_REASONS:
            lost.set_total(facts.get(f"dropped_{reason}", 0), source=sid, reason=reason)
        held.set(facts.get("buffered", 0), source=sid)
        conns.set(facts.get("connections", 0), source=sid)


def _newest_backup(data_dir: str) -> float | None:
    """Modification time of the newest manual or scheduled backup file (file names only: no archive is opened)."""
    from ttywall.settings import backup

    try:
        times = [p.stat().st_mtime for p in backup.backups_dir(data_dir, create=False).iterdir()
                 if backup.valid_name(p.name) and backup.kind_of(p.name) in ("manual", "scheduled")]
    except OSError:
        return None
    return max(times) if times else None


def _refresh_web_metrics(web_ctx: Any, metrics: Metrics) -> None:
    """Series that come from the settings store, the sign-in service and pairing (docs/architecture.md 8)."""
    try:
        settings = web_ctx.settings
        metrics.gauge("ttywall_config_revision", "Configuration revision").set(settings.revision)
        metrics.gauge("ttywall_secrets_undecryptable", "Stored secrets that cannot be decrypted (need re-entry)").set(
            sum(1 for s in settings.secret_info() if s["needs_reentry"]))
        fails = metrics.counter("ttywall_auth_failures_total", "Failed authentication attempts", ("kind",))
        counts = dict.fromkeys(("login", "password", "token", "display_key", "metrics_token"), 0) | web_ctx.auth.failures
        for kind, n in counts.items():
            fails.set_total(n, kind=kind)
        metrics.gauge("ttywall_pairing_requests", "Display pairing requests waiting for approval").set(
            len(web_ctx.pairing.pending()))
        if web_ctx.data_dir:
            newest = _newest_backup(web_ctx.data_dir)
            if newest is not None:
                metrics.gauge("ttywall_backup_last_success_timestamp_seconds",
                              "Time of the newest manual or scheduled backup").set(newest)
    except ValueError:
        log.debug("metric registered with different labels elsewhere; skipping")
    except Exception:  # noqa: BLE001 a scrape never fails because of an extra series
        log.debug("could not collect the settings metrics", exc_info=True)


def _read_token_file(path: str) -> str | None:
    """The token in ``path`` (surrounding whitespace stripped), or the closed marker when unreadable or empty."""
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read().strip() or "\x00empty"
    except (OSError, UnicodeError):
        return "\x00unreadable"  # a configured but unreadable file keeps /metrics closed


def _general_token_file(web_ctx: Any) -> str:
    """``general.metrics_token_file`` of the stored settings (only the bootstrap file or the CLI can set it: web
    writes cannot add ``*_file`` references), or ''."""
    if web_ctx is None:
        return ""
    sec = web_ctx.settings.get_section("general")
    gen = sec[0] if sec else None
    return str(gen.get("metrics_token_file") or "").strip() if isinstance(gen, dict) else ""


def metrics_token_source(web_ctx: Any) -> str | None:
    """Where a token that wins over Settings > API tokens comes from (the name of the variable or option), or None
    when the stored secret (if any) is the one in use. Shown in the web interface; never the value."""
    env = os.environ.get("TTYWALL_METRICS_TOKEN")
    if env is not None and env.strip():
        return "TTYWALL_METRICS_TOKEN"
    if os.environ.get("TTYWALL_METRICS_TOKEN_FILE", "").strip():
        return "TTYWALL_METRICS_TOKEN_FILE"
    if _general_token_file(web_ctx):
        return "general.metrics_token_file"
    return None


def metrics_token(web_ctx: Any) -> str | None:
    """The bearer token /metrics requires, or None (open). Order: ``TTYWALL_METRICS_TOKEN``,
    ``TTYWALL_METRICS_TOKEN_FILE``, ``general.metrics_token_file`` of the bootstrap file, then the secret stored
    under Settings > API tokens. A token that cannot be read or decrypted keeps /metrics closed (the string is never
    matched) rather than opening it. The value is never logged."""
    src = metrics_token_source(web_ctx)
    if src == "TTYWALL_METRICS_TOKEN":
        return os.environ["TTYWALL_METRICS_TOKEN"].strip()
    if src == "TTYWALL_METRICS_TOKEN_FILE":
        return _read_token_file(os.environ["TTYWALL_METRICS_TOKEN_FILE"].strip())
    if src == "general.metrics_token_file":
        return _read_token_file(_general_token_file(web_ctx))
    if web_ctx is None:
        return None
    from ttywall.settings.secrets import NeedsReentry

    try:
        tok = web_ctx.settings.get_secret("settings", "general", "metrics_token")
    except NeedsReentry:
        return "\x00unreadable"
    if tok is None:
        return None
    return tok.strip() or "\x00empty"  # the header value is stripped too; an empty stored token never matches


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

    async def metrics_h(request: web.Request) -> web.Response:
        token = metrics_token(web_ctx)
        if token is not None:
            sent = request.headers.get("Authorization", "")
            if not (sent[:7].lower() == "bearer " and hmac.compare_digest(sent[7:].strip().encode(), token.encode())):
                if web_ctx is not None:
                    web_ctx.auth.count_failure("metrics_token")
                return web.Response(status=401, text="metrics need a bearer token\n",
                                    headers={"WWW-Authenticate": 'Bearer realm="ttywall metrics"'})
        _refresh_metrics(store, metrics)
        if web_ctx is not None:
            _refresh_web_metrics(web_ctx, metrics)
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
        sslctx = tls.context()
        if web_ctx is not None:
            web_ctx.tls_context = sslctx  # a planned certificate change reloads it (web/api_displays.py)
        await web.TCPSite(runner, config.https_host, config.https_port, ssl_context=sslctx).start()
        log.info("https listening on %s:%s (certificate %s)", config.https_host, config.https_port,
                 tls.pin[:23] + "...")
    return runner
