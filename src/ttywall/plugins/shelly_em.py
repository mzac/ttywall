"""shelly_em plugin: Shelly energy meters (Pro EM / Pro 3EM / EM Gen3, and the Gen1 EM / 3EM) read locally
(docs/plugins/shelly_em.md).

``GET`` only. Power: ``/rpc/EM.GetStatus?id=0`` (3-phase) or ``/rpc/EM1.GetStatus?id=0`` (one phase) on Generation 2+,
``/status`` on Generation 1. Today's energy is the share of the meter's lifetime counters since midnight:
``/rpc/EMData.GetStatus`` / ``/rpc/EM1Data.GetStatus`` on Generation 2+, the same ``/status`` answer on Generation 1.
Login: digest (SHA-256, user ``admin``) on Generation 2+, basic on Generation 1. Nothing is
switched or configured. The meter is the grid connection (``role: grid``, positive = import) or the solar feed (``role: pv``); the facts are those of the ``energy`` source.
"""

from __future__ import annotations

import base64
import hashlib
import time
from typing import Any, Mapping
from urllib.parse import urlsplit

from ttywall.plugin_api import AuthError, Context, Plugin, Snapshot
import ttywall.plugins._energy_direct as E
from ttywall.plugins._energy_day import DayRecorder
from ttywall.plugins._digest import Digest, parse_challenges


class ShellyEmPlugin(Plugin):
    api = 1
    name = "shelly_em"
    title = "Shelly energy meter"
    category = "energy"
    page_scenes = ("energy",)
    summary = "Grid or solar power from a Shelly EM / 3EM / Pro EM over the local API."
    keywords = ("shelly", "meter", "em", "3em", "power", "grid", "solar", "electricity")
    default_interval = 5.0
    secrets = {"password": "Password of the meter's login (digest on Generation 2+, basic on Generation 1); leave empty without a login"}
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
                         "description": "Only used with a password; Generation 2+ always signs in as admin",
                         "x-ttywall": {"order": 7, "advanced": True}},
        },
    }

    def __init__(self) -> None:
        self._keeper = E.SeriesKeeper()
        self._day = DayRecorder()
        self._digest: Digest | None = None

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
        body = await self._get(ctx, url)
        try:
            power = self._power(body, gen1, ch, cfg.get("model") == "em1")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ValueError("unexpected answer from the meter") from None
        if power is None:
            raise ValueError("the meter answer has no power value")
        if cfg.get("invert"):
            power = -power
        role = "pv" if cfg.get("role") == "pv" else "grid"
        return E.build({role: power}, self._keeper, today=await self._today(ctx, base, body, role))

    async def _get(self, ctx: Context, url: str) -> Any:
        cfg = ctx.config
        gen1 = str(cfg.get("generation", "2")) == "1"
        pw = ctx.secret("password")
        sp = urlsplit(url)
        uri = (sp.path or "/") + (f"?{sp.query}" if sp.query else "")
        if self._digest is not None and self._digest.pw != pw:
            self._digest = None
        fresh = False  # the digest challenge in use was taken during this call
        while True:
            headers = {"Accept": "application/json"}
            if gen1 and pw:
                tok = base64.b64encode(f"{cfg.get('username') or 'admin'}:{pw}".encode()).decode()
                headers["Authorization"] = "Basic " + tok
            elif self._digest is not None:
                headers["Authorization"] = self._digest.header("GET", uri)
            # a request with credentials never follows a redirect
            async with ctx.http().get(url, headers=headers, allow_redirects="Authorization" not in headers) as r:
                if r.status == 401 and not gen1 and pw and not fresh:
                    # first request, or the kept nonce expired: take the meter's challenge once
                    offered = r.headers.getall("WWW-Authenticate", [])
                    chs = parse_challenges(offered)
                    dg = self._digest or Digest("admin", pw)
                    if chs and chs[0].get("algorithm", "").upper() == "SHA-256" and dg.accept(offered):
                        self._digest, fresh = dg, True
                        continue
                if r.status in (401, 403):
                    self._digest = None
                    if pw and not gen1 and r.status == 401 and not fresh:
                        raise AuthError("the meter does not offer SHA-256 digest login (HTTP 401); is it a Generation 1 meter?")
                    if pw:
                        raise AuthError(f"the meter rejected the login (HTTP {r.status}); check the password")
                    raise AuthError(f"the meter wants a login (HTTP {r.status}); enter its password")
                if r.status != 200:
                    raise ConnectionError(f"the meter answered HTTP {r.status}")
                try:
                    return await r.json(content_type=None)
                except ValueError:
                    raise ValueError("the meter answered something that is not JSON") from None

    async def _today(self, ctx: Context, base: str, status: Any, role: str) -> dict[str, float | None] | None:
        """Today's energy (kWh) from the lifetime counters, or None when they cannot be read: the power stands
        without them."""
        cfg = ctx.config
        gen1 = str(cfg.get("generation", "2")) == "1"
        single, ch, invert = cfg.get("model") == "em1", int(cfg.get("channel", 0)), bool(cfg.get("invert"))
        try:
            if gen1:
                em = status["emeters"]
                em = [em[ch]] if single else em
                act, ret = _sum([e.get("total") for e in em]), _sum([e.get("total_returned") for e in em])
            else:
                body = await self._get(ctx, f"{base}/rpc/{'EM1Data' if single else 'EMData'}.GetStatus?id={ch}")
                keys = ("total_act_energy", "total_act_ret_energy") if single else ("total_act", "total_act_ret")
                act, ret = E.num(body[keys[0]]), E.num(body[keys[1]])
        except AuthError:
            raise
        except Exception:  # noqa: BLE001 - no counters (old firmware, a lost request) must not hide the power
            return None
        if invert:
            act, ret = ret, act
        totals = {"pv_today": act} if role == "pv" else {"import_today": act, "export_today": ret}
        totals = {k: None if v is None else v / 1000.0 for k, v in totals.items()}
        self._day.load(ctx)
        # counters of another meter, channel or direction are not comparable with the kept start values
        meter = hashlib.sha256(f"{base}|{gen1}|{single}|{ch}|{role}|{invert}".encode()).hexdigest()[:16]
        if self._day.extra.get("meter") != meter:
            self._day.extra = {}
        now = self._day.now()
        today = E.day_share(self._day, now, time.strftime("%y%m%d", time.localtime(now)), totals)
        self._day.extra["meter"] = meter
        return today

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


ShellyEmPlugin.widgets = {"today": E.TodayWidget, "power": E.PowerWidget}
