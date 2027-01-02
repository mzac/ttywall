"""Plugin base class, runtime Context, Widget protocol and plugin registry."""

from __future__ import annotations

import asyncio
import importlib
import importlib.metadata
import importlib.util
import inspect
import logging
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, AsyncIterator, Callable, Mapping, Protocol, Sequence, runtime_checkable

from ttywall.config import ConfigError, get_secret, get_value
from ttywall.settings.secrets import NeedsReentry
from ttywall.core.state import Snapshot, SourceState, SourceView
from ttywall.render.cells import Canvas
from ttywall.render.term import TermProfile

ENTRY_POINT_GROUP = "ttywall.plugins"

API_VERSION: tuple[int, int] = (1, 20)
"""(major, minor) of the plugin contract (``ttywall.plugin_api``). Minor
versions only add; a plugin declares the major it was written for (``api = 1``)."""
API_MAJOR = API_VERSION[0]
UNDECLARED_API = 1
"""Major assumed for a plugin that declares no ``api`` (written before versioning).
Fixed at 1 on purpose: after a major bump such plugins are refused, never silently
accepted under the new contract."""

# type name -> "module:Class", one per line and sorted (plugin PRs then touch different lines; checked by
# tests/plugins/test_docs_and_check.py). Modules that do not exist (yet) are skipped.
BUILTIN_PLUGINS: dict[str, str] = {
    "adguard": "ttywall.plugins.adguard:AdGuardPlugin",
    "adsb": "ttywall.plugins.adsb:AdsbPlugin",
    "advisories": "ttywall.plugins.advisories:AdvisoriesPlugin",
    "ais": "ttywall.plugins.ais:AisPlugin",
    "alerts": "ttywall.plugins.alerts:AlertsPlugin",
    "apt_ui": "ttywall.plugins.apt_ui:AptUiPlugin",
    "argocd": "ttywall.plugins.argocd:ArgocdPlugin",
    "aws": "ttywall.plugins.aws:AwsPlugin",
    "azure_devops": "ttywall.plugins.azure_devops:AzureDevOpsPlugin",
    "bgp": "ttywall.plugins.bgp:BgpPlugin",
    "bikeshare": "ttywall.plugins.bikeshare:BikesharePlugin",
    "birds": "ttywall.plugins.birds:BirdsPlugin",
    "board": "ttywall.plugins.board:BoardPlugin",
    "calendar": "ttywall.plugins.calendar_ics:CalendarPlugin",
    "camera": "ttywall.plugins.camera:CameraPlugin",
    "ceph": "ttywall.plugins.ceph:CephPlugin",
    "certs": "ttywall.plugins.certs:CertsPlugin",
    "checkmk": "ttywall.plugins.checkmk:CheckmkPlugin",
    "clock": "ttywall.plugins.clock:ClockPlugin",
    "cloudflare": "ttywall.plugins.cloudflare:CloudflarePlugin",
    "cnpg": "ttywall.plugins.cnpg:CnpgPlugin",
    "crowdsec": "ttywall.plugins.crowdsec:CrowdsecPlugin",
    "discord": "ttywall.plugins.discord:DiscordPlugin",
    "displays": "ttywall.plugins.displays:DisplaysPlugin",
    "dns": "ttywall.plugins.dns:DnsPlugin",
    "docker": "ttywall.plugins.docker:DockerPlugin",
    "domains": "ttywall.plugins.domains:DomainsPlugin",
    "due_dates": "ttywall.plugins.due_dates:DueDatesPlugin",
    "ecowitt": "ttywall.plugins.ecowitt:EcowittPlugin",
    "endoflife": "ttywall.plugins.endoflife:EndOfLifePlugin",
    "energy": "ttywall.plugins.energy:EnergyPlugin",
    "enphase": "ttywall.plugins.enphase:EnphasePlugin",
    "exec": "ttywall.plugins.exec:ExecPlugin",
    "fleet": "ttywall.plugins.fleet:FleetPlugin",
    "freshservice": "ttywall.plugins.freshservice:FreshservicePlugin",
    "frigate": "ttywall.plugins.frigate:FrigatePlugin",
    "fronius": "ttywall.plugins.fronius:FroniusPlugin",
    "garden": "ttywall.plugins.garden:GardenPlugin",
    "gatus": "ttywall.plugins.gatus:GatusPlugin",
    "gitea": "ttywall.plugins.gitea:GiteaPlugin",
    "github": "ttywall.plugins.github:GitHubPlugin",
    "gitlab": "ttywall.plugins.gitlab:GitLabPlugin",
    "glances": "ttywall.plugins.glances:GlancesPlugin",
    "gridmix": "ttywall.plugins.gridmix:GridMixPlugin",
    "hazards": "ttywall.plugins.hazards:HazardsPlugin",
    "hdhomerun": "ttywall.plugins.hdhomerun:HdHomeRunPlugin",
    "healthchecks": "ttywall.plugins.healthchecks:HealthchecksPlugin",
    "hfprop": "ttywall.plugins.hfprop:HfPropPlugin",
    "homeassistant": "ttywall.plugins.homeassistant:HomeAssistantPlugin",
    "household": "ttywall.plugins.household:HouseholdPlugin",
    "http_json": "ttywall.plugins.http_json:HttpJsonPlugin",
    "http_snapshot": "ttywall.plugins.http_snapshot:HttpSnapshotPlugin",
    "icinga": "ttywall.plugins.icinga:IcingaPlugin",
    "immich": "ttywall.plugins.immich:ImmichPlugin",
    "influxdb": "ttywall.plugins.influxdb:InfluxdbPlugin",
    "internet_outages": "ttywall.plugins.internet_outages:InternetOutagesPlugin",
    "irc": "ttywall.plugins.irc:IrcPlugin",
    "jellyfin": "ttywall.plugins.jellyfin:JellyfinPlugin",
    "jira": "ttywall.plugins.jira:JiraPlugin",
    "jsm_ops": "ttywall.plugins.jsm_ops:JsmOpsPlugin",
    "kubernetes": "ttywall.plugins.kubernetes:KubernetesPlugin",
    "kuma": "ttywall.plugins.kuma:KumaPlugin",
    "launches": "ttywall.plugins.launches:LaunchesPlugin",
    "librenms": "ttywall.plugins.librenms:LibreNMSPlugin",
    "linear": "ttywall.plugins.linear:LinearPlugin",
    "logql": "ttywall.plugins.logql:LogqlPlugin",
    "longhorn": "ttywall.plugins.longhorn:LonghornPlugin",
    "marine": "ttywall.plugins.marine:MarinePlugin",
    "matrix": "ttywall.plugins.matrix:MatrixPlugin",
    "mattermost": "ttywall.plugins.mattermost:MattermostPlugin",
    "metno": "ttywall.plugins.metno:MetNoPlugin",
    "mikrotik": "ttywall.plugins.mikrotik:MikrotikPlugin",
    "mqtt_topic": "ttywall.plugins.mqtt_topic:MqttTopicPlugin",
    "museum": "ttywall.plugins.museum:MuseumPlugin",
    "netdata": "ttywall.plugins.netdata:NetdataPlugin",
    "nextcloud": "ttywall.plugins.nextcloud:NextcloudPlugin",
    "nowplaying": "ttywall.plugins.nowplaying:NowPlayingPlugin",
    "npm": "ttywall.plugins.npm:NpmPlugin",
    "ntp": "ttywall.plugins.ntp:NtpPlugin",
    "nut": "ttywall.plugins.nut:NutPlugin",
    "nws": "ttywall.plugins.nws:NwsPlugin",
    "observatory": "ttywall.plugins.observatory:ObservatoryPlugin",
    "onthisday": "ttywall.plugins.onthisday:OnThisDayPlugin",
    "opnsense": "ttywall.plugins.opnsense:OpnsensePlugin",
    "p1": "ttywall.plugins.p1:P1Plugin",
    "pagerduty": "ttywall.plugins.pagerduty:PagerDutyPlugin",
    "pbs": "ttywall.plugins.pbs:PbsPlugin",
    "picture": "ttywall.plugins.picture:PicturePlugin",
    "pihole": "ttywall.plugins.pihole:PiholePlugin",
    "ping": "ttywall.plugins.ping:PingPlugin",
    "plex": "ttywall.plugins.plex:PlexPlugin",
    "portainer": "ttywall.plugins.portainer:PortainerPlugin",
    "prayer": "ttywall.plugins.prayer:PrayerPlugin",
    "printer3d": "ttywall.plugins.printer3d:Printer3dPlugin",
    "promql": "ttywall.plugins.promql:PromqlPlugin",
    "protect": "ttywall.plugins.protect:ProtectPlugin",
    "proxmox": "ttywall.plugins.proxmox:ProxmoxPlugin",
    "pskreporter": "ttywall.plugins.pskreporter:PskReporterPlugin",
    "redmine": "ttywall.plugins.redmine:RedminePlugin",
    "rivers": "ttywall.plugins.rivers:RiversPlugin",
    "rooms": "ttywall.plugins.rooms:RoomsPlugin",
    "rss": "ttywall.plugins.rss:RssPlugin",
    "rtl433": "ttywall.plugins.rtl433:Rtl433Plugin",
    "satellites": "ttywall.plugins.satellites:SatellitesPlugin",
    "schoolday": "ttywall.plugins.schoolday:SchoolDayPlugin",
    "scrutiny": "ttywall.plugins.scrutiny:ScrutinyPlugin",
    "seismo": "ttywall.plugins.seismo:SeismoPlugin",
    "self": "ttywall.plugins.self_health:SelfPlugin",
    "selftest": "ttywall.plugins.selftest:SelfTestPlugin",
    "servarr": "ttywall.plugins.servarr:ServarrPlugin",
    "servicenow": "ttywall.plugins.servicenow:ServiceNowPlugin",
    "shelly_em": "ttywall.plugins.shelly_em:ShellyEmPlugin",
    "sky": "ttywall.plugins.sky:SkyPlugin",
    "skycast": "ttywall.plugins.skycast:SkycastPlugin",
    "slack": "ttywall.plugins.slack:SlackPlugin",
    "snmp": "ttywall.plugins.snmp:SnmpPlugin",
    "solaredge": "ttywall.plugins.solaredge:SolarEdgePlugin",
    "spaceapi": "ttywall.plugins.spaceapi:SpaceApiPlugin",
    "spatiumddi": "ttywall.plugins.spatiumddi:SpatiumDdiPlugin",
    "speedtest": "ttywall.plugins.speedtest:SpeedtestPlugin",
    "starlink": "ttywall.plugins.starlink:StarlinkPlugin",
    "statuspage": "ttywall.plugins.statuspage:StatuspagePlugin",
    "syncthing": "ttywall.plugins.syncthing:SyncthingPlugin",
    "synology": "ttywall.plugins.synology:SynologyPlugin",
    "syslog": "ttywall.plugins.syslog:SyslogPlugin",
    "tailscale": "ttywall.plugins.tailscale:TailscalePlugin",
    "talos": "ttywall.plugins.talos:TalosPlugin",
    "technitium": "ttywall.plugins.technitium:TechnitiumPlugin",
    "tides": "ttywall.plugins.tides:TidesPlugin",
    "timer": "ttywall.plugins.timer:TimerPlugin",
    "traefik": "ttywall.plugins.traefik:TraefikPlugin",
    "transit": "ttywall.plugins.transit:TransitPlugin",
    "truenas": "ttywall.plugins.truenas:TruenasPlugin",
    "unifi": "ttywall.plugins.unifi:UnifiPlugin",
    "unraid": "ttywall.plugins.unraid:UnraidPlugin",
    "updates": "ttywall.plugins.updates:UpdatesPlugin",
    "victron": "ttywall.plugins.victron:VictronPlugin",
    "weather": "ttywall.plugins.weather:WeatherPlugin",
    "weatherflow": "ttywall.plugins.weatherflow:WeatherFlowPlugin",
    "weatherlink": "ttywall.plugins.weatherlink:WeatherLinkPlugin",
    "wordwall": "ttywall.plugins.wordwall:WordWallPlugin",
    "wspr": "ttywall.plugins.wspr:WsprPlugin",
    "youtrack": "ttywall.plugins.youtrack:YouTrackPlugin",
    "zabbix": "ttywall.plugins.zabbix:ZabbixPlugin",
    "zammad": "ttywall.plugins.zammad:ZammadPlugin",
    "zendesk": "ttywall.plugins.zendesk:ZendeskPlugin",
    "zfs": "ttywall.plugins.zfs:ZfsPlugin",
}

