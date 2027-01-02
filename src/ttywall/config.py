"""Configuration: YAML loading, JSON Schema validation, typed access.

Bad config raises ``ConfigError`` (``load_config_or_exit`` prints it and exits
with status 2): never a half-running dashboard. Secrets are NOT read at load
time: call ``get_secret(section, "password")`` when needed, which resolves
``password_file`` / ``password_env`` lazily (plain ``password:`` literals are
deliberately not accepted for secrets).
"""

from __future__ import annotations

import functools
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

import jsonschema
import yaml

from ttywall.core import yamlload

from ttywall.core.dashboards import FONT_NAME, Dashboard, _bindings, _goto_key, parse_dashboard
from ttywall.core.keyboard import KeyBinding
from ttywall.core import walls as _walls
from ttywall.core.walls import SCHEMA as _WALLS_SCHEMA, Wall
from ttywall.core.screensaver import SCHEMA as _SCREENSAVER_SCHEMA, STYLE_SCHEMA as _SS_STYLE, ScreensaverConfig, parse as parse_screensaver
from ttywall.core.schedules import DAYS, HHMM, Schedule, normalise_set, parse_schedule
from ttywall.core.severity import Severity
from ttywall.core.state import DisplayAlertPolicy, FlashPolicy, ProblemsPolicy, SourceAlertPolicy


class ConfigError(Exception):
    """Invalid or unreadable configuration (message is safe to print).

    ``path`` (when known) is where in the document the first refused value sits, as the segments of the path
    (``("plugins", 0, "interval")``); the web interface turns it into ``error.field``."""

    def __init__(self, *args: Any, path: tuple[Any, ...] | None = None) -> None:
        super().__init__(*args)
        self.path = tuple(path) if path else None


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
# custom keys (#155): the shapes and the reserved names are checked by core.keyboard.parse_bindings (with reasons)
_KEYS_SCHEMA = {"type": "object", "maxProperties": 64,
                "additionalProperties": {"oneOf": [{"type": "string", "minLength": 1, "maxLength": 200},
                                                   {"type": "object", "maxProperties": 1}]}}

_GOTO_KEY_SCHEMA = {"type": "string", "maxLength": 3}  # #273: checked by core.keyboard.parse_goto_key (with reasons)

_SEVERITY = {"enum": ["ok", "info", "warn", "crit", "unknown"]}
_SECRET_REF = {"type": "string", "minLength": 1}

_FLASH_MODE = {
    "oneOf": [
        {"enum": ["until_ack", "none"]},
        {"type": "object", "required": ["calm_after"], "additionalProperties": False,
         "properties": {"calm_after": {"$ref": "#/$defs/duration"}}},  # flash, then solid after this long
    ]
}
_FLASH = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"crit": _FLASH_MODE, "warn": _FLASH_MODE, "unknown": _FLASH_MODE},
}

# #11: header clock overrides of a dashboard or a display (the keys of ``general.header_*`` without the prefix)
_HEADER = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "clock": {"type": "string", "enum": ["left", "center", "right", "off"]},
        "date": {"type": "boolean"}, "seconds": {"type": "boolean"}, "spinner": {"type": "boolean"},
    },
}

# #11: one cell of a dashboard's KPI strip: a value spec of the core ``value`` widget (render/valuewidget.py)
_KPI_CELL = {
    "type": "object", "additionalProperties": False, "required": ["source"],
    "anyOf": [{"required": ["fact"]}, {"required": ["item"]}],
    "properties": {
        "source": {"type": "string", "minLength": 1}, "label": {"type": "string", "maxLength": 24},
        "fact": {"type": "string"}, "item": {"type": "string"}, "unit": {"type": "string", "maxLength": 8},
        "digits": {"type": "integer", "minimum": 0, "maximum": 6}, "format": {"enum": ["plain", "compact"]},
        "trend": {"type": "boolean"},
        "thresholds": {"type": "object", "additionalProperties": False,
                       "properties": {"warn": {"type": "number"}, "crit": {"type": "number"},
                                      "direction": {"enum": ["above", "below"]}}},
    },
}

