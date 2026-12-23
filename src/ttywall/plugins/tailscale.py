"""tailscale plugin: infrastructure devices of a tailnet (docs/plugins/tailscale.md).

Two ways to read them. The Tailscale cloud API with OAuth client credentials (read-only device scope; the 1 hour access
token is cached and refreshed here), or, with ``socket_path``, the LocalAPI of a ``tailscaled`` on its Unix socket.
Only devices the configuration marks as infrastructure (tag or name) can be problems.

Read-only: cloud mode does ``GET`` on the devices list, and the only other request is the OAuth token exchange (a
``POST`` that changes nothing at Tailscale). LocalAPI mode can only ``GET`` a path on the allow-list of ``_tailscaled``.
"""

from __future__ import annotations

import fnmatch
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from urllib.parse import quote

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SourceView, TermProfile
from ttywall.plugin_api import SizeHints
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, fmt_age, notice)
from ttywall.plugins._tailscaled import local_devices, local_get

SEVERITY_DEFAULTS = {"offline": "crit", "key_expiring": "warn", "key_expired": "crit", "route_unapproved": "warn",
                     "no_router": "crit", "update": "info"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
REFRESH_MARGIN = 120.0  # seconds before expiry at which the access token is replaced
EXIT_ROUTES = ("0.0.0.0/0", "::/0")


def _iso(value: Any) -> float | None:
    if not value or not isinstance(value, str) or value.startswith("0001-"):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()
    except ValueError:
        return None


class TailscalePlugin(Plugin):
    api = 1
    name = "tailscale"
    title = "Tailscale"
    category = "network"
    summary = "Devices and keys of a tailnet."
    keywords = ('vpn', 'tailnet', 'mesh', 'tailscaled', 'localapi')
    default_interval = 60.0
    secrets = {"client_secret": "Secret of an OAuth client with the read-only scope devices:core:read"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "client_id": {"type": "string", "title": "OAuth client ID",
                          "description": "ID of the OAuth client (the client secret is a secret option). Needed "
                                         "unless a tailscaled socket is given",
                          "x-ttywall": {"order": 1, "group": "Connection"}},
            "tailnet": {"type": "string", "default": "-", "title": "Tailnet",
                        "description": "Tailnet name, or - for the one the OAuth client belongs to",
                        "x-ttywall": {"order": 2, "group": "Connection"}},
            "api_base": {"type": "string", "format": "uri", "default": "https://api.tailscale.com",
                         "title": "API base URL", "description": "Only changes for a self-hosted control server or a test",
                         "x-ttywall": {"order": 3, "group": "Connection", "advanced": True}},
            "socket_path": {"type": "string", "pattern": "^/", "title": "tailscaled socket",
                            "description": "Path of a tailscaled Unix socket, e.g. /var/run/tailscale/tailscaled.sock."
                                           " Set: read this node's LocalAPI, not the cloud API (no OAuth client)",
                            "x-ttywall": {"order": 3.5, "group": "Connection"}},
            "infra_tags": {"type": "array", "items": {"type": "string"}, "title": "Infrastructure tags",
                           "description": "One per line, e.g. tag:infra. Devices with one of these tags are watched",
                           "x-ttywall": {"order": 4, "group": "Which devices"}},
            "infra_names": {"type": "array", "items": {"type": "string"}, "title": "Infrastructure names",
                            "description": "One per line, host names or * globs (router*). Also watched",
                            "x-ttywall": {"order": 5, "group": "Which devices"}},
            "watch_routes": {"type": "array", "items": {"type": "string"}, "title": "Watched routes",
                             "description": "Subnets (192.0.2.0/24) that must have an online router with the route approved",
                             "x-ttywall": {"order": 6, "group": "Which devices"}},
            "offline_after": {"type": "integer", "minimum": 0, "default": 300, "title": "Offline after",
                              "description": "Seconds a watched device may be offline before it is a problem",
                              "x-ttywall": {"order": 7, "group": "Problems", "unit": "s"}},
            "key_expiry_warn_days": {"type": "integer", "minimum": 0, "default": 14, "title": "Key expiry warning",
                                     "description": "Days before a node key expires at which to warn",
                                     "x-ttywall": {"order": 8, "group": "Problems", "unit": "d"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 9, "group": "Problems", "advanced": True}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[tuple[str, ...], str] | None:
        if not options.get("socket_path") and not options.get("client_id"):
            return ("client_id",), "required"
        return None

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._token: str | None = None
        self._token_exp = 0.0

    # -- OAuth ---------------------------------------------------------------------------------------------

    async def _access_token(self, ctx: Context, force: bool = False) -> str:
        if not force and self._token and self._now() < self._token_exp - REFRESH_MARGIN:
            return self._token
        secret = ctx.secret("client_secret", required=True)
        base = str(ctx.config.get("api_base") or "https://api.tailscale.com").rstrip("/")
        form = {"client_id": str(ctx.config["client_id"]), "client_secret": secret or "",
                "grant_type": "client_credentials"}
        self._token = None
        # the OAuth token exchange is a POST that changes nothing at Tailscale (docs/plugins/tailscale.md)
        async with ctx.http().request("POST", f"{base}/api/v2/oauth/token", data=form) as r:
            if r.status in (400, 401, 403):
                raise AuthError(f"Tailscale rejected the OAuth client (HTTP {r.status}); check the client ID, "
                                "its secret and that it has not been revoked")
            if r.status != 200:
                raise ConnectionError(f"Tailscale OAuth endpoint answered HTTP {r.status}")
            try:
                body = await r.json(content_type=None)
                token, ttl = str(body["access_token"]), float(body.get("expires_in", 3600))
            except (ValueError, KeyError, TypeError):
                raise ValueError("unexpected answer from the Tailscale OAuth endpoint") from None
        self._token, self._token_exp = token, self._now() + ttl
        return token

    # -- cloud API -----------------------------------------------------------------------------------------

    async def _devices(self, ctx: Context) -> list[Mapping[str, Any]]:
        if ctx.config.get("socket_path"):
            timeout = float(ctx.config.get("timeout") or 10)
            return local_devices(await local_get(str(ctx.config["socket_path"]), "/localapi/v0/status", timeout))
        base = str(ctx.config.get("api_base") or "https://api.tailscale.com").rstrip("/")
        tailnet = quote(str(ctx.config.get("tailnet") or "-"), safe="")
        for attempt in (0, 1):
            token = await self._access_token(ctx, force=attempt == 1)
            async with ctx.http().get(f"{base}/api/v2/tailnet/{tailnet}/devices", params={"fields": "all"},
                                      headers={"Authorization": f"Bearer {token}"}) as r:
                if r.status == 401 and attempt == 0:
                    continue  # the token was revoked or expired early: get a new one once
                if r.status in (401, 403):
                    raise AuthError(f"Tailscale refused the device list (HTTP {r.status}); the OAuth client needs "
                                    "the devices:core:read scope")
                if r.status != 200:
                    raise ConnectionError(f"Tailscale answered HTTP {r.status}")
                try:
                    body = await r.json(content_type=None)
                except ValueError:
                    raise ValueError("Tailscale answered non-JSON") from None
            devices = body.get("devices") if isinstance(body, dict) else None
            if not isinstance(devices, list):
                raise ValueError("unexpected answer from Tailscale (no device list)")
            return devices
        raise AuthError("Tailscale refused a fresh access token")  # pragma: no cover

    # -- mapping -------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        devices = await self._devices(ctx)
        try:
            return self._build(ctx, devices)
        except (KeyError, TypeError, AttributeError, ValueError) as e:
            raise ValueError(f"unexpected answer from Tailscale ({type(e).__name__})") from None

    def _build(self, ctx: Context, devices: list[Mapping[str, Any]]) -> Snapshot:
        cfg = ctx.config
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        now = self._now()
        tags = {str(t) for t in cfg.get("infra_tags") or []}
        names = [str(n).lower() for n in cfg.get("infra_names") or []]
        offline_after = float(cfg.get("offline_after", 300))
        warn_days = float(cfg.get("key_expiry_warn_days", 14))
        items: list[Item] = []
        facts: dict[str, Any] = {"devices": len(devices), "devices_online": 0, "infra": 0, "infra_online": 0}
        serving: dict[str, int] = {}  # watched route -> online routers
        watch = [str(r) for r in cfg.get("watch_routes") or []]

        def online(d: Mapping[str, Any]) -> bool:
            if "connectedToControl" in d:
                return bool(d["connectedToControl"])
            seen = _iso(d.get("lastSeen"))
            return seen is not None and now - seen < 120

        for d in devices:
            if not isinstance(d["name"], str) or not isinstance(d.get("tags") or [], list):
                raise ValueError("bad device")
            # the MagicDNS name is unique in the tailnet (a second "router1" becomes "router1-1"); the OS host name
            # is not (an old, offline entry of a reinstalled machine keeps it): key and show the unique one
            host = d["name"].split(".")[0].replace("/", "_") or str(d.get("hostname") or d.get("id") or "?")
            hostname = str(d.get("hostname") or host)
            up = online(d)
            facts["devices_online"] += up
            if up:
                for r in d.get("enabledRoutes") or []:
                    if r in watch:
                        serving[r] = serving.get(r, 0) + 1
            if not (set(d.get("tags") or []) & tags or any(fnmatch.fnmatchcase(host.lower(), n) or
                                                           fnmatch.fnmatchcase(hostname.lower(), n) for n in names)):
                continue  # phones and laptops are never problems
            facts["infra"] += 1
            facts["infra_online"] += up
            seen = _iso(d.get("lastSeen"))
            expires = None if d.get("keyExpiryDisabled") else _iso(d.get("expires"))
            facts[f"infra/{host}/online"] = int(up)
            facts[f"infra/{host}/last_seen"] = seen or 0
            facts[f"infra/{host}/expires"] = expires or 0
            facts[f"infra/{host}/os"] = str(d.get("os") or "")
            facts[f"infra/{host}/version"] = str(d.get("clientVersion") or "").split("-")[0]
            labels = {"host": host, "kind": "device"}
            if up:
                items.append(Item(f"device/{host}", host, Severity.OK, "online", labels=labels))
            elif seen is not None and now - seen <= offline_after:
                items.append(Item(f"device/{host}", host, Severity.INFO, f"offline {fmt_age(now - seen)}", labels=labels))
            else:
                age = "" if seen is None else f" for {fmt_age(now - seen)}"
                items.append(Item(f"device/{host}", host, Severity.parse(sev["offline"]), f"offline{age}",
                                  since=seen, labels=labels))
            if expires is not None or d.get("expired"):
                left = -1.0 if d.get("expired") else (expires - now) / 86400
                if left < 0:
                    items.append(Item(f"key/{host}", f"{host} key", Severity.parse(sev["key_expired"]),
                                      "node key expired", since=expires, labels={**labels, "kind": "key"}))
                elif left < warn_days:
                    items.append(Item(f"key/{host}", f"{host} key", Severity.parse(sev["key_expiring"]),
                                      f"node key expires in {int(left)}d", labels={**labels, "kind": "key"}))
            pending = [r for r in d.get("advertisedRoutes") or [] if r not in (d.get("enabledRoutes") or [])]
            if pending:
                items.append(Item(f"routes/{host}", f"{host} routes", Severity.parse(sev["route_unapproved"]),
                                  "not approved: " + ", ".join(pending)[:60], labels={**labels, "kind": "routes"}))
            if d.get("updateAvailable"):
                items.append(Item(f"update/{host}", f"{host} update", Severity.parse(sev["update"]),
                                  "client update available", labels={**labels, "kind": "update"}))
        for r in watch:
            n = serving.get(r, 0)
            facts[f"route/{r}"] = n
            items.append(Item(f"route/{r}", f"route {r}", Severity.OK if n else Severity.parse(sev["no_router"]),
                              f"{n} router(s)" if n else "no online router with this route approved",
                              labels={"kind": "route"}))
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        devices = await self._devices(ctx)
        if ctx.config.get("socket_path"):
            return f"connected to tailscaled; {len(devices)} devices visible to this node"
        return f"connected; {len(devices)} devices in the tailnet"


# ---- widgets -------------------------------------------------------------------------------------------------------


class DevicesWidget:
    """Watched (infrastructure) devices: state, last seen, key expiry, client version. Options: ``max``."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "title": "Most rows shown"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        hosts = sorted({k.split("/")[1] for k in view.facts if k.startswith("infra/")})
        if self.max:
            hosts = hosts[: self.max]
        if not hosts:
            notice(canvas, view, "no watched devices" if "devices" in view.facts else "no data")
            return
        rows = []
        for h in hosts:
            f = view.facts
            up = f.get(f"infra/{h}/online")
            seen, exp = f.get(f"infra/{h}/last_seen") or 0, f.get(f"infra/{h}/expires") or 0
            item = view.item(f"device/{h}")
            bad = item is not None and item.severity >= Severity.WARN
            state = Cell("online", C_GREEN) if up else Cell("OFFLINE", C_RED if bad else C_YELLOW, True)
            rows.append((Cell(h, C_WHITE), state, "-" if up or not seen else fmt_age(view.now - seen),
                         "-" if not exp else (f"{int((exp - view.now) // 86400)}d"), str(f.get(f"infra/{h}/version") or "-")))
        draw_table(canvas, (Column("DEVICE", 6, 10, max_width=28), Column("STATE", 6, 9), Column("DOWN", 4, 5, "r"),
                            Column("KEY", 3, 4, "r"), Column("VERSION", 7, 2)), rows)


class SummaryWidget:
    """Devices and watched devices online, watched routes, problems."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "devices" not in f:
            notice(canvas, view, "no data")
            return
        lines = [("tailnet", f"{f['devices_online']}/{f['devices']} devices online", C_GREY),
                 ("watched", f"{f['infra_online']}/{f['infra']} online",
                  C_GREEN if f["infra_online"] == f["infra"] else C_RED)]
        routes = sorted(k[6:] for k in f if k.startswith("route/"))
        if routes:
            ok = [r for r in routes if f[f"route/{r}"]]
            lines.append(("routes", f"{len(ok)}/{len(routes)} served", C_GREEN if len(ok) == len(routes) else C_RED))
        lines.append(("problems", str(len(view.problems)) if view.problems else "none",
                      C_RED if any(i.severity is Severity.CRIT for i in view.problems) else
                      C_YELLOW if view.problems else C_GREEN))
        kw = max(len(a) for a, _, _ in lines)
        for y, (a, b, fg) in enumerate(lines[: canvas.h]):
            canvas.text_ellipsis(0, y, a, kw, C_DIM)
            canvas.text_ellipsis(kw + 2, y, b, max(0, canvas.w - kw - 2), fg, bold=fg in (C_RED, C_YELLOW))


TailscalePlugin.widgets = {"devices": DevicesWidget, "summary": SummaryWidget, "problems": ProblemsWidget}


# page editor sizes in characters (docs/plugins.md, size_hints)
DevicesWidget.size_hints = SizeHints((32, 8), (80, 16), None, "both")
SummaryWidget.size_hints = SizeHints((28, 6), (50, 10), (100, 20), "both")