log = logging.getLogger(__name__)


RUNTIME_OPTIONS: dict[str, dict[str, Any]] = {
    "id": {"type": "string"},
    "type": {"type": "string"},
    "interval": {},  # a duration; checked by the configuration schema and parse_duration
    "verify": {"type": "boolean"},
    "ca_file": {"type": "string"},
    "fingerprint": {"type": "string"},
    "timeout": {"type": "number", "exclusiveMinimum": 0},
}
"""Options every instance has, owned by the runtime (``ctx.http`` reads the TLS and timeout ones).
A plugin's ``config_schema`` never declares them: they are removed before it is applied."""

_RUNTIME_SCHEMA = {"type": "object", "properties": RUNTIME_OPTIONS}


def plugin_options(cls: type["Plugin"], raw: Mapping[str, Any]) -> dict[str, Any]:
    """The part of an instance's configuration that ``cls.config_schema`` describes: ``raw``
    without the runtime options and without the ``<name>_file`` / ``<name>_env`` references of
    its secrets (and of its own options, which ``ctx.value`` resolves)."""
    names = set(cls.secrets) | set((cls.config_schema or {}).get("properties") or {})
    refs = {f"{n}{s}" for n in names for s in ("_file", "_env")}
    declared = set((cls.config_schema or {}).get("properties") or {})
    return {k: v for k, v in raw.items() if k not in RUNTIME_OPTIONS and (k not in refs or k in declared)}


