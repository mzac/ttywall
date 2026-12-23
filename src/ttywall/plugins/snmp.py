"""snmp plugin: switches, printers, UPSes and appliances over SNMP v2c / v3 (docs/plugins/snmp.md).

Read-only: GET and GETBULK only (``_snmp.py`` cannot build anything else). Profiles for IF-MIB, HOST-RESOURCES-MIB,
UPS-MIB (RFC 1628), Printer-MIB (RFC 3805), ENTITY-SENSOR-MIB and custom OIDs with thresholds. The community and the
v3 user and keys are secrets (``ctx.secret``).
"""

from __future__ import annotations

import fnmatch
import math
import re
import shlex
import time
from collections import deque
from dataclasses import replace
from typing import Any, Callable, Mapping, Sequence

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, Snapshot, SizeHints, SourceView
from ttywall.plugin_api import GraphWidget, TermProfile
import ttywall.plugins._rates as R
import ttywall.plugins._snmp as S
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, SEV_FG, SEV_WORD, V_SPARK, Cell, draw_big,
                                     draw_table, fmt_age, fmt_num, notice, parse_options, plan_columns, spark,
                                     threshold_severity)

SEVERITY_DEFAULTS = {"interface_down": "crit", "interface_errors": "warn", "on_battery": "warn", "battery_low": "crit",
                     "printer_jam": "crit"}
SEV_CHOICES = ["ok", "info", "warn", "crit"]
PROFILES = ["if_mib", "host_resources", "ups", "printer", "entity_sensor"]
DEFAULT_PROFILES = ["if_mib"]
MIN_INTERVAL = 10.0
MAX_OIDS = 60
HISTORY = 60
STATIC_REFRESH = 600.0            # names, aliases, speeds and types of interfaces change rarely: read them every 10 min
CUSTOM_OPTIONS = {"scale": float, "unit": str, "warn": float, "crit": float, "warn_below": float, "crit_below": float,
                  "map": str, "rate": ("yes", "no")}

O = S.parse_oid
SYSTEM = {"descr": O("1.3.6.1.2.1.1.1.0"), "uptime": O("1.3.6.1.2.1.1.3.0"), "name": O("1.3.6.1.2.1.1.5.0")}
IF_NAME, IF_DESCR, IF_ALIAS = O("1.3.6.1.2.1.31.1.1.1.1"), O("1.3.6.1.2.1.2.2.1.2"), O("1.3.6.1.2.1.31.1.1.1.18")
IF_TYPE, IF_HIGH_SPEED, IF_SPEED = O("1.3.6.1.2.1.2.2.1.3"), O("1.3.6.1.2.1.31.1.1.1.15"), O("1.3.6.1.2.1.2.2.1.5")
IF_ADMIN, IF_OPER = O("1.3.6.1.2.1.2.2.1.7"), O("1.3.6.1.2.1.2.2.1.8")
IF_IN_ERR, IF_OUT_ERR, IF_IN_DISC, IF_OUT_DISC = (O("1.3.6.1.2.1.2.2.1.14"), O("1.3.6.1.2.1.2.2.1.20"),
                                                    O("1.3.6.1.2.1.2.2.1.13"), O("1.3.6.1.2.1.2.2.1.19"))
IF_HC_IN, IF_HC_OUT = O("1.3.6.1.2.1.31.1.1.1.6"), O("1.3.6.1.2.1.31.1.1.1.10")
IF_IN, IF_OUT = O("1.3.6.1.2.1.2.2.1.10"), O("1.3.6.1.2.1.2.2.1.16")
IF_LOOPBACK = 24
OPER_WORDS = {1: "up", 2: "down", 3: "testing", 4: "unknown", 5: "dormant", 6: "not present", 7: "lower layer down"}

HR_CPU = O("1.3.6.1.2.1.25.3.3.1.2")
HR_ST = {k: O(f"1.3.6.1.2.1.25.2.3.1.{n}") for k, n in (("type", 2), ("descr", 3), ("unit", 4), ("size", 5), ("used", 6))}
HR_FIXED, HR_RAM = O("1.3.6.1.2.1.25.2.1.4"), O("1.3.6.1.2.1.25.2.1.2")

UPS = O("1.3.6.1.2.1.33.1")
UPS_SCALARS = {"battery_status": UPS + (2, 1, 0), "seconds_on_battery": UPS + (2, 2, 0), "minutes_remaining": UPS + (2, 3, 0),
               "charge": UPS + (2, 4, 0), "battery_temp": UPS + (2, 7, 0), "output_source": UPS + (4, 1, 0),
               "alarms": UPS + (6, 1, 0)}
UPS_LOAD, UPS_IN_VOLT = UPS + (4, 4, 1, 5), UPS + (3, 3, 1, 3)
BATTERY_WORDS = {1: "unknown", 2: "normal", 3: "low", 4: "depleted"}
SOURCE_WORDS = {1: "other", 2: "none", 3: "normal", 4: "bypass", 5: "battery", 6: "booster", 7: "reducer"}

PRT_SUP = {k: O(f"1.3.6.1.2.1.43.11.1.1.{n}") for k, n in (("class", 4), ("descr", 6), ("max", 8), ("level", 9))}
PRT_IN = {k: O(f"1.3.6.1.2.1.43.8.2.1.{n}") for k, n in (("max", 9), ("level", 10), ("name", 13))}
PRT_ALERT = {k: O(f"1.3.6.1.2.1.43.18.1.1.{n}") for k, n in (("severity", 2), ("code", 7), ("descr", 8))}
PRT_JAM = 8

ENT_NAME = O("1.3.6.1.2.1.47.1.1.1.1.7")
SENSOR = {k: O(f"1.3.6.1.2.1.99.1.1.1.{n}") for k, n in (("type", 1), ("scale", 2), ("precision", 3), ("value", 4), ("status", 5))}
SENSOR_CELSIUS = 8


# ---- helpers ---------------------------------------------------------------------------------------------------