CONFIG_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "$defs": {"duration": _DURATION, "severity": _SEVERITY, "flash": _FLASH, "header": _HEADER},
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
                "https": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"listen": {"type": "string"}},
                },
                "mdns": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"enabled": {"type": "boolean"}, "name": {"type": "string", "minLength": 1},
                                   "interface": {"type": "string"}},
                },
                "trusted_proxies": {"type": "array", "items": {"type": "string"}},
                "timezone": {"type": "string"},
                "theme": {"type": "string", "minLength": 1},
                "max_viewers": {"type": "integer", "minimum": 1},
                "state_file": {"type": "string"},
            },
        },
        "timezone": {"type": "string"},
        "general": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "timezone": {"type": "string"},
                "time_format": {"type": "string", "enum": ["24h", "12h"]},
                # header clock (17.7): position, date, seconds, activity spinner
                "header_clock": {"type": "string", "enum": ["left", "center", "right", "off"]},
                "header_date": {"type": "boolean"},
                "header_seconds": {"type": "boolean"},
                "header_spinner": {"type": "boolean"},
                "instance": {"type": "string", "pattern": r"^[A-Za-z0-9_-]+$"},
                # displays may use plain http/ws (off by default: the API key would travel in clear)
                "allow_plaintext_displays": {"type": "boolean"},
                # #445: the built-in `self` source (id `self`) exists on every installation; false removes it
                "self_source": {"type": "boolean"},
                # #274: the MCP endpoint /mcp for AI assistants (API tokens); off by default
                "mcp": {"type": "boolean"},
                # web sign-in sessions (14.2): end after this many days without use / after this many days at most
                "session_idle_days": {"type": "number", "exclusiveMinimum": 0, "maximum": 365},
                "session_absolute_days": {"type": "number", "exclusiveMinimum": 0, "maximum": 3650},
                # sign-in from an authenticating reverse proxy's headers (14.4); off by default, believed only from
                # peers inside TTYWALL_TRUSTED_PROXIES
                "proxy_signin": {
                    "type": "object",
                    "additionalProperties": False,
                    # turned on without a user header it would do nothing: refuse that instead
                    "if": {"properties": {"enabled": {"const": True}}, "required": ["enabled"]},
                    "then": {"required": ["user_header"]},
                    "properties": {
                        "enabled": {"type": "boolean"},
                        "user_header": {"type": "string", "pattern": r"^[A-Za-z0-9-]{1,64}$"},
                        "groups_header": {"type": "string", "pattern": r"^[A-Za-z0-9-]{0,64}$"},
                        "groups_separator": {"type": "string", "minLength": 1, "maxLength": 3},
                        "admin_groups": {"type": "array", "maxItems": 64, "items": {"type": "string", "minLength": 1, "maxLength": 128}},
                        "viewer_groups": {"type": "array", "maxItems": 64, "items": {"type": "string", "minLength": 1, "maxLength": 128}},
                    },
                },
                # OpenID Connect sign-in (14.4); off by default. The client secret is the write-only secret
                # settings/general/oidc_client_secret
                "oidc": {
                    "type": "object",
                    "additionalProperties": False,
                    "if": {"properties": {"enabled": {"const": True}}, "required": ["enabled"]},
                    "then": {"required": ["issuer", "client_id"]},
                    "properties": {
                        "enabled": {"type": "boolean"},
                        "issuer": {"type": "string", "pattern": r"^https?://[^\s/?#]+[^\s?#]*$", "maxLength": 512},
                        "client_id": {"type": "string", "minLength": 1, "maxLength": 256},
                        "scopes": {"type": "string", "maxLength": 256},
                        "groups_claim": {"type": "string", "minLength": 1, "maxLength": 128},
                        "admin_groups": {"type": "array", "maxItems": 64, "items": {"type": "string", "minLength": 1, "maxLength": 256}},
                        "viewer_groups": {"type": "array", "maxItems": 64, "items": {"type": "string", "minLength": 1, "maxLength": 256}},
                        "create_users": {"type": "boolean"},
                        "redirect_url": {"type": "string", "pattern": r"^https?://[^\s]+$", "maxLength": 512},
                        "button_label": {"type": "string", "maxLength": 60},
                    },
                },
                # file holding the /metrics bearer token (same as TTYWALL_METRICS_TOKEN_FILE)
                "metrics_token_file": {"type": "string", "maxLength": 512},
            },
        },
        "plugin_dirs": {"type": "array", "items": {"type": "string"}},
        "displays": {
            "type": "object",
            "propertyNames": {"pattern": r"^[A-Za-z0-9][A-Za-z0-9_.-]*$"},
            "additionalProperties": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "pages": {"type": "array", "items": {"type": "string"}},
                    "rotate": {"$ref": "#/$defs/duration"},
                    "dashboard": {"type": "string", "minLength": 1},
                    "font": {"type": "string", "pattern": FONT_NAME.pattern},
                    "theme": {"type": "string", "minLength": 1},
                    "header": {"$ref": "#/$defs/header"},  # #11: header clock overrides of this display
                    "schedules": {"type": "boolean"},
                    # D26: graphics is an option, never the default
                    "mode": {"enum": ["text", "graphics"]},
                    "games": {"enum": ["on", "off", True, False]},  # #604: off (the default) = game pages are left out here
                    "night": {"enum": ["off", "red", False]},  # #799: the red night look; default off (False: a bare YAML off)
                    "brightness": {"type": "integer", "minimum": 10, "maximum": 100},  # #799: percent of the picture's brightness
                    "messages": {"enum": ["banner", "widget-only", "off"]},  # #130: how the message board shows here
                    "jitter": {"type": "boolean"},  # #85: move the picture one cell every hour (burn-in); default off
                    "motion": {"type": "boolean"},  # #562: pixel boxes may animate (graphics displays); default on
                    "lock_vt": {"type": "boolean"},  # #272: refuse console switching (Ctrl-Alt-Fn) on this display; default off
                    "bell": {"enum": ["off", "once", "repeat"]},  # #135: ring the console bell when a problem turns critical
                    "bell_quiet": {  # #256: quiet hours: between from and to (server time zone) the bell is off, or down to once
                        "type": "object", "additionalProperties": False,
                        "properties": {"from": {"type": "string"}, "to": {"type": "string"}, "mode": {"enum": ["off", "once"]}},
                    },
                    "bell_pattern": {  # #543: how it rings: BELs per ring (1-5), seconds between repeats, repeats per episode
                        "type": "object", "additionalProperties": False,
                        "properties": {"count": {"type": "integer", "minimum": 1, "maximum": 5},
                                       "every": {"type": "integer", "minimum": 10, "maximum": 3600},
                                       "max": {"type": "integer", "minimum": 1, "maximum": 50}},
                    },
                    "screensaver": _SCREENSAVER_SCHEMA,  # #89: off by default
                    "fps": {"type": "integer", "minimum": 5, "maximum": 20},
                    "bandwidth": {"type": "number", "minimum": 50, "maximum": 100000},  # kB/s the display may use
                    "keyboard": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "mode": {"enum": ["off", "navigate", "operate"]},
                            "hints": {"enum": ["auto", "always", "off"]},
                            "idle": {"$ref": "#/$defs/duration"},
                            "hold": {"$ref": "#/$defs/duration"},
                            "wake": {"type": "boolean"},
                            "wake_for": {"$ref": "#/$defs/duration"},
                            "dashboards": {"type": "array", "maxItems": 64,
                                           "items": {"type": "string", "minLength": 1, "maxLength": 200}},
                            "keys": _KEYS_SCHEMA,
                            "goto_key": _GOTO_KEY_SCHEMA,
                        },
                    },
                },
            },
        },
        "dashboards": {
            "type": "object",
            "propertyNames": {"pattern": r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$"},
            "additionalProperties": {
                "type": "object",
                "required": ["pages"],
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string"},
                    "pages": {"type": "array", "minItems": 1, "items": {"type": "string"}},
                    "every": {"$ref": "#/$defs/duration"},
                    "dwell": {"type": "object", "additionalProperties": {"$ref": "#/$defs/duration"}},
                    "rotate_pages": {"type": "array", "items": {"type": "string"}},
                    "hold_on_problem": {"type": "boolean"},
                    "screensaver": _SS_STYLE,  # #556: the saver of displays that set none themselves
                    "theme": {"type": "string", "minLength": 1},
                    "keys": _KEYS_SCHEMA,
                    "goto_key": _GOTO_KEY_SCHEMA,
                    "header": {"$ref": "#/$defs/header"},  # #11: header clock overrides of this dashboard
                    "kpi": {"type": "array", "maxItems": 8, "items": _KPI_CELL},  # #11: KPI header strip fed by facts
                },
            },
        },
        "themes": {
            "type": "object",
            "propertyNames": {"pattern": r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$"},
            "additionalProperties": {"type": "object"},  # palette, roles, lines: checked by render.themes
        },
        "schedules": {
            "type": "object",
            "propertyNames": {"pattern": r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$"},
            "additionalProperties": {
                "type": "object",
                "required": ["start", "end", "set"],
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string"},
                    "displays": {"type": "array", "items": {"type": "string"}},
                    "days": {"type": "array", "items": {"enum": list(DAYS)}, "uniqueItems": True},
                    "start": {"type": "string", "pattern": HHMM.pattern},
                    "end": {"type": "string", "pattern": HHMM.pattern},
                    "set": {
                        "type": "object",
                        "minProperties": 1,
                        "additionalProperties": False,
                        "properties": {
                            "screen": {"oneOf": [{"type": "boolean"}, {"enum": ["on", "off"]}]},
                            "dashboard": {"type": "string", "minLength": 1},
                            "page": {"type": "string", "minLength": 1},
                            "theme": {"type": "string", "minLength": 1},
                            "rotate": {"type": "boolean"},
                            "flash": {"type": "boolean"},
                            "screensaver": _SS_STYLE,
                            "night": {"enum": ["off", "red", False]},
                            "brightness": {"type": "integer", "minimum": 10, "maximum": 100},
                        },
                    },
                },
            },
        },
        "webhooks": {
            "type": "object",
            "propertyNames": {"pattern": r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$"},
            "additionalProperties": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "title": {"type": "string"},
                    "enabled": {"type": "boolean"},
                    "preset": {"type": "string"},
                    "secret_sha256": {"type": "string", "pattern": "^[0-9a-fA-F]{64}$"},
                    "allow_ips": {"type": "array", "items": {"type": "string"}},
                    "rate": {"type": "integer", "minimum": 1, "maximum": 600},
                    "rules": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "required": ["when", "do"],
                            "additionalProperties": False,
                            "properties": {
                                "name": {"type": "string"},
                                "when": {"oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
                                "displays": {"oneOf": [{"type": "string"}, {"type": "array", "items": {"type": "string"}}]},
                                "cooldown": {"type": ["string", "number"]},
                                "for": {"type": ["string", "number"]},
                                "do": {"type": "object"},
                            },
                        },
                    },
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
                "mute_max": {"$ref": "#/$defs/duration"},  # longest mute that can be set
                "mute_breakthrough": {"$ref": "#/$defs/duration"},  # a NEW crit breaks through a mute after this
                "flash_decay": {"$ref": "#/$defs/duration"},
                "stale_factor": {"type": "number", "exclusiveMinimum": 0},
                "flash": {"$ref": "#/$defs/flash"},
                "screen_signal": {"enum": ["border", "header", "none"]},
                "flash_rate": {"enum": [0.5, 1]},
                "flashing": {"type": "boolean"},
                "backups": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "enabled": {"type": "boolean"},
                        "warn_age": {"$ref": "#/$defs/duration"},
                        "crit_age": {"$ref": "#/$defs/duration"},
                        "jobs": {
                            "type": "array", "maxItems": 100,
                            "items": {"type": "object", "additionalProperties": False, "required": ["match"],
                                      "properties": {"match": {"type": "string", "minLength": 1, "maxLength": 80},
                                                     "warn_age": {"$ref": "#/$defs/duration"},
                                                     "crit_age": {"$ref": "#/$defs/duration"}}},
                        },
                    },
                },
                "sources": {
                    "type": "object",
                    "additionalProperties": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {"never_flash": {"type": "boolean"}, "flash": {"$ref": "#/$defs/flash"}},
                    },
                },
                "displays": {
                    "type": "object",
                    "additionalProperties": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {"never_flash": {"type": "boolean"},
                                       "screen_signal": {"enum": ["border", "header", "none"]}},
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
        "walls": _WALLS_SCHEMA,  # #134: a page across several displays; none unless declared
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
                    # #535: default border / title / fill of the boxes of this page (render/appearance.py DEFAULT_PROPS)
                    "appearance": {
                        "type": "object", "additionalProperties": False,
                        "properties": {
                            "border": {"enum": ["single", "double", "heavy", "rounded", "ascii", "dashed", "none"]},
                            "title": {"enum": ["left", "center", "hidden"]},
                            "fill": {"type": "boolean"},
                        },
                    },
                    "game": {"type": "object"},  # #604: a game page, e.g. {name: snake}; checked by core/games.normalise
                    "min_size": {  # below this size the page is skipped in rotation (17.1)
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {"cols": {"type": "integer", "minimum": 1},
                                       "rows": {"type": "integer", "minimum": 1}},
                    },
                    "graphics": {  # D26: the page is drawn as pixels on displays in graphics mode (text elsewhere)
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "scene": {"enum": ["radar", "cameras", "clock", "weather", "transit", "energy", "starlink", "satellites", "hfprop", "observatory", "tonight", "quakes", "photos", "icinga", "onthisday", "tides", "ships", "rooms", "gridmix", "scoreboard", "rivers", "prayer", "counter", "garden", "schoolday", "picture", "bikeshare", "launches", "birds", "museum", "household", "nowplaying", "makerspace", "wordwall", "seismo", "daypicture", "news"]},
                            "region": {"type": "string", "maxLength": 32},  # scene quakes (core/quakeopts.py)
                            # #813: scene scoreboard (core/scoreboardopts.py)
                            "board": {"type": "string", "maxLength": 40},
                            "operator": {"type": "boolean"},  # the operator strip (last entry, keys)
                            "hold": {"type": "boolean"},  # a running match keeps its page
                            "source": {"type": "string", "minLength": 1},
                            "period": {"type": "number", "minimum": 5, "maximum": 12},
                            "range": {"oneOf": [{"const": "auto"}, {"type": "number", "exclusiveMinimum": 0}]},
                            "phosphor": {"enum": ["p7", "green", "amber"]},
                            "clutter": {"type": "boolean"},
                            "labels": {"anyOf": [{"type": "boolean"}, {"enum": ["all", "moving", "watch", "off"]}]},  # text: ships
                            "ground": {"type": "boolean"},
                            "data": {"enum": ["plain", "atc"]},  # none: the look's own data block
                            "look": {"enum": ["atc", "tracker", "phosphor"]},  # radar: atc (default), tracker, phosphor (sweep)
                            "colour_by": {"enum": ["none", "altitude"]},  # radar: default altitude on tracker, none on atc
                            "icon": {"enum": ["plane", "dot"]},
                            "sweep": {"type": "boolean"},  # false: no beam and afterglow, steady blips, a picture only on change
                            "list_size": {"enum": ["small", "normal"]},  # the flight list on the right
                            "scope": {"enum": ["round", "square"]},  # square (default): fills the area left of a narrow panel
                            # #153: a map under the scope. vector = bundled Natural Earth/OurAirports lines (no
                            # network); tiles = raster XYZ tiles (default OpenStreetMap; the tile server sees the area)
                            "map": {"enum": ["none", "vector", "tiles", "detailed", "coarse"]},   # coarse: scene ships
                            # detailed = a local OpenStreetMap extract (Overpass download or map_file), cached
                            "map_detail": {"enum": ["low", "normal", "high"]},
                            "map_labels": {"type": "boolean"},
                            "map_refresh_days": {"type": "integer", "minimum": 1, "maximum": 365},
                            "overpass_url": {"type": "string", "maxLength": 512, "pattern": r"^https?://"},
                            "map_file": {"type": "string", "maxLength": 512},
                            "map_style": {"enum": ["phosphor", "color"]},
                            "map_tiles": {"type": "string", "maxLength": 512,
                                          "pattern": r"^https?://(?=.*\{z\})(?=.*\{x\})(?=.*\{y\})"},
                            "map_attribution": {"type": "string", "maxLength": 120},
                            "map_airports": {"type": "boolean"},
                            "map_brightness": {"type": "number", "minimum": 0, "maximum": 1},
                            # #150: scene cameras. Pictures of 1..9 cameras of camera sources (homeassistant, camera,
                            # protect); the pictures are fetched only while a display shows them
                            # an entry is "<source>/<camera>" or a mapping (per-camera settings, core/camentry.py)
                            "cameras": {"type": "array", "minItems": 1, "maxItems": 9,
                                        "items": {"type": ["string", "object"]}},
                            "layout": {"enum": ["auto", "1", "2x2", "3x3", "1+3", "custom", "fit", "fill", "pair", "frame", "collage",
                                                "polaroids", "filmstrip", "full", "earth"]},  # auto, fit and on: scene photos; full, earth: picture
                            # #815: scene picture (core/pictureopts.py): x, y, width, height in percent
                            "crop": {"type": "array", "minItems": 4, "maxItems": 4, "items": {"type": "number"}},
                            # #905: scene photos (core/photoopts.py)
                            "duration": {"type": "number", "minimum": 10, "maximum": 3600},
                            "order": {"enum": ["shuffle", "newest", "oldest", "chronological"]},
                            "caption": {"enum": ["none", "date"]},
                            "weather": {"type": "string", "maxLength": 64},   # layout frame, scenes tides, household
                            # #825: scene household (core/householdopts.py)
                            "transit": {"type": "string", "maxLength": 64},
                            "walk": {"type": "number", "minimum": 0, "maximum": 90},
                            "privacy": {"enum": ["source", "initials", "hidden"]},
                            # #810: scene rivers (core/riversopts.py)
                            "gauge": {"type": "string", "maxLength": 64},
                            "days": {"enum": [3, 5, 7]},
                            # #809: scene gridmix (core/gridmixopts.py)
                            "hero": {"enum": ["renewable", "wind_solar", "carbon"]},
                            "stack": {"type": "array", "maxItems": 14, "uniqueItems": True,
                                      "items": {"type": "string", "maxLength": 20}},
                            # #786: scene tides (core/tidesopts.py)
                            "marine": {"type": "string", "maxLength": 64},
                            "subtitle": {"type": "string", "maxLength": 40},
                            "height_unit": {"enum": ["m", "ft"]},
                            "beach_facing": {"anyOf": [{"type": "number", "minimum": 0, "maximum": 359}, {"const": ""}]},
                            "night_from": {"type": "string", "maxLength": 5},
                            "night_to": {"type": "string", "maxLength": 5},
                            # layout custom: the grid [columns, rows] the entries' ``at`` [x, y, w, h] are in cells of
                            "grid": {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "integer"}},
                            "fit": {"enum": ["fit", "fill"]},
                            "interval": {"type": "number", "minimum": 0.1, "maximum": 3600},   # below 0.5: needs video
                            "video": {"type": "boolean"},   # #283: 1-4 cameras, up to 10 pictures a second (opt-in)
                            "thumbnail": {"type": "boolean"},  # #283: half-block pictures on text displays (opt-in)
                            "captions": {"type": "boolean"},
                            "sharpen": {"type": "boolean"},
                            "resolution": {"enum": ["auto", "full", "half"]},
                            "tolerance": {"type": "integer", "minimum": 0, "maximum": 32},
                            # #164: scene clock (render/gfx/studioclock.py; the rules are in core/clockopts.py)
                            "style": {"enum": ["studio", "analog", "dashboard", "pro"]},   # clock: studio|analog; weather: dashboard|pro
                            "face": {"enum": ["round", "square"]},
                            "colour": {"enum": ["red", "amber", "green", "blue", "white"]},
                            "color": {"enum": ["red", "amber", "green", "blue", "white"]},
                            "seconds": {"anyOf": [{"enum": ["ring", "hand", "off"]}, {"const": False}]},
                            "date": {"type": "boolean"},
                            "tz": {"type": "string", "minLength": 1, "maxLength": 64},
                            "hour_format": {"enum": ["inherit", "24h", "12h"]},
                            "digits": {"type": "string", "maxLength": 20},
                            "seconds_ring": {"type": "string", "maxLength": 20},
                            "hour_markers": {"type": "string", "maxLength": 20},
                            "seconds_digits": {"anyOf": [{"type": "string", "maxLength": 20}, {"const": False}]},
                            "unlit": {"type": "string", "maxLength": 20},
                            "background": {"type": "string", "maxLength": 20},
                            "ampm": {"type": "string", "maxLength": 20},
                            "ghost": {"type": "boolean"},
                            "glow": {"type": "boolean"},
                            "tz_label": {"type": "boolean"},
                            "alerts": {"type": "boolean"},
                            "zones": {"type": "array", "maxItems": 4, "items": {"type": "object"}},
                            "lamps": {"type": "array", "maxItems": 4, "items": {"type": "object"}},
                            "countdown": {"type": "object"},
                            # #599: scene weather (render/gfx/weather.py; the rules are in core/weatheropts.py)
                            "forecast": {"type": "string", "minLength": 1, "maxLength": 64},
                            "fallback": {"anyOf": [{"type": "string", "minLength": 1, "maxLength": 64},
                                                   {"type": "array", "maxItems": 3,
                                                    "items": {"type": "string", "minLength": 1, "maxLength": 64}}]},
                            "title": {"type": "string", "maxLength": 40},
                            "forecast_label": {"type": "string", "maxLength": 24},
                            # #587: display units of the weather scene (core/wxunits.py)
                            "units": {"enum": ["metric", "imperial", "inherit"]},   # inherit: scene tides only
                            "temperature_unit": {"enum": ["c", "f"]},
                            "wind_unit": {"enum": ["kmh", "mph", "kn", "ms"]},
                            "pressure_unit": {"enum": ["hpa", "inhg", "mmhg"]},
                            "rain_unit": {"enum": ["mm", "in"]},
                            "distance_unit": {"enum": ["km", "mi"]},
                            # #742: scene transit (departure board; the rules are in core/transitopts.py)
                            "stops": {"type": "array", "maxItems": 20, "items": {"type": "string", "minLength": 1}},
                            # #743: scene energy (core/energyopts.py)
                            "px_per_kw": {"oneOf": [{"const": "auto"}, {"type": "number", "minimum": 1, "maximum": 200}]},
                            "latitude": {"type": "number", "minimum": -90, "maximum": 90},
                            "longitude": {"type": "number", "minimum": -180, "maximum": 180},
                            "wind_warn": {"type": "number", "minimum": 1, "maximum": 500},
                            "wind_alarm": {"type": "number", "minimum": 1, "maximum": 500},
                            "hours": {"enum": [6, 12, 24, 36, 48]},
                            "turn": {"type": "integer", "minimum": 5, "maximum": 120},   # scene rooms: page turn; news: seconds per lead story
                            # #826: scene seismo (core/seismoopts.py; hours is shared with tides)
                            "gain": {"anyOf": [{"const": "auto"}, {"type": "number", "minimum": 0}]},
                            "hazards": {"type": "string", "maxLength": 64},
                            # #823: scene makerspace (the rules are in core/makerspaceopts.py; subtitle as for tides)
                            "welcome": {"type": "string", "maxLength": 90},
                            "machines": {"type": "array", "maxItems": 24, "items": {"type": "object"}},
                            "calendar": {"type": "string", "maxLength": 64},
                            "printer": {"type": "string", "maxLength": 64},
                            "show_position": {"type": "boolean"},  # satellites: mark the observer on the map (#775)
                            # #789: scene ships (core/shipsopts.py; range, labels and map are shared with radar)
                            "offset": {"type": "string", "maxLength": 32},
                            "rings": {"type": "boolean"},
                            "max_labels": {"type": "integer", "minimum": 0, "maximum": 100},
                            "vector_minutes": {"anyOf": [{"const": "auto"}, {"type": "number", "minimum": 0, "maximum": 60}]},
                            "trails": {"type": "boolean"},
                            "panel": {"enum": ["right", "off", False]},   # YAML reads an unquoted off as false
                            "legend": {"type": "boolean"},
                            "show_observer": {"type": "boolean"},
                            # #832: scene icinga (core/icingaopts.py)
                            "group_checks": {"type": "integer", "minimum": 2, "maximum": 50},
                            "agent_checks": {"type": "integer", "minimum": 2, "maximum": 50},
                            "outage_hosts": {"type": "integer", "minimum": 1, "maximum": 10000},
                            "outage_problems": {"type": "integer", "minimum": 2, "maximum": 100000},
                            "comments": {"type": "boolean"},
                            # #802: scene observatory (core/obsopts.py)
                            "east": {"enum": ["left", "right"]},
                            "stars": {"type": "boolean"},
                            "sky": {"type": "string", "maxLength": 64},
                            # #827: scene daypicture (core/daypictureopts.py)
                            "inputs": {"type": "object", "additionalProperties": False,
                                       "properties": {r: {"type": "string", "maxLength": 128} for r in
                                                      ("temperature", "wind", "cloud", "rain", "solar", "load")}},
                            "keep_days": {"type": "integer", "minimum": 1, "maximum": 7},
                            "day": {"type": "integer", "minimum": 0, "maximum": 7},
                            "temp_min": {"type": "number", "minimum": -80, "maximum": 60},
                            "temp_max": {"type": "number", "minimum": -80, "maximum": 70},
                            "power_max": {"type": "number", "minimum": 0.1, "maximum": 1000},
                            # #800: scene tonight (core/tonightopts.py): optional companion sources and pinned targets
                            "conditions": {"type": "string", "maxLength": 64},
                            "satellites": {"type": "string", "maxLength": 64},
                            "space": {"type": "string", "maxLength": 64},
                            "pinned": {"type": "array", "maxItems": 5, "items": {"type": "string", "minLength": 1,
                                                                                 "maxLength": 24}},
                        },
                        "required": ["scene"],
                        "if": {"properties": {"scene": {"const": "cameras"}}},
                        "then": {"required": ["cameras"],
                                 "properties": {"layout": {"enum": ["auto", "1", "2x2", "3x3", "1+3", "custom"]}}},
                    },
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
                                "appearance": {"type": "object"},  # checked by core/pageoptions (#92)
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


