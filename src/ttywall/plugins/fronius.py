"""fronius plugin: Fronius inverter, local Solar API v1 (docs/plugins/fronius.md).

One ``GET /solar_api/v1/GetPowerFlowRealtimeData.fcgi`` per poll. Nothing is written to the inverter. The facts are those
of the ``energy`` source (solar, house, grid, battery, today), so its widgets work unchanged.
"""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.plugin_api import Context, Plugin, Snapshot
import ttywall.plugins._energy_direct as E
from ttywall.plugins._energy_day import DayRecorder

PATH = "/solar_api/v1/GetPowerFlowRealtimeData.fcgi"


class FroniusPlugin(Plugin):
    api = 1
    name = "fronius"
    title = "Fronius inverter"
    category = "energy"
    page_scenes = ("energy",)
    summary = "Solar, battery and grid power from a Fronius inverter's local Solar API."
    keywords = ("solar", "pv", "inverter", "battery", "grid", "symo", "gen24", "primo")
    default_interval = 10.0
    secrets: dict[str, str] = {}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Inverter URL",
                    "description": "Base URL of the inverter or Datamanager, e.g. http://inverter.example.net",
                    "x-ttywall": {"order": 1}},
            "battery_low_pct": {"type": "integer", "minimum": 0, "maximum": 100, "default": 20,
                                "title": "Battery low at", "description": "Percent; 0 = never a problem",
                                "x-ttywall": {"order": 2, "group": "Problems", "unit": "%"}},
            "battery_critical_pct": {"type": "integer", "minimum": 0, "maximum": 100, "default": 10,
                                     "title": "Battery critical at", "description": "Percent; 0 = never a problem",
                                     "x-ttywall": {"order": 3, "group": "Problems", "unit": "%"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity mapping",
                         "description": "What each condition means here",
                         "properties": {k: {"enum": E.SEV_CHOICES, "default": d, "title": t} for k, d, t in (
                             ("battery_low", "warn", "Battery below the low level"),
                             ("battery_critical", "crit", "Battery below the critical level"))},
                         "x-ttywall": {"order": 4, "advanced": True}},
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
        url = str(ctx.config["url"]).rstrip("/") + PATH
        async with ctx.http().get(url, headers={"Accept": "application/json"}) as r:
            if r.status != 200:
                raise ConnectionError(f"the inverter answered HTTP {r.status}")
            try:
                body = await r.json(content_type=None)
            except ValueError:
                raise ValueError("the inverter answered something that is not JSON") from None
        try:
            return self._build(ctx, body)
        except (KeyError, TypeError, AttributeError):
            raise ValueError("unexpected answer from the Fronius Solar API") from None

    def _build(self, ctx: Context, body: Any) -> Snapshot:
        status = body["Head"]["Status"]
        code = int(status.get("Code", 0))
        if code != 0:
            raise ValueError(f"the Solar API reports status {code}: {str(status.get('Reason') or '')[:80]}")
        data = body["Body"]["Data"]
        site = data["Site"]
        inverters = data.get("Inverters") or {}
        soc = None
        for inv in inverters.values():  # a hybrid inverter carries the battery's charge level
            s = E.num(inv.get("SOC"))
            if s is not None:
                soc = s
                break
        load = E.num(site.get("P_Load"))
        akku = E.num(site.get("P_Akku"))  # Fronius: positive = discharging; the facts: positive = charging
        vals = {"pv": E.num(site.get("P_PV")), "grid": E.num(site.get("P_Grid")),
                "load": -load if load is not None else None,  # Fronius reports consumption as negative
                "battery": -akku if akku is not None else None}
        if all(v is None for v in vals.values()) and soc is None:
            raise ValueError("the Solar API answer has no power values")
        e_day = E.num(site.get("E_Day"))
        today = {"pv_today": e_day / 1000.0 if e_day is not None else None}
        extra = {}
        for key, name in (("rel_SelfConsumption", "self_consumption_pct"), ("rel_Autonomy", "self_sufficiency_pct")):
            v = E.num(site.get(key))
            if v is not None:
                extra[name] = round(min(100.0, max(0.0, v)), 1)
        mode = str(site.get("Mode") or "")[:40]
        if mode:
            extra["mode"] = mode
        return E.build(vals, self._keeper, soc=soc, today=today, extra=extra,
                       low=int(ctx.config.get("battery_low_pct", 20)),
                       crit=int(ctx.config.get("battery_critical_pct", 10)), sev=ctx.config.get("severity"))

    async def test(self, ctx: Context) -> str:  # type: ignore[override]
        snap = await self.poll(ctx)
        return "reading " + ", ".join(sorted(k for k in snap.facts if k.endswith("_w") or k == "battery_pct"))


FroniusPlugin.widgets = dict(E.WIDGETS)
