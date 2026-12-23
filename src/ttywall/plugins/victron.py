"""victron plugin: a Victron GX device (Cerbo GX, Venus OS) over Modbus TCP (docs/plugins/victron.md).

Read-only: the client (``_modbus.py``) can only build "read holding registers" requests. The registers are those of
``com.victronenergy.system`` (unit id 100) in Victron's public register list. The facts are those of the ``energy``
source, so its widgets and the energy page work unchanged.
"""

from __future__ import annotations

import asyncio
from typing import Any, Mapping

from ttywall.plugin_api import Context, Item, Plugin, Severity, Snapshot
import ttywall.plugins._energy_direct as E
from ttywall.plugins._energy_day import DayRecorder
from ttywall.plugins._modbus import ModbusReader

AC = (808, 19)      # 808-816 PV on AC (output, grid, genset), 817-819 consumption, 820-822 grid, 826 active input
DC = (840, 11)      # 840 battery voltage, 842 battery power, 843 state of charge, 850 DC-coupled PV
SOURCE_GRID, SOURCE_GENERATOR, SOURCE_SHORE, SOURCE_NONE = 1, 2, 3, 240
SEVERITY_DEFAULTS = {"grid_outage": "crit", "battery_low": "warn", "battery_critical": "crit"}
TIMEOUT_S = 10.0


def u16(v: int) -> float | None:
    """Unsigned register; 0xFFFF = no value."""
    return None if v == 0xFFFF else float(v)


def power(v: int) -> float | None:
    """Unsigned power register. A few negative watts (an inverter at night) wrap around to about 65 kW: they are 0."""
    return 0.0 if 0xFF00 <= v < 0xFFFF else u16(v)


def s16(v: int) -> float | None:
    """Signed register; 0x7FFF = no value."""
    return None if v == 0x7FFF else float(v - 0x10000 if v & 0x8000 else v)


def total(values: list[float | None]) -> float | None:
    known = [v for v in values if v is not None]
    return sum(known) if known else None


class VictronPlugin(Plugin):
    api = 1
    name = "victron"
    title = "Victron GX (Modbus TCP)"
    category = "energy"
    page_scenes = ("energy",)
    summary = "Solar, battery and grid power from a Victron GX device over Modbus TCP, read-only."
    keywords = ("solar", "pv", "battery", "cerbo", "venus os", "multiplus", "inverter", "grid")
    default_interval = 5.0
    secrets: dict[str, str] = {}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["host"],
        "properties": {
            "host": {"type": "string", "minLength": 1, "maxLength": 253, "title": "GX device",
                     "description": "Host name or address of the GX device, e.g. gx.example.net (turn on Modbus TCP "
                                    "there under Settings > Services)", "x-ttywall": {"order": 1}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 502, "title": "Port",
                     "x-ttywall": {"order": 2}},
            "unit": {"type": "integer", "minimum": 0, "maximum": 255, "default": 100, "title": "Unit id",
                     "description": "Unit id of the system service (100 on a GX device)",
                     "x-ttywall": {"order": 3, "advanced": True}},
            "grid_alarm": {"type": "boolean", "default": True, "title": "Grid loss is a problem",
                           "description": "Turn off for an off-grid system, which never has an AC input",
                           "x-ttywall": {"order": 4, "group": "Problems"}},
            "battery_low_pct": {"type": "integer", "minimum": 0, "maximum": 100, "default": 20,
                                "title": "Battery low at", "description": "Percent; 0 = never a problem",
                                "x-ttywall": {"order": 5, "group": "Problems", "unit": "%"}},
            "battery_critical_pct": {"type": "integer", "minimum": 0, "maximum": 100, "default": 10,
                                     "title": "Battery critical at", "description": "Percent; 0 = never a problem",
                                     "x-ttywall": {"order": 6, "group": "Problems", "unit": "%"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": E.SEV_CHOICES, "default": d, "title": t} for k, d, t in (
                             ("grid_outage", "crit", "Grid lost"),
                             ("battery_low", "warn", "Battery below the low level"),
                             ("battery_critical", "crit", "Battery below the critical level"))},
                         "x-ttywall": {"order": 7, "advanced": True}},
        },
    }

    @classmethod
    def check_config(cls, options: Mapping[str, Any], **_: Any):  # type: ignore[override]
        lo, crit = options.get("battery_low_pct", 20), options.get("battery_critical_pct", 10)
        if lo and crit and crit > lo:
            return ("battery_critical_pct", "must not be above battery_low_pct")
        return None

    def __init__(self) -> None:
        self._keeper = E.SeriesKeeper()
        self._day = DayRecorder()

    async def poll(self, ctx: Context) -> Snapshot:
        return self._day.attach(ctx, await self._current(ctx), self.name)

    async def _current(self, ctx: Context) -> Snapshot:
        host, port = str(ctx.config["host"]), int(ctx.config.get("port", 502))
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), TIMEOUT_S)
        except (OSError, asyncio.TimeoutError):
            raise ConnectionError(f"cannot connect to Modbus TCP (port {port}): is it turned on at the GX device?") \
                from None
        try:
            mb = ModbusReader(reader, writer, int(ctx.config.get("unit", 100)), TIMEOUT_S)
            ac = await mb.read(*AC)
            dc = await mb.read(*DC)
        except asyncio.TimeoutError:
            raise ConnectionError("the GX device did not answer in time") from None
        finally:
            writer.close()
        return self._build(ctx, {AC[0] + i: v for i, v in enumerate(ac)} | {DC[0] + i: v for i, v in enumerate(dc)})

    def _build(self, ctx: Context, reg: Mapping[int, int]) -> Snapshot:
        pv = total([power(reg[a]) for a in (*range(808, 817), 850)])
        load = total([power(reg[a]) for a in range(817, 820)])
        grid = total([s16(reg[a]) for a in range(820, 823)])
        battery = soc = None
        if u16(reg[840]):   # a system without a battery reads 0 V, and 0 % must not pass as an empty battery
            battery, soc = s16(reg[842]), u16(reg[843])
        if pv is None and load is None and grid is None and soc is None:
            raise ValueError("the GX device has no power values")
        source = reg[826]
        sev = {**SEVERITY_DEFAULTS, **(ctx.config.get("severity") or {})}
        items: list[Item] = []
        extra: dict[str, Any] = {}
        if source == SOURCE_GENERATOR:
            extra["mode"] = "generator"
        if ctx.config.get("grid_alarm", True):
            if source == SOURCE_NONE:
                extra["grid_ok"] = 0
                items.append(Item("grid", "Grid", Severity.parse(sev["grid_outage"]), "outage: no AC input",
                                  labels={"kind": "grid"}))
            elif source in (SOURCE_GRID, SOURCE_SHORE):
                extra["grid_ok"] = 1
                items.append(Item("grid", "Grid", Severity.OK, "grid power present", labels={"kind": "grid"}))
        return E.build({"pv": pv, "load": load, "grid": grid, "battery": battery}, self._keeper, soc=soc, extra=extra,
                       items=items, low=int(ctx.config.get("battery_low_pct", 20)),
                       crit=int(ctx.config.get("battery_critical_pct", 10)), sev=sev)

    async def test(self, ctx: Context) -> str:  # type: ignore[override]
        snap = await self.poll(ctx)
        return "reading " + ", ".join(sorted(k for k in snap.facts if k.endswith("_w") or k == "battery_pct"))


VictronPlugin.widgets = dict(E.WIDGETS)