def parse_bell_quiet(did: str, raw: Any) -> tuple[int, int, str] | None:
    """#256: ``displays.<id>.bell_quiet`` = ``{from: "22:00", to: "07:00", mode: off|once}`` -> (minutes, minutes, mode)."""
    if not raw:
        return None
    from ttywall.core.schedules import parse_hhmm

    if not isinstance(raw, dict) or "from" not in raw or "to" not in raw:
        raise ConfigError(f"displays.{did}.bell_quiet: needs from and to (\"HH:MM\")")
    try:
        a, b = parse_hhmm(raw["from"]), parse_hhmm(raw["to"])
    except ValueError as e:
        raise ConfigError(f"displays.{did}.bell_quiet: {e}") from None
    mode = raw.get("mode", "off")
    if mode not in ("off", "once"):
        raise ConfigError(f"displays.{did}.bell_quiet.mode: off or once")
    return (a, b, mode)


BELL_PATTERN_DEFAULT = (3, 60, 10)  # BELs per ring, seconds between repeats, rings per episode (#135)


def parse_bell_pattern(did: str, raw: Any) -> tuple[int, int, int]:
    """#543: ``displays.<id>.bell_pattern`` = ``{count: 1-5, every: 10-3600, max: 1-50}`` -> (count, every, max); missing parts keep the default."""
    if not raw:
        return BELL_PATTERN_DEFAULT
    if not isinstance(raw, dict) or set(raw) - {"count", "every", "max"}:
        raise ConfigError(f"displays.{did}.bell_pattern: an object with count, every and max")
    out = []
    for key, default, lo, hi in zip(("count", "every", "max"), BELL_PATTERN_DEFAULT, (1, 10, 1), (5, 3600, 50)):
        v = raw.get(key, default)
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise ConfigError(f"displays.{did}.bell_pattern.{key}: a whole number from {lo} to {hi}")
        out.append(v)
    return (out[0], out[1], out[2])


