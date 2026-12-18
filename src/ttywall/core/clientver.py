"""Is a display's client the one this server serves? (#154, part 1: tracking only; the server never pushes code.)

The hello of a client carries ``sha256`` (of its own file) and ``build`` (the installer's build id, ``<version>+<12 hex>``);
the ``client`` string carries the version. A client without ``sha256`` is old: status ``unknown``.
"""

from __future__ import annotations

import re
from typing import Any

UP_TO_DATE, UPDATE, NEWER, UNKNOWN, FEATURES = "up_to_date", "update_available", "newer", "unknown", "features_missing"
LABELS = {UP_TO_DATE: "up to date", UPDATE: "update available", NEWER: "newer than server",
          UNKNOWN: "unknown (old client)", FEATURES: "features missing"}
FEATURE_TEXT = {"keys": "keyboard on the display", "gfx": "graphics pages", "layer": "pictures inside text pages",
                "truecolour": "true-colour pictures (cameras)"}
SHA = re.compile(r"^[0-9a-f]{64}$")
BUILD = re.compile(r"^[0-9A-Za-z.+_-]{1,40}$")


def parse_version(s: Any) -> tuple[int, ...] | None:
    """``0.2.0`` or ``ttywall-tty/0.2.0`` or ``0.2.0+abc`` -> (0, 2, 0); None when there is no version in it."""
    if not isinstance(s, str):
        return None
    m = re.search(r"(\d+(?:\.\d+)*)", s.rsplit("/", 1)[-1])
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def clean_hello(hello: dict) -> dict[str, str]:
    """The tracking fields of a hello that are safe to keep (anything else is dropped)."""
    out: dict[str, str] = {}
    sha, build = hello.get("sha256"), hello.get("build")
    if isinstance(sha, str) and SHA.match(sha):
        out["sha256"] = sha
    if isinstance(build, str) and BUILD.match(build):
        out["build"] = build
    return out


def missing_features(hello: dict) -> list[str]:
    """Capabilities this server can use that the client lacks. Only what an update could bring: no graphics is not
    listed when the client said why (``gfx_error``: no framebuffer)."""
    caps = hello.get("caps") or []
    out = []
    if "keys" not in caps:
        out.append("keys")
    g = hello.get("gfx") if isinstance(hello.get("gfx"), dict) else None
    if g is None:
        if not hello.get("gfx_error") and "gfx" not in caps:
            out.append("gfx")
    else:
        if not g.get("tc"):
            out.append("truecolour")
        if not g.get("layer"):
            out.append("layer")
    return out


def assess(hello: dict, server: dict[str, str] | None) -> dict[str, Any]:
    """Status of one display: ``{"status", "label", "client", "server", "missing", "changes"}``."""
    client_ver = parse_version(hello.get("client"))
    missing = missing_features(hello) if hello else []
    sha = hello.get("sha256")
    doc: dict[str, Any] = {"client_version": ".".join(map(str, client_ver)) if client_ver else None,
                           "client_sha256": sha, "client_build": hello.get("build"),
                           "server_version": server["version"] if server else None,
                           "server_build": server["build"] if server else None,
                           "missing": missing, "changes": []}
    if server is None:
        status = UNKNOWN
    elif not hello:
        status = UNKNOWN
    elif not isinstance(sha, str):
        status = UNKNOWN
    elif sha == server["sha256"]:
        status = FEATURES if missing else UP_TO_DATE
    else:
        sv = parse_version(server["version"])
        status = NEWER if client_ver and sv and client_ver > sv else UPDATE
    doc["status"], doc["label"] = status, LABELS[status]
    doc["outdated"] = status in (UPDATE, UNKNOWN) and bool(hello)
    if status in (UPDATE, UNKNOWN, FEATURES) and server is not None:
        if status == UPDATE:
            doc["changes"].append(f"client {doc['client_version'] or '?'} -> {server['version']}")
        doc["changes"] += [f"adds {FEATURE_TEXT[m]}" for m in missing if status != FEATURES]
        if status == FEATURES:
            doc["changes"] += [f"lacks {FEATURE_TEXT[m]} (needs a console with that support, or a newer client)" for m in missing]
        if status == UNKNOWN and hello:
            doc["changes"].append("this client does not report its version file: upgrade to see tracking")
    return doc


def upgrade_command(url: str | None, pin: str | None = None) -> str | None:
    """The copy-paste upgrade, with this server's own URL. Config and key stay (``--upgrade``)."""
    if not url:
        return None
    return (f"curl -fsSLk -o ttywall-client-install.sh {url}/client/install.sh\n"
            f"sudo sh ttywall-client-install.sh --upgrade")
