"""Process settings (3.5): environment variables, flags and the ``server:`` block of
the bootstrap file. Never stored in the settings database and never editable in
the web interface."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import yaml

from ttywall.core import yamlload

from ttywall.config import ConfigError, validate_dict

DEFAULT_CONFIG = "/config/ttywall.yaml"
DEFAULT_DATA_DIR = "/data"


@dataclass
class ProcessSettings:
    data_dir: str | None = None  # None: in-memory store, nothing persists
    config_path: str | None = None
    server: dict[str, Any] = field(default_factory=dict)  # the file's server: block, env applied
    plugin_dirs: tuple[str, ...] = ()
    readonly: bool = False  # TTYWALL_CONFIG_READONLY: enforced on every configuration write of the web interface (M10)
    legacy_state_file: str | None = None  # server.state_file: imported once, then renamed
    # Read here so that M7/M8 (web, display API) only consume them. None = variable not set.
    https_listen: str | None = None  # TTYWALL_HTTPS_LISTEN ("" disables)
    tls_cert_file: str | None = None  # TTYWALL_TLS_CERT_FILE
    tls_key_file: str | None = None  # TTYWALL_TLS_KEY_FILE
    trusted_proxies: tuple[str, ...] = ()  # TTYWALL_TRUSTED_PROXIES (CIDRs) or server.trusted_proxies
    # TTYWALL_ALLOWED_HOSTS (comma/space list of host names): while the default administrator password is unchanged,
    # sign-in is accepted only for an IP literal, localhost or one of these (DNS rebinding on a fresh install)
    allowed_hosts: tuple[str, ...] = ()
    admin_password_file: str | None = None  # TTYWALL_ADMIN_PASSWORD_FILE
    # TTYWALL_ADMIN_PASSWORD: a secret, so never in repr()/logs
    admin_password: str | None = field(default=None, repr=False)
    ha_mode: str = "auto"  # TTYWALL_HA_MODE: auto | true | false


def read_bootstrap(path: str | os.PathLike[str] | None) -> dict[str, Any] | None:
    """Parse and validate the bootstrap file. None when no file is configured.
    Raises ConfigError (message safe to print) for an unreadable or invalid file."""
    if path is None:
        return None
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read config {str(p)!r}: {e.strerror}") from None
    try:
        data = yamlload.load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark else ""
        raise ConfigError(f"{str(p)!r} is not valid YAML{where}") from None
    if data is None:
        data = {}
    if not isinstance(data, Mapping):
        raise ConfigError("configuration must be a YAML mapping")
    validate_dict(data)
    return dict(data)


def resolve_config_path(flag: str | None, env: Mapping[str, str] | None = None) -> str | None:
    """``--config`` flag, else ``TTYWALL_CONFIG``, else /config/ttywall.yaml if it exists."""
    env = os.environ if env is None else env
    if flag:
        return flag
    if env.get("TTYWALL_CONFIG"):
        return env["TTYWALL_CONFIG"]
    return DEFAULT_CONFIG if os.path.exists(DEFAULT_CONFIG) else None


def resolve_data_dir(server: Mapping[str, Any], env: Mapping[str, str] | None = None,
                     flag: str | None = None) -> str | None:
    env = os.environ if env is None else env
    if flag:
        return flag
    if env.get("TTYWALL_DATA_DIR"):
        return env["TTYWALL_DATA_DIR"]
    sf = server.get("state_file")
    if sf:
        return os.path.dirname(os.path.abspath(sf))
    if os.path.isdir(DEFAULT_DATA_DIR) and os.access(DEFAULT_DATA_DIR, os.W_OK):
        return DEFAULT_DATA_DIR
    return None


def process_settings(data: Mapping[str, Any] | None, config_path: str | None,
                     env: Mapping[str, str] | None = None, data_dir_flag: str | None = None) -> ProcessSettings:
    env = os.environ if env is None else env
    data = data or {}
    server = {k: (dict(v) if isinstance(v, Mapping) else v) for k, v in dict(data.get("server", {})).items()}
    if env.get("TTYWALL_HTTP_LISTEN"):
        server.setdefault("http", {})["listen"] = env["TTYWALL_HTTP_LISTEN"]
    if env.get("TTYWALL_HTTPS_LISTEN") is not None:
        server.setdefault("https", {})["listen"] = env["TTYWALL_HTTPS_LISTEN"]  # "" disables the TLS listener
    if env.get("TTYWALL_SSH_LISTEN"):  # the optional pty viewer is off unless this (or server.ssh.listen) is set
        server.setdefault("ssh", {})["listen"] = env["TTYWALL_SSH_LISTEN"]
    proxies = env.get("TTYWALL_TRUSTED_PROXIES")
    trusted = ([p for p in proxies.replace(",", " ").split() if p] if proxies is not None
               else list(server.get("trusted_proxies", ())))
    hosts = tuple(h.lower().rstrip(".") for h in env.get("TTYWALL_ALLOWED_HOSTS", "").replace(",", " ").split() if h)
    https = env.get("TTYWALL_HTTPS_LISTEN")
    if https is None and isinstance(server.get("https"), Mapping):
        https = server["https"].get("listen")
    dirs = list(data.get("plugin_dirs", ()))
    dirs += [d for d in env.get("TTYWALL_PLUGIN_DIRS", "").split(os.pathsep) if d]
    return ProcessSettings(
        data_dir=resolve_data_dir(server, env, data_dir_flag),
        config_path=config_path,
        server=server,
        plugin_dirs=tuple(dirs),
        readonly=env.get("TTYWALL_CONFIG_READONLY", "").lower() in ("1", "true", "yes"),
        legacy_state_file=server.get("state_file"),
        https_listen=https,
        tls_cert_file=env.get("TTYWALL_TLS_CERT_FILE") or None,
        tls_key_file=env.get("TTYWALL_TLS_KEY_FILE") or None,
        trusted_proxies=tuple(trusted),
        allowed_hosts=hosts,
        admin_password_file=env.get("TTYWALL_ADMIN_PASSWORD_FILE") or None,
        admin_password=env.get("TTYWALL_ADMIN_PASSWORD") or None,
        ha_mode=(env.get("TTYWALL_HA_MODE") or "auto").lower(),
    )