def text(v: Any, limit: int = 60) -> str:
    """Text from an agent is untrusted: decoded, printable characters only, bounded."""
    if isinstance(v, bytes):
        v = v.decode("utf-8", "replace")
    s = "".join(c if c.isprintable() else " " for c in str(v if v is not None else ""))
    return " ".join(s.split())[:limit]


def num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_") or "x"


def by_index(rows: Sequence[tuple[S.Oid, Any]], base: S.Oid) -> dict[S.Oid, Any]:
    return {oid[len(base):]: v for oid, v in rows}


def idx_text(idx: S.Oid) -> str:
    return ".".join(str(n) for n in idx)


def parse_custom(line: str, n: int) -> dict[str, Any]:
    """``name=1.3.6.1.4.1... [scale=0.1] [unit=C] [warn=70] [crit=85] [warn_below=..] [crit_below=..] [rate=yes]
    [map=1:up:ok,2:down:crit]``."""
    where = f"option oids, line {n}"
    try:
        parts = shlex.split(line)
    except ValueError:
        raise ValueError(f"{where}: unbalanced quotes") from None
    if not parts:
        raise ValueError(f"{where}: empty")
    name, sep, oid = parts[0].partition("=")
    name = name.strip()
    if not sep or not name or len(name) > 60 or not name.isprintable():
        raise ValueError(f"{where}: use 'name=OID'")
    try:
        parsed = S.parse_oid(oid)
    except ValueError as e:
        raise ValueError(f"{where}: {e}") from None
    opts = parse_options(shlex.join(parts[1:]), CUSTOM_OPTIONS, where)
    mapping: dict[int, tuple[str, Severity]] = {}
    for ent in (opts.pop("map", "") or "").split(","):
        if not ent.strip():
            continue
        bits = ent.split(":")
        try:
            if len(bits) not in (2, 3):
                raise ValueError
            sev = Severity.parse(bits[-1])
            mapping[int(bits[0])] = (bits[1] if len(bits) == 3 else bits[0], sev)
        except (ValueError, KeyError):
            raise ValueError(f"{where}: map entries look like 1:up:ok or 2:crit") from None
    if opts.get("scale") == 0:
        raise ValueError(f"{where}: scale must not be 0")
    return {"name": name, "oid": parsed, "map": mapping, **opts}


def fmt_bps(v: float | None) -> str:
    if v is None:
        return "-"
    for div, suf in ((1e9, "G"), (1e6, "M"), (1e3, "k")):
        if v >= div:
            return f"{v / div:.1f}{suf}"
    return f"{v:.0f}"


def compile_patterns(lines: Sequence[Any]) -> list[str]:
    return [str(p).strip().lower() for p in (lines or []) if str(p).strip()]


def matches(pats: Sequence[str], *names: str) -> bool:
    return any(fnmatch.fnmatchcase(n.lower(), p) for p in pats for n in names if n)