@functools.cache
def known_timezones() -> frozenset[str]:
    """IANA zone names of this machine's tz database (empty without one); read once."""
    import zoneinfo
    try:
        return frozenset(zoneinfo.available_timezones())
    except Exception:  # noqa: BLE001
        return frozenset()


def fallback_timezone(data: Mapping[str, Any]) -> str:
    """The zone used when ``general.timezone`` is not set: ``server.timezone`` or a top-level ``timezone`` of
    the bootstrap file, else the process's ``TZ`` (when it is an IANA name), else UTC."""
    named = ((data.get("server") or {}).get("timezone") or data.get("timezone")) if isinstance(data, Mapping) else None
    if named:
        return str(named)
    tz = os.environ.get("TZ", "").lstrip(":")
    return tz if tz in known_timezones() else "UTC"


@dataclass(frozen=True)
class KeyboardConfig:
    """What a keyboard on a display may do (17.8). Configuration, not control: no MQTT entity sets it."""

    mode: str = "navigate"  # off | navigate | operate
    hints: str = "auto"  # auto | always | off
    idle: float = 60.0  # seconds without a key until the plain dashboard is back
    hold: float = 300.0  # a key holds the page for this long after the last key (0 = no hold)
    wake: bool = True  # a key wakes a screen that is off
    wake_for: float = 0.0  # >0: the screen goes off again this long after the last key; 0 (default) = stays on
    dashboards: tuple[str, ...] = ()  # dashboards the chooser offers besides the display's own
    keys: Mapping[str, KeyBinding] = field(default_factory=dict)  # custom keys of this display (#155), win per key
    goto_key: str | None = None  # another key for the go-to page list (#273); wins over the dashboard's; G always works


