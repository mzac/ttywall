"""WeatherFlow Tempest cloud API for the weatherflow plugin (docs/plugins/weatherflow.md, issues #607 and #608).

The only place that talks to the cloud, and read-only by construction: ``get`` refuses every path outside the five
REST paths of ``ALLOWED`` (GET only), and the WebSocket sends only the ``listen_*`` messages of ``LISTEN_TYPES``.
The personal access token travels as the ``token`` query parameter (the API takes no other way); it is scrubbed
from every error text here (``scrub``) and never logged. Standard library plus the plugin's shared aiohttp session."""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping
from urllib.parse import quote

from ttywall.plugin_api import AuthError, Context

REST_URL = "https://swd.weatherflow.com/swd/rest"
WS_URL = "wss://ws.weatherflow.com/swd/data"
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
# the five REST paths ttywall may GET ({id} = digits)
ALLOWED = (re.compile(r"^/stations$"), re.compile(r"^/stations/\d{1,12}$"), re.compile(r"^/observations/station/\d{1,12}$"),
           re.compile(r"^/observations/device/\d{1,12}$"), re.compile(r"^/better_forecast$"))
LISTEN_TYPES = frozenset({"listen_start", "listen_stop", "listen_rapid_start", "listen_rapid_stop"})
FORECAST_UNITS = {"units_temp": "c", "units_wind": "mps", "units_pressure": "hpa", "units_precip": "mm",
                  "units_distance": "km"}     # asked in metric, converted by the plugin to the source's units
HOURS, DAYS = 48, 10

_TOKEN_PARAM = re.compile(r"(token=)[^&\s'\"<>]+", re.I)


def scrub(text: Any, token: str | None) -> str:
    """``text`` without the token (plain, URL-quoted) and without any ``token=`` query value."""
    s = str(text)
    if token:
        for variant in {token, quote(token, safe=""), quote(token)}:
            s = s.replace(variant, "***")
    return _TOKEN_PARAM.sub(r"\1***", s)


def path_allowed(path: str) -> bool:
    return any(rx.match(path) for rx in ALLOWED)


def ws_message_ok(msg: Mapping[str, Any]) -> bool:
    return msg.get("type") in LISTEN_TYPES


class TempestApi:
    """Calls with one token. Raises ``AuthError`` for 401/403, ``ConnectionError`` (scrubbed) for everything else."""

    def __init__(self, ctx: Context, token: str, rest_url: str = REST_URL, ws_url: str = WS_URL) -> None:
        self.ctx, self.token = ctx, token
        self.rest_url, self.ws_url = rest_url.rstrip("/"), ws_url
        self.requests = 0

    def clean(self, text: Any) -> str:
        return scrub(text, self.token)

    async def get(self, path: str, **params: Any) -> Any:
        if not path_allowed(path):
            raise ValueError(f"path {path!r} is not on the allow-list")      # a bug here, never a user error
        query = {k: str(v) for k, v in params.items() if v is not None} | {"token": self.token}
        self.requests += 1
        try:
            async with self.ctx.http().get(self.rest_url + path, params=query,
                                           headers={"User-Agent": USER_AGENT, "Accept": "application/json"}) as r:
                status = r.status
                body: Any = None
                try:
                    body = await r.json(content_type=None)
                except Exception:
                    body = None
        except Exception as e:                      # aiohttp's text may carry the URL (and so the token)
            raise ConnectionError(self.clean(f"Tempest API unreachable ({type(e).__name__})")) from None
        if status in (401, 403):
            raise AuthError("the Tempest API rejected the token (check it under Data Authorizations)")
        code = ((body or {}).get("status") or {}).get("status_code") if isinstance(body, dict) else None
        if status != 200:
            raise ConnectionError(f"Tempest API answered HTTP {status}")
        if not isinstance(body, dict):
            raise ValueError("Tempest API answered non-JSON")
        if code in (401, 403):
            raise AuthError("the Tempest API rejected the token (check it under Data Authorizations)")
        # "DATA_ERROR - null" (status_code 2) came back next to valid data: only an answer without data is an error
        if isinstance(code, int) and code != 0 and not (body.get("obs") or body.get("stations") or body.get("forecast")):
            raise ConnectionError(f"Tempest API status {code}")
        return body

    async def ws_connect(self) -> Any:
        try:
            return await self.ctx.http().ws_connect(self.ws_url, params={"token": self.token}, heartbeat=30,
                                                    headers={"User-Agent": USER_AGENT})
        except Exception as e:
            status = getattr(e, "status", None)
            if status in (401, 403):
                raise AuthError("the Tempest API rejected the token (check it under Data Authorizations)") from None
            raise ConnectionError(self.clean(f"Tempest WebSocket unreachable ({type(e).__name__})")) from None

    async def ws_send(self, ws: Any, message: Mapping[str, Any]) -> None:
        if not ws_message_ok(message):
            raise ValueError("only listen_* messages may be sent")
        await ws.send_json(dict(message))


# ---- stations ------------------------------------------------------------------------------------------------------