def inherits_server_mqtt(cls: type["Plugin"], raw: Mapping[str, Any]) -> bool:
    """True for a plugin that sets ``inherits_server_mqtt = True`` (``mqtt_topic``) when the instance names no ``host``:
    it then connects to the broker ttywall itself uses."""
    if not getattr(cls, "inherits_server_mqtt", False) or raw.get("host"):
        return False
    when = getattr(cls, "inherits_server_mqtt_when", None)    # optional: only for some options (``updates``: backend diun)
    return bool(when(raw)) if callable(when) else True


def inherit_server_mqtt(cls: type["Plugin"], raw: Mapping[str, Any], lookup: Any,
                        server: tuple[Mapping[str, Any] | None, Any] | None) -> tuple[Mapping[str, Any], Any]:
    """``(raw, lookup)`` with the server's broker filled in (host, port, tls, ca_file, user name) for an instance
    that names none, and a lookup that falls back to the server's MQTT password. The instance's own values win.
    Unchanged when the plugin does not inherit or the server has no MQTT configured."""
    if not inherits_server_mqtt(cls, raw) or server is None or not server[0]:
        return raw, lookup
    from ttywall.control.mqtt import resolve_credentials

    mqtt, mqtt_lookup = server
    out = dict(raw)
    out["host"] = str(mqtt["host"])
    for k in ("port", "tls"):
        if k not in out and k in mqtt:
            out[k] = mqtt[k]
    if "ca_file" not in out and mqtt.get("ca_file"):
        out["ca_file"] = mqtt["ca_file"]
    if "username" not in out and "username_file" not in out and "username_env" not in out:
        user, _pw = resolve_credentials(mqtt, mqtt_lookup)
        if user:
            out["username"] = user

    def merged(config: Mapping[str, Any], name: str) -> str | None:
        own = lookup(config, name) if lookup is not None else get_secret(config, name)
        if own is not None or name != "password" or any(k in raw for k in ("username", "username_file", "username_env")):
            return own     # an instance with its own user name never gets the server's password
        return resolve_credentials(mqtt, mqtt_lookup)[1]

    return out, merged


_VALIDATORS: dict[int, tuple[Any, Any]] = {}