# (least, most) seconds of the keyboard's durations (docs/display-device.md "Keyboard"); 0 is "no hold" / "stay on"
KEYBOARD_LIMITS = {"idle": (10.0, 600.0), "hold": (0.0, 3600.0), "wake_for": (0.0, 86400.0)}


def parse_keyboard(did: str, raw: Mapping[str, Any]) -> KeyboardConfig:
    d = KeyboardConfig()
    durs: dict[str, float] = {}
    for name, (lo, hi) in KEYBOARD_LIMITS.items():
        if name not in raw:
            continue
        v = parse_duration(raw[name])
        if not lo <= v <= hi:
            raise ConfigError(f"displays.{did}.keyboard.{name}: {raw[name]!r} is not between {lo:g} s and {hi:g} s")
        durs[name] = v
    keys = _bindings(f"displays.{did}.keyboard", raw.get("keys"))
    return KeyboardConfig(
        mode=raw.get("mode", d.mode),
        hints=raw.get("hints", d.hints),
        idle=durs.get("idle", d.idle),
        hold=durs.get("hold", d.hold),
        wake=bool(raw.get("wake", d.wake)),
        wake_for=durs.get("wake_for", d.wake_for),
        dashboards=tuple(dict.fromkeys(raw.get("dashboards", ()))),
        keys=keys,
        goto_key=_goto_key(f"displays.{did}.keyboard", raw.get("goto_key"), keys),
    )


@dataclass(frozen=True)
class DisplayConfig:
    id: str
    pages: tuple[str, ...] = ()  # empty = all pages in config order
    rotate: float = 0.0  # seconds, 0 = only on command
    dashboard: str | None = None  # assigned dashboard (17.1); None = ``pages`` / ``rotate`` above
    font: str | None = None  # console font file name (17.4); None = leave the device's font
    theme: str | None = None  # theme override for this display
    header: Mapping[str, Any] = field(default_factory=dict)  # #11: header clock overrides (clock/date/seconds/spinner)
    schedules: bool = True  # the "Schedules" switch of the display
    mode: str = "text"  # D26: "graphics" draws graphics pages as pixels (when the client can); never the default
    games: bool = False  # #604: False = game pages are left out of this display's pages and no game can be played on it
    night: str = "off"  # #799: "red" = only red light
    brightness: int = 100  # #799: percent, applied to text palettes and pictures (not the backlight)
    fps: int = 15  # graphics: picture rate ceiling
    bandwidth: float = 500.0  # graphics: kB/s the display may use
    messages: str = "banner"  # #130: banner | widget-only | off
    jitter: bool = False  # #85: the text picture moves one cell each hour against burn-in
    motion: bool = True  # #562: pixel boxes that ask for it animate on this graphics display; off = still frames
    lock_vt: bool = False  # #272: the client refuses VT switching (Ctrl-Alt-Fn); off = a login prompt stays reachable
    bell: str = "off"  # #135: off | once (rings when a problem turns crit) | repeat (and again until ack)
    bell_pattern: tuple[int, int, int] = BELL_PATTERN_DEFAULT  # #543: (BELs per ring, seconds between repeats, rings per episode)
    bell_quiet: tuple[int, int, str] | None = None  # #256: (from, to minutes after midnight, "off" | "once"); None = no quiet hours
    keyboard: KeyboardConfig = field(default_factory=KeyboardConfig)  # 17.8
    screensaver: ScreensaverConfig = field(default_factory=ScreensaverConfig)  # #89


