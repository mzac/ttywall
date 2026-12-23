"""The read-only LocalAPI client of the ``tailscale`` plugin: ``GET`` of an allow-listed path on a ``tailscaled`` Unix
socket, and the status answer as devices. The shared ``ctx.http()`` sessions speak TCP only, hence its own session."""

from __future__ import annotations

import json
from typing import Any, Mapping

import aiohttp

from ttywall.plugin_api import AuthError
from ttywall.plugins._common import read_capped

# LocalAPI: the closed list of what may be asked of tailscaled, with GET and nothing else. The socket itself would
# accept writes from a root (or operator) client, so this list and the single GET in local_get are the guard.
LOCALAPI_PATHS = ("/localapi/v0/status",)
LOCALAPI_HOST = "local-tailscaled.sock"  # the Host header tailscaled expects on its socket
MULLVAD_DOMAIN = ".mullvad.ts.net"
MAX_STATUS_BODY = 16 * 1024 * 1024
BACKEND_STATES = ("NoState", "NeedsLogin", "NeedsMachineAuth", "Stopped", "Starting", "Running", "InUseOtherUser")


def _strings(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("bad list")
    return value


def _local_device(peer: Mapping[str, Any], version: str = "") -> dict[str, Any]:
    """An ``ipnstate.PeerStatus`` as a device of the cloud API's shape, so both ways share one mapping. The LocalAPI
    knows nothing of routes that are advertised but not approved, nor of a peer's client version or updates."""
    own = {f"{a}/{128 if ':' in a else 32}" for a in _strings(peer.get("TailscaleIPs"))}
    routes = _strings(peer.get("PrimaryRoutes"))
    routes += [r for r in _strings(peer.get("AllowedIPs")) if r not in own and r not in routes]
    hostname = str(peer.get("HostName") or "")
    return {"name": str(peer.get("DNSName") or "") or hostname, "hostname": hostname, "id": str(peer.get("ID") or ""),
            "os": str(peer.get("OS") or ""), "tags": _strings(peer.get("Tags")),
            "connectedToControl": bool(peer.get("Online")), "lastSeen": peer.get("LastSeen"),
            "expires": peer.get("KeyExpiry"),  # absent when key expiry is disabled for the device
            "expired": bool(peer.get("Expired")), "enabledRoutes": routes, "clientVersion": version}


def _hidden(peer: Mapping[str, Any]) -> bool:
    """Peers ``tailscale status`` hides too: nodes of users this node is shared with, and the exit nodes of the
    Mullvad add-on (hundreds of servers that are nobody's device)."""
    name = str(peer.get("DNSName") or "").rstrip(".")
    return bool(peer.get("ShareeNode") or peer.get("ExitNodeOption") and name.endswith(MULLVAD_DOMAIN))


def local_devices(status: Any) -> list[dict[str, Any]]:
    """The devices in a ``/localapi/v0/status`` answer: the node itself and the peers it can see. Raises when the
    daemon is not connected: what it remembers would look current while it is not."""
    if not isinstance(status, dict) or not isinstance(status.get("BackendState"), str):
        raise ValueError("unexpected answer from tailscaled (no backend state)")
    state = status["BackendState"]
    if state != "Running":
        raise ConnectionError(f"tailscaled is not running (state {state if state in BACKEND_STATES else 'unknown'})")
    node, peers = status.get("Self"), status.get("Peer")
    if not isinstance(node, dict) or not isinstance(peers if peers is not None else {}, dict):
        raise ValueError("unexpected answer from tailscaled (no peer list)")
    if not node.get("Online"):
        raise ConnectionError("tailscaled is not connected to the control server")
    try:
        out = [_local_device(node, str(status.get("Version") or ""))]
        out += [_local_device(p) for p in (peers or {}).values() if not _hidden(p)]
    except (TypeError, AttributeError, ValueError) as e:
        raise ValueError(f"unexpected answer from tailscaled ({type(e).__name__})") from None
    return out


async def local_get(socket_path: str, path: str, timeout: float) -> Any:
    """The JSON answer to ``GET path``. There is no other method here, and no path outside ``LOCALAPI_PATHS``."""
    if path not in LOCALAPI_PATHS:
        raise ValueError("path not on the LocalAPI allow-list")
    try:
        # no cookies, no proxy, no redirect
        async with aiohttp.ClientSession(connector=aiohttp.UnixConnector(path=socket_path),
                                         timeout=aiohttp.ClientTimeout(total=timeout),
                                         cookie_jar=aiohttp.DummyCookieJar()) as session:
            async with session.get(f"http://{LOCALAPI_HOST}{path}", allow_redirects=False) as r:
                if r.status in (401, 403):
                    raise AuthError(f"tailscaled refused the status request (HTTP {r.status})")
                if r.status != 200:
                    raise ConnectionError(f"tailscaled answered HTTP {r.status}")
                raw = await read_capped(r, MAX_STATUS_BODY, "the tailscaled status")
    except TimeoutError:  # before ClientError: aiohttp's own timeouts are both
        raise ConnectionError(f"tailscaled did not answer within {timeout:g} s") from None
    except aiohttp.ClientError:
        raise ConnectionError(f"cannot reach tailscaled on {socket_path}: is the socket there and may the ttywall "
                              "user open it?") from None
    try:
        return json.loads(raw)
    except ValueError:
        raise ValueError("tailscaled answered non-JSON") from None