def _validate(instance: Any, schema: Any, formats: Any = None) -> None:
    """``jsonschema.validate`` with the schema checked and the validator built once per schema
    object (both are slow: milliseconds per call, on the event loop for every settings write)."""
    import jsonschema
    from jsonschema.exceptions import best_match

    hit = _VALIDATORS.get(id(schema))
    if hit is None or hit[0] is not schema:
        cls = jsonschema.validators.validator_for(schema)
        cls.check_schema(schema)
        hit = _VALIDATORS[id(schema)] = (schema, cls(schema, format_checker=formats))
    error = best_match(hit[1].iter_errors(instance))
    if error is not None:
        raise error


def _run_check_config(cls: type["Plugin"], opts: Mapping[str, Any], raw: Mapping[str, Any]) -> Any:
    """``cls.check_config(opts)``; since plugin API 1.11 a plugin whose ``check_config`` takes an ``interval``
    keyword (or ``**kwargs``) also gets the instance's poll interval in seconds (``interval`` or the plugin's
    ``default_interval``). Older plugins are called as before."""
    import inspect

    try:
        params = inspect.signature(cls.check_config).parameters
    except (TypeError, ValueError):
        params = {}
    if "interval" in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        from ttywall.config import parse_duration

        try:
            interval = parse_duration(raw["interval"]) if "interval" in raw else float(cls.default_interval)
        except Exception:  # noqa: BLE001  the runtime schema reports a bad interval
            interval = float(cls.default_interval)
        return cls.check_config(opts, interval=float(interval))
    return cls.check_config(opts)


def validate_options(cls: type["Plugin"], raw: Mapping[str, Any]) -> None:
    """Validate an instance's configuration: the runtime options, then ``cls.config_schema``
    on what is left (:func:`plugin_options`). Raises ``jsonschema.ValidationError``; its
    message may quote values, so callers report only its path and validator."""
    import jsonschema

    _validate(dict(raw), _RUNTIME_SCHEMA)
    opts = plugin_options(cls, raw)
    _validate(opts, cls.config_schema, _FORMATS)
    bad = _run_check_config(cls, opts, raw)
    if bad is not None:
        path, rule = bad
        raise jsonschema.ValidationError(rule, validator=rule, path=list(path))


def _check_timezone(value: object) -> bool:
    """``"format": "timezone"``: an IANA zone name this server knows (the web form offers the same list)."""
    if not isinstance(value, str):
        return True  # the type rule reports it
    from ttywall.config import known_timezones

    return value in known_timezones()


def _format_checker() -> Any:
    import jsonschema

    fc = jsonschema.FormatChecker(formats=())  # only the formats ttywall defines: no surprises from the defaults
    fc.checks("timezone")(_check_timezone)
    return fc


_FORMATS = _format_checker()


def describe_invalid(e: Any) -> str:
    """A ``jsonschema.ValidationError`` as "at <path> (<rule>)" without quoting any value
    (a secret typed into the wrong field must not reach a log or an API answer). For an
    unknown option the option's name is given: names are never secret."""
    where = ".".join(str(p) for p in e.absolute_path) or "(entry)"
    extra = ""
    if e.validator == "additionalProperties" and isinstance(e.instance, Mapping):
        known = set((e.schema.get("properties") or {}) if isinstance(e.schema, Mapping) else ())
        names = sorted(str(k) for k in e.instance if k not in known)
        if names:
            extra = ": unknown option " + ", ".join(repr(n[:40]) for n in names[:5])
    return f"at {where} ({e.validator}{extra})"


class AuthError(Exception):
    """Raise from a plugin when credentials are rejected. The source becomes
    ``auth_failed`` and is NOT retried quickly (avoids account lock-outs).
    The message must not contain secrets."""


@runtime_checkable
class Widget(Protocol):
    """A named renderable. Must render sensibly from 40x8 cells upward."""

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None: ...


@dataclass(frozen=True)
class PixelEnv:
    """What a pixel box (``PixelBox``) is told about where it is drawn (plugin API 1.4). ``source`` is the id of the
    source instance the widget belongs to, ``cameras`` the camera hub (None when there is none; asking it for a
    camera starts the fetch, so only a display that shows pixels may ask), ``timezone`` the server's zone name and
    ``fg``/``bg``/``accent`` RGB colours that fit the display's text."""

    source: str = ""
    cameras: Any = None
    timezone: str = "UTC"
    fg: tuple[int, int, int] = (200, 200, 200)
    bg: tuple[int, int, int] = (0, 0, 0)
    accent: tuple[int, int, int] = (0, 200, 200)
    colours: tuple[tuple[str, tuple[int, int, int]], ...] = ()  # theme pixel roles set by the theme (API 1.8), see ``role``
    photos: Any = None  # the photo hub (API 1.20), for the built-in photo boxes; None when there is none
    fmt: str = ""  # the framebuffer's pixel format ("rgb565", "xrgb8888"; API 1.20), "" when unknown

    def role(self, name: str, default: tuple[int, int, int]) -> tuple[int, int, int]:
        """The RGB colour of the theme's pixel role ``name`` (``graph_down``, ``graph_up``, ``graph_latency``,
        ``graph_loss``), ``default`` when the theme leaves it alone."""
        for k, v in self.colours:
            if k == name:
                return v
        return default


