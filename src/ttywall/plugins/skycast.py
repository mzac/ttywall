"""skycast plugin: the sky an astronomer plans by, hour by hour (docs/plugins/skycast.md).

Read-only, GET only, and only these hosts: Open-Meteo (forecast and air quality; the customer hosts with an
``api_key``) always; with ``seeing: 7timer`` the 7Timer! ASTRO product; with ``seeing: geomet`` point queries of
Environment Canada's GeoMet WMS. Seeing and transparency come from a provider that has them or are absent: nothing is
derived from wind or jet stream. A value nobody gave is ``None`` (shown as unknown).

Privacy: the place is the write-only secret ``location``, rounded to two decimals before it is sent to the providers
that are turned on. No coordinate is put in facts, items, the saved state, logs or error texts.
"""

from __future__ import annotations

import asyncio
import math
import time
from datetime import date, datetime, timedelta, tzinfo
from typing import Any, Callable, Mapping

import aiohttp

import ttywall.plugins._openmeteo as om
from ttywall.plugin_api import AuthError, Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_CYAN, C_DIM, C_GREY, C_WHITE, C_YELLOW, ProblemsWidget, notice, parse_location,
                                     private_url, zone)
from ttywall.plugins._skycast_box import PixelHours, PixelNow, PixelOutlook

HOSTS = {**om.HOSTS, "7timer": "https://www.7timer.info", "geomet": "https://geo.weather.gc.ca"}
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
MIN_INTERVAL = 900.0
HOUR = 3600
HOURS = 96                      # the grid: to the end of the third night, also from the morning after a night
OLD_AFTER = 12 * HOUR           # a forecast older than this is marked old
KEEP = 72 * HOUR                # a saved forecast older than this is not shown at all
PROVIDER_KEEP = 12 * HOUR       # seeing values of an earlier answer are kept this long when the provider fails
GEOMET_EVERY = 6 * HOUR         # the model behind it runs every 6 hours
GEOMET_HORIZON = 84 * HOUR
GEOMET_LAYERS = ("RDPS_10km_SeeingIndex", "RDPS_10km_SkyTransparencyIndex")
GEOMET_GIVE_UP = 5              # failures in a row after which the rest is not asked

MAIN_FIELDS = {"cloud": "cloud_cover", "cloud_low": "cloud_cover_low", "cloud_mid": "cloud_cover_mid",
               "cloud_high": "cloud_cover_high", "temp": "temperature_2m", "dew": "dew_point_2m",
               "rh": "relative_humidity_2m", "wind": "wind_speed_10m", "gust": "wind_gusts_10m",
               "jet": "wind_speed_250hPa"}
WIND_UNITS = {"kmh": ("km/h", 1.0), "ms": ("m/s", 1 / 3.6), "mph": ("mph", 1 / 1.609344), "kn": ("kn", 1 / 1.852)}

# 7Timer ASTRO scales (https://www.7timer.info/doc.php?lang=en): 1 is best. Seeing in arc seconds (low, high; None =
# open end), transparency in magnitudes per air mass.
SEVENTIMER_ARCSEC: dict[int, tuple[float | None, float | None]] = {
    1: (None, 0.5), 2: (0.5, 0.75), 3: (0.75, 1.0), 4: (1.0, 1.25), 5: (1.25, 1.5), 6: (1.5, 2.0), 7: (2.0, 2.5),
    8: (2.5, None)}
SCALES = {"7timer": {"seeing": (1, 8), "transparency": (1, 8)}, "geomet": {"seeing": (0, 5), "transparency": (0, 5)}}
_SEVENTIMER_WORDS = {1: "excellent", 2: "excellent", 3: "good", 4: "good", 5: "average", 6: "average", 7: "poor",
                     8: "bad"}
_GEOMET_WORDS = {0: "cloudy", 1: "bad", 2: "poor", 3: "average", 4: "good", 5: "excellent"}
NAMES = {"7timer": "7Timer!", "geomet": "GeoMet (Environment Canada)"}
CREDIT = {"": "Open-Meteo.com CC BY 4.0", "7timer": "Open-Meteo CC BY 4.0, 7Timer!",
          "geomet": "Open-Meteo CC BY 4.0, ECCC Canada"}
ATTRIBUTION = {
    "": "Weather data by Open-Meteo.com (CC BY 4.0); aerosols: CAMS via Open-Meteo",
    "7timer": "; seeing and transparency: 7Timer! (non-commercial use)",
    "geomet": "; seeing and transparency: Data Source: Environment and Climate Change Canada",
}


def scale_word(provider: str, index: Any) -> str:
    table = _SEVENTIMER_WORDS if provider == "7timer" else _GEOMET_WORDS
    return table.get(index, "unknown")


def arcsec_text(lo: float | None, hi: float | None) -> str:
    if lo is None:
        return f"<{hi:g}\""
    if hi is None:
        return f">{lo:g}\""
    return f"{lo:g}-{hi:g}\""


def _num(v: Any) -> float | None:
    return None if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) else float(v)


def _index(v: Any, limits: tuple[int, int]) -> int | None:
    """A provider's scale value; anything else (7Timer writes -9999 for undefined) is unknown."""
    n = _num(v)
    if n is None or n != int(n) or not limits[0] <= n <= limits[1]:
        return None
    return int(n)


def _solar_shift(lon: float) -> float:
    return lon * 240.0