class SnmpPlugin(Plugin):
    api = 1
    name = "snmp"
    title = "SNMP"
    category = "network"
    summary = "Switches, printers, UPSes and appliances over SNMP v2c/v3 (read-only)."
    keywords = ("snmp", "switch", "ups", "printer", "toner", "interfaces", "mib", "if-mib", "v3")
    default_interval = 60.0
    secrets = {"community": "SNMP v2c community string (a read-only one)",
               "user": "SNMPv3 user name (USM)",
               "auth_key": "SNMPv3 authentication key",
               "priv_key": "SNMPv3 privacy (encryption) key"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["host"],
        "properties": {
            "host": {"type": "string", "minLength": 1, "title": "Host",
                     "description": "Name or address of the device, e.g. sw1.example.net or 192.0.2.10",
                     "x-ttywall": {"order": 1}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 161, "title": "UDP port",
                     "x-ttywall": {"order": 2, "advanced": True}},
            "version": {"enum": ["2c", "3"], "default": "2c", "title": "SNMP version",
                        "description": "2c needs the community secret; 3 needs user and auth_key (and priv_key for authPriv)",
                        "x-ttywall": {"order": 3}},
            "security_level": {"enum": ["authPriv", "authNoPriv"], "default": "authPriv", "title": "v3 security level",
                               "description": "authPriv: authenticated and encrypted (AES-128). authNoPriv: authenticated only",
                               "x-ttywall": {"order": 4, "group": "SNMPv3"}},
            "auth_protocol": {"enum": list(S.AUTH_PROTOCOLS), "default": "sha", "title": "v3 authentication protocol",
                              "x-ttywall": {"order": 5, "group": "SNMPv3"}},
            "context": {"type": "string", "default": "", "title": "v3 context name",
                        "description": "Only for agents that use contexts (VLAN-aware bridges); usually empty",
                        "x-ttywall": {"order": 6, "group": "SNMPv3", "advanced": True}},
            "profiles": {"type": "array", "items": {"type": "string"}, "default": DEFAULT_PROFILES, "title": "Profiles",
                         "description": "One per line, from: if_mib (interfaces), host_resources (CPU, disks), ups (UPS-MIB), "
                                        "printer (toner, paper, jams), entity_sensor (temperatures)",
                         "x-ttywall": {"order": 7}},
            "interfaces": {"type": "array", "items": {"type": "string"}, "title": "Shown interfaces",
                           "description": "One pattern per line, matched against the name, description and alias (Gi1/0/*, uplink*). "
                                          "Empty: all except loopbacks",
                           "x-ttywall": {"order": 8, "group": "Interfaces"}},
            "ignore": {"type": "array", "items": {"type": "string"}, "title": "Ignored interfaces",
                       "description": "Patterns that are never shown (Vlan*, Null*)",
                       "x-ttywall": {"order": 9, "group": "Interfaces"}},
            "watch": {"type": "array", "items": {"type": "string"}, "title": "Interfaces that must be up",
                      "description": "Patterns: an administratively enabled interface that is not up is a problem. "
                                     "Empty: no interface is judged down (unused switch ports are down)",
                      "x-ttywall": {"order": 10, "group": "Interfaces"}},
            "errors_per_min": {"type": "number", "minimum": 0, "default": 10, "title": "Errors per minute that warn",
                               "description": "Input/output errors plus discards rising faster than this on an interface. 0 turns it off",
                               "x-ttywall": {"order": 11, "group": "Interfaces", "advanced": True}},
            "storage_ignore": {"type": "array", "items": {"type": "string"}, "title": "Ignored storage",
                               "description": "Patterns for HOST-RESOURCES storage descriptions (/run*, /snap/*)",
                               "x-ttywall": {"order": 12, "group": "Host resources"}},
            "cpu_warn": {"type": "number", "default": 85, "title": "CPU warning at",
                         "x-ttywall": {"order": 13, "group": "Host resources", "unit": "%", "advanced": True}},
            "cpu_crit": {"type": "number", "default": 95, "title": "CPU critical at",
                         "x-ttywall": {"order": 14, "group": "Host resources", "unit": "%", "advanced": True}},
            "storage_warn": {"type": "number", "default": 85, "title": "Disk warning at",
                             "x-ttywall": {"order": 15, "group": "Host resources", "unit": "%", "advanced": True}},
            "storage_crit": {"type": "number", "default": 95, "title": "Disk critical at",
                             "x-ttywall": {"order": 16, "group": "Host resources", "unit": "%", "advanced": True}},
            "temp_warn": {"type": "number", "default": 65, "title": "Temperature warning at",
                          "x-ttywall": {"order": 17, "unit": "C", "advanced": True}},
            "temp_crit": {"type": "number", "default": 80, "title": "Temperature critical at",
                          "x-ttywall": {"order": 18, "unit": "C", "advanced": True}},
            "battery_warn": {"type": "number", "default": 50, "title": "UPS charge warning below",
                             "x-ttywall": {"order": 19, "group": "UPS", "unit": "%", "advanced": True}},
            "battery_crit": {"type": "number", "default": 20, "title": "UPS charge critical below",
                             "x-ttywall": {"order": 20, "group": "UPS", "unit": "%", "advanced": True}},
            "load_warn": {"type": "number", "default": 80, "title": "UPS load warning at",
                          "x-ttywall": {"order": 21, "group": "UPS", "unit": "%", "advanced": True}},
            "load_crit": {"type": "number", "default": 95, "title": "UPS load critical at",
                          "x-ttywall": {"order": 22, "group": "UPS", "unit": "%", "advanced": True}},
            "supply_warn": {"type": "number", "default": 15, "title": "Toner/paper warning below",
                            "x-ttywall": {"order": 23, "group": "Printer", "unit": "%", "advanced": True}},
            "supply_crit": {"type": "number", "default": 5, "title": "Toner/paper critical below",
                            "x-ttywall": {"order": 24, "group": "Printer", "unit": "%", "advanced": True}},
            "oids": {"type": "array", "items": {"type": "string"}, "maxItems": MAX_OIDS, "title": "Custom OIDs",
                     "description": "One per line: name=OID, then optional key=value pairs: scale=0.1 unit=C warn=70 crit=85 "
                                    "warn_below=10 crit_below=5 rate=yes map=1:up:ok,2:down:crit. "
                                    "Example: temp=1.3.6.1.4.1.99999.1.1.0 scale=0.1 unit=C warn=60 crit=75",
                     "x-ttywall": {"order": 25}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k.replace("_", " ")}
                                        for k, d in SEVERITY_DEFAULTS.items()},
                         "x-ttywall": {"order": 26, "advanced": True}},
            **R.schema(27),
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        if interval is not None and interval < MIN_INTERVAL:
            return (["interval"], "interval-too-short")
        names = set()
        for n, line in enumerate(options.get("oids") or [], 1):
            try:
                c = parse_custom(str(line), n)
            except ValueError:
                return (["oids", n - 1], "invalid-oid-line")
            if c["name"] in names:
                return (["oids", n - 1], "duplicate-name")
            names.add(c["name"])
        if options.get("version") == "3" and options.get("security_level", "authPriv") not in ("authPriv", "authNoPriv"):
            return (["security_level"], "unknown-level")
        profiles = options.get("profiles", DEFAULT_PROFILES)
        if any(p not in PROFILES for p in profiles or []):
            return (["profiles"], "unknown-profile")
        if not (profiles or options.get("oids")):
            return (["profiles"], "nothing-to-read")
        if options.get("graphs") and "if_mib" not in (profiles or []):
            return (["graphs"], "needs-if_mib")
        return R.check_graphs(options)

    def __init__(self, now: Callable[[], float] = time.time, client_factory: Callable[..., S.SnmpClient] = S.SnmpClient) -> None:
        self._now = now
        self._factory = client_factory
        self._ctr: dict[str, tuple[float, int, int]] = {}      # counter key -> (time, value, bits)
        self._hist: dict[str, deque[float]] = {}
        self._static: tuple[float, dict[str, dict[S.Oid, Any]]] | None = None
        self._graphs: R.RateGraphs | None = None
        self._graph_if: dict[str, tuple[S.Oid, float | None]] = {}   # graph name -> (ifIndex, speed in bit/s)
        self._boot: int | None = None                                # last sysUpTime, to see a reboot

    # ---- traffic graphs

    def _rate_graphs(self, ctx: Context) -> R.RateGraphs:
        if self._graphs is None:
            self._graphs = R.RateGraphs(ctx.config.get("graphs"), int(ctx.config.get("graph_step", R.DEFAULT_STEP)))
        return self._graphs

    def _graph_reset(self) -> None:
        if self._graphs is not None:
            self._graphs.reset()

    async def _graph_read(self, ctx: Context, cl: S.SnmpClient) -> None:
        """One reading of the graphed interfaces' octet counters (GET): 64-bit, else 32-bit."""
        graphs = self._rate_graphs(ctx)
        if not self._graph_if:
            return
        oids = [SYSTEM["uptime"]]
        for idx, _speed in self._graph_if.values():
            oids += [base + idx for base in (IF_HC_IN, IF_HC_OUT, IF_IN, IF_OUT)]
        got = await cl.get(oids)
        now = self._now()
        up = got.get(SYSTEM["uptime"])
        if isinstance(up, int):
            if self._boot is not None and up < self._boot:
                graphs.reset()                      # the agent restarted: its counters did too
            self._boot = int(up)
        period = float(ctx.config.get("sample_interval") or ctx.interval)
        for name, (idx, speed) in self._graph_if.items():
            for direction, high, low in (("rx", IF_HC_IN, IF_IN), ("tx", IF_HC_OUT, IF_OUT)):
                wide = got.get(high + idx)
                value = wide if isinstance(wide, int) else got.get(low + idx)
                graphs.add(name, direction, now, value if isinstance(value, int) else None, R.max_gap(period),
                           wrap_bits=None if isinstance(wide, int) else 32, speed_bps=speed,
                           counter=(idx, isinstance(wide, int)))

    async def _sample(self, ctx: Context) -> Snapshot | None:
        if not self._graph_if:
            return None
        cl = self._client(ctx)
        try:
            await self._graph_read(ctx, cl)
        except S.SnmpAuthError as e:
            raise AuthError(f"the device rejected the SNMP credentials: {e}") from None
        finally:
            cl.close()
        series = self._rate_graphs(ctx).series()
        return Snapshot(partial=True, series=series) if series else None

    async def run(self, ctx: Context) -> None:
        every = ctx.config.get("sample_interval") if ctx.config.get("graphs") else None
        await R.sample_loop(self, ctx, float(every) if every else None, self._sample, self._graph_reset)

    # ---- client

    def _client(self, ctx: Context) -> S.SnmpClient:
        cfg = ctx.config
        host, port = str(cfg["host"]), int(cfg.get("port", 161))
        timeout = float(cfg.get("timeout") or 2.0)
        try:
            if str(cfg.get("version", "2c")) == "3":
                user = ctx.secret("user", required=True) or ""
                akey = ctx.secret("auth_key", required=True) or ""
                priv = None
                if cfg.get("security_level", "authPriv") == "authPriv":
                    priv = ("aes", ctx.secret("priv_key", required=True) or "")
                return self._factory(host, port, version="3", user=user, auth=(str(cfg.get("auth_protocol", "sha")), akey),
                                     priv=priv, context=str(cfg.get("context") or ""), timeout=timeout)
            return self._factory(host, port, version="2c", community=ctx.secret("community", required=True) or "", timeout=timeout)
        except ValueError as e:
            raise ValueError(f"cannot set up SNMP: {e}") from None

    async def poll(self, ctx: Context) -> Snapshot:
        if ctx.interval < MIN_INTERVAL:
            raise ValueError(f"the interval must be at least {MIN_INTERVAL:g} seconds")
        customs = [parse_custom(str(x), n) for n, x in enumerate(ctx.config.get("oids") or [], 1)]
        cl = self._client(ctx)
        try:
            snap = await self._poll(ctx, cl, customs)
            if ctx.config.get("graphs"):
                await self._graph_read(ctx, cl)
                snap = replace(snap, series=self._rate_graphs(ctx).series())
            return snap
        except S.SnmpAuthError as e:
            raise AuthError(f"the device rejected the SNMP credentials: {e}") from None
        except S.SnmpError as e:
            raise ValueError(f"unexpected SNMP answer: {e}") from None
        finally:
            cl.close()

    async def test(self, ctx: Context) -> str:
        cl = self._client(ctx)
        try:
            got = await cl.get(list(SYSTEM.values()))
        except S.SnmpAuthError as e:
            raise AuthError(f"the device rejected the SNMP credentials: {e}") from None
        except S.SnmpError as e:
            raise ConnectionError(f"the device answered, but: {e}") from None
        finally:
            cl.close()
        if not got:
            raise ConnectionError("the device answered, but not with a system name or description")
        up = got.get(SYSTEM["uptime"])
        return (f"{text(got.get(SYSTEM['name'])) or 'device'}: {text(got.get(SYSTEM['descr']), 50)}"
                + (f", up {fmt_age(up / 100.0)}" if isinstance(up, int) else ""))

    # ---- one poll

    async def _poll(self, ctx: Context, cl: S.SnmpClient, customs: list[dict[str, Any]]) -> Snapshot:
        cfg = ctx.config
        now = self._now()
        sev = {**SEVERITY_DEFAULTS, **(cfg.get("severity") or {})}
        profiles = [p for p in (cfg.get("profiles", DEFAULT_PROFILES) or []) if p in PROFILES]
        items: list[Item] = []
        rows: list[dict[str, Any]] = []
        facts: dict[str, Any] = {"kind": "snmp"}
        sysd = await cl.get(list(SYSTEM.values()))
        facts["name"] = text(sysd.get(SYSTEM["name"]))
        facts["descr"] = text(sysd.get(SYSTEM["descr"]), 80)
        up = sysd.get(SYSTEM["uptime"])
        facts["uptime"] = up / 100.0 if isinstance(up, int) else None
        if "if_mib" in profiles:
            await self._if_mib(cl, cfg, sev, now, items, rows, facts)
        if "host_resources" in profiles:
            await self._host_resources(cl, cfg, items, rows, facts)
        if "ups" in profiles:
            await self._ups(cl, cfg, sev, items, rows, facts)
        if "printer" in profiles:
            await self._printer(cl, cfg, sev, items, rows, facts)
        if "entity_sensor" in profiles:
            await self._sensors(cl, cfg, items, rows, facts)
        if customs:
            await self._customs(cl, customs, now, items, rows, facts)
        if not sysd and not items:
            raise ValueError("the device answered, but with nothing we asked for")
        seen = {k for k in self._ctr if any(i.key == k.split("|")[0] for i in items)}
        for k in [k for k in self._ctr if k not in seen]:
            del self._ctr[k]
        facts["rows"] = rows
        facts["requests"] = cl.requests
        return Snapshot(items=tuple(items), facts=facts)

    # -- counters

    def _rate(self, key: str, now: float, value: Any, scale: float = 1.0) -> float | None:
        """Per-second rate of a counter between polls; None for the first poll, a reset or a wrap we cannot tell."""
        if not isinstance(value, int) or isinstance(value, bool):
            return None
        bits = getattr(value, "bits", 32)
        prev = self._ctr.get(key)
        self._ctr[key] = (now, int(value), bits)
        if prev is None or now <= prev[0]:
            return None
        d = int(value) - prev[1]
        if d < 0:
            if bits != 32 or prev[1] < 2 ** 31:
                return None
            d += 2 ** 32
        return d * scale / (now - prev[0])

    def _push(self, key: str, v: float | None) -> list[float]:
        h = self._hist.setdefault(key, deque(maxlen=HISTORY))
        if v is not None:
            h.append(round(v, 3))
        return list(h)

    # -- IF-MIB

    async def _if_mib(self, cl, cfg, sev, now, items, rows, facts) -> None:
        if self._static is None or now - self._static[0] > STATIC_REFRESH:
            st: dict[str, dict[S.Oid, Any]] = {}
            for k, base in (("name", IF_NAME), ("descr", IF_DESCR), ("alias", IF_ALIAS), ("type", IF_TYPE), ("high", IF_HIGH_SPEED),
                            ("speed", IF_SPEED)):
                st[k] = by_index(await cl.walk(base), base)
            self._static = (now, st)
        st = self._static[1]
        admin = by_index(await cl.walk(IF_ADMIN), IF_ADMIN)
        oper = by_index(await cl.walk(IF_OPER), IF_OPER)
        shown_pats = compile_patterns(cfg.get("interfaces") or [])
        ignore = compile_patterns(cfg.get("ignore") or [])
        watch = compile_patterns(cfg.get("watch") or [])
        pick: list[S.Oid] = []
        for idx in sorted(oper):
            nm = text(st["name"].get(idx) or st["descr"].get(idx) or idx_text(idx))
            names = (nm, text(st["descr"].get(idx)), text(st["alias"].get(idx)))
            if shown_pats:
                if not matches(shown_pats, *names):
                    continue
            elif st["type"].get(idx) == IF_LOOPBACK:
                continue
            if matches(ignore, *names):
                continue
            pick.append(idx)
        pick = pick[:200]
        candidates = [(idx, tuple(text(st[k].get(idx)) for k in ("name", "descr", "alias"))) for idx in sorted(oper)]
        self._graph_if = {}
        for name, pattern in R.parse_graphs(cfg.get("graphs")):
            idx = R.first_match(pattern, candidates)
            if idx is not None:
                high = st["high"].get(idx)
                speed = float(high) * 1e6 if isinstance(high, int) and high else float(st["speed"].get(idx) or 0)
                self._graph_if[name] = (idx, speed or None)
        hc_in = by_index(await cl.walk(IF_HC_IN), IF_HC_IN)
        hc_out = by_index(await cl.walk(IF_HC_OUT), IF_HC_OUT)
        # 32-bit counters only when some shown interface has no 64-bit one (old agents, some virtual interfaces)
        lo_in = by_index(await cl.walk(IF_IN), IF_IN) if any(i not in hc_in for i in pick) else {}
        lo_out = by_index(await cl.walk(IF_OUT), IF_OUT) if any(i not in hc_out for i in pick) else {}
        errs = {k: by_index(await cl.walk(b), b) for k, b in (("ie", IF_IN_ERR), ("oe", IF_OUT_ERR), ("id", IF_IN_DISC), ("od", IF_OUT_DISC))}
        limit = float(cfg.get("errors_per_min", 10))
        up_n = down_n = 0
        for idx in pick:
            ix = idx_text(idx)
            descr, alias = text(st["descr"].get(idx)), text(st["alias"].get(idx))
            nm = text(st["name"].get(idx) or descr or ix)
            names = (nm, descr, alias)
            ad, op = admin.get(idx, 1), oper.get(idx, 4)
            key = f"if/{ix}"
            rin = self._rate(f"{key}|in", now, hc_in.get(idx, lo_in.get(idx)), 8.0)
            rout = self._rate(f"{key}|out", now, hc_out.get(idx, lo_out.get(idx)), 8.0)
            errsum = sum(v for v in (errs[k].get(idx) for k in errs) if isinstance(v, int))
            erate = self._rate(f"{key}|err", now, S.Counter64(errsum) if any(isinstance(errs[k].get(idx), int) for k in errs) else None, 60.0)
            hist = self._push(key, (rin or 0) + (rout or 0) if rin is not None or rout is not None else None)
            speed = st["high"].get(idx)
            speed_bps = float(speed) * 1e6 if isinstance(speed, int) and speed else (float(st["speed"].get(idx) or 0) or None)
            watched = bool(watch) and matches(watch, *names)
            if ad == 2:
                level, detail = Severity.OK, "administratively down"
            elif op == 1:
                level, detail = Severity.OK, "up"
                up_n += 1
            else:
                word = OPER_WORDS.get(op, "down")
                level, detail = (Severity.parse(sev["interface_down"]), word) if watched else (Severity.OK, word)
                down_n += 1
            if op == 1 and ad != 2 and limit > 0 and erate is not None and erate >= limit:
                level = max(level, Severity.parse(sev["interface_errors"]))
                detail = f"up, {erate:.0f} errors/discards per minute"
            labels = {"kind": "interface", "interface": nm}
            if rin is not None:
                labels["rx_bps"] = str(round(rin))
            if rout is not None:
                labels["tx_bps"] = str(round(rout))
            items.append(Item(key, nm + (f" ({alias})" if alias and alias != nm else ""), level, detail, labels=labels))
            rows.append({"group": "interfaces", "name": nm, "alias": alias, "text": detail, "sev": level.label, "in_bps": rin,
                         "out_bps": rout, "speed_bps": speed_bps, "err_per_min": erate, "oper": OPER_WORDS.get(op, "?"),
                         "admin": "down" if ad == 2 else "up", "watched": watched, "history": hist})
        facts.update(if_up=up_n, if_down=down_n, if_total=len(pick))

    # -- HOST-RESOURCES

    async def _host_resources(self, cl, cfg, items, rows, facts) -> None:
        loads = [v for _, v in await cl.walk(HR_CPU) if isinstance(v, int)]
        if loads:
            avg = sum(loads) / len(loads)
            s = threshold_severity(avg, float(cfg.get("cpu_warn", 85)), float(cfg.get("cpu_crit", 95)))
            facts["cpu"] = round(avg, 1)
            items.append(Item("cpu", "CPU", s, f"{avg:.0f}%" + (f" over {len(loads)} cores" if len(loads) > 1 else ""),
                              labels={"kind": "cpu"}))
            rows.append({"group": "host", "name": "CPU", "text": f"{avg:.0f}%", "value": avg, "unit": "%", "sev": s.label,
                         "history": self._push("cpu", avg)})
        t = {k: by_index(await cl.walk(b), b) for k, b in HR_ST.items()}
        ign = compile_patterns(cfg.get("storage_ignore") or [])
        warn, crit = float(cfg.get("storage_warn", 85)), float(cfg.get("storage_crit", 95))
        for idx, ty in sorted(t["type"].items()):
            if ty not in (HR_FIXED, HR_RAM):
                continue
            descr = text(t["descr"].get(idx)) or idx_text(idx)
            size, used, unit = t["size"].get(idx), t["used"].get(idx), t["unit"].get(idx)
            if not (isinstance(size, int) and isinstance(used, int) and isinstance(unit, int)) or size <= 0 or matches(ign, descr):
                continue
            pct = min(100.0, 100.0 * used / size)
            ram = ty == HR_RAM
            s = Severity.OK if ram else threshold_severity(pct, warn, crit)   # RAM includes caches: shown, never judged
            tot = size * unit
            detail = f"{pct:.0f}% of {fmt_num(float(tot), 'B')}"
            items.append(Item(f"storage/{idx_text(idx)}", descr, s, detail, labels={"kind": "ram" if ram else "storage"}))
            rows.append({"group": "host", "name": descr, "text": detail, "value": pct, "unit": "%", "sev": s.label, "history": []})
            if ram:
                facts["ram_percent"] = round(pct, 1)

    # -- UPS-MIB

    async def _ups(self, cl, cfg, sev, items, rows, facts) -> None:
        got = await cl.get(list(UPS_SCALARS.values()))
        v = {k: got.get(o) for k, o in UPS_SCALARS.items()}
        if not got:
            raise ValueError("the device has no UPS-MIB")
        bs, src, charge = v["battery_status"], v["output_source"], num(v["charge"])
        on_batt = src == 5 or (isinstance(v["seconds_on_battery"], int) and v["seconds_on_battery"] > 0)
        level, detail = Severity.OK, "mains power" if src in (3, None) else SOURCE_WORDS.get(src, "?")
        if on_batt:
            level = Severity.parse(sev["on_battery"])
            mins = num(v["minutes_remaining"])
            detail = "on battery" + (f", {mins:.0f} min left" if mins is not None else "")
        items.append(Item("ups/power", "UPS power", level, detail, labels={"kind": "ups"}))
        rows.append({"group": "ups", "name": "Power", "text": detail, "sev": level.label, "history": []})
        if bs in (3, 4):
            level = Severity.parse(sev["battery_low"])
            btext = BATTERY_WORDS[bs]
        else:
            level, btext = Severity.OK, BATTERY_WORDS.get(bs, "unknown")
        if charge is not None:
            level = max(level, threshold_severity(charge, float(cfg.get("battery_warn", 50)), float(cfg.get("battery_crit", 20)), "below"))
            btext += f", {charge:.0f}% charge"
        items.append(Item("ups/battery", "UPS battery", level, btext, labels={"kind": "ups"}))
        rows.append({"group": "ups", "name": "Battery", "text": btext, "value": charge, "unit": "%", "sev": level.label,
                     "history": self._push("ups/charge", charge)})
        load = [x for _, x in await cl.walk(UPS_LOAD) if isinstance(x, int)]
        if load:
            peak = max(load)
            s = threshold_severity(peak, float(cfg.get("load_warn", 80)), float(cfg.get("load_crit", 95)))
            items.append(Item("ups/load", "UPS load", s, f"{peak}%", labels={"kind": "ups"}))
            rows.append({"group": "ups", "name": "Load", "text": f"{peak}%", "value": float(peak), "unit": "%", "sev": s.label,
                         "history": self._push("ups/load", peak)})
            facts["ups_load"] = peak
        temp = num(v["battery_temp"])
        if temp is not None:
            rows.append({"group": "ups", "name": "Battery temperature", "text": f"{temp:.0f} C", "value": temp, "unit": "C",
                         "sev": "ok", "history": []})
        alarms = num(v["alarms"])
        if alarms:
            items.append(Item("ups/alarms", "UPS alarms", Severity.WARN, f"{alarms:.0f} alarm(s) active", labels={"kind": "ups"}))
        facts.update(ups_charge=charge, on_battery=bool(on_batt), ups_runtime_min=num(v["minutes_remaining"]),
                     ups_temperature=temp)

    # -- Printer-MIB

    async def _printer(self, cl, cfg, sev, items, rows, facts) -> None:
        warn, crit = float(cfg.get("supply_warn", 15)), float(cfg.get("supply_crit", 5))
        sup = {k: by_index(await cl.walk(b), b) for k, b in PRT_SUP.items()}
        low = 0
        for idx in sorted(sup["level"]):
            descr = text(sup["descr"].get(idx)) or f"supply {idx_text(idx)}"
            lvl, cap, cls = sup["level"].get(idx), sup["max"].get(idx), sup["class"].get(idx)
            if not isinstance(lvl, int):
                continue
            waste = cls == 4          # a receptacle that is filled (waste toner), not consumed
            pct: float | None = None
            if lvl == -3:
                s, detail = Severity.OK, "some remain"
            elif lvl < 0 or not isinstance(cap, int) or cap <= 0:
                continue
            else:
                pct = 100.0 * lvl / cap
                if waste:
                    s = threshold_severity(pct, 80.0, 95.0)
                    detail = f"{pct:.0f}% full"
                else:
                    s = Severity.CRIT if lvl == 0 else threshold_severity(pct, warn, crit, "below")
                    detail = "empty" if lvl == 0 else f"{pct:.0f}% left"
            low += s >= Severity.WARN
            items.append(Item(f"supply/{idx_text(idx)}", descr, s, detail, labels={"kind": "supply"}))
            rows.append({"group": "supplies", "name": descr, "text": detail, "value": pct, "unit": "%", "sev": s.label, "history": []})
        paper = {k: by_index(await cl.walk(b), b) for k, b in PRT_IN.items()}
        for idx in sorted(paper["level"]):
            name = text(paper["name"].get(idx)) or f"tray {idx_text(idx)}"
            lvl, cap = paper["level"].get(idx), paper["max"].get(idx)
            if not isinstance(lvl, int) or lvl == -2:
                continue
            if lvl == -3:
                s, detail, pct = Severity.OK, "some paper", None
            elif lvl == 0:
                s, detail, pct = Severity.CRIT, "empty", 0.0
            elif isinstance(cap, int) and cap > 0 and lvl > 0:
                pct = 100.0 * lvl / cap
                s = threshold_severity(pct, warn, crit, "below")
                detail = f"{pct:.0f}% left"
            else:
                continue
            low += s >= Severity.WARN
            items.append(Item(f"tray/{idx_text(idx)}", name, s, detail, labels={"kind": "tray"}))
            rows.append({"group": "trays", "name": name, "text": detail, "value": pct, "unit": "%", "sev": s.label, "history": []})
        alerts = {k: by_index(await cl.walk(b), b) for k, b in PRT_ALERT.items()}
        jam = 0
        for n, idx in enumerate(sorted(alerts["severity"])[:30]):
            sv, code = alerts["severity"].get(idx), alerts["code"].get(idx)
            descr = text(alerts["descr"].get(idx)) or "printer alert"
            if code == PRT_JAM:
                s, jam = Severity.parse(sev["printer_jam"]), jam + 1
                descr = "Paper jam"
            elif sv == 3:
                s = Severity.CRIT
            elif sv == 4:
                s = Severity.WARN
            else:
                continue
            items.append(Item(f"alert/{idx_text(idx)}", descr, s, f"code {code}" if code is not None else "", labels={"kind": "alert"}))
            rows.append({"group": "alerts", "name": descr, "text": s.label, "sev": s.label, "history": []})
        facts.update(printer_low=low, printer_alerts=len([r for r in rows if r["group"] == "alerts"]), printer_jams=jam)

    # -- ENTITY-SENSOR-MIB

    async def _sensors(self, cl, cfg, items, rows, facts) -> None:
        t = {k: by_index(await cl.walk(b), b) for k, b in SENSOR.items()}
        if not t["type"]:
            return
        names = by_index(await cl.walk(ENT_NAME), ENT_NAME)
        warn, crit = float(cfg.get("temp_warn", 65)), float(cfg.get("temp_crit", 80))
        hottest: float | None = None
        for idx in sorted(t["type"]):
            if t["type"][idx] != SENSOR_CELSIUS:
                continue
            raw, scale = t["value"].get(idx), t["scale"].get(idx, 9)
            nm = text(names.get(idx)) or f"sensor {idx_text(idx)}"
            if t["status"].get(idx, 1) != 1 or not isinstance(raw, int) or not isinstance(scale, int):
                items.append(Item(f"sensor/{idx_text(idx)}", nm, Severity.WARN, "sensor not operational", labels={"kind": "temperature"}))
                continue
            prec = t["precision"].get(idx, 0)
            prec = prec if isinstance(prec, int) and -8 <= prec <= 9 else 0
            # RFC 3433: the value is fixed-point with ``precision`` decimal places, in units of 10^(3*(scale-9))
            val = raw / 10.0 ** prec * 10.0 ** (3 * (scale - 9))
            s = threshold_severity(val, warn, crit)
            hottest = val if hottest is None else max(hottest, val)
            items.append(Item(f"sensor/{idx_text(idx)}", nm, s, f"{val:.1f} C", labels={"kind": "temperature"}))
            rows.append({"group": "sensors", "name": nm, "text": f"{val:.1f} C", "value": val, "unit": "C", "sev": s.label,
                         "history": self._push(f"sensor/{idx_text(idx)}", val)})
        facts["temperature"] = hottest

    # -- custom OIDs

    async def _customs(self, cl, customs, now, items, rows, facts) -> None:
        got = await cl.get([c["oid"] for c in customs])
        for c in customs:
            name, raw = c["name"], got.get(c["oid"])
            key = f"oid/{name}"
            if raw is None:
                items.append(Item(key, name, Severity.UNKNOWN, "the device has no such object", labels={"kind": "oid"}))
                continue
            unit = c.get("unit", "")
            scale = c.get("scale", 1.0)
            val: float | None = None
            if isinstance(raw, bytes):     # many vendor MIBs send numbers as text ("23.5"): use them as numbers
                try:
                    f = float(raw.decode("ascii").strip())
                except (UnicodeDecodeError, ValueError):
                    pass
                else:
                    if math.isfinite(f):
                        raw = int(f) if f.is_integer() else f
            if c.get("rate") == "yes":
                val = self._rate(f"{key}|rate", now, raw, scale)
            elif isinstance(raw, (int, float)):
                val = float(raw) * scale
            level, shown = Severity.OK, text(raw)
            if isinstance(raw, int) and raw in c["map"] and not c.get("rate") == "yes":
                label, level = c["map"][raw]
                shown = label
            elif isinstance(raw, (int, float)) or c.get("rate") == "yes":
                shown = "-" if val is None else fmt_num(val, unit)
                if val is not None:
                    level = max(threshold_severity(val, c.get("warn"), c.get("crit")),
                                threshold_severity(val, c.get("warn_below"), c.get("crit_below"), "below"))
            elif any(k in c for k in ("warn", "crit", "warn_below", "crit_below")):
                level, shown = Severity.UNKNOWN, f"not a number: {shown}"
            items.append(Item(key, name, level, shown, labels={"kind": "oid"}))
            rows.append({"group": "custom", "name": name, "text": shown, "value": val, "unit": unit, "sev": level.label,
                         "history": self._push(key, val)})
            if val is not None:
                facts[f"oid_{slug(name)}"] = round(val, 4)