class PixelBox(Protocol):
    """A widget that can draw itself as pixels as well as text (plugin API 1.4, docs/plugins.md). On a graphics
    display the box interior is left blank in the text and the picture is drawn over it; everywhere else (text
    displays, the web mirror and ``/view``) ``render`` is used, so it must always work. ``bind(env)`` (optional)
    is called before either, with the ``PixelEnv`` of the box."""

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None: ...

    def pixel_state(self, view: SourceView, env: PixelEnv, now: float) -> Any:
        """None = draw text now. Else a hashable token: the picture changes exactly when the token changes (the
        server redraws and sends only then). Runs on the event loop: no I/O, no waiting."""

    def pixel_motion(self, view: SourceView, env: PixelEnv, now: float) -> float:
        """Optional (plugin API 1.12). The frames per second this box wants right now: 0 (or no such method) = still.
        While it is positive, a graphics display calls ``render_pixels`` for this box alone on its own tick, at most
        ``min(value, the display's fps)`` times a second, and sends only the tiles that changed. Not called on text
        displays, in the mirror or in ``/view``. A box that was moving and returns 0 is drawn once more: ``render_pixels``
        must then give its still (resting) frame. The picture must be a pure function of the token and ``now``.
        Runs in the worker thread, like ``render_pixels``: no I/O. The server may stop or slow the motion of a display
        (``motion: off``, an overloaded link), so the still frame has to be complete."""

    def render_pixels(self, view: SourceView, env: PixelEnv, w: int, h: int, now: float) -> Any:
        """The picture, a ``PIL.Image`` in RGB mode of exactly ``w`` x ``h`` pixels. Runs in a worker thread: no
        I/O; read-only access to what ``view`` and ``env`` hold."""


@dataclass(frozen=True)
class SizeHints:
    """What size a widget wants in the page editor, in characters (additive, plugin API stays 1).

    Declare it on the widget class: ``size_hints = SizeHints((32, 8), (80, 16))``. ``min`` is the smallest size the
    widget renders sensibly, ``preferred`` the size "Natural sizes" gives it, ``max`` (optional) the most "Fill the
    page" grows it to, ``grow`` the axes it may grow on (``both``, ``width``, ``height`` or ``none``). A widget may
    also define ``preferred_size(view, cols_available) -> (w, h)`` (characters, from its content: rows, longest line); "Natural sizes" and "Fill the page" ask it with the source's live view and
    the width of the page, and keep the answer between ``min`` and ``max``. Saved layouts and "Keep sizes" are not affected."""

    min: tuple[int, int]
    preferred: tuple[int, int]
    max: tuple[int, int] | None = None
    grow: str = "both"

    def __post_init__(self) -> None:
        if self.grow not in ("both", "width", "height", "none"):
            raise ValueError("grow: both, width, height or none")
        if min(*self.min, *self.preferred) < 1 or (self.max is not None and min(self.max) < 1):
            raise ValueError("sizes are at least 1x1")


WidgetFactory = Callable[[Mapping[str, Any]], Widget]
"""Plugin.widgets values: ``factory(options) -> Widget``; a Widget class whose
``__init__`` accepts the options mapping qualifies. ``options`` is the box's
``options:`` mapping from the page config (empty when absent)."""


SecretLookup = Callable[[Mapping[str, Any], str], "str | None"]
"""``lookup(config, name) -> value | None``. Raises ``settings.secrets.NeedsReentry``
(a stored value cannot be decrypted) or ``ConfigError`` (unreadable file/env)."""


@dataclass(frozen=True)
class SourceHealth:
    """What ``Context.source_state`` returns (plugin API 1.13): ``state`` is ``"fresh"``, ``"stale"``, ``"failed"`` or
    ``"auth_failed"``; ``age`` the seconds since that source last updated successfully (``None`` = it never has;
    a source that is still starting is ``"stale"`` with ``age`` ``None``)."""

    state: str
    age: float | None = None

    @property
    def fresh(self) -> bool:
        return self.state == "fresh"


def source_health_lookup(store: Any) -> Callable[[str], "SourceHealth | None"] | None:
    """``Context(source_lookup=...)`` for a ``core.state.Store`` (``None`` without a store)."""
    if store is None:
        return None

    def lookup(source_id: str) -> SourceHealth | None:
        h = store.source_health(source_id)
        return None if h is None else SourceHealth(h[0], h[1])

    return lookup