def _position(st: dict[str, Any]) -> tuple[float, float] | None:
    """The station's latitude and longitude when both are sane numbers (kept in memory, for the sun facts only)."""
    la, lo = st.get("latitude"), st.get("longitude")
    ok = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (la, lo))
    return (float(la), float(lo)) if ok and -90 <= la <= 90 and -180 <= lo <= 180 else None


def zone_name(name: Any) -> str:
    """``name`` when it is an IANA time zone this host knows, else ``""``."""
    if not isinstance(name, str) or not name or len(name) > 64:
        return ""
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo(name)
    except Exception:  # noqa: BLE001  (unknown name or no zone data)
        return ""
    return name


def pick_station(body: Any, want: str, serials: tuple[str, ...]) -> dict[str, Any]:
    """The station to use from ``/stations``: ``want`` (name or id), else the only one, else the one whose device
    serial numbers match ``serials``. Returns ``{id, name, device_id, serial, pos, tz}`` (``pos`` is never to be shown; ``tz`` the station's
    time zone name or ``""``)."""
    stations = [s for s in (body.get("stations") if isinstance(body, dict) else None) or [] if isinstance(s, dict)]
    if not stations:
        raise ValueError("the token has no stations")
    chosen = None
    want = want.strip()
    if want:
        for s in stations:
            if str(s.get("station_id")) == want or str(s.get("name", "")).strip().lower() == want.lower():
                chosen = s
                break
        if chosen is None:
            raise ValueError("no station of the token matches the station option")
    elif len(stations) == 1:
        chosen = stations[0]
    else:
        for s in stations:
            if any(d.get("serial_number") in serials for d in s.get("devices") or [] if isinstance(d, dict)):
                chosen = s
                break
        if chosen is None:
            raise ValueError(f"the token has {len(stations)} stations: set the station option (name or id)")
    st = next((d for d in chosen.get("devices") or [] if isinstance(d, dict) and d.get("device_type") == "ST"
               and isinstance(d.get("device_id"), int)), None)
    if st is None:
        raise ValueError("the station has no Tempest (ST) device")
    return {"id": int(chosen["station_id"]), "name": str(chosen.get("name") or "")[:40], "device_id": st["device_id"],
            "serial": str(st.get("serial_number") or ""), "pos": _position(chosen), "tz": zone_name(chosen.get("timezone"))}


# ---- forecast ------------------------------------------------------------------------------------------------------


def condition_code(icon: Any) -> str:
    """Tempest ``icon`` (clear-day, possibly-rainy-night, ...) -> the weather contract's condition code."""
    s = str(icon or "").lower()
    for key, code in (("thunder", "thunderstorm"), ("sleet", "sleet"), ("snow", "snow"), ("rain", "rain"),
                      ("fog", "fog"), ("partly-cloudy", "partly_cloudy"), ("cloudy", "cloudy"), ("clear", "clear"),
                      ("wind", "windy")):
        if key in s:
            return code
    return "unknown"


def _n(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def forecast_facts(body: Any, t: Any) -> dict[str, Any]:
    """``/better_forecast`` (asked in metric) -> ``hourly``, ``daily``, ``condition``, ``condition_code`` (the weather
    contract) and the ``forecast_credit``. ``t`` converts a temperature from C to the source's unit."""
    if not isinstance(body, dict) or not isinstance(body.get("forecast"), dict):
        raise ValueError("forecast expected")
    off = body.get("timezone_offset_minutes")
    tz = timezone(timedelta(minutes=off if isinstance(off, (int, float)) and abs(off) <= 14 * 60 else 0))

    def rnd(v: float | None) -> float | None:
        return None if v is None else round(t(v), 1)

    hourly: list[dict[str, Any]] = []
    for h in body["forecast"].get("hourly") or []:
        ts = _n(h.get("time")) if isinstance(h, dict) else None
        if ts is None:
            continue
        pop = _n(h.get("precip_probability"))
        row = {"time": datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%dT%H:%M"), "temp": rnd(_n(h.get("air_temperature"))),
               "pop": None if pop is None else int(pop), "code": condition_code(h.get("icon"))}
        icon = str(h.get("icon") or "").lower()
        if icon.endswith(("-day", "-night")):
            row["is_day"] = icon.endswith("-day")
        hourly.append(row)
    daily: list[dict[str, Any]] = []
    for d in body["forecast"].get("daily") or []:
        ts = _n(d.get("day_start_local")) if isinstance(d, dict) else None
        if ts is None:
            continue
        pop = _n(d.get("precip_probability"))
        daily.append({"date": datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d"), "high": rnd(_n(d.get("air_temp_high"))),
                      "low": rnd(_n(d.get("air_temp_low"))), "pop": None if pop is None else int(pop),
                      "code": condition_code(d.get("icon"))})
    out: dict[str, Any] = {"hourly": hourly[:HOURS], "daily": daily[:DAYS], "forecast_credit": "Tempest"}
    cur = body.get("current_conditions")
    if isinstance(cur, dict):
        text = str(cur.get("conditions") or "")[:40]
        if text:
            out["condition"] = text
        out["condition_code"] = condition_code(cur.get("icon"))
    return out
