"""shelly_em plugin: Shelly energy meters (Pro EM / Pro 3EM / EM Gen3, and the Gen1 EM / 3EM) read locally
(docs/plugins/shelly_em.md).

One ``GET`` per poll: ``/rpc/EM.GetStatus?id=0`` (3-phase) or ``/rpc/EM1.GetStatus?id=0`` (one phase) on Generation 2+,
``/status`` on Generation 1. Nothing is switched or configured. The meter is the grid connection (``role: grid``,
positive = import) or the solar feed (``role: pv``); the facts are those of the ``energy`` source.
"""

from __future__ import annotations

import base64
from typing import Any, Mapping

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot
import ttywall.plugins._energy_direct as E
from ttywall.plugins._energy_day import DayRecorder


class ShellyEmPlugin(Plugin):
    api = 1
    name = "shelly_em"
    title = "Shelly energy meter"
    category = "energy"
    page_scenes = ("energy",)
    summary = "Grid or solar power from a Shelly EM / 3EM / Pro EM over the local API."
    keywords = ("shelly", "meter", "em", "3em", "power", "grid", "solar", "electricity")
    default_interval = 5.0
    secrets = {"password": "Password of the meter's login, Generation 1 only (HTTP basic); leave empty without a login"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Meter URL",
                    "description": "Base URL of the meter, e.g. http://shelly-em.example.net",
                    "x-ttywall": {"order": 1}},
            "generation": {"enum": ["2", "1"], "default": "2", "title": "Generation",
                           "description": "2 for the Pro EM / Pro 3EM / Gen3 (RPC), 1 for the old EM / 3EM",
                           "x-ttywall": {"order": 2}},
            "model": {"enum": ["em", "em1"], "default": "em", "title": "Meter type",
                      "description": "em = all phases summed (Pro 3EM, Gen1 3EM); em1 = one channel, picked by "
                                     "channel (Pro EM-50, Gen1 EM, a Pro 3EM in monophase mode)",
                      "x-ttywall": {"order": 3}},
            "channel": {"type": "integer", "minimum": 0, "maximum": 7, "default": 0, "title": "Channel",
                        "description": "Meter id (Generation 2) or emeter index (Generation 1 with model em1)",
                        "x-ttywall": {"order": 4}},
            "role": {"enum": ["grid", "pv"], "default": "grid", "title": "What it measures",
                     "description": "grid: positive = import from the grid; pv: solar production",
                     "x-ttywall": {"order": 5}},
            "invert": {"type": "boolean", "default": False, "title": "Turn the sign",
                       "description": "For a clamp fitted the other way round",
                       "x-ttywall": {"order": 6}},
            "username": {"type": "string", "default": "admin", "title": "User name (Generation 1)",
                         "description": "Only used with a password", "x-ttywall": {"order": 7, "advanced": True}},
        },
    }

    def __init__(self) -> None:
        self._keeper = E.SeriesKeeper()
        self._day = DayRecorder()

    async def poll(self, ctx: Context) -> Snapshot:
        return self._day.attach(ctx, await self._current(ctx), self.name)

    async def _current(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        base = str(cfg["url"]).rstrip("/")
        gen1 = str(cfg.get("generation", "2")) == "1"
        ch = int(cfg.get("channel", 0))
        if gen1:
            url = base + "/status"
        else:
            url = f"{base}/rpc/{'EM1' if cfg.get('model') == 'em1' else 'EM'}.GetStatus?id={ch}"
        headers = {"Accept": "application/json"}
        pw = ctx.secret("password")
        if gen1 and pw:
            tok = base64.b64encode(f"{cfg.get('username') or 'admin'}:{pw}".encode()).decode()
            headers["Authorization"] = "Basic " + tok
        async with ctx.http().get(url, headers=headers) as r:
            if r.status in (401, 403):
                raise AuthError(f"the meter wants a login (HTTP {r.status}); Generation 2 digest login is not supported, "
                                "use Generation 1 basic login or turn the login off on the LAN")
            if r.status != 200:
                raise ConnectionError(f"the meter answered HTTP {r.status}")
            try:
                body = await r.json(content_type=None)
            except ValueError:
                raise ValueError("the meter answered something that is not JSON") from None
        try:
            power = self._power(body, gen1, ch, cfg.get("model") == "em1")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ValueError("unexpected answer from the meter") from None
        if power is None:
            raise ValueError("the meter answer has no power value")
        if cfg.get("invert"):
            power = -power
        role = "pv" if cfg.get("role") == "pv" else "grid"
        return E.build({role: power}, self._keeper)

    @staticmethod
    def _power(body: Any, gen1: bool, ch: int, single: bool) -> float | None:
        if gen1:
            em = body["emeters"]
            return E.num(em[ch].get("power")) if single else _sum([e.get("power") for e in em])
        return E.num(body["act_power" if single else "total_act_power"])

    async def test(self, ctx: Context) -> str:  # type: ignore[override]
        snap = await self.poll(ctx)
        return "reading " + ", ".join(sorted(k for k in snap.facts if k.endswith("_w")))


def _sum(vals: list[Any]) -> float | None:
    nums = [E.num(v) for v in vals]
    return None if not nums or any(n is None for n in nums) else float(sum(n for n in nums if n is not None))


ShellyEmPlugin.widgets = {"power": E.PowerWidget}