@dataclass(frozen=True)
class PluginConfig:
    id: str
    type: str
    raw: Mapping[str, Any]  # the whole entry, for the plugin to validate/read
    # (name, updated) of secrets stored for this instance: a change restarts it
    secret_rev: tuple[tuple[str, float], ...] = ()
    # where the object is declared: "file" (bootstrap file, built-ins, anything not in the database) | "ui"
    origin: str = "file"


@dataclass
class Config:
    raw: Mapping[str, Any]
    path: Path | None = None
    ssh_enabled: bool = False  # the optional pty viewer: only when server.ssh.listen is given
    ssh_host: str = "0.0.0.0"
    ssh_port: int = 2222
    host_key_file: str | None = None
    http_host: str = "0.0.0.0"
    http_port: int = 8080
    https_host: str = "0.0.0.0"
    mdns: dict | None = None  # server.mdns: advertise _ttywall._tcp (off unless enabled)
    https_port: int | None = 8443  # None: no TLS listener (server.https.listen: "")
    allow_plaintext_displays: bool = False
    session_idle_timeout: float = 7 * 86400.0  # general.session_idle_days (seconds here)
    session_absolute_timeout: float = 30 * 86400.0  # general.session_absolute_days
    timezone: str = "UTC"
    mcp_enabled: bool = False  # general.mcp (#274)
    time_format: str = "24h"  # general.time_format: header clock and footer times, 24h | 12h
    header_clock: str = "center"  # general.header_clock: left | center | right | off
    header_date: bool = True
    header_seconds: bool = True
    header_spinner: bool = False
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
    dashboards: dict[str, Dashboard] = field(default_factory=dict)
    walls: dict[str, Wall] = field(default_factory=dict)  # #134
    themes: Mapping[str, Any] = field(default_factory=dict)  # custom themes (documents), by id
    schedules: list[Schedule] = field(default_factory=list)
    webhooks: dict[str, Any] = field(default_factory=dict)  # id -> core.webhooks.Webhook (#151)
    data_dir: str | None = None
    revision: int = 0  # settings store revision this snapshot was built from
    displays_revision: int = 0  # revision of the paired-displays table this snapshot was built from
    disabled_displays: frozenset[str] = frozenset()  # display settings objects switched off (their runtime state is kept)
    # (kind, owner) -> lookup(config_section, name) for secrets (settings store); None = file/env only
    secret_lookup_factory: Any = None

    def secret_lookup(self, kind: str, owner: str) -> Any:
        f = self.secret_lookup_factory
        return f(kind, owner) if f is not None else None

    def page_names_for(self, display_id: str, dashboard: str | None = None) -> list[str]:
        """The pages a display can show: ``dashboard`` (an override), else its assigned dashboard, else its own
        ``pages`` list, else every page. A member of a video wall: those of the wall's lead."""
        if (wall := _walls.wall_of(self.walls, display_id)) is not None:
            display_id = wall.lead  # the members of a video wall show the lead's pages (#134)
        d = self.displays.get(display_id)
        names = None
        for name in (dashboard, d.dashboard if d is not None else None):
            if name and name in self.dashboards:
                names = list(self.dashboards[name].pages)
                break
        if names is None:
            names = list(d.pages) if d is not None and d.pages else list(self.pages)
        if d is None or not d.games:
            # games off (#604): the game pages are left out; a display with nothing else keeps them (and says why)
            names = [n for n in names if not self.is_game_page(n)] or names
        return names

    def is_game_page(self, name: str) -> bool:
        raw = self.pages.get(name)
        return isinstance(raw, Mapping) and "game" in raw

    def theme_names(self) -> list[str]:
        from ttywall.render.themes import all_names

        return all_names(self.themes)


def _fmt_error(e: jsonschema.ValidationError) -> str:
    path = ".".join(str(p) for p in e.absolute_path) or "(top level)"
    if e.validator == "additionalProperties":
        msg = e.message  # names the unexpected keys
    elif e.validator in ("anyOf", "oneOf"):
        msg = "does not match any allowed form"
    else:
        msg = e.message
    return f"{path}: {msg}"


def _check_binding(where: str, b: KeyBinding, shown: Any, pages: Mapping[str, Any], dashboards: Mapping[str, Any]) -> None:
    if b.kind == "page":
        if b.arg not in pages:
            raise ConfigError(f"{where}: unknown page {b.arg!r}")
        if b.arg not in shown:
            raise ConfigError(f"{where}: page {b.arg!r} is not one of the pages shown here ({', '.join(shown)})")
    elif b.kind == "dashboard" and b.arg not in dashboards:
        raise ConfigError(f"{where}: unknown dashboard {b.arg!r}")


def validate_dict(data: Any) -> None:
    """Raise ConfigError listing every schema violation."""
    errors = sorted(_VALIDATOR.iter_errors(data), key=lambda e: list(map(str, e.absolute_path)))
    if errors:
        # never echo values (they may be secrets): messages from jsonschema can
        # contain the offending instance, so cut them down
        lines = [_scrub(_fmt_error(e)) for e in errors[:20]]
        more = f"\n  ... and {len(errors) - 20} more" if len(errors) > 20 else ""
        raise ConfigError("invalid configuration:\n  " + "\n  ".join(lines) + more, path=_first_path(errors))


def _first_path(errors: Sequence[jsonschema.ValidationError]) -> tuple[Any, ...] | None:
    """Where the first error with a path of its own sits; for an unknown key the key itself is added."""
    for e in errors:
        path = tuple(e.absolute_path)
        if e.validator == "additionalProperties" and isinstance(e.instance, Mapping):
            known = set((e.schema.get("properties") or {}) if isinstance(e.schema, Mapping) else ())
            extra = sorted(str(k) for k in e.instance if k not in known)
            if extra:
                path += (extra[0],)
        if e.validator == "required":
            m = re.match(r"'([^']+)' is a required property", e.message)
            if m:
                path += (m.group(1),)
        if path:
            return path
    return None


def _scrub(msg: str) -> str:
    return msg if len(msg) <= 160 else msg[:157] + "..."


BUILTIN_SELF = {"id": "self", "type": "self", "mqtt_alert": False}


def builtin_self_wanted(general: Mapping[str, Any] | None, plugins: Any) -> bool:
    """#445: one implicit ``self`` source (ttywall's own health) so the collector table exists everywhere. ``plugins``
    holds ``PluginConfig``s or source documents (mappings). Left out when the user has a ``self`` instance, owns the id
    ``self``, or turned it off (``general.self_source: false``)."""
    if (general or {}).get("self_source", True) is False:
        return False

    def ident(p: Any) -> tuple[Any, Any]:
        return (p.get("id"), p.get("type")) if isinstance(p, Mapping) else (p.id, p.type)

    return not any("self" in ident(p) for p in plugins)


def plugins_with_builtin(config: "Config") -> list[PluginConfig]:
    """What the scheduler runs: the configured sources plus the built-in ``self`` one. The built-in instance is not in
    ``Config.plugins``, ``Config.raw``, exports or backups, and raises no problems (``mqtt_alert`` off)."""
    out = list(config.plugins)
    if builtin_self_wanted(config.raw.get("general") if isinstance(config.raw, Mapping) else None, out):
        out.append(PluginConfig(id="self", type="self", raw=dict(BUILTIN_SELF)))
    return out


