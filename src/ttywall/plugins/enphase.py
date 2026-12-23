"""enphase plugin: Enphase IQ Gateway (Envoy), local API (docs/plugins/enphase.md).

One ``GET /production.json?details=1`` per poll, with the owner's access token as a bearer token (firmware 7 and newer).
Nothing is written to the gateway. The facts are those of the ``energy`` source (solar, house, grid, today).
"""

from __future__ import annotations

from typing import Any

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot
import ttywall.plugins._energy_direct as E
from ttywall.plugins._energy_day import DayRecorder

PATH = "/production.json?details=1"


class EnphasePlugin(Plugin):
    api = 1
    name = "enphase"
    title = "Enphase gateway"
    category = "energy"
    page_scenes = ("energy",)
    summary = "Solar production, house load and grid power from an Enphase IQ Gateway (Envoy) local API."
    keywords = ("solar", "pv", "envoy", "iq gateway", "microinverter", "grid", "consumption")
    default_interval = 15.0
    secrets = {"token": "Access token of the gateway (JWT from Enlighten, valid for a year); leave empty on old firmware without a token"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Gateway URL",
                    "description": "Base URL of the gateway, e.g. https://envoy.example.net (the certificate is self-signed: "
                                   "set a fingerprint or turn verification off in the connection options)",
                    "x-ttywall": {"order": 1}},
        },
    }

    def __init__(self) -> None:
        self._keeper = E.SeriesKeeper()
        self._day = DayRecorder()

    async def poll(self, ctx: Context) -> Snapshot:
        return self._day.attach(ctx, await self._current(ctx), self.name)

    async def _current(self, ctx: Context) -> Snapshot:
        url = str(ctx.config["url"]).rstrip("/") + PATH
        headers = {"Accept": "application/json"}
        tok = ctx.secret("token")
        if tok:
            headers["Authorization"] = "Bearer " + tok
        async with ctx.http().get(url, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"the gateway refused the token (HTTP {r.status}); create a new one in Enlighten"
                                if tok else f"the gateway wants an access token (HTTP {r.status}); set the token secret")
            if r.status != 200:
                raise ConnectionError(f"the gateway answered HTTP {r.status}")
            try:
                body = await r.json(content_type=None)
            except ValueError:
                raise ValueError("the gateway answered something that is not JSON") from None
        try:
            return self._build(body)
        except (KeyError, TypeError, AttributeError):
            raise ValueError("unexpected answer from the Enphase gateway") from None

    def _build(self, body: Any) -> Snapshot:
        prod = [p for p in body.get("production", []) if isinstance(p, dict)]
        # the revenue-grade meter (eim) when it is enabled, else the sum of the microinverters
        pick = next((p for p in prod if p.get("type") == "eim" and E.num(p.get("activeCount", 1)) != 0), None) \
            or next((p for p in prod if p.get("type") == "inverters"), None)
        pv = E.num(pick.get("wNow")) if pick else None
        pv_day = E.num(pick.get("whToday")) if pick else None
        load = grid = load_day = None
        for c in body.get("consumption", []) or []:
            if not isinstance(c, dict) or E.num(c.get("activeCount", 1)) == 0:
                continue  # no consumption CT clamps: the gateway still lists the entries, with meaningless figures
            kind = c.get("measurementType")
            if kind == "total-consumption":
                load, load_day = E.num(c.get("wNow")), E.num(c.get("whToday"))
            elif kind == "net-consumption":
                grid = E.num(c.get("wNow"))  # positive = import, as in the facts
        if pv is None and load is None and grid is None:
            raise ValueError("the gateway answer has no power values")
        if pv is not None:
            pv = max(0.0, pv)  # the gateway reports a small negative figure at night
        today = {"pv_today": pv_day / 1000.0 if pv_day is not None else None,
                 "load_today": load_day / 1000.0 if load_day is not None else None}
        return E.build({"pv": pv, "load": max(0.0, load) if load is not None else None, "grid": grid, "battery": None},
                       self._keeper, today=today)

    async def test(self, ctx: Context) -> str:  # type: ignore[override]
        snap = await self.poll(ctx)
        return "reading " + ", ".join(sorted(k for k in snap.facts if k.endswith("_w")))


EnphasePlugin.widgets = dict(E.WIDGETS)
