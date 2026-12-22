"""p1 plugin: a smart meter's P1 port (DSMR telegrams) read over TCP (docs/plugins/p1.md).

A serial-to-network bridge (ser2net, a P1 reader with a TCP port) sends the meter's telegrams. The plugin connects,
reads one telegram and closes: nothing is ever written to the socket. Meter serial numbers are not published.
The facts are those of the ``energy`` source (grid power, import and export today).
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from ttywall.plugin_api import Context, Plugin, Snapshot
import ttywall.plugins._energy_direct as E
from ttywall.plugins._energy_day import DayRecorder

TELEGRAM = re.compile(rb"/[^!]*!([0-9A-Fa-f]{4})?\r?\n")
MAX_BYTES = 32768
TIMEOUT_S = 25.0    # a DSMR 4 meter sends every 10 s, and the first telegram after connecting is usually cut
MIDNIGHT_GAP_S = 900.0  # the last reading of the day before may be this old to start today's counting from it


def crc16(data: bytes) -> int:
    """CRC-16/ARC (polynomial 0xA001 reflected, start 0): over the telegram from ``/`` to ``!``."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def find_telegram(buf: bytes) -> tuple[str | None, int, int]:
    """(the first complete telegram with a good checksum or None, bytes used, telegrams with a bad one)."""
    pos = bad = 0
    while True:
        m = TELEGRAM.search(buf, pos)
        if m is None:
            return None, pos, bad
        pos = m.end()
        raw = m.group(0)
        text = raw.decode("ascii", "replace")
        given = m.group(1)
        if given is not None:
            if crc16(raw[:raw.rindex(b"!") + 1]) == int(given, 16):
                return text, pos, bad
        elif not re.search(r"(?m)^[13]-\d:0\.2\.8\(|^0-0:96\.1\.4\(", text):
            return text, pos, bad   # DSMR 2/3 telegrams have no checksum; newer ones must have one
        bad += 1


def value(telegram: str, code: str, unit: str) -> float | None:
    m = re.search(rf"(?m)^1-\d:{re.escape(code)}\((\d{{1,9}}(?:\.\d{{1,4}})?)\*{unit}\)", telegram)
    return float(m.group(1)) if m else None


def energy_total(telegram: str, direction: int) -> float | None:
    """The meter's total (``x.8.0``) or the sum of its tariff registers (``x.8.1``, ``x.8.2``)."""
    whole = value(telegram, f"{direction}.8.0", "kWh")
    if whole is not None:
        return whole
    parts = [value(telegram, f"{direction}.8.{t}", "kWh") for t in (1, 2)]
    return sum(p for p in parts if p is not None) if any(p is not None for p in parts) else None


def meter_day(telegram: str) -> str | None:
    """The meter's own local date (YYMMDD); old meters send none."""
    m = re.search(r"(?m)^0-0:1\.0\.0\((\d{6})\d{6}[SW]?\)", telegram)
    return m.group(1) if m else None


class P1Plugin(Plugin):
    api = 1
    name = "p1"
    title = "P1 smart meter (DSMR)"
    category = "home"
    summary = "Grid import and export from a smart meter's P1 port, over a serial-to-network bridge."
    keywords = ("dsmr", "smart meter", "slimme meter", "ser2net", "grid", "electricity", "power")
    default_interval = 15.0   # plus the wait for a telegram (up to 20 s on DSMR 4): must stay below 3 intervals
    secrets: dict[str, str] = {}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["host", "port"],
        "properties": {
            "host": {"type": "string", "minLength": 1, "maxLength": 253, "title": "Bridge host",
                     "description": "Host name or address of the serial-to-network bridge, e.g. p1.example.net",
                     "x-ttywall": {"order": 1}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "title": "Port",
                     "description": "TCP port on which the bridge sends the telegrams", "x-ttywall": {"order": 2}},
        },
    }

    def __init__(self) -> None:
        self._keeper = E.SeriesKeeper()
        self._day = DayRecorder()
        self._clock = time.time

    async def poll(self, ctx: Context) -> Snapshot:
        self._day.load(ctx)
        telegram = await self._read(str(ctx.config["host"]), int(ctx.config["port"]))
        return self._day.attach(ctx, self._build(telegram), self.name)

    async def _read(self, host: str, port: int) -> str:
        """One telegram. Only reads: the writer is used to close the connection and for nothing else."""
        buf, bad = b"", 0
        writer = None
        try:
            async with asyncio.timeout(TIMEOUT_S):
                try:
                    reader, writer = await asyncio.open_connection(host, port)
                except OSError:
                    raise ConnectionError(f"cannot connect to the bridge (port {port})") from None
                while True:
                    data = await reader.read(4096)
                    if not data:
                        raise ConnectionError(f"the bridge closed the connection (port {port}) before a telegram")
                    buf += data
                    telegram, used, n = find_telegram(buf)
                    bad += n
                    if telegram is not None:
                        return telegram
                    buf = buf[used:][-MAX_BYTES:]
                    if bad >= 3:
                        raise ValueError("the telegrams have a wrong checksum: check the bridge's serial settings")
        except TimeoutError:
            if bad:
                raise ValueError("the telegrams have a wrong checksum: check the bridge's serial settings") from None
            raise ConnectionError(f"no complete telegram from the bridge (port {port}) in {TIMEOUT_S:g} s") from None
        except ConnectionResetError:
            raise ConnectionError(f"the bridge reset the connection (port {port})") from None
        finally:
            if writer is not None:
                writer.close()

    def _build(self, telegram: str) -> Snapshot:
        used, returned = value(telegram, "1.7.0", "kW"), value(telegram, "2.7.0", "kW")
        if used is None and returned is None:
            raise ValueError("the telegram has no power values (1.7.0, 2.7.0)")
        grid = ((used or 0.0) - (returned or 0.0)) * 1000.0
        today = self._today(meter_day(telegram) or time.strftime("%y%m%d", time.localtime(self._clock())),
                            {"import_today": energy_total(telegram, 1), "export_today": energy_total(telegram, 2)})
        return E.build({"pv": None, "load": None, "grid": grid, "battery": None}, self._keeper, today=today)

    def _today(self, day: str, totals: dict[str, float | None]) -> dict[str, float | None]:
        """Today's share of the meter's totals. It is only known when the last reading of the day before is: started
        in the middle of a day, nothing is shown until the next midnight."""
        now = self._clock()
        saved: dict[str, Any] = self._day.extra
        base = saved.get("base") if isinstance(saved.get("base"), dict) else {}
        if saved.get("day") != day:
            last, at = saved.get("last"), saved.get("at")
            fresh = isinstance(last, dict) and isinstance(at, (int, float)) and 0 <= now - at <= MIDNIGHT_GAP_S
            base = dict(last) if fresh else {}
        self._day.extra = {"day": day, "base": base, "last": totals, "at": now}
        out: dict[str, float | None] = {}
        for key, total in totals.items():
            start = E.num(base.get(key))
            out[key] = total - start if total is not None and start is not None and total >= start else None
        return out

    async def test(self, ctx: Context) -> str:  # type: ignore[override]
        snap = await self.poll(ctx)
        return f"reading a telegram, grid {snap.facts['grid_w']:g} W"


P1Plugin.widgets = dict(E.WIDGETS)