def build_config(data: Mapping[str, Any], path: Path | None = None, *, data_dir: str | None = None) -> Config:
    """Validate ``data`` and build a typed Config."""
    if data is None:
        data = {}
    if not isinstance(data, Mapping):
        raise ConfigError("configuration must be a YAML mapping")
    validate_dict(data)
    server = data.get("server", {})
    ssh_listen = server.get("ssh", {}).get("listen")
    ssh_host, ssh_port = parse_listen(ssh_listen or "0.0.0.0:2222", 2222)
    http_host, http_port = parse_listen(server.get("http", {}).get("listen", "0.0.0.0:8080"), 8080)
    https_listen = server.get("https", {}).get("listen", "0.0.0.0:8443")
    https_host, https_port = parse_listen(https_listen, 8443) if https_listen else ("0.0.0.0", None)

    pages = dict(data.get("pages", {}))
    displays: dict[str, DisplayConfig] = {}
    for did, d in data.get("displays", {}).items():
        names = tuple(d.get("pages", ()))
        for n in names:
            if n not in pages:
                raise ConfigError(f"displays.{did}.pages: unknown page {n!r}")
        displays[did] = DisplayConfig(
            id=did,
            pages=names,
            rotate=parse_duration(d.get("rotate", 0)),
            dashboard=d.get("dashboard"),
            font=d.get("font"),
            theme=d.get("theme"),
            header=dict(d.get("header") or {}),
            schedules=bool(d.get("schedules", True)),
            mode=d.get("mode", "text"),
            games=d.get("games") in (True, "on"),
            night=d.get("night") or "off",
            brightness=int(d.get("brightness", 100)),
            fps=int(d.get("fps", 15)),
            bandwidth=float(d.get("bandwidth", 500)),
            messages=d.get("messages", "banner"),
            bell=d.get("bell", "off"),
            bell_quiet=parse_bell_quiet(did, d.get("bell_quiet")),
            bell_pattern=parse_bell_pattern(did, d.get("bell_pattern")),
            lock_vt=bool(d.get("lock_vt", False)),
            jitter=bool(d.get("jitter", False)),
            motion=bool(d.get("motion", True)),
            keyboard=parse_keyboard(did, d.get("keyboard") or {}),
            screensaver=parse_screensaver(d.get("screensaver")),
        )

    seen: set[str] = set()
    plugins: list[PluginConfig] = []
    for p in data.get("plugins", []):
        if p["id"] in seen:
            raise ConfigError(f"plugins: duplicate id {p['id']!r}")
        seen.add(p["id"])
        plugins.append(PluginConfig(id=p["id"], type=p["type"], raw=p))
    with_self = {**data, "plugins": [*data.get("plugins", []), BUILTIN_SELF] if builtin_self_wanted(data.get("general"), plugins) else data.get("plugins", [])}

    for name, page in pages.items():
        grid = page.get("grid", {})
        gc, gr = grid.get("cols", 12), grid.get("rows", 12)
        for i, box in enumerate(page.get("boxes", [])):
            x, y, w, h = box["at"]
            if w < 1 or h < 1 or x + w > gc or y + h > gr:
                raise ConfigError(f"pages.{name}.boxes.{i}.at: outside the {gc}x{gr} grid or empty",
                                  path=("pages", name, "boxes", i, "at"))

    from ttywall.core import games as _games

    for name, page in pages.items():
        if "game" in page:
            try:
                _games.normalise(page["game"], f"pages.{name}.game")
            except ValueError as e:
                raise ConfigError(str(e), path=("pages", name, "game")) from None

    from ttywall.core.camentry import parse_camera_page

    for name, page in pages.items():
        g = page.get("graphics")
        if isinstance(g, Mapping) and g.get("scene") == "cameras":
            try:
                parse_camera_page(g, f"pages.{name}.graphics")
            except ValueError as e:
                raise ConfigError(str(e)) from None

    for name, page in pages.items():
        g = page.get("graphics")
        if isinstance(g, Mapping) and g.get("scene") == "clock":
            from ttywall.core import clockopts

            try:
                clockopts.normalise(g, str((data.get("general") or {}).get("timezone") or fallback_timezone(data)), f"pages.{name}.graphics")
            except ValueError as e:
                raise ConfigError(str(e)) from None

    for name, page in pages.items():
        g = page.get("graphics")
        if isinstance(g, Mapping) and g.get("scene") == "weather":
            from ttywall.core import weatheropts

            try:
                weatheropts.normalise(g, str((data.get("general") or {}).get("timezone") or fallback_timezone(data)), f"pages.{name}.graphics")
            except ValueError as e:
                raise ConfigError(str(e)) from None

    from ttywall.core import pagescenes

    for name, page in pages.items():
        g = page.get("graphics")
        if isinstance(g, Mapping) and g.get("scene") != "ships" and (isinstance(g.get("labels"), str) or g.get("map") == "coarse"):
            raise ConfigError(f"pages.{name}.graphics: labels is true or false and map is not coarse on this scene")
        if isinstance(g, Mapping) and g.get("scene") in pagescenes.PAGE_SCENES:
            try:
                pagescenes.normalise(g, str((data.get("general") or {}).get("timezone") or fallback_timezone(data)), f"pages.{name}.graphics")
            except ValueError as e:
                raise ConfigError(str(e)) from None

    from ttywall.core.pageoptions import clean_pages, plugin_types_of

    pages = clean_pages(pages, plugin_types_of(with_self.get("plugins", [])), data.get("plugin_dirs", ()))
    dashboards, themes, schedules = _layout_objects(data, pages, displays)
    try:
        walls = _walls.parse(data.get("walls"), displays, pages)
    except _walls.WallError as e:
        raise ConfigError(str(e)) from None
    webhooks = _webhooks(data)

    return Config(
        raw=data,
        path=path,
        ssh_enabled=bool(ssh_listen),
        ssh_host=ssh_host,
        ssh_port=ssh_port,
        https_host=https_host,
        https_port=https_port,
        mdns=dict(server["mdns"]) if (server.get("mdns") or {}).get("enabled") else None,
        allow_plaintext_displays=bool(data.get("general", {}).get("allow_plaintext_displays", False)),
        session_idle_timeout=float((data.get("general") or {}).get("session_idle_days", 7)) * 86400.0,
        session_absolute_timeout=float((data.get("general") or {}).get("session_absolute_days", 30)) * 86400.0,
        host_key_file=server.get("ssh", {}).get("host_key_file"),
        http_host=http_host,
        http_port=http_port,
        timezone=(data.get("general") or {}).get("timezone") or fallback_timezone(data),
        mcp_enabled=bool((data.get("general") or {}).get("mcp", False)),
        time_format=(data.get("general") or {}).get("time_format") or "24h",
        header_clock=(data.get("general") or {}).get("header_clock") or "center",
        header_date=bool((data.get("general") or {}).get("header_date", True)),
        header_seconds=bool((data.get("general") or {}).get("header_seconds", True)),
        header_spinner=bool((data.get("general") or {}).get("header_spinner", False)),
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
        dashboards=dashboards,
        walls=walls,
        themes=themes,
        schedules=schedules,
        webhooks=webhooks,
        data_dir=data_dir,
    )