class Context:
    """What the scheduler hands to ``Plugin.run``."""

    def __init__(
        self,
        id: str,
        config: Mapping[str, Any],
        *,
        publish: Callable[[Snapshot], None],
        set_status: Callable[..., None],
        interval: float = 30.0,
        logger: logging.Logger | None = None,
        http_factory: Callable[..., Any] | None = None,
        secret_lookup: SecretLookup | None = None,
        state_load: Callable[[], Any] | None = None,
        state_save: Callable[[Any], None] | None = None,
        fact_lookup: Callable[[str, str], Any] | None = None,
        source_lookup: Callable[[str], "SourceHealth | None"] | None = None,
        origin: str = "file",
    ) -> None:
        self.id = id
        self.origin = origin  # "file" (declared in the bootstrap file) or "ui" (settings database)
        self._source_lookup = source_lookup
        self._fact_lookup = fact_lookup
        # read-only view: a plugin must not change its own options
        self.config: Mapping[str, Any] = config if isinstance(config, MappingProxyType) else MappingProxyType(dict(config))
        self.interval = interval
        self.logger = logger or logging.getLogger(f"ttywall.plugin.{id}")
        self._publish = publish
        self._set_status = set_status
        self._http_factory = http_factory
        self._secret_lookup = secret_lookup
        self._state_load = state_load
        self._state_save = state_save
        self._state_mem: Any = None

    def secret(self, name: str, *, required: bool = False) -> str | None:
        """The secret's value at call time: a ``<name>_file`` / ``<name>_env``
        option of the instance, else the encrypted settings store. The plugin
        cannot tell which and must not care. Do not cache it across
        reconnects (rotation). A stored value that cannot be decrypted raises
        ``AuthError`` (the source becomes ``auth_failed``: "needs re-entry")."""
        if self._secret_lookup is None:
            return get_secret(self.config, name, required=required)
        try:
            v = self._secret_lookup(self.config, name)
        except ConfigError:
            raise
        except NeedsReentry:
            raise AuthError(f"secret {name!r} needs re-entry") from None
        if v is None and required:
            raise ConfigError(f"missing secret {name!r}: set it in the settings or give {name}_file / {name}_env")
        return v

    def value(self, name: str, default: str | None = None) -> str | None:
        """Non-secret option that may also come from ``_file``/``_env``."""
        return get_value(self.config, name, default)

    def http(self, **options: Any) -> Any:
        """The source's shared ``aiohttp.ClientSession`` (see core/httpclient.py):
        options ``verify``, ``ca_file``, ``fingerprint``, ``timeout`` (call
        arguments first, then the config entry). Do not close it."""
        if self._http_factory is None:
            raise RuntimeError("http session factory is not wired yet")
        return self._http_factory(self, **options)

    def load_state(self) -> Any:
        """What the instance last saved with ``save_state`` (plugin API 1.7), or ``None``. Survives a restart of
        ttywall (kept in the runtime state in the settings database, included in backups and exports of the runtime state; never put secrets in it). Plain JSON data only."""
        if self._state_load is None:
            return self._state_mem
        return self._state_load()

    def save_state(self, data: Any) -> None:
        """Keep a small JSON-serialisable value (a dict, at most 64 KiB serialised; larger or unserialisable
        values are dropped with a log line) for ``load_state``. Never put secrets in it."""
        if self._state_save is None:
            self._state_mem = data
        else:
            self._state_save(data)

    def fact(self, source_id: str, key: str, default: Any = None) -> Any:
        """A fact another source instance published last (plugin API 1.10), read-only: ``ctx.fact("k8s1",
        "node/node1/version")``. ``default`` when the source or the fact does not exist (yet): sources start
        side by side, so a plugin that needs a fact must cope with its absence and ask again later. Only the
        value of a fact is readable, never another source's options or secrets."""
        if self._fact_lookup is None:
            return default
        v = self._fact_lookup(source_id, key)
        return default if v is None else v

    def source_state(self, source_id: str) -> SourceHealth | None:
        """The health of another source instance (plugin API 1.13), read-only: ``ctx.source_state("ha1")`` is a
        ``SourceHealth(state, age)``, or ``None`` when no such source exists or the state cannot be read. Use it
        next to ``ctx.fact``: the store keeps a source's last facts after it failed, so a plugin that derives
        values from them must check that the source is ``fresh`` before publishing them as current."""
        if self._source_lookup is None:
            return None
        return self._source_lookup(source_id)

    def publish(self, snapshot: Snapshot) -> None:
        """Replace (or with ``partial=True`` merge into) this instance's items."""
        self._publish(snapshot)

    def set_status(self, state: SourceState | str, error: str | None = None) -> None:
        """Report source health (``"fresh"``, ``"stale"``, ``"failed"``,
        ``"auth_failed"`` or the ``SourceState`` member). A stream with nothing new
        calls ``set_status("fresh")`` at least once per interval as keep-alive."""
        self._set_status(SourceState(state), error)


CATEGORIES: dict[str, str] = {
    # IT
    "monitoring": "Monitoring and metrics", "servers": "Servers and virtual machines", "storage": "Storage and backup",
    "containers": "Containers and Kubernetes", "network": "Network", "dns": "DNS and domains",
    "security": "Security and updates", "cloud": "Cloud and status pages",
    # Work
    "ticketing": "Tickets and on-call", "code": "Code and builds", "chat": "Chat", "time": "Calendar and time",
    # Home and world
    "home": "Smart home and sensors", "energy": "Energy and power", "cameras": "Cameras", "media": "Media",
    "weather": "Weather and nature", "transport": "Transport", "space": "Space and radio",
    # Build your own
    "generic": "Generic and scripts", "builtin": "Built in",
}
"""Closed list of plugin categories (plugin API 1.5, more keys in 1.14), in menu order: key -> label of the group
in the source picker."""

CATEGORY_HEADINGS: dict[str, tuple[str, ...]] = {
    "IT": ("monitoring", "servers", "storage", "containers", "network", "dns", "security", "cloud"),
    "Work": ("ticketing", "code", "chat", "time"),
    "Home and world": ("home", "energy", "cameras", "media", "weather", "transport", "space"),
    "Build your own": ("generic", "builtin"),
}
"""The small headings over the groups (web interface and docs; not part of the plugin API). Every key of
``CATEGORIES`` stands under exactly one."""


@dataclass(frozen=True)
class Photo:
    """One photo of a source (plugin API 1.18, ``Plugin.photos``). ``id`` names it for ``Plugin.picture``: stable, at
    most 128 characters and saying nothing (a random id of the service, never a file name or path). Times are epoch
    seconds, 0 = not known: ``taken`` when the picture was made, ``added`` when it came into the source (upload).
    ``place`` and ``people`` are caption parts for a source's own opt-in options: leave them empty unless the user
    switched them on. ``width``/``height`` are hints (0 = not known); the picture itself decides."""

    id: str
    width: int = 0
    height: int = 0
    taken: float = 0.0
    added: float = 0.0
    place: str = ""
    people: tuple[str, ...] = ()


