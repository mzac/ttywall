"""Configuration: YAML loading, JSON Schema validation, typed access.

Bad config raises ``ConfigError`` (``load_config_or_exit`` prints it and exits
with status 2): never a half-running dashboard. Secrets are NOT read at load
time: call ``get_secret(section, "password")`` when needed, which resolves
``password_file`` / ``password_env`` lazily (plain ``password:`` literals are
deliberately not accepted for secrets).
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import jsonschema
import yaml

from ttywall.core.severity import Severity
from ttywall.core.state import FlashPolicy, ProblemsPolicy


class ConfigError(Exception):
    """Invalid or unreadable configuration (message is safe to print)."""


_DURATION_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$")
_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(value: Any) -> float:
    """``90``, ``"90"``, ``"30s"``, ``"5m"``, ``"24h"``, ``"2d"`` -> seconds."""
    if isinstance(value, bool):
        raise ConfigError(f"invalid duration: {value!r}")
    if isinstance(value, (int, float)):
        if value < 0:
            raise ConfigError(f"negative duration: {value!r}")
        return float(value)
    if isinstance(value, str):
        m = _DURATION_RE.match(value)
        if m:
            return float(m.group(1)) * _UNITS[m.group(2)]
    raise ConfigError(f"invalid duration: {value!r}")


def parse_listen(value: str, default_port: int) -> tuple[str, int]:
    """``"0.0.0.0:2222"``, ``"[::]:2222"``, ``":2222"``, ``"host"``."""
    v = value.strip()
    if v.startswith("["):
        host, _, rest = v[1:].partition("]")
        port = rest.lstrip(":")
    elif v.count(":") == 1:
        host, _, port = v.partition(":")
    else:
        host, port = v, ""
    try:
        return host or "0.0.0.0", int(port) if port else default_port
    except ValueError:
        raise ConfigError(f"invalid listen address: {value!r}") from None


# ---- secrets ---------------------------------------------------------------------


def get_secret(section: Mapping[str, Any], name: str, *, required: bool = False) -> str | None:
    """Resolve secret ``name`` from ``<name>_file`` or ``<name>_env`` of a
    config section, at call time. Returns None when neither key is present and
    ``required`` is False. Never includes secret values in error messages."""
    f = section.get(f"{name}_file")
    e = section.get(f"{name}_env")
    if f is not None:
        try:
            return Path(str(f)).read_text(encoding="utf-8").rstrip("\r\n")
        except OSError as ex:
            raise ConfigError(f"cannot read {name}_file {f!r}: {ex.strerror}") from None
    if e is not None:
        val = os.environ.get(str(e))
        if val is None:
            raise ConfigError(f"environment variable {e!r} (for {name}_env) is not set")
        return val
    if required:
        raise ConfigError(f"missing secret: set {name}_file or {name}_env")
    return None


def get_value(section: Mapping[str, Any], name: str, default: str | None = None) -> str | None:
    """Like get_secret but a literal ``<name>`` is also accepted (for values
    that are not secret, such as user names)."""
    if name in section:
        return str(section[name])
    v = get_secret(section, name)
    return default if v is None else v


# ---- schema ----------------------------------------------------------------------

_DURATION = {
    "oneOf": [
        {"type": "number", "minimum": 0},
        {"type": "string", "pattern": r"^\s*\d+(\.\d+)?\s*[smhd]?\s*$"},
    ]
}
_SEVERITY = {"enum": ["ok", "info", "warn", "crit", "unknown"]}
_SECRET_REF = {"type": "string", "minLength": 1}

CONFIG_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "$defs": {"duration": _DURATION, "severity": _SEVERITY},
    "properties": {
        "server": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "ssh": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "listen": {"type": "string"},
                        "host_key_file": {"type": "string"},
                    },
                },
                "http": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"listen": {"type": "string"}},
                },
                "timezone": {"type": "string"},
                "theme": {"enum": ["dark16"]},
                "max_viewers": {"type": "integer", "minimum": 1},
                "state_file": {"type": "string"},
            },
        },
        "timezone": {"type": "string"},
        "plugin_dirs": {"type": "array", "items": {"type": "string"}},
        "displays": {
            "type": "object",
            "propertyNames": {"pattern": r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"},
            "additionalProperties": {
                "type": "object",
                "required": ["public_key"],
                "additionalProperties": False,
                "properties": {
                    "public_key": {
                        "type": "string",
                        "pattern": r"^(ssh-|ecdsa-|sk-)\S+\s+\S+(\s.*)?$",
                    },
                    "pages": {"type": "array", "items": {"type": "string"}},
                    "rotate": {"$ref": "#/$defs/duration"},
                },
            },
        },
        "mqtt": {
            "type": "object",
            "required": ["host"],
            "additionalProperties": False,
            "properties": {
                "host": {"type": "string", "minLength": 1},
                "port": {"type": "integer", "minimum": 1, "maximum": 65535},
                "tls": {"type": "boolean"},
                "ca_file": {"type": "string"},
                "username": {"type": "string"},
                "username_file": _SECRET_REF,
                "username_env": _SECRET_REF,
                "password_file": _SECRET_REF,
                "password_env": _SECRET_REF,
                "discovery_prefix": {"type": "string", "minLength": 1},
                "instance": {"type": "string", "pattern": r"^[A-Za-z0-9_-]+$"},
            },
        },
        "problems": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "ack_ttl": {"$ref": "#/$defs/duration"},
                "mute_default": {"$ref": "#/$defs/duration"},
                "mute_max": {"$ref": "#/$defs/duration"},
                "flash_decay": {"$ref": "#/$defs/duration"},
                "stale_factor": {"type": "number", "exclusiveMinimum": 0},
                "flash": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "crit": {"enum": ["until_ack", "none"]},
                        "warn": {"enum": ["until_ack", "none"]},
                        "unknown": {"enum": ["until_ack", "none"]},
                    },
                },
            },
        },
        "plugins": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id", "type"],
                "properties": {
                    "id": {"type": "string", "pattern": r"^[A-Za-z0-9_-]+$"},
                    "type": {"type": "string", "minLength": 1},
                    "interval": {"$ref": "#/$defs/duration"},
                },
                # remaining keys are validated by the plugin's own config_schema
                "additionalProperties": True,
            },
        },
        "rules": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["match"],
                "additionalProperties": False,
                "properties": {
                    "match": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "source": {"type": "string"},
                            "key": {"type": "string"},
                            "labels": {
                                "type": "object",
                                "additionalProperties": {"type": "string"},
                            },
                        },
                    },
                    "action": {"enum": ["ignore"]},
                    "cap": {"$ref": "#/$defs/severity"},
                    "raise": {"$ref": "#/$defs/severity"},
                    "rename": {"type": "string"},
                    "for": {"$ref": "#/$defs/duration"},
                },
                "anyOf": [
                    {"required": ["action"]},
                    {"required": ["cap"]},
                    {"required": ["raise"]},
                    {"required": ["rename"]},
                    {"required": ["for"]},
                ],
            },
        },
        "pages": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string"},
                    "grid": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "cols": {"type": "integer", "minimum": 1},
                            "rows": {"type": "integer", "minimum": 1},
                        },
                    },
                    "boxes": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["widget", "at"],
                            "additionalProperties": False,
                            "properties": {
                                "widget": {"type": "string", "minLength": 1},
                                "at": {
                                    "type": "array",
                                    "minItems": 4,
                                    "maxItems": 4,
                                    "items": {"type": "integer", "minimum": 0},
                                },
                                "title": {"type": "string"},
                                "options": {"type": "object"},
                            },
                        },
                    },
                },
            },
        },
    },
}

_VALIDATOR = jsonschema.Draft202012Validator(CONFIG_SCHEMA)


# ---- typed config ----------------------------------------------------------------


@dataclass(frozen=True)
class DisplayConfig:
    id: str
    public_key: str
    pages: tuple[str, ...] = ()  # empty = all pages in config order
    rotate: float = 0.0  # seconds, 0 = only on command


@dataclass(frozen=True)
class PluginConfig:
    id: str
    type: str
    raw: Mapping[str, Any]  # the whole entry, for the plugin to validate/read


@dataclass
class Config:
    raw: Mapping[str, Any]
    path: Path | None = None
    ssh_host: str = "0.0.0.0"
    ssh_port: int = 2222
    host_key_file: str | None = None
    http_host: str = "0.0.0.0"
    http_port: int = 8080
    timezone: str = "UTC"
    theme: str = "dark16"
    max_viewers: int = 8
    state_file: str | None = None
    plugin_dirs: tuple[str, ...] = ()
    displays: dict[str, DisplayConfig] = field(default_factory=dict)
    mqtt: Mapping[str, Any] | None = None
    problems: ProblemsPolicy = field(default_factory=ProblemsPolicy)
    plugins: list[PluginConfig] = field(default_factory=list)
    rules: list[Mapping[str, Any]] = field(default_factory=list)
    pages: Mapping[str, Any] = field(default_factory=dict)

    def page_names_for(self, display_id: str) -> list[str]:
        d = self.displays.get(display_id)
        if d is not None and d.pages:
            return list(d.pages)
        return list(self.pages)


def _fmt_error(e: jsonschema.ValidationError) -> str:
    path = ".".join(str(p) for p in e.absolute_path) or "(top level)"
    if e.validator == "additionalProperties":
        msg = e.message  # names the unexpected keys
    elif e.validator in ("anyOf", "oneOf"):
        msg = "does not match any allowed form"
    else:
        msg = e.message
    return f"{path}: {msg}"


def validate_dict(data: Any) -> None:
    """Raise ConfigError listing every schema violation."""
    errors = sorted(_VALIDATOR.iter_errors(data), key=lambda e: list(map(str, e.absolute_path)))
    if errors:
        # never echo values (they may be secrets): messages from jsonschema can
        # contain the offending instance, so cut them down
        lines = [_scrub(_fmt_error(e)) for e in errors[:20]]
        more = f"\n  ... and {len(errors) - 20} more" if len(errors) > 20 else ""
        raise ConfigError("invalid configuration:\n  " + "\n  ".join(lines) + more)


def _scrub(msg: str) -> str:
    return msg if len(msg) <= 160 else msg[:157] + "..."


def build_config(data: Mapping[str, Any], path: Path | None = None) -> Config:
    """Validate ``data`` and build a typed Config."""
    if data is None:
        data = {}
    if not isinstance(data, Mapping):
        raise ConfigError("configuration must be a YAML mapping")
    validate_dict(data)
    server = data.get("server", {})
    ssh_host, ssh_port = parse_listen(server.get("ssh", {}).get("listen", "0.0.0.0:2222"), 2222)
    http_host, http_port = parse_listen(server.get("http", {}).get("listen", "0.0.0.0:8080"), 8080)

    pages = dict(data.get("pages", {}))
    displays: dict[str, DisplayConfig] = {}
    for did, d in data.get("displays", {}).items():
        names = tuple(d.get("pages", ()))
        for n in names:
            if n not in pages:
                raise ConfigError(f"displays.{did}.pages: unknown page {n!r}")
        displays[did] = DisplayConfig(
            id=did,
            public_key=d["public_key"].strip(),
            pages=names,
            rotate=parse_duration(d.get("rotate", 0)),
        )

    seen: set[str] = set()
    plugins: list[PluginConfig] = []
    for p in data.get("plugins", []):
        if p["id"] in seen:
            raise ConfigError(f"plugins: duplicate id {p['id']!r}")
        seen.add(p["id"])
        plugins.append(PluginConfig(id=p["id"], type=p["type"], raw=p))

    for name, page in pages.items():
        grid = page.get("grid", {})
        gc, gr = grid.get("cols", 12), grid.get("rows", 12)
        for i, box in enumerate(page.get("boxes", [])):
            x, y, w, h = box["at"]
            if w < 1 or h < 1 or x + w > gc or y + h > gr:
                raise ConfigError(f"pages.{name}.boxes.{i}.at: outside the {gc}x{gr} grid or empty")

    return Config(
        raw=data,
        path=path,
        ssh_host=ssh_host,
        ssh_port=ssh_port,
        host_key_file=server.get("ssh", {}).get("host_key_file"),
        http_host=http_host,
        http_port=http_port,
        timezone=server.get("timezone") or data.get("timezone") or "UTC",
        theme=server.get("theme", "dark16"),
        max_viewers=server.get("max_viewers", 8),
        state_file=server.get("state_file"),
        plugin_dirs=tuple(data.get("plugin_dirs", ())),
        displays=displays,
        mqtt=data.get("mqtt"),
        problems=_problems_policy(data.get("problems", {})),
        plugins=plugins,
        rules=list(data.get("rules", [])),
        pages=pages,
    )


def _problems_policy(p: Mapping[str, Any]) -> ProblemsPolicy:
    pol = ProblemsPolicy()
    if "ack_ttl" in p:
        pol.ack_ttl = parse_duration(p["ack_ttl"])
    if "mute_default" in p:
        pol.mute_default = parse_duration(p["mute_default"])
    if "mute_max" in p:
        pol.mute_max = parse_duration(p["mute_max"])
    if "stale_factor" in p:
        pol.stale_factor = float(p["stale_factor"])
    flash = FlashPolicy()
    for name, mode in p.get("flash", {}).items():
        flash.modes[Severity.parse(name)] = mode
    if "flash_decay" in p:
        flash.flash_decay = parse_duration(p["flash_decay"])
    pol.flash = flash
    return pol


def load_config(path: str | os.PathLike[str]) -> Config:
    """Read, parse, validate. Raises ConfigError with a printable message."""
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError(f"cannot read config {str(p)!r}: {e.strerror}") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark else ""
        raise ConfigError(f"{str(p)!r} is not valid YAML{where}") from None
    return build_config(data if data is not None else {}, p)


def load_config_or_exit(path: str | os.PathLike[str]) -> Config:
    try:
        return load_config(path)
    except ConfigError as e:
        print(f"ttywall: config error: {e}", file=sys.stderr)
        raise SystemExit(2) from None