# ---- widgets ---------------------------------------------------------------------------------------------------

_BY_LABEL = {s.label: s for s in Severity}


def _sev_fg(label: str, stale: bool) -> int:
    return C_GREY if stale else SEV_FG.get(_BY_LABEL.get(label, Severity.OK), C_WHITE)


def _group(view: SourceView, group: str | None) -> list[Mapping[str, Any]]:
    return [r for r in (view.facts.get("rows") or []) if group is None or r["group"] == group]


class InterfacesWidget:
    """Interfaces, worst first: state, in/out rate, errors and an activity sparkline. Options: ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = _group(view, "interfaces")
        if not rows:
            notice(canvas, view, "no interfaces" if view.items else "no data")
            return
        stale = view.status.state.value != "fresh"
        rows = sorted(rows, key=lambda r: (-int(_BY_LABEL.get(r["sev"], Severity.OK)), r["name"].lower()))
        if self.max:
            rows = rows[: self.max]
        sp = min(24, max(8, canvas.w - 64)) if canvas.w >= 72 else 0
        cols = [Column("SEV", 4, 10), Column("INTERFACE", 8, 9, max_width=24), Column("STATE", 8, 6, max_width=26),
                Column("IN", 5, 4, "r", 6), Column("OUT", 5, 4, "r", 6)]
        if sp:
            cols.append(Column("ACTIVITY", sp, 3))
        cells = []
        for r in rows:
            sv = _BY_LABEL.get(r["sev"], Severity.OK)
            line = [Cell(SEV_WORD.get(sv, "?"), _sev_fg(r["sev"], stale), sv >= Severity.WARN), Cell(r["name"], C_WHITE),
                    Cell(r["text"], C_GREY), Cell(fmt_bps(r["in_bps"]), C_DIM if stale else C_WHITE),
                    Cell(fmt_bps(r["out_bps"]), C_DIM if stale else C_WHITE)]
            if sp:
                line.append(Cell(" " * sp))
            cells.append(tuple(line))
        draw_table(canvas, tuple(cols), cells, hide_empty=False)
        if sp and canvas.h > 1:
            shown = min(len(rows), canvas.h - 1)
            x = 0
            for i, w in plan_columns(tuple(cols), cells, canvas.w):
                if cols[i].title == "ACTIVITY":
                    for y, r in enumerate(rows[:shown], 1):
                        spark(canvas, x, y, w, r["history"], V_SPARK, unit="b")
                x += w + 2


class TableWidget:
    """Everything else as a table: name, value and state. Options: ``group`` (interfaces, host, ups, supplies, trays,
    alerts, sensors, custom; empty = all but interfaces) and ``max``."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.group = str(o["group"]) if o.get("group") else None
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = [r for r in _group(view, self.group) if self.group or r["group"] != "interfaces"]
        if not rows:
            notice(canvas, view, "nothing to show" if view.items else "no data")
            return
        stale = view.status.state.value != "fresh"
        rows = sorted(rows, key=lambda r: -int(_BY_LABEL.get(r["sev"], Severity.OK)))
        if self.max:
            rows = rows[: self.max]
        cells = []
        for r in rows:
            sv = _BY_LABEL.get(r["sev"], Severity.OK)
            cells.append((Cell(SEV_WORD.get(sv, "?"), _sev_fg(r["sev"], stale), sv >= Severity.WARN), Cell(r["name"], C_WHITE),
                          Cell(r["text"], C_GREY if stale else _sev_fg(r["sev"], False) if sv >= Severity.WARN else C_WHITE)))
        draw_table(canvas, (Column("SEV", 4, 10), Column("NAME", 8, 9, max_width=30), Column("VALUE", 8, 8)), cells)