def grid_start(now: float, lon: float) -> int:
    """The first hour of the facts: the (mean solar) noon before the night that runs or comes next, but never after
    the current hour. A night counts as over at 09:00 solar time."""
    shift = _solar_shift(lon)
    noon = ((now + shift - 9 * HOUR) // 86400) * 86400 + 43200 - shift
    return int(min(noon, now) // HOUR) * HOUR


def night_hours(now: float, lon: float, nights: int) -> list[int]:
    """The hours still to come (the running one included) in the next ``nights`` nights, 15:00 to 09:00 solar time:
    what is asked of a provider that answers one hour per request."""
    shift = _solar_shift(lon)
    first = (now + shift - 9 * HOUR) // 86400
    out = []
    for t in range(int(now // HOUR) * HOUR, int(now) + GEOMET_HORIZON, HOUR):
        solar = t + shift
        hour = (solar % 86400) / HOUR
        if (hour >= 15 or hour < 9) and (solar - 12 * HOUR) // 86400 - first < nights:
            out.append(t)
    return out


class SkycastPlugin(Plugin):
    api = 1
    name = "skycast"
    title = "Sky forecast (astronomy)"
    category = "space"
    page_scenes = ("tonight",)
    summary = "Cloud layers, wind, dew margin, optional seeing and transparency for the coming nights."
    keywords = ("astronomy", "observing", "telescope", "seeing", "transparency", "cloud", "dew", "stargazing",
                "open-meteo", "7timer", "geomet")
    default_interval = 3600.0
    secrets = {"location": "The place as 'lat,lon' or a grid square (locator, such as JJ00aa) (required; write-only, "
                           "rounded to two decimals and sent only to the providers turned on)",
               "api_key": "Open-Meteo customer API key, only for commercial use (optional; write-only)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "name": {"type": "string", "maxLength": 24, "default": "Sky", "title": "Site name",
                     "description": "Shown on the boxes; do not put the place's coordinates here", "x-ttywall": {"order": 1}},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone of the site",
                         "description": "Times are shown in this zone; empty: the server's", "x-ttywall": {"order": 2}},
            "hour_format": {"enum": ["24h", "12h"], "default": "24h", "title": "Hours", "x-ttywall": {"order": 3}},
            "units": {"enum": ["metric", "imperial"], "default": "metric", "title": "Units",
                      "description": "metric: C, km/h. imperial: F, mph", "x-ttywall": {"order": 4}},
            "wind_unit": {"enum": list(WIND_UNITS), "title": "Wind speed unit",
                          "description": "Empty: km/h (metric) or mph (imperial)", "x-ttywall": {"order": 5}},
            "nights": {"type": "integer", "minimum": 1, "maximum": 3, "default": 3, "title": "Nights ahead",
                       "x-ttywall": {"order": 6}},
            "seeing": {"enum": ["off", "7timer", "geomet"], "default": "off", "title": "Seeing and transparency",
                       "description": "off: none (Open-Meteo has none). 7timer: 7Timer!, worldwide, a one-person "
                                      "service, non-commercial use only. geomet: Environment Canada, North America",
                       "x-ttywall": {"order": 7}},
            "max_cloud": {"type": "number", "minimum": 0, "maximum": 100, "default": 30,
                          "title": "Good hour: most cloud", "x-ttywall": {"order": 8, "unit": "%"}},
            "max_wind": {"type": "number", "minimum": 0, "title": "Good hour: most wind",
                         "description": "In the wind unit; empty: 20 km/h", "x-ttywall": {"order": 9}},
            "min_dew_margin": {"type": "number", "minimum": 0, "title": "Good hour: least dew margin",
                               "description": "Temperature minus dew point, in degrees of the units; empty: 1.0 C",
                               "x-ttywall": {"order": 10}},
            "max_seeing": {"type": "number", "minimum": 0.5, "maximum": 5, "title": "Good hour: worst seeing",
                           "description": "Arc seconds; only with 7timer (the upper end of its range must be within)",
                           "x-ttywall": {"order": 11, "unit": "arcsec"}},
            "dew_warn": {"type": "integer", "minimum": 1, "maximum": 48, "title": "Warn about dew, hours ahead",
                         "description": "A warning while the dew margin in the next hours is under the limit; "
                                        "empty: none", "x-ttywall": {"order": 12, "unit": "h"}},
            "cloud_info": {"type": "integer", "minimum": 1, "maximum": 48, "title": "Announce cloud, hours ahead",
                           "description": "An info item while more cloud than the limit comes in the next hours; "
                                          "empty: none", "x-ttywall": {"order": 13, "unit": "h"}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time, hosts: Mapping[str, str] | None = None,
                 pause: float = 0.1) -> None:
        self._now = now
        self._hosts = {**HOSTS, **(hosts or {})}
        self._pause = pause      # between the GeoMet point queries
        self._saved: dict[str, Any] | None = None
        self._published = False

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None) -> tuple[list[str | int], str] | None:
        if interval is not None and interval < MIN_INTERVAL:
            return ["interval"], "the models change a few times a day: use 15m or more"
        if options.get("max_seeing") is not None and options.get("seeing") != "7timer":
            return ["max_seeing"], "a seeing limit in arc seconds needs seeing: 7timer"
        return None

    # ---- requests ----------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, what: str, url: str, params: Mapping[str, str]) -> tuple[int, str]:
        with private_url(what):   # the query is the place (and the key)
            async with ctx.http().get(url, params=params, headers={"User-Agent": USER_AGENT},
                                      allow_redirects=False) as r:   # never off the host list with the place
                return r.status, await r.text()

    async def _open_meteo(self, ctx: Context, kind: str, path: str, params: Mapping[str, str]) -> Any:
        key = ctx.secret("api_key")
        base, extra = om.endpoint(kind, key, self._hosts)
        status, text = await self._get(ctx, "Open-Meteo", base + path, {**params, **extra})
        if key and (status in (401, 403) or (status == 400 and "api key" in text.lower())):
            raise AuthError(f"Open-Meteo rejected the API key (HTTP {status})")
        if status != 200:
            raise ConnectionError(f"Open-Meteo answered HTTP {status}")
        return _json(text, "Open-Meteo")

    async def _main(self, ctx: Context, lat: str, lon: str) -> dict[str, list[float | None]]:
        body = await self._open_meteo(ctx, "forecast", "/v1/forecast", {
            "latitude": lat, "longitude": lon, "hourly": ",".join(MAIN_FIELDS.values()), "timeformat": "unixtime",
            "timezone": "GMT", "wind_speed_unit": "kmh", "temperature_unit": "celsius", "past_hours": "24",
            "forecast_hours": str(HOURS + 6)})
        try:
            block = body["hourly"]
            times = [int(t) for t in block["time"]]
            cols = [block[name] for name in MAIN_FIELDS.values()]
            if not times or any(not isinstance(c, list) or len(c) != len(times) for c in cols):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ValueError("unexpected answer from Open-Meteo") from None
        return {str(t): [_num(c[i]) for c in cols] for i, t in enumerate(times)}

    async def _aod(self, ctx: Context, lat: str, lon: str) -> dict[str, float | None]:
        body = await self._open_meteo(ctx, "air", "/v1/air-quality", {
            "latitude": lat, "longitude": lon, "hourly": "aerosol_optical_depth", "timeformat": "unixtime",
            "timezone": "GMT", "past_hours": "24", "forecast_hours": str(HOURS + 6)})
        try:
            block = body["hourly"]
            return {str(int(t)): _num(v) for t, v in zip(block["time"], block["aerosol_optical_depth"])}
        except (KeyError, TypeError, ValueError):
            raise ValueError("unexpected answer from Open-Meteo") from None

    async def _seventimer(self, ctx: Context, lat: str, lon: str) -> dict[str, list[int | None]]:
        status, text = await self._get(ctx, "7Timer", f"{self._hosts['7timer']}/bin/astro.php", {
            "lon": lon, "lat": lat, "ac": "0", "unit": "metric", "output": "json", "tzshift": "0"})
        if status != 200:
            raise ConnectionError(f"7Timer answered HTTP {status}")
        body = _json(text, "7Timer")
        out: dict[str, list[int | None]] = {}
        try:
            init = datetime.strptime(str(body["init"]) + "+0000", "%Y%m%d%H%z").timestamp()
            for row in body["dataseries"]:
                t = int(init) + int(row["timepoint"]) * HOUR
                value = [_index(row.get("seeing"), SCALES["7timer"]["seeing"]),
                         _index(row.get("transparency"), SCALES["7timer"]["transparency"])]
                for hour in (t - HOUR, t, t + HOUR):   # a value every 3 hours stands for the hour on either side
                    out[str(hour)] = value
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            raise ValueError("unexpected answer from 7Timer") from None
        if not out:
            raise ValueError("unexpected answer from 7Timer")
        return out

    async def _geomet_point(self, ctx: Context, layer: str, lat: str, lon: str, t: int) -> tuple[bool, int | None]:
        """``(covered, value)`` of one hour. ``covered`` False: the answer has no point here at all."""
        la, lo = float(lat), float(lon)
        status, text = await self._get(ctx, "GeoMet", f"{self._hosts['geomet']}/geomet", {
            "service": "WMS", "version": "1.3.0", "request": "GetFeatureInfo", "layers": layer, "query_layers": layer,
            "crs": "EPSG:4326", "bbox": f"{la - .05:.2f},{lo - .05:.2f},{la + .05:.2f},{lo + .05:.2f}", "width": "3",
            "height": "3", "i": "1", "j": "1", "info_format": "application/json",
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))})
        if "NoMatch" in text and 'locator="time"' in text:
            return True, None          # this hour is outside what the model run covers
        if status != 200:
            raise ConnectionError(f"GeoMet answered HTTP {status}")
        body = _json(text, "GeoMet")
        try:
            features = body.get("features") or []
            if not features:
                return False, None
            return True, _index(features[0]["properties"]["value"], SCALES["geomet"]["seeing"])
        except (KeyError, TypeError, AttributeError, IndexError):
            raise ValueError("unexpected answer from GeoMet") from None

    async def _geomet(self, ctx: Context, lat: str, lon: str, hours: list[int]) -> dict[str, list[int | None]]:
        """The values of ``hours``. An hour with a failed request is left out, so the next poll asks for it again."""
        out: dict[str, list[int | None]] = {}
        failed, error = 0, None
        for t in hours:
            values: list[int | None] = []
            for layer in GEOMET_LAYERS:
                try:
                    covered, value = await self._geomet_point(ctx, layer, lat, lon, t)
                    failed = 0
                except (ConnectionError, ValueError, aiohttp.ClientError, TimeoutError) as e:
                    error, failed = e, failed + 1
                    if failed >= GEOMET_GIVE_UP:
                        raise
                    break
                if not covered:
                    raise ValueError("GeoMet has no data for this place (North America only)")
                values.append(value)
                if self._pause:
                    await asyncio.sleep(self._pause)
            else:
                out[str(t)] = values
        if error is not None and not out:
            raise error
        return out

    # ---- poll --------------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        loc = ctx.secret("location")
        if not loc:
            raise ValueError("set the 'location' secret ('lat,lon' or a grid square)")
        flat, flon = parse_location(loc)
        lat, lon = f"{flat:.2f}", f"{flon:.2f}"
        now = self._now()
        saved = self._load(ctx)
        try:
            rows = await self._main(ctx, lat, lon)
        except AuthError:
            raise
        except (ConnectionError, ValueError, aiohttp.ClientError, TimeoutError) as e:
            main = saved.get("main")
            # after a restart the store is empty: show the saved forecast (its age says how old), then fail
            if not self._published and main and now - main["at"] < KEEP:
                ctx.publish(self._snapshot(cfg, flon, saved, now))
                self._published = True
            if isinstance(e, (ConnectionError, ValueError)):
                raise
            raise ConnectionError(f"Open-Meteo could not be reached ({type(e).__name__})") from None
        saved["main"] = {"at": int(now), "rows": rows}
        errors: dict[str, str] = {}
        try:
            saved["aod"] = await self._aod(ctx, lat, lon)
        except (AuthError, ConnectionError, ValueError, aiohttp.ClientError, TimeoutError) as e:
            saved["aod"] = {}
            errors["air"] = _reason("Open-Meteo air quality", e)
        provider = str(cfg.get("seeing") or "off")
        old = saved.get("seeing")
        if not old or old.get("from") != provider:
            old = saved["seeing"] = None
        if provider != "off":
            try:
                await self._seeing(ctx, saved, provider, lat, lon, flon, now)
            except (ConnectionError, ValueError, aiohttp.ClientError, TimeoutError) as e:
                errors[provider] = _reason(NAMES[provider], e)
                if old and now - old["at"] >= PROVIDER_KEEP:
                    saved["seeing"] = None
        self._save(ctx, saved, now, flon)
        self._published = True
        return self._snapshot(cfg, flon, saved, now, errors)

    async def _seeing(self, ctx: Context, saved: dict[str, Any], provider: str, lat: str, lon: str, flon: float,
                      now: float) -> None:
        old = saved.get("seeing") or {"rows": {}}
        if provider == "7timer":
            rows = await self._seventimer(ctx, lat, lon)
            saved["seeing"] = {"from": provider, "at": int(now), "rows": {**old["rows"], **rows}}
            return
        end = grid_start(now, flon) + HOURS * HOUR    # nothing past the facts: it would be asked again every time
        hours = [t for t in night_hours(now, flon, int(ctx.config.get("nights") or 3)) if t < end]
        at = int(now)
        if old.get("at") and now - old["at"] < GEOMET_EVERY:    # the same model run: only what is missing
            hours, at = [t for t in hours if str(t) not in old["rows"]], old["at"]
        rows = await self._geomet(ctx, lat, lon, hours) if hours else {}
        saved["seeing"] = {"from": provider, "at": at, "rows": {**old["rows"], **rows}}

    def _load(self, ctx: Context) -> dict[str, Any]:
        if self._saved is None:
            raw = ctx.load_state()
            doc: dict[str, Any] = {}
            if isinstance(raw, dict) and raw.get("v") == 1:
                main, see = raw.get("main"), raw.get("seeing")
                if _valid_rows(main, len(MAIN_FIELDS)):
                    doc["main"] = main
                    doc["aod"] = raw["aod"] if isinstance(raw.get("aod"), dict) else {}
                if _valid_rows(see, 2) and see.get("from") in SCALES:
                    doc["seeing"] = see
            self._saved = doc
        return self._saved

    def _save(self, ctx: Context, saved: dict[str, Any], now: float, lon: float) -> None:
        first = grid_start(now, lon)

        def prune(rows: Mapping[str, Any]) -> dict[str, Any]:
            return {t: v for t, v in rows.items() if first <= int(t) < first + HOURS * HOUR}

        saved["main"]["rows"] = prune(saved["main"]["rows"])
        saved["aod"] = prune(saved.get("aod") or {})
        if saved.get("seeing"):
            saved["seeing"]["rows"] = prune(saved["seeing"]["rows"])
        ctx.save_state({"v": 1, **{k: v for k, v in saved.items() if v}})

    # ---- facts -------------------------------------------------------------------------------------------------

    def _snapshot(self, cfg: Mapping[str, Any], lon: float, saved: Mapping[str, Any], now: float,
                  errors: Mapping[str, str] | None = None) -> Snapshot:
        units = str(cfg.get("units") or "metric")
        imperial = units == "imperial"
        wind_key = str(cfg.get("wind_unit") or ("mph" if imperial else "kmh"))
        wind_unit, factor = WIND_UNITS[wind_key]
        temp_unit = "F" if imperial else "C"
        provider = str(cfg.get("seeing") or "off")
        max_cloud = float(cfg.get("max_cloud", 30))
        max_wind = float(cfg["max_wind"]) if cfg.get("max_wind") is not None else round(20 * factor, 1)
        min_dew = float(cfg["min_dew_margin"]) if cfg.get("min_dew_margin") is not None else (1.8 if imperial else 1.0)
        max_seeing = cfg.get("max_seeing") if provider == "7timer" else None

        def temp(c: float | None) -> float | None:
            return None if c is None else round(c * 9 / 5 + 32 if imperial else c, 1)

        def speed(v: float | None) -> float | None:
            return None if v is None else round(v * factor, 1)

        start = grid_start(now, lon)
        grid = [start + i * HOUR for i in range(HOURS)]
        main, aod = saved["main"]["rows"], saved.get("aod") or {}
        see = saved.get("seeing")
        if not see or see["from"] != provider:
            see = None
        hourly: dict[str, list[Any]] = {k: [] for k in ("t", *MAIN_FIELDS, "margin", "aod", "ok")}
        if provider != "off":
            hourly.update(seeing_index=[], transparency=[])
        if provider == "7timer":
            hourly["seeing_arcsec"] = []
        for t in grid:
            row = dict(zip(MAIN_FIELDS, main.get(str(t)) or [None] * len(MAIN_FIELDS)))
            margin = None
            if row["temp"] is not None and row["dew"] is not None:
                margin = round((row["temp"] - row["dew"]) * (1.8 if imperial else 1.0), 1)
            out: dict[str, Any] = {k: None if v is None else round(v) for k, v in row.items()}
            out.update(t=t, temp=temp(row["temp"]), dew=temp(row["dew"]), wind=speed(row["wind"]),
                       gust=speed(row["gust"]), jet=speed(row["jet"]), margin=margin, aod=aod.get(str(t)))
            seeing = None
            if provider != "off":
                seeing, transparency = (see or {}).get("rows", {}).get(str(t)) or (None, None)
                out.update(seeing_index=seeing, transparency=transparency)
                if provider == "7timer":
                    out["seeing_arcsec"] = list(SEVENTIMER_ARCSEC[seeing]) if seeing else None
            tests: list[bool | None] = [
                None if out["cloud"] is None else out["cloud"] <= max_cloud,
                None if out["wind"] is None else out["wind"] <= max_wind,
                None if margin is None else margin >= min_dew]
            if max_seeing is not None:
                hi = SEVENTIMER_ARCSEC[seeing][1] if seeing else None
                tests.append(None if seeing is None else hi is not None and hi <= float(max_seeing))
            out["ok"] = False if False in tests else None if None in tests else True
            for k, col in hourly.items():
                col.append(out[k])

        good: list[dict[str, int]] = []
        for t, ok in zip(grid, hourly["ok"]):
            if ok is True:
                if good and good[-1]["end"] == t:
                    good[-1]["end"] = t + HOUR
                else:
                    good.append({"start": t, "end": t + HOUR})

        key = "" if provider == "off" else provider
        here = grid.index(int(now // HOUR) * HOUR)
        facts: dict[str, Any] = {
            "name": str(cfg.get("name") or "Sky"), "tz": str(cfg.get("timezone") or ""),
            "hour_format": str(cfg.get("hour_format") or "24h"), "nights": int(cfg.get("nights") or 3),
            "temp_unit": temp_unit, "wind_unit": wind_unit, "hourly": hourly, "good": good,
            "limits": {"max_cloud": max_cloud, "max_wind": max_wind, "min_dew_margin": min_dew,
                       **({"max_seeing": max_seeing} if max_seeing is not None else {})},
            "updated": saved["main"]["at"], "attribution": ATTRIBUTION[""] + (ATTRIBUTION[key] if key else ""),
            "credit": CREDIT[key], "licence": "CC BY 4.0", "credit_required": True, "seeing_from": key or None,
        }
        now_row = {k: col[here] for k, col in hourly.items() if k != "t"}
        facts["now"] = now_row
        facts.update(cloud=now_row["cloud"], wind=now_row["wind"], temp=now_row["temp"], dew_margin=now_row["margin"],
                     jet=now_row["jet"])
        if key:
            facts["seeing_scale"] = {k: list(v) for k, v in SCALES[key].items()}
            facts["seeing_updated"] = see["at"] if see else None
        if errors:
            facts["errors"] = dict(errors)
        cloud_word = "-" if facts["cloud"] is None else f"{facts['cloud']}%"
        facts["strip"] = f"cloud {cloud_word}"

        items = [Item(f"provider/{k}", "Sky forecast", Severity.UNKNOWN, text, labels={"kind": "provider"})
                 for k, text in (errors or {}).items() if k != "air"]
        tz = zone(facts["tz"]) if facts["tz"] else None
        clock = "%I:%M %p" if facts["hour_format"] == "12h" else "%H:%M"
        ahead = cfg.get("dew_warn")
        if ahead:
            items += _ahead_item("dew", "Dew", hourly["margin"][here:here + int(ahead)], lambda v: v < min_dew,
                                 Severity.WARN, lambda v: f"margin {v:.1f} {temp_unit}", grid[here:], tz, clock)
        ahead = cfg.get("cloud_info")
        if ahead:
            items += _ahead_item("cloud", "Cloud", hourly["cloud"][here:here + int(ahead)], lambda v: v > max_cloud,
                                 Severity.INFO, lambda v: f"cloud {v}%", grid[here:], tz, clock)
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        errors = snap.facts.get("errors") or {}
        cloud = snap.facts["cloud"]
        out = f"connected; cloud now {'unknown' if cloud is None else f'{cloud}%'}"
        return out + "".join(f"; {v}" for v in errors.values())


def _ahead_item(key: str, title: str, values: list[Any], bad: Callable[[Any], bool], severity: Severity,
                text: Callable[[Any], str], times: list[int], tz: tzinfo | None,
                clock: str) -> list[Item]:
    """The opt-in item: ``severity`` from the first hour that is over the limit, OK while none is, nothing while no
    hour has a value."""
    if all(v is None for v in values):
        return []
    for t, v in zip(times, values):
        if v is not None and bad(v):
            at = datetime.fromtimestamp(t, tz).astimezone(tz).strftime(clock).lstrip("0" if "%p" in clock else "")
            return [Item(key, title, severity, f"{text(v)} from {at}", labels={"kind": key})]
    return [Item(key, title, Severity.OK, f"within the limit for {len(values)} h", labels={"kind": key})]


def _json(text: str, who: str) -> Any:
    import json

    try:
        body = json.loads(text)
    except (ValueError, RecursionError):
        raise ValueError(f"{who} answered non-JSON") from None
    if not isinstance(body, dict):
        raise ValueError(f"unexpected answer from {who}")
    return body


def _reason(who: str, e: Exception) -> str:
    """Our own messages as they are; a library's error text (which may quote the URL) only as its type."""
    if isinstance(e, (AuthError, ConnectionError, ValueError)) and not isinstance(e, aiohttp.ClientError):
        return str(e)
    return f"{who} could not be reached ({type(e).__name__})"


def _valid_rows(doc: Any, width: int) -> bool:
    try:
        return isinstance(doc["at"], int) and all(
            int(t) >= 0 and len(v) == width and all(x is None or _num(x) is not None for x in v)
            for t, v in doc["rows"].items())
    except (KeyError, TypeError, ValueError, AttributeError):
        return False


# ---- widgets -----------------------------------------------------------------------------------------------------


class _Sky:
    """Base of the text widgets: the times in the site's zone and the age of the forecast."""

    size_hints = SizeHints((40, 8), (80, 20), None, "both")
    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "hour_format": {"enum": ["inherit", "24h", "12h"], "default": "inherit", "title": "Hours",
                        "description": "inherit: the source's hour format"},
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Pixels",
                   "description": "auto: drawn in pixels on graphics displays that support it; off: always text"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        self.hour_format = str((options or {}).get("hour_format", "inherit"))
        px = (options or {}).get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"     # YAML reads an unquoted ``off`` as false

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if "hourly" not in view.facts:
            notice(canvas, view, "no data")
            return
        self.draw(view, canvas)

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        raise NotImplementedError

    def twelve(self, view: SourceView) -> bool:
        option = self.hour_format if self.hour_format in ("24h", "12h") else view.facts.get("hour_format")
        return option == "12h"

    def local(self, view: SourceView, t: float) -> datetime:
        return datetime.fromtimestamp(t, zone(str(view.facts.get("tz") or view.tz)))

    def hour(self, view: SourceView, t: float) -> str:
        dt = self.local(view, t)
        return f"{dt.hour % 12 or 12}{'a' if dt.hour < 12 else 'p'}" if self.twelve(view) else f"{dt.hour:02d}"

    @staticmethod
    def age(view: SourceView) -> tuple[str, bool]:
        seconds = max(0, view.now - view.facts["updated"])
        text = f"{int(seconds // 60)} min" if seconds < 5400 else f"{int(seconds // HOUR)} h"
        return f"forecast {text} old", seconds >= OLD_AFTER

    def current(self, view: SourceView) -> int | None:
        times = view.facts["hourly"]["t"]
        i = int((view.now - times[0]) // HOUR)
        return i if 0 <= i < len(times) else None

    def footer(self, view: SourceView, canvas: Canvas, y: int) -> None:
        """The credit line the providers ask for, with the age of the forecast where both fit."""
        age, old = self.age(view)
        credit = str(view.facts.get("credit") or "")
        if old:
            age = f"OLD: {age}"
        if len(age) + len(credit) + 2 <= canvas.w:
            canvas.text_ellipsis(0, y, age, len(age), C_YELLOW if old else C_DIM)
            canvas.text_ellipsis(canvas.w - len(credit), y, credit, len(credit), C_DIM)
        elif old:
            canvas.text_ellipsis(0, y, age, canvas.w, C_YELLOW)
        else:
            canvas.text_ellipsis(0, y, credit, canvas.w, C_DIM)


def _span(values: list[Any]) -> str:
    """"1-2\"" over several arc second ranges, open ends kept."""
    lows, highs = [v[0] for v in values], [v[1] for v in values]
    lo = None if None in lows else min(lows)
    hi = None if None in highs else max(highs)
    if lo is None and hi is None:
        return "varies"
    return arcsec_text(lo, hi)


class NowWidget(PixelNow, _Sky):
    """The current hour: cloud, seeing, transparency, wind, dew margin and jet stream, the age of the forecast."""

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f, i = view.facts, self.current(view)
        h = f["hourly"]
        limits, provider = f["limits"], f.get("seeing_from")

        def at(key: str) -> Any:
            return None if i is None else h[key][i]

        def line(label: str, value: Any, text: Callable[[Any], str], bad: Callable[[Any], bool] | None = None,
                 extra: str = "") -> tuple[str, str, int, str]:
            if value is None:
                return label, "unknown", C_DIM, ""
            return label, text(value), C_YELLOW if bad and bad(value) else C_WHITE, extra

        lows = [(n, at(k)) for n, k in (("low", "cloud_low"), ("mid", "cloud_mid"), ("high", "cloud_high"))]
        lines = [line("Cloud", at("cloud"), lambda v: f"{v}%", lambda v: v > limits["max_cloud"],
                      "  ".join(f"{n} {'?' if v is None else v}" for n, v in lows))]
        if provider == "7timer":
            rng = at("seeing_arcsec")
            lines.append(line("Seeing", at("seeing_index"), lambda v: f"{arcsec_text(*rng)} {scale_word(provider, v)}",
                              extra=f"{at('seeing_index')} of 1-8, 1 best"))
            lines.append(line("Transp.", at("transparency"), lambda v: scale_word(provider, v),
                              extra=f"{at('transparency')} of 1-8, 1 best"))
        elif provider == "geomet":
            for label, key in (("Seeing", "seeing_index"), ("Transp.", "transparency")):
                lines.append(line(label, at(key), lambda v: scale_word(provider, v), extra=f"{at(key)} of 0-5, 5 best"))
        gust = at("gust")
        lines.append(line("Wind", at("wind"), lambda v: f"{v:.0f} {f['wind_unit']}", lambda v: v > limits["max_wind"],
                          "" if gust is None else f"gusts {gust:.0f}"))
        rh = at("rh")
        lines.append(line("Dew gap", at("margin"), lambda v: f"{v:.1f} {f['temp_unit']}",
                          lambda v: v < limits["min_dew_margin"], "" if rh is None else f"humidity {rh}%"))
        lines.append(line("Jet", at("jet"), lambda v: f"{v:.0f} {f['wind_unit']}", extra="jet stream, 250 hPa"))
        for y, (label, text, fg, extra) in enumerate(lines[: max(1, canvas.h - 1)]):
            canvas.text_ellipsis(0, y, label, 8, C_GREY)
            canvas.text_ellipsis(8, y, text, canvas.w - 8, fg, bold=fg != C_DIM)
            x = 8 + max(len(text), 17) + 2
            if extra and canvas.w - x >= len(extra):
                canvas.text_ellipsis(x, y, extra, canvas.w - x, C_DIM)
        if canvas.h >= 2:
            self.footer(view, canvas, min(len(lines), canvas.h - 1))


class HoursWidget(PixelHours, _Sky):
    """The next 12 to 24 hours as columns; a shade block before each number (more = better), yellow past a limit.
    A column is two characters of number, so the dew margin is cut down to whole degrees (".8" under one degree;
    never rounded up, so a margin under the limit does not look better)."""

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f, first = view.facts, self.current(view)
        h, limits, provider = f["hourly"], f["limits"], f.get("seeing_from")
        label_w = 5
        hours = min(24, (canvas.w - label_w) // 3)
        if first is None or hours < 1:
            notice(canvas, view, "no forecast for this hour")
            return
        hours = min(hours, len(h["t"]) - first)
        cell = min(6, (canvas.w - label_w) // hours)
        shades = canvas.glyphs.shades

        def whole(v: float) -> str:   # two characters at most in a narrow column, or the numbers run together
            return f"{min(v, 99) if cell == 3 else v:.0f}"

        def cloud(v: float) -> tuple[str, float, bool]:
            return whole(v), 1 - v / 100, v > limits["max_cloud"]

        def wind(v: float) -> tuple[str, float, bool]:
            return whole(v), 1 - v / max(1.0, 2 * limits["max_wind"]), v > limits["max_wind"]

        def dew(v: float) -> tuple[str, float, bool]:
            if v < 0:
                text = "0"
            elif cell >= 6 and v < 10:
                text = f"{math.floor(v * 10) / 10:.1f}"
            elif v < 1:
                text = f"{math.floor(v * 10) / 10:.1f}"[1:]
            else:
                text = f"{math.floor(v):.0f}"
            return text, v / max(1.0, 4 * limits["min_dew_margin"]), v < limits["min_dew_margin"]

        def graded(v: int) -> tuple[str, float, bool]:
            quality = v / 5 if provider == "geomet" else (8 - v) / 7
            return str(v), quality, False

        rows: list[tuple[str, str, Callable[[Any], tuple[str, float, bool]]]] = [("cld%", "cloud", cloud)]
        if provider:
            rows += [("see", "seeing_index", graded), ("trn", "transparency", graded)]
        rows += [("wind", "wind", wind), ("dew", "margin", dew)]
        for c in range(hours):
            canvas.text_ellipsis(label_w + c * cell, 0, self.hour(view, h["t"][first + c]).rjust(cell), cell,
                                 C_CYAN if c == 0 else C_GREY)
        y = 1
        for label, key, grade in rows[: max(0, canvas.h - 1)]:
            canvas.text_ellipsis(0, y, label, label_w - 1, C_GREY)
            for c in range(hours):
                v, x = h[key][first + c], label_w + c * cell
                if v is None:
                    canvas.text(x, y, "?".rjust(cell), C_DIM)
                    continue
                text, quality, bad = grade(v)
                shade = shades[1 + min(3, max(0, int(quality * 4)))]
                gap = "" if cell == 3 else " "
                fill = shade * max(0, cell - len(gap) - max(2, len(text)))
                canvas.text(x, y, (gap + fill + text.rjust(2))[-cell:], C_YELLOW if bad else C_CYAN)
            y += 1
        if y < canvas.h:
            scale = "" if not provider else "1-8, 1 best; " if provider == "7timer" else "0-5, 5 best; "
            legend = f"{scale}wind {f['wind_unit']}; dew {f['temp_unit']}"
            if len(legend) + 20 <= canvas.w:
                legend += "; yellow: past limit"
            if canvas.h - y >= 2:
                canvas.text_ellipsis(0, y, legend, canvas.w, C_DIM)
                y += 1
            self.footer(view, canvas, y)


class OutlookWidget(PixelOutlook, _Sky):
    """One line (wrapped) per night, 18:00 to 06:00: the cloud, seeing, wind and dew in words."""

    def night_indices(self, view: SourceView) -> list[tuple[date, list[int]]]:
        """(evening, the hours of its night in ``hourly``) for every night the forecast has something of."""
        f = view.facts
        h = f["hourly"]
        evening = (self.local(view, view.now) - timedelta(hours=6)).date()
        local = [self.local(view, t) for t in h["t"]]
        out = []
        for n in range(int(f.get("nights") or 3)):
            day = evening + timedelta(days=n)
            idx = [i for i, d in enumerate(local)
                   if (d.date() == day and d.hour >= 18) or (d.date() == day + timedelta(days=1) and d.hour < 6)]
            if idx:
                out.append((day, idx))
        return out

    def nights(self, view: SourceView) -> list[tuple[str, str]]:
        return [(f"{('Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun')[day.weekday()]} night", self.describe(view, idx))
                for day, idx in self.night_indices(view)]

    def describe(self, view: SourceView, idx: list[int]) -> str:
        f = view.facts
        h, limits, provider = f["hourly"], f["limits"], f.get("seeing_from")
        clear = [None if h["cloud"][i] is None else h["cloud"][i] <= limits["max_cloud"] for i in idx]
        at = lambda k: self.hour(view, h["t"][idx[k]])   # noqa: E731
        known = [c for c in clear if c is not None]
        if not known:
            return "no forecast"
        if all(known):
            parts = ["clear"]
        elif not any(known):
            parts = ["cloudy"]
        else:
            runs: list[tuple[int, int]] = []      # clear runs as [first, after last)
            for k, c in enumerate(clear):
                if c:
                    if runs and runs[-1][1] == k:
                        runs[-1] = (runs[-1][0], k + 1)
                    else:
                        runs.append((k, k + 1))
            a, b = max(runs, key=lambda r: r[1] - r[0])
            if a == 0 and b < len(idx):
                parts = [f"clear until {at(b)}, then " + ("cloud" if clear[b] is False else "unknown")]
            elif b == len(idx) and a > 0:
                parts = [("cloud" if clear[a - 1] is False else "unknown") + f", clear from {at(a)}"]
            else:
                parts = [f"clear {at(a)} to {at(b) if b < len(idx) else 'dawn'}"]
        if len(known) < len(clear) and parts[0] in ("clear", "cloudy"):
            parts[0] += " as far as known"
        look = [i for i, c in zip(idx, clear) if c] or idx
        if provider == "7timer":
            ranges = [h["seeing_arcsec"][i] for i in look if h["seeing_arcsec"][i]]
            parts.append(f"seeing {_span(ranges)}" if ranges else "seeing unknown")
        elif provider == "geomet":
            values = sorted(h["seeing_index"][i] for i in look if h["seeing_index"][i])
            parts.append(f"seeing {scale_word(provider, values[len(values) // 2])}" if values else "seeing unknown")
        if any(h["wind"][i] is not None and h["wind"][i] > limits["max_wind"] for i in look):
            parts.append("windy")
        dew = [k for k, i in enumerate(idx) if h["margin"][i] is not None and h["margin"][i] < limits["min_dew_margin"]]
        if dew:
            parts.append("dew all night" if len(dew) == len(idx) else f"dew after {at(dew[0])}")
        return "; ".join(parts)

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        nights = self.nights(view)
        if not nights:
            notice(canvas, view, "no forecast for these nights")
            return
        room, y = canvas.h - 1, 0
        for n, (label, text) in enumerate(nights):
            # leave a row for every night still to come
            most = max(1, room - y - (len(nights) - n - 1))
            lines = _wrap(f"{label}: {text}", canvas.w)[:most]
            for k, line in enumerate(lines):
                if y >= room:
                    break
                canvas.text_ellipsis(0 if not k else 2, y, line, canvas.w, C_WHITE if not k else C_GREY)
                y += 1
        if canvas.h >= 2:
            self.footer(view, canvas, y)


def _wrap(text: str, width: int) -> list[str]:
    """Words onto lines of ``width``; the following lines are indented by two (the caller draws the indent)."""
    lines: list[str] = []
    line = ""
    for word in text.split():
        limit = width if not lines else width - 2
        if line and len(line) + 1 + len(word) > limit:
            lines.append(line)
            line = word
        else:
            line = f"{line} {word}" if line else word
    return lines + [line]


SkycastPlugin.widgets = {"now": NowWidget, "hours": HoursWidget, "outlook": OutlookWidget, "problems": ProblemsWidget}
