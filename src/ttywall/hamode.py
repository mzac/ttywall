"""Home Assistant app mode (docs/architecture.md 5.4, 14.3).

Detected by ``SUPERVISOR_TOKEN`` in the environment plus ``/data/options.json`` (``TTYWALL_HA_MODE=true|false``
overrides, for tests). Options are read once, as root, before the privilege drop (the Supervisor may write the
file with mode 0600), and cached here. The Supervisor token stays in the environment and is never logged,
stored or returned by any API.

Ingress: ``X-Ingress-Path`` and ``X-Remote-User-*`` are believed only when the TCP peer is the Supervisor's
ingress proxy (``172.30.32.2``; ``TTYWALL_HA_INGRESS_PEERS`` overrides it, for tests).
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Mapping

log = logging.getLogger("ttywall.hamode")

INGRESS_PEER = "172.30.32.2"
DEFAULT_OPTIONS_FILE = "/data/options.json"
DEFAULT_SUPERVISOR = "http://supervisor"
HA_PLUGIN_DIR = "/config/plugins"
HA_FONT_DIR = "/config/fonts"      # the app's /data cannot be reached by the user (#984)


@dataclass(frozen=True)
class HaMode:
    enabled: bool = False
    options: Mapping[str, Any] = field(default_factory=dict)
    ingress_peers: tuple[str, ...] = (INGRESS_PEER,)
    supervisor_url: str = DEFAULT_SUPERVISOR

    @property
    def admins(self) -> frozenset[str]:
        v = self.options.get("ha_admins")
        return frozenset(str(x).lower() for x in v if isinstance(x, str)) if isinstance(v, list) else frozenset()

    @property
    def supervisor_proxy(self) -> bool:
        return self.enabled and self.options.get("homeassistant_via_supervisor") is True

    @property
    def log_format(self) -> str | None:
        v = self.options.get("log_format")
        return v.lower() if isinstance(v, str) and v.lower() in ("text", "json") else None

    @property
    def log_level(self) -> str | None:
        v = self.options.get("log_level")
        return v.upper() if isinstance(v, str) and v.upper() in ("DEBUG", "INFO", "WARNING", "ERROR") else None


OFF = HaMode()
_cached: HaMode | None = None


def read_options(path: str) -> dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        log.warning("cannot read the app options %s: %s", path, getattr(e, "strerror", None) or type(e).__name__)
        return {}
    return data if isinstance(data, dict) else {}


def detect(env: Mapping[str, str] | None = None) -> HaMode:
    env = os.environ if env is None else env
    flag = (env.get("TTYWALL_HA_MODE") or "auto").lower()
    path = env.get("TTYWALL_HA_OPTIONS_FILE") or DEFAULT_OPTIONS_FILE
    if flag in ("false", "0", "no", "off"):
        return OFF
    if flag in ("true", "1", "yes", "on"):
        enabled = True
    else:
        enabled = bool(env.get("SUPERVISOR_TOKEN")) and os.path.exists(path)
    if not enabled:
        return OFF
    peers = tuple(p for p in (env.get("TTYWALL_HA_INGRESS_PEERS") or INGRESS_PEER).replace(",", " ").split() if p)
    url = (env.get("TTYWALL_HA_SUPERVISOR_URL") or DEFAULT_SUPERVISOR).rstrip("/")
    return HaMode(True, read_options(path) if os.path.exists(path) else {}, peers, url)


def load(env: Mapping[str, str] | None = None) -> HaMode:
    """Detect once per process (the options file may be unreadable after the privilege drop)."""
    global _cached
    if env is not None:
        return detect(env)
    if _cached is None:
        _cached = detect()
    return _cached


def reset() -> None:
    global _cached
    _cached = None


def fetch_mqtt(mode: HaMode, token: str | None = None, timeout: float = 5.0) -> dict[str, Any] | None:
    """``GET /services/mqtt``: the broker registered with the Supervisor, or None (no broker, no Supervisor,
    refused). The answer holds a password: the caller keeps it in memory only; nothing here logs it."""
    token = token or os.environ.get("SUPERVISOR_TOKEN")
    if not (mode.enabled and token):
        return None
    req = urllib.request.Request(mode.supervisor_url + "/services/mqtt", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (fixed http(s) base)
            doc = json.loads(r.read(65536))
    except urllib.error.HTTPError as e:
        log.info("the Supervisor has no MQTT service for this app (HTTP %s): enter the broker under Settings > MQTT",
                 e.code)
        return None
    except (OSError, ValueError) as e:
        log.warning("cannot ask the Supervisor for the MQTT service: %s", type(e).__name__)
        return None
    data = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("host"), str) or not data["host"]:
        return None
    try:
        port = int(data.get("port") or 1883)
    except (TypeError, ValueError):
        return None
    out: dict[str, Any] = {"host": data["host"], "port": port, "tls": bool(data.get("ssl"))}
    if isinstance(data.get("username"), str) and data["username"]:
        out["username"] = data["username"]
    if isinstance(data.get("password"), str) and data["password"]:
        out["password"] = data["password"]
    return out
