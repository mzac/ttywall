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
                "truecolour": "true-colour pictures (cameras)", "vtlock": "the console switching setting"}
SHA = re.compile(r"^[0-9a-f]{64}$")
BUILD = re.compile(r"^[0-9A-Za-z.+_-]{1,40}$")
VERSION = re.compile(r"^[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$")
# #279: the state of an update as a display shows it. "requested" is the server's own, the rest come from the client
UPDATE_STATES = ("requested", "updating", "updated", "refused", "failed", "rolled_back")
UPDATE_REASONS = {
    "": "", "downloading": "downloading", "verifying": "verifying", "waiting": "installed, waiting for it to connect",
    "not_allowed": "updates not allowed on this device", "hash_mismatch": "the file is not the one of that release",
    "no_release": "no GitHub release found for this version", "github_unreachable": "GitHub unreachable",
    "download_failed": "download from the server failed", "bad_file": "the file is not a client of that version",
    "bad_request": "the helper could not read the request", "downgrade": "older than the installed client",
    "no_connection": "the new client did not connect: previous one restored",
    "no_helper": "the update helper on the device did not answer", "read_only_root": "the device has a read-only root",
    "replaced": "the client was replaced meanwhile", "helper_error": "the update helper failed",
}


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


def clean_update(u: Any) -> dict[str, Any] | None:
    """The ``update`` object of a status frame in a known shape (it comes from the device), else None."""
    if not isinstance(u, dict) or u.get("state") not in UPDATE_STATES:
        return None
    out: dict[str, Any] = {"state": u["state"]}
    reason, version, sha, method, t = (u.get(k) for k in ("reason", "version", "sha256", "method", "time"))
    if isinstance(reason, str) and reason and reason in UPDATE_REASONS:
        out["reason"] = reason
    if isinstance(version, str) and VERSION.match(version):
        out["version"] = version
    if isinstance(sha, str) and SHA.match(sha):
        out["sha256"] = sha
    if method in ("release", "server"):
        out["method"] = method
    if isinstance(t, int) and not isinstance(t, bool) and 0 <= t <= 10**11:
        out["time"] = t
    return out


def update_text(u: Any) -> str:
    """One line for the Displays page and MQTT: ``updated to 1.2.0``, ``refused: GitHub unreachable``; "" for none."""
    u = clean_update(u)
    if u is None:
        return ""
    state, why, ver = u["state"], UPDATE_REASONS.get(u.get("reason", ""), ""), u.get("version", "")
    if state == "requested":
        return "update requested"
    if state == "updated":
        how = " (trusted the server: no release check)" if u.get("method") == "server" else ""
        return f"updated to {ver}{how}" if ver else f"updated{how}"
    head = {"updating": "updating", "refused": "refused", "failed": "failed", "rolled_back": "rolled back"}[state]
    return f"{head}: {why}" if why else head


def wanted(display: Any, mode: str | None = None) -> set[str]:
    """What a display's settings ask of its client: ``keys`` while the keyboard is not off, ``gfx`` in graphics mode.
    ``mode``: the effective mode (a command can override the setting); default the configured one."""
    out: set[str] = set()
    if display is None:
        return out
    if getattr(getattr(display, "keyboard", None), "mode", "off") != "off":
        out.add("keys")
    if (mode or getattr(display, "mode", "text")) == "graphics":
        out.add("gfx")
    if getattr(display, "bell", "off") != "off":
        out.add("bell")
    if not getattr(display, "lock_vt", False):
        out.add("vtlock")  # #272: switching allowed, but a client older than the setting locks it by itself
    return out


def missing_features(hello: dict, wants: set[str] | frozenset[str] = frozenset()) -> list[str]:
    """Capabilities the display's settings ask for (``wants``, see ``wanted``) that the client did not offer. True
    colour and the layer count only in graphics mode, and only when the client offered graphics at all."""
    caps = hello.get("caps") or []
    out = []
    if "keys" in wants and "keys" not in caps:
        out.append("keys")
    if "bell" in wants and "bell" not in caps:
        out.append("bell")
    if "vtlock" in wants and caps and "vtlock" not in caps:  # no caps: a --view client, no console of its own
        out.append("vtlock")
    if "gfx" in wants:
        g = hello.get("gfx") if isinstance(hello.get("gfx"), dict) else None
        if g is None:
            out.append("gfx")
        else:
            if not g.get("tc"):
                out.append("truecolour")
            if not g.get("layer"):
                out.append("layer")
    return out


def _why(feature: str, hello: dict) -> str:
    if feature == "keys":
        return "the client has no key input (started without a keyboard, or with --no-keys)" if hello.get("caps") \
            else "the client does not own its console (a --view client)"
    if feature == "bell":
        return "this client is older than the bell (update it)"
    if feature == "vtlock":
        return "this client is older than the setting and locks Ctrl-Alt-Fn unless its client.conf says lock_vt = no (update it)"
    if feature == "gfx":
        why = hello.get("gfx_error")
        return f"the client reported: {why}" if isinstance(why, str) and why else "the client offered no framebuffer"
    return "the framebuffer or console of this device does not allow it"


def assess(hello: dict, server: dict[str, str] | None, wants: set[str] | frozenset[str] = frozenset()) -> dict[str, Any]:
    """Status of one display: ``{"status", "label", "outdated", "client_*", "server_*", "missing", "changes"}``.
    ``wants``: what the display's settings ask for (``wanted``); features outside it are never "missing"."""
    client_ver = parse_version(hello.get("client"))
    missing = missing_features(hello, wants) if hello else []
    sha = hello.get("sha256")
    doc: dict[str, Any] = {"client_version": ".".join(map(str, client_ver)) if client_ver else None,
                           "client_sha256": sha, "client_build": hello.get("build"),
                           "server_version": server["version"] if server else None,
                           "server_build": server["build"] if server else None,
                           "missing": missing, "changes": []}
    if server is None or not hello or not isinstance(sha, str):
        status = UNKNOWN
    elif sha == server["sha256"]:
        status = FEATURES if missing else UP_TO_DATE
    else:
        sv = parse_version(server["version"])
        status = NEWER if client_ver and sv and client_ver > sv else UPDATE
    doc["status"], doc["label"] = status, LABELS[status]
    doc["outdated"] = status in (UPDATE, UNKNOWN) and bool(hello) and server is not None
    if server is not None and hello:
        if status == UPDATE:
            was = doc["client_build"] or f"{doc['client_version'] or '?'}+{sha[:12]}"
            doc["changes"].append(f"client build {was} → {server['build']}")
        elif status == UNKNOWN:
            doc["changes"].append(f"client {doc['client_version'] or '?'} → {server['build']} (this client is too old "
                                  "to report its build)")
        doc["changes"] += [f"lacks {FEATURE_TEXT[m]}: {_why(m, hello)}" for m in missing]
    return doc


def upgrade_command(url: str | None, installer_sha256: str | None = None) -> str | None:
    """The copy-paste upgrade, with this server's own URL (one line per step). ``curl -k`` skips the certificate
    check, so the checksum line (as in the Add display command) verifies the download. Config, key and pin stay."""
    if not url:
        return None
    check = f'echo "{installer_sha256}  ttywall-client-install.sh" | sha256sum -c\n' if installer_sha256 else ""
    return (f"curl -fsSLk -o ttywall-client-install.sh {url}/client/install.sh\n{check}"
            f"sudo sh ttywall-client-install.sh --upgrade")