class ValueWidget:
    """One number, big. Options: ``metric`` (the row's name, e.g. ``Battery`` or a custom OID's name; default the first)."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.metric = str((options or {}).get("metric") or "")

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        rows = [r for r in _group(view, None) if r["group"] != "interfaces"]
        row = next((r for r in rows if r["name"] == self.metric), None) if self.metric else (rows[0] if rows else None)
        if row is None:
            notice(canvas, view, "no such value" if rows else "no data")
            return
        stale = view.status.state.value != "fresh"
        fg = _sev_fg(row["sev"], stale)
        canvas.text_ellipsis(0, 0, row["name"], canvas.w, C_GREY if stale else C_WHITE, bold=True)
        val = row["text"] if row.get("value") is None else fmt_num(row["value"], row.get("unit", ""))
        if canvas.h >= 4 and draw_big(canvas, 0, 1, val, fg, canvas.w, canvas.h - 1):
            return
        canvas.text_ellipsis(0, 1, val, canvas.w, fg, bold=True)


SnmpPlugin.widgets = {"interfaces": InterfacesWidget, "table": TableWidget, "value": ValueWidget, "graph": GraphWidget}
InterfacesWidget.size_hints = SizeHints((32, 8), (70, 16), None, "both")
TableWidget.size_hints = SizeHints((30, 4), (50, 10), None, "both")
ValueWidget.size_hints = SizeHints((14, 3), (24, 8), (40, 12), "both")