class Plugin:
    """Base class for source plugins. One instance per configured entry."""

    api: int | None = None  # major plugin API version this plugin was written for (set it: ``api = 1``)
    name: str = ""  # type name used in the config
    title: str = ""  # shown in the web interface (defaults to name)
    category: str = ""  # plugin API 1.5: one of ``CATEGORIES``; groups the type in "Add a source" (empty = generic)
    summary: str = ""  # plugin API 1.5: one line (<= 100 characters) shown on the type's tile
    keywords: tuple[str, ...] = ()  # plugin API 1.5: extra search words ("ups", "vpn")
    page_scenes: tuple[str, ...] = ()  # plugin API 1.15: full-screen graphics scenes (``graphics.scene``) that show this type; the picker marks it
    requires: tuple[str, ...] = ()  # plugin API 1.6: programs outside ttywall the type needs ("talosctl"); checked with shutil.which
    requires_when: Mapping[str, Mapping[str, str]] = {}  # plugin API 1.9: program -> {"field", "pattern"}: only needed while that option's value matches (re.search, case-insensitive); the form shows the note then, the picker says "for some options"
    config_schema: Mapping[str, Any] = {"type": "object"}  # extra keys of the entry
    secrets: Mapping[str, str] = {}  # secret name -> description (names only)
    secrets_multiline: tuple[str, ...] = ()  # secrets that are pasted files: the form shows a text area
    context_secret: str = ""  # a multiline secret holding a multi-context file (kubeconfig...): see ``contexts``
    default_interval: float = 30.0
    widgets: Mapping[str, WidgetFactory] = {}

    @staticmethod
    def contexts(text: str) -> tuple[list[str], str | None]:
        """For plugins with ``context_secret``: (context names, default context) of the pasted file.
        Returns names only, never credentials; raises ``ValueError`` (message must not quote the file)."""
        raise NotImplementedError

    async def choices(self, ctx: Context, field: str) -> list[dict[str, Any]]:
        """Optional, read-only lookup for the web form. A ``config_schema`` property marked
        ``"x-ttywall": {"choices": "<name>"}`` gets a "Choose from the list" button; the web interface then calls
        ``choices(ctx, "<name>")`` with the unsaved form (typed secrets included, for this call only) and shows the
        result in a searchable picker. Return a list of ``{"value": str, "label": str, "detail": str = "",
        "group": str = "", "facets": {"area": ["Office"], ...}}``: ``value`` is what is stored in the option,
        ``facets`` become filter drop-downs. Return names and current values only, never credentials. Raise
        ``AuthError`` or any exception for a failure (the message is redacted before it is shown). Limit: 5000 entries."""
        raise NotImplementedError(f"plugin {self.name!r} has no choices")

    @staticmethod
    def check_secret(name: str, text: str, config: Mapping[str, Any]) -> None:
        """Called by the web interface before it stores a pasted secret (a multiline one). Raise
        ``ValueError`` (never quoting ``text``) when it cannot work for this source."""

    async def run(self, ctx: Context) -> None:
        """Long-running. Default: publish everything ``collect`` yields."""
        async for snapshot in self.collect(ctx):
            ctx.publish(snapshot)

    async def collect(self, ctx: Context) -> AsyncIterator[Snapshot]:
        """Default poll loop: ``poll`` every ``ctx.interval`` seconds."""
        while True:
            yield await self.poll(ctx)
            await asyncio.sleep(ctx.interval)

    async def poll(self, ctx: Context) -> Snapshot:
        raise NotImplementedError(f"plugin {self.name!r} implements neither run, collect nor poll")

    async def test(self, ctx: Context) -> str:
        """Optional: one cheap authenticated request; returns a one-line
        result for "Test" in the web interface."""
        raise NotImplementedError(f"plugin {self.name!r} has no test")

    def frames(self, ctx: Context, camera: str, *, interval: float) -> AsyncIterator[bytes]:
        """Optional (plugin API 1.4), an async generator: encoded pictures (JPEG, PNG or PPM) of one camera, about
        one per ``interval`` seconds, until it is closed. Read-only. Raise ``AuthError`` for rejected credentials,
        anything else for a failure; clean up in ``finally`` (the camera hub closes the generator). Never log a
        picture or a URL with credentials. The picture is shown on displays, kept in memory only and forgotten
        30 seconds after the last display stopped showing it."""
        raise NotImplementedError(f"plugin {self.name!r} has no camera pictures")

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        """Optional extra check of the instance's options after ``config_schema`` (plugin API 1.4). Return None when
        fine, else ``(path, rule)``: where the problem is and a short rule name (``"credentials-in-url"``). Never
        quote a value: the result is shown in the web interface and logs. Plugin API 1.11: a plugin that declares
        an ``interval`` keyword (or ``**kwargs``) is also told the instance's poll interval in seconds (the
        ``interval`` option, else ``default_interval``), so a request budget can be checked at save time; a
        ``check_config(cls, options)`` without it keeps working. Secrets are not available here."""
        return None

    def photos(self, ctx: Context) -> Sequence[Photo] | None:
        """Optional (plugin API 1.18): the photos this source offers now, from what ``run``/``poll`` already fetched
        (no I/O: it is called often, on the event loop). None = not listed yet (the pages keep the last list); an
        empty list = there are none. Return the same object while nothing changed. The list is kept in memory only:
        never put it, an id or a caption into items, facts, saved state or a log."""
        return None

    async def picture(self, ctx: Context, photo_id: str) -> bytes:
        """Optional (plugin API 1.18): one photo of ``photos()`` as JPEG, PNG or WebP bytes (at most 16 MiB and 40
        megapixels; a preview of about screen size is best). Read-only. Called only while a display shows the photos.
        Raise ``AuthError`` for rejected credentials, anything else for a failure (the photo is skipped). The picture
        is kept in memory only and forgotten 30 seconds after the last display stopped showing it."""
        raise NotImplementedError(f"plugin {self.name!r} has no photos")

    @classmethod
    def has_photos(cls) -> bool:
        return cls.picture is not Plugin.picture

    @classmethod
    def has_frames(cls) -> bool:
        return cls.frames is not Plugin.frames


