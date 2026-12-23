"""solaredge plugin: a SolarEdge inverter over local Modbus TCP, SunSpec registers (docs/plugins/solaredge.md).

Read-only: the client (``_modbus.py``) can only build "read holding registers" requests. The registers are those of
SolarEdge's "SunSpec Implementation Technical Note" (version 3.3), protocol (base 0) addresses: common block at 40000,
inverter model 101-103 at 40069, then optionally the multiple-MPPT model 160 (Synergy units) and up to three meters
(a common block and model 201-204 each). The facts are those of the ``energy`` source. The battery is not read: its
registers are not in the published note.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from ttywall.plugin_api import Context, Item, Plugin, Severity, Snapshot
import ttywall.plugins._energy_direct as E
from ttywall.plugins._energy_day import DayRecorder
from ttywall.plugins._modbus import ModbusException, ModbusReader

COMMON = (40000, 4)         # "SunS", model id 1, length
INVERTER = (40069, 40)      # 40069-40108
AFTER_INVERTER = 40121      # model 160, or the first meter's common block
METER_STEP = 174            # from one meter block to the next
METER_LEN = 122             # common block (67 registers) and the meter model up to the energy scale factor
METERS = 3
STATUS = {1: "off", 2: "sleeping", 3: "starting", 4: "producing", 5: "throttled", 6: "shutting down", 7: "fault",
          8: "standby"}
ASLEEP = (1, 2)
FAULT = 7
TIMEOUT_S = 10.0


def s16(v: int) -> int | None:
    """SunSpec int16 and scale factor; 0x8000 = not implemented."""
    return None if v == 0x8000 else v - 0x10000 if v & 0x8000 else v


def scaled(raw: int | None, sf: int) -> float | None:
    """``raw`` with its scale factor register (a power of ten)."""
    e = s16(sf)
    if raw is None or e is None or not -10 <= e <= 10:
        return None
    return raw * 10 ** e if e >= 0 else raw / 10 ** -e


def acc32(high: int, low: int) -> int | None:
    """An energy counter. 0 and all ones = not implemented."""
    v = high << 16 | low
    return None if v in (0, 0xFFFFFFFF) else v


def text(regs: list[int]) -> str:
    return b"".join(r.to_bytes(2, "big") for r in regs).split(b"\0")[0].decode("ascii", "replace").strip()


def kwh(raw: int | None, sf: int) -> float | None:
    wh = scaled(raw, sf)
    return None if wh is None else wh / 1000.0


async def grid_meter(mb: ModbusReader) -> list[int] | None:
    """The registers of the first export/import meter, or None. Production and consumption meters are passed over."""
    try:
        model, length = await mb.read(AFTER_INVERTER, 2)
        base = AFTER_INVERTER + (2 + length if model == 160 else 0)   # Synergy inverters move the meters up
        for n in range(METERS):
            at = base + n * METER_STEP
            if (await mb.read(at, 2))[0] != 1:
                return None
            regs = await mb.read(at, METER_LEN)
            options = text(regs[34:42]).lower()
            if 201 <= regs[67] <= 204 and ("export" in options or "import" in options):
                return regs
    except ModbusException as exc:
        if exc.code != 2:       # 2 = illegal address: there is no such meter
            raise
    return None


class SolarEdgePlugin(Plugin):
    api = 1
    name = "solaredge"
    title = "SolarEdge inverter (Modbus TCP)"
    category = "energy"
    page_scenes = ("energy",)
    summary = "Solar and grid power from a SolarEdge inverter over local Modbus TCP, read-only."
    keywords = ("solar", "pv", "inverter", "sunspec", "grid", "setapp", "modbus meter")
    default_interval = 10.0
    secrets: dict[str, str] = {}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["host"],
        "properties": {
            "host": {"type": "string", "minLength": 1, "maxLength": 253, "title": "Inverter",
                     "description": "Host name or address of the inverter on the wired network, e.g. "
                                    "inverter.example.net (turn on Modbus TCP there first)", "x-ttywall": {"order": 1}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "default": 1502, "title": "Port",
                     "description": "1502 where Modbus TCP is set up with SetApp, 502 on inverters with a display",
                     "x-ttywall": {"order": 2}},
            "unit": {"type": "integer", "minimum": 0, "maximum": 255, "default": 1, "title": "Device id",
                     "description": "Modbus id of the inverter", "x-ttywall": {"order": 3, "advanced": True}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {"inverter_fault": {"enum": E.SEV_CHOICES, "default": "warn",
                                                           "title": "Inverter fault"}},
                         "x-ttywall": {"order": 4, "advanced": True}},
        },
    }

    def __init__(self) -> None:
        self._keeper = E.SeriesKeeper()
        self._day = DayRecorder()
        self._clock = time.time

    async def poll(self, ctx: Context) -> Snapshot:
        self._day.load(ctx)
        inverter, meter = await self._read(ctx)
        return self._day.attach(ctx, self._build(ctx, inverter, meter), self.name)

    async def _read(self, ctx: Context) -> tuple[list[int], list[int] | None]:
        """One connection per poll: the inverter accepts only one Modbus client, so it is not held open."""
        host, port = str(ctx.config["host"]), int(ctx.config.get("port", 1502))
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), TIMEOUT_S)
        except (OSError, asyncio.TimeoutError):
            raise ConnectionError(f"cannot connect to Modbus TCP (port {port}): is it turned on at the inverter, and "
                                  "is no other program connected to it?") from None
        try:
            mb = ModbusReader(reader, writer, int(ctx.config.get("unit", 1)), TIMEOUT_S)
            common = await mb.read(*COMMON)
            if common[:3] != [0x5375, 0x6E53, 1]:
                raise ValueError("the device has no SunSpec registers: is this a SolarEdge inverter?")
            inverter = await mb.read(*INVERTER)
            if inverter[0] not in (101, 102, 103):
                raise ValueError("the device is not a SunSpec inverter")
            return inverter, await grid_meter(mb)
        except asyncio.TimeoutError:
            raise ConnectionError("the inverter did not answer in time (check the device id)") from None
        finally:
            writer.close()

    def _build(self, ctx: Context, inv: list[int], meter: list[int] | None) -> Snapshot:
        def reg(address: int) -> int:
            return inv[address - INVERTER[0]]

        status = reg(40107)
        word = STATUS.get(status)
        ac = scaled(s16(reg(40083)), reg(40084))
        # at night the inverter sleeps: it may report no power or a little consumption, which is no solar power
        pv = 0.0 if status in ASLEEP else max(0.0, ac) if ac is not None else None
        grid = None
        totals: dict[str, float | None] = {"pv_today": kwh(acc32(reg(40093), reg(40094)), reg(40095))}
        if meter is not None:
            power = scaled(s16(meter[85]), meter[89])
            grid = -power if power is not None else None      # the meter counts export as positive
            totals["export_today"] = kwh(acc32(meter[105], meter[106]), meter[121])
            totals["import_today"] = kwh(acc32(meter[113], meter[114]), meter[121])
        # a battery on the DC side that charges from the grid makes the AC power negative: that is not house power
        load = max(0.0, grid + (pv if status in ASLEEP else ac)) if pv is not None and grid is not None else None
        if pv is None and grid is None and status != FAULT:     # a fault is shown even without power values
            raise ValueError("the inverter has no power values")
        now = self._clock()
        today = E.day_share(self._day, now, time.strftime("%y%m%d", time.localtime(now)), totals)
        made, imp, exp = (today.get(k) for k in ("pv_today", "import_today", "export_today"))
        if made is not None and imp is not None and exp is not None:
            today["load_today"] = max(0.0, made + imp - exp)
        items: list[Item] = []
        extra: dict[str, Any] = {}
        if word is not None:
            sev, message = Severity.OK, word
            if status == FAULT:
                sev = Severity.parse((ctx.config.get("severity") or {}).get("inverter_fault", "warn"))
                vendor = reg(40108)
                if vendor not in (0, 0xFFFF):
                    message = f"fault (code {vendor})"
            items.append(Item("inverter", "Inverter", sev, message, labels={"kind": "inverter"}))
            if word != "producing":
                extra["mode"] = word
        return E.build({"pv": pv, "load": load, "grid": grid, "battery": None}, self._keeper, today=today,
                       extra=extra, items=items)

    async def test(self, ctx: Context) -> str:  # type: ignore[override]
        inverter, meter = await self._read(ctx)
        state = STATUS.get(inverter[40107 - INVERTER[0]], "state unknown")
        return f"reading the inverter ({state}), " + ("with a grid meter" if meter else "no export/import meter")


SolarEdgePlugin.widgets = dict(E.WIDGETS)