def _webhooks(data: Mapping[str, Any]) -> dict[str, Any]:
    from ttywall.core.webhooks import WebhookError, parse_hook

    out: dict[str, Any] = {}
    for hid, doc in (data.get("webhooks") or {}).items():
        try:
            out[hid] = parse_hook(hid, doc, parse_duration)
        except WebhookError as e:
            raise ConfigError(str(e) if str(e).startswith("webhooks.") else f"webhooks.{hid}: {e}") from None
    return out


def _layout_objects(data: Mapping[str, Any], pages: Mapping[str, Any], displays: Mapping[str, DisplayConfig]):
    """Dashboards, custom themes and schedules, checked against each other and against the pages."""
    from ttywall.render.themes import BUILTIN, ThemeError, theme_from_doc

    themes = dict(data.get("themes", {}))
    for tid, doc in themes.items():
        try:
            theme_from_doc(tid, doc)
        except ThemeError as e:
            raise ConfigError(f"themes.{tid}: {e}") from None
    known_themes = set(BUILTIN) | set(themes)

    def need_page(where: str, name: str) -> None:
        if name not in pages:
            raise ConfigError(f"{where}: unknown page {name!r}")

    def need_theme(where: str, name: str) -> None:
        if name not in known_themes:
            raise ConfigError(f"{where}: unknown theme {name!r}")

    dashboards: dict[str, Dashboard] = {}
    for did, doc in data.get("dashboards", {}).items():
        for key in ("pages", "rotate_pages"):
            for n in doc.get(key) or ():
                need_page(f"dashboards.{did}.{key}", n)
        for n in doc.get("dwell") or {}:
            need_page(f"dashboards.{did}.dwell", n)
        if doc.get("theme"):
            need_theme(f"dashboards.{did}.theme", doc["theme"])
        dashboards[did] = parse_dashboard(did, doc, parse_duration)
    for did, dash in dashboards.items():
        for key, b in dash.keys.items():
            _check_binding(f"dashboards.{did}.keys.{key}", b, dash.pages, pages, dashboards)
    for did, d in displays.items():
        if d.dashboard and d.dashboard not in dashboards:
            raise ConfigError(f"displays.{did}.dashboard: unknown dashboard {d.dashboard!r}")
        if d.theme:
            need_theme(f"displays.{did}.theme", d.theme)
        for dn in d.keyboard.dashboards:
            if dn not in dashboards:
                raise ConfigError(f"displays.{did}.keyboard.dashboards: unknown dashboard {dn!r}")
        # custom keys (#155): a page target must be one the display can show
        # (the order of Config.page_names_for: the dashboard, else the display's own pages, else all)
        shown = dashboards[d.dashboard].pages if d.dashboard in dashboards else (d.pages or tuple(pages))
        for key, b in d.keyboard.keys.items():
            _check_binding(f"displays.{did}.keyboard.keys.{key}", b, shown, pages, dashboards)
    if (name := (data.get("server") or {}).get("theme")):
        need_theme("server.theme", name)
    schedules: list[Schedule] = []
    for sid, doc in data.get("schedules", {}).items():
        sets = normalise_set(doc["set"])
        if sets.get("dashboard") and sets["dashboard"] not in dashboards:
            raise ConfigError(f"schedules.{sid}.set.dashboard: unknown dashboard {sets['dashboard']!r}")
        if sets.get("theme"):
            need_theme(f"schedules.{sid}.set.theme", sets["theme"])
        if sets.get("page"):
            need_page(f"schedules.{sid}.set.page", sets["page"])
        try:
            sch = parse_schedule(sid, {**doc, "set": sets})
        except ValueError as e:
            raise ConfigError(f"schedules.{sid}: {e}") from None
        schedules.append(sch)
    return dashboards, themes, schedules


def _dur(value: Any, *path: Any) -> float:
    """``parse_duration`` whose refusal says where in the document the value sits (``error.field``)."""
    try:
        return parse_duration(value)
    except ConfigError as e:
        raise ConfigError(str(e), path=path) from None


def _flash_policy(spec: Mapping[str, Any], base: FlashPolicy | None = None, where: tuple[Any, ...] = ()) -> FlashPolicy:
    flash = FlashPolicy()
    if base is not None:
        flash.modes, flash.calm, flash.flash_decay = dict(base.modes), dict(base.calm), base.flash_decay
    for name, mode in spec.items():
        sev = Severity.parse(name)
        if isinstance(mode, Mapping):
            flash.modes[sev] = "until_ack"
            flash.calm[sev] = _dur(mode["calm_after"], *where, name)
        else:
            flash.modes[sev] = mode
            flash.calm.pop(sev, None)
    return flash


def _problems_policy(p: Mapping[str, Any]) -> ProblemsPolicy:
    pol = ProblemsPolicy()
    if "ack_ttl" in p:
        pol.ack_ttl = _dur(p["ack_ttl"], "problems", "ack_ttl")
    if "mute_default" in p:
        pol.mute_default = _dur(p["mute_default"], "problems", "mute_default")
    if "mute_max" in p:
        pol.mute_cap = _dur(p["mute_max"], "problems", "mute_max")
    if "mute_breakthrough" in p:
        pol.mute_break = _dur(p["mute_breakthrough"], "problems", "mute_breakthrough")
    if pol.mute_cap is not None and pol.mute_default > pol.mute_cap:
        raise ConfigError("problems: mute_default is longer than mute_max", path=("problems", "mute_default"))
    if "stale_factor" in p:
        pol.stale_factor = float(p["stale_factor"])
    pol.flash = _flash_policy(p.get("flash", {}), where=("problems", "flash"))
    if "flash_decay" in p:
        pol.flash.flash_decay = _dur(p["flash_decay"], "problems", "flash_decay")
    if "screen_signal" in p:
        pol.screen_signal = p["screen_signal"]
    if "flash_rate" in p:
        pol.flash_rate = float(p["flash_rate"])
    if "flashing" in p:
        pol.flashing = bool(p["flashing"])
    b = p.get("backups") or {}
    if b:
        from ttywall.core.backups import BackupPolicy, JobLimits

        bp = BackupPolicy(enabled=bool(b.get("enabled", True)))
        if "warn_age" in b:
            bp.warn = _dur(b["warn_age"], "problems", "backups", "warn_age")
        if "crit_age" in b:
            bp.crit = _dur(b["crit_age"], "problems", "backups", "crit_age")
        for i, j in enumerate(b.get("jobs") or ()):
            where = ("problems", "backups", "jobs", i)
            bp.jobs.append(JobLimits(
                str(j["match"]),
                _dur(j["warn_age"], *where, "warn_age") if "warn_age" in j else None,
                _dur(j["crit_age"], *where, "crit_age") if "crit_age" in j else None))
        pol.backups = bp
    for sid, o in p.get("sources", {}).items():
        pol.sources[sid] = SourceAlertPolicy(
            never=bool(o.get("never_flash", False)),
            flash=_flash_policy(o["flash"], pol.flash, ("problems", "sources", sid, "flash")) if "flash" in o else None)
    for did, o in p.get("displays", {}).items():
        pol.displays[did] = DisplayAlertPolicy(never_flash=bool(o.get("never_flash", False)),
                                               screen_signal=o.get("screen_signal"))
    return pol


def load_config(path: str | os.PathLike[str]) -> Config:
    """Read, parse, validate. Raises ConfigError with a printable message."""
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
    return build_config(data if data is not None else {}, p)


def load_config_or_exit(path: str | os.PathLike[str]) -> Config:
    try:
        return load_config(path)
    except ConfigError as e:
        print(f"ttywall: config error: {e}", file=sys.stderr)
        raise SystemExit(2) from None