# ---- registry ----------------------------------------------------------------------


class PluginRegistry:
    """Maps plugin type names to Plugin subclasses."""

    def __init__(self) -> None:
        self._classes: dict[str, type[Plugin]] = {}
        self.refused: dict[str, str] = {}  # type name -> why it was not loaded
        self.origins: dict[str, str] = {}  # type name -> where it came from (built-in, entry point, plugin directory)
        self._origin = "built-in"

    def register(self, cls: type[Plugin], name: str | None = None) -> None:
        n = name or cls.name
        if not n:
            raise ValueError(f"{cls!r} has no name")
        api = getattr(cls, "api", None)
        if api is None:
            log.warning("plugin %r declares no 'api'; assuming plugin API %d (add 'api = %d')",
                        n, UNDECLARED_API, UNDECLARED_API)
            api = UNDECLARED_API
        if api != API_MAJOR:
            reason = (f"plugin {n!r} refused: written for plugin API {api!r}, "
                      f"this server provides API {API_MAJOR} (version {API_VERSION[0]}.{API_VERSION[1]})")
            self.refused[n] = reason
            self._classes.pop(n, None)
            log.error(reason)
            return
        self.refused.pop(n, None)
        self._classes[n] = cls
        self.origins[n] = self._origin

    def get(self, type_name: str) -> type[Plugin]:
        if type_name in self.refused:
            raise KeyError(self.refused[type_name])
        try:
            return self._classes[type_name]
        except KeyError:
            raise KeyError(
                f"unknown plugin type {type_name!r} (known: {', '.join(sorted(self._classes)) or 'none'})"
            ) from None

    def names(self) -> list[str]:
        return sorted(self._classes)

    def load_builtins(self) -> None:
        self._origin = "built-in"
        for type_name, target in BUILTIN_PLUGINS.items():
            mod_name, _, attr = target.partition(":")
            try:
                mod = importlib.import_module(mod_name)
            except ModuleNotFoundError as e:
                if e.name == mod_name:
                    continue  # not written yet
                log.error("built-in plugin %s failed to import: %s", type_name, e)
                continue
            except Exception as e:  # noqa: BLE001
                log.error("built-in plugin %s failed to import: %s", type_name, e)
                continue
            cls = getattr(mod, attr, None)
            if inspect.isclass(cls) and issubclass(cls, Plugin):
                self.register(cls, type_name)

    def load_entry_points(self) -> None:
        for ep in importlib.metadata.entry_points(group=ENTRY_POINT_GROUP):
            if ep.name in self._classes:
                continue  # built-ins win
            try:
                cls = ep.load()
            except Exception as e:  # noqa: BLE001
                log.error("plugin entry point %s failed to load: %s", ep.name, e)
                continue
            if inspect.isclass(cls) and issubclass(cls, Plugin):
                dist = getattr(getattr(ep, "dist", None), "name", None)
                self._origin = f"entry point ({dist})" if dist else "entry point"
                self.register(cls, ep.name)
                self._origin = "built-in"

    def load_dirs(self, dirs: list[str] | tuple[str, ...]) -> None:
        """Import every ``*.py`` in each directory; register the Plugin
        subclasses defined there (by their ``name``)."""
        for d in dirs:
            self._origin = f"plugin directory ({d})"
            for f in sorted(Path(d).glob("*.py")):
                if f.name.startswith("_"):
                    continue
                spec = importlib.util.spec_from_file_location(f"ttywall_ext_{f.stem}", f)
                if spec is None or spec.loader is None:
                    continue
                try:
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)
                except Exception as e:  # noqa: BLE001
                    log.error("plugin file %s failed to load: %s", f, e)
                    continue
                from ttywall.render import extsaver  # a file may also hold screensavers (#89)

                extsaver.register_module(mod, self._origin)
                for obj in vars(mod).values():
                    if (
                        inspect.isclass(obj)
                        and issubclass(obj, Plugin)
                        and obj is not Plugin
                        and obj.__module__ == mod.__name__
                        and obj.name
                    ):
                        self.register(obj)
        self._origin = "built-in"


def load_registry(plugin_dirs: list[str] | tuple[str, ...] = ()) -> PluginRegistry:
    """Built-ins, then entry points, then ``plugin_dirs`` (later wins on dirs)."""
    reg = PluginRegistry()
    reg.load_builtins()
    reg.load_entry_points()
    from ttywall.render import extsaver

    extsaver.load_entry_points()
    reg.load_dirs(plugin_dirs)
    return reg
