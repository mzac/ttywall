"""The data adapters of the ``gridmix`` source (#808): each provider's answers as one ``Table``.

Read-only: ``GET`` only, through one ``PoliteFetch``. Nothing of an answer is trusted: only numbers and timestamps are
taken, and series names are only matched against known words.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping
from urllib.parse import urlencode

import aiohttp

from ttywall.core.gridmixopts import NO_FORECAST, PROVIDER_NAMES, without_words  # noqa: F401 for the plugin
from ttywall.plugin_api import AuthError, Context
from ttywall.plugins._common import PoliteError, PoliteFetch, parse_iso

# the sources a mix is made of, in the order of equal values
KEYS = ("wind", "solar", "hydro", "geothermal", "biomass", "other_renewable", "nuclear", "gas", "coal", "oil", "waste",
        "storage", "imports", "other")
NAMES = {"wind": "Wind", "solar": "Solar", "hydro": "Hydro", "geothermal": "Geothermal", "biomass": "Biomass",
         "other_renewable": "Other renewables", "nuclear": "Nuclear", "gas": "Gas", "coal": "Coal", "oil": "Oil",
         "waste": "Waste", "storage": "Storage", "imports": "Imports", "other": "Other"}
# what a request that the mix can do without may fail with
FETCH_ERRORS = (AuthError, ValueError, OSError, TimeoutError, aiohttp.ClientError)
RENEWABLE = ("wind", "solar", "hydro", "geothermal", "biomass", "other_renewable")


@dataclass
class Table:
    """What one provider knows. Times are epoch seconds; values are ``unit`` (``MW`` or ``%``)."""

    unit: str = "MW"
    rows: dict[float, dict[str, float]] = field(default_factory=dict)      # time -> source key -> value
    load: dict[float, float] = field(default_factory=dict)                 # MW
    carbon: dict[float, float] = field(default_factory=dict)               # g CO2/kWh, measured or estimated
    forecast: dict[str, dict[float, float]] = field(default_factory=dict)  # wind|solar|load|renewable|carbon
    at: float = 0.0                     # start of the newest complete period
    tz: str = ""                        # the region's zone, "" when the provider does not say
    region: str = ""
    share_of: str = "generation"        # what a share is a part of: load | generation | supply


def number(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and abs(f) < 1e9 else None


def epoch(v: Any) -> float | None:
    dt = parse_iso(v) if isinstance(v, str) else None
    return dt.timestamp() if dt else None


def newest_complete(rows: Mapping[float, Mapping[str, float]], need: Mapping[float, float] | None = None) -> float:
    """The newest time whose row has at least 80 % of the sources the fullest row has (and a load, when the provider
    has one): providers publish the last rows source by source, and half a row is not the mix."""
    most = max((len(r) for r in rows.values()), default=0)
    for t in sorted(rows, reverse=True):
        if most and len(rows[t]) >= 0.8 * most and (not need or t in need):
            return t
    return 0.0


def _add(rows: dict[float, dict[str, float]], t: float, key: str, value: float) -> None:
    row = rows.setdefault(t, {})
    row[key] = row.get(key, 0.0) + value


async def fetch_json(ctx: Context, polite: PoliteFetch, url: str, what: str,
                     headers: Mapping[str, str] | None = None) -> Any:
    try:
        body = await polite.get(ctx.http(), url, headers={"Accept": "application/json", **(headers or {})}, what=what)
    except PoliteError as e:
        if e.status in (401, 403) and headers and "X-Api-Key" in headers:
            raise AuthError(f"{what} refused the API key ({e.status})") from None
        raise
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        raise ValueError(f"{what}: the answer is not JSON") from None


# ---- Energy-Charts (Europe) ---------------------------------------------------------------------------------------

EC_URL = "https://api.energy-charts.info"
EC = "Energy-Charts"


def ec_key(ident: str) -> str | None:
    """The source a series of ``public_power`` stands for: a key of ``KEYS``, ``load``, or None for what is not
    generation (shares, residual load, cross border trade, what the pumps take). Matched by words, so that a
    renamed id (``hydro_run_of_river``, ``fossil_brown_coal_lignite``) still lands right."""
    s = ident.lower().replace("_", " ").replace("-", " ")
    if "share" in s or "residual" in s or "consumption" in s or "cross" in s or "trading" in s or "forecast" in s:
        return None
    for word, key in (("load", "load"), ("wind", "wind"), ("solar", "solar"), ("geothermal", "geothermal"),
                      ("biomass", "biomass"), ("biogas", "biomass"), ("pumped", "storage"), ("battery", "storage"),
                      ("hydro", "hydro"), ("river", "hydro"), ("nuclear", "nuclear"), ("gas", "gas"), ("coal", "coal"),
                      ("lignite", "coal"), ("oil", "oil"), ("waste", "waste")):
        if word in s:
            return key
    return "other"


def cc_by(text: Any) -> bool:
    """True only for a licence text that says CC BY 4.0 and nothing more restrictive."""
    s = str(text or "").lower().replace("-", " ")
    if any(w in s for w in ("by nc", "by sa", "by nd", "noncommercial", "non commercial")):
        return False
    return "cc by 4.0" in s or "creativecommons.org/licenses/by/4.0" in s


def ec_series(doc: Any, zone: str) -> tuple[list[str], list[tuple[float, Mapping[str, Any]]]]:
    """``(series ids, [(time, values)])`` of a v2 answer, refused when its licence is not CC BY 4.0."""
    if not isinstance(doc, Mapping) or not isinstance(doc.get("series"), list) or not isinstance(doc.get("data"), list):
        raise ValueError(f"{EC}: the answer is not a time series")
    if not cc_by(doc.get("license")):
        raise ValueError(f"{EC}: the data of zone '{zone}' is not published under CC BY 4.0 (its licence field says "
                         "something else or nothing), so ttywall does not show it")
    ids = [s["id"] for s in doc["series"] if isinstance(s, Mapping) and isinstance(s.get("id"), str)]
    data = []
    for d in doc["data"][:5000]:
        if isinstance(d, Mapping) and isinstance(d.get("values"), Mapping):
            t = epoch(d.get("timestamp"))
            if t is not None:
                data.append((t, d["values"]))
    return ids, data


async def energy_charts(ctx: Context, polite: PoliteFetch, base: str, zone: str, now: float) -> Table:
    today = datetime.fromtimestamp(now, timezone.utc).date()
    q = urlencode({"country": zone, "start": (today - timedelta(days=1)).isoformat(),
                   "end": (today + timedelta(days=1)).isoformat()})
    doc = await fetch_json(ctx, polite, f"{base}/v2/public_power?{q}", EC)
    ids, data = ec_series(doc, zone)
    t = Table(share_of="load", region=zone.upper(), tz=str(doc.get("timezone") or "")[:64])
    keys = {i: ec_key(i) for i in ids}
    for at, values in data:
        for ident, key in keys.items():
            v = number(values.get(ident)) if key else None
            if v is None:
                continue
            if key == "load":
                t.load[at] = v
            else:
                _add(t.rows, at, key, v)
    t.at = newest_complete(t.rows, t.load)
    if not t.load:
        t.share_of = "generation"
    return t


async def energy_charts_forecast(ctx: Context, polite: PoliteFetch, base: str, zone: str,
                                 now: float) -> dict[str, dict[float, float]]:
    """Wind, solar and load in MW and the renewable share of load, today and as far as published. Each part is
    optional: what fails is left out. Four requests, three of them to one endpoint (it allows a burst of four)."""
    out: dict[str, dict[float, float]] = {}

    async def one(path: str, params: dict[str, str]) -> tuple[list[str], list[tuple[float, Mapping[str, Any]]]] | None:
        try:
            doc = await fetch_json(ctx, polite, f"{base}/v2/{path}?{urlencode(params)}", EC)
            return ec_series(doc, zone)
        except FETCH_ERRORS as e:
            ctx.logger.debug("no %s: %s", path, e)
            return None

    got = await one("signal", {"country": zone})
    if got:
        ident = next((i for i in got[0] if "share" in i.lower()), None)
        if ident:
            out["renewable"] = {t: v for t, values in got[1] if (v := number(values.get(ident))) is not None}
    today = datetime.fromtimestamp(now, timezone.utc).date()      # to the end of tomorrow, where it is published
    span = {"start": (today - timedelta(days=1)).isoformat(), "end": (today + timedelta(days=2)).isoformat()}
    for kind, ftype in (("wind", "current"), ("solar", "current"), ("load", "day-ahead")):
        got = await one("public_power_forecast",
                        {"country": zone, "production_type": kind, "forecast_type": ftype, **span})
        if not got or not got[0]:
            continue
        points = {t: v for t, values in got[1] if (v := number(values.get(got[0][0]))) is not None}
        if points:
            out[kind] = points
    return out


# ---- Carbon Intensity (Great Britain) ------------------------------------------------------------------------------

CI_URL = "https://api.carbonintensity.org.uk"
CI = "Carbon Intensity API"
CI_FUELS = {"wind": "wind", "solar": "solar", "hydro": "hydro", "biomass": "biomass", "nuclear": "nuclear",
            "gas": "gas", "coal": "coal", "imports": "imports", "other": "other"}


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def _ci_rows(doc: Any) -> tuple[list[Mapping[str, Any]], str]:
    data = doc.get("data") if isinstance(doc, Mapping) else None
    name = ""
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], Mapping) and "data" in data[0]:
        data = data[0]
    if isinstance(data, Mapping):
        name, data = str(data.get("shortname") or "")[:40], data.get("data")
    if not isinstance(data, list):
        raise ValueError(f"{CI}: the answer has no list of periods")
    return [r for r in data[:5000] if isinstance(r, Mapping)], name


def _ci_mix(row: Mapping[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for m in row.get("generationmix") or ():
        if isinstance(m, Mapping) and isinstance(m.get("fuel"), str):
            v = number(m.get("perc"))
            if v is not None:
                key = CI_FUELS.get(m["fuel"], "other")
                out[key] = out.get(key, 0.0) + v
    return out


async def carbon_intensity(ctx: Context, polite: PoliteFetch, base: str, zone: str, now: float,
                           renewable: tuple[str, ...]) -> Table:
    """Great Britain: shares in percent, never megawatts. ``zone`` "" or "gb" is the whole country, else the
    provider's region id."""
    half = now // 1800 * 1800
    start = half // 86400 * 86400 - 86400
    region = "" if zone in ("", "gb") else zone
    t = Table(unit="%", share_of="supply", tz="Europe/London", region="Great Britain")
    ahead: list[Mapping[str, Any]] = []
    if region:
        tail = f"regionid/{int(region)}"
        mix, name = _ci_rows(await fetch_json(ctx, polite,
                                              f"{base}/regional/intensity/{_iso(start)}/{_iso(half)}/{tail}", CI))
        # asked from the running half hour the service answers with one period only (or nothing): ask from its end
        try:
            ahead, _ = _ci_rows(await fetch_json(ctx, polite,
                                                 f"{base}/regional/intensity/{_iso(half + 1800)}/fw48h/{tail}", CI))
        except FETCH_ERRORS as e:
            ctx.logger.debug("no regional forecast: %s", e)
        intensity = mix
        t.region = name or f"GB region {region}"
    else:
        mix, _ = _ci_rows(await fetch_json(ctx, polite, f"{base}/generation/{_iso(start)}/{_iso(half)}", CI))
        intensity, _ = _ci_rows(await fetch_json(ctx, polite,
                                                 f"{base}/intensity/{_iso(start)}/{_iso(half + 36 * 3600)}", CI))
    for row in mix:
        at, values = epoch(row.get("from")), _ci_mix(row)
        if at is not None and at <= now and values:
            t.rows[at] = values
    t.at = newest_complete(t.rows)
    for row in [*intensity, *ahead]:
        at, i = epoch(row.get("from")), row.get("intensity")
        if at is None or not isinstance(i, Mapping):
            continue
        measured, predicted = number(i.get("actual")), number(i.get("forecast"))
        if at <= t.at:
            v = measured if measured is not None else predicted
            if v is not None:
                t.carbon[at] = v
        elif predicted is not None:
            t.forecast.setdefault("carbon", {})[at] = predicted
            values = _ci_mix(row)
            if values:
                t.forecast.setdefault("renewable", {})[at] = sum(v for k, v in values.items() if k in renewable)
                for k in ("wind", "solar"):
                    t.forecast.setdefault(k, {})[at] = values.get(k, 0.0)
    return t


# ---- EIA (USA) -----------------------------------------------------------------------------------------------------

EIA_URL = "https://api.eia.gov"
EIA = "EIA"
EIA_FUELS = {"WND": "wind", "WNB": "wind", "SUN": "solar", "SNB": "solar", "WAT": "hydro", "GEO": "geothermal",
             "NUC": "nuclear", "NG": "gas", "COL": "coal", "OIL": "oil", "PS": "storage", "BAT": "storage",
             "OES": "storage", "UES": "storage"}


def _eia_rows(doc: Any) -> list[tuple[float, Mapping[str, Any]]]:
    data = (doc.get("response") or {}).get("data") if isinstance(doc, Mapping) else None
    if not isinstance(data, list):
        raise ValueError(f"{EIA}: the answer has no data")
    out = []
    for r in data[:5000]:
        if isinstance(r, Mapping) and isinstance(r.get("period"), str) and len(r["period"]) == 13:
            at = epoch(r["period"] + ":00:00+00:00")
            if at is not None:
                out.append((at, r))
    return out


async def eia(ctx: Context, polite: PoliteFetch, base: str, zone: str, now: float) -> Table:
    """A balancing authority of the USA (``US48``: the lower 48 states), hourly. The key goes in a header, never in
    the URL."""
    key = ctx.secret("api_key")
    if not key:
        raise AuthError("EIA needs an API key (free, from eia.gov/opendata): set the secret api_key")
    start = datetime.fromtimestamp(now - 86400, timezone.utc).strftime("%Y-%m-%dT00")

    async def get(route: str, extra: list[tuple[str, str]]) -> list[tuple[float, Mapping[str, Any]]]:
        q = [("frequency", "hourly"), ("data[0]", "value"), ("facets[respondent][]", zone), ("start", start),
             ("sort[0][column]", "period"), ("sort[0][direction]", "desc"), ("length", "5000"), *extra]
        url = f"{base}/v2/electricity/rto/{route}/data/?{urlencode(q)}"
        return _eia_rows(await fetch_json(ctx, polite, url, EIA, {"X-Api-Key": key.strip()}))

    t = Table(region=zone, share_of="load")
    for at, r in await get("fuel-type-data", []):
        v = number(r.get("value"))
        if v is not None:
            _add(t.rows, at, EIA_FUELS.get(str(r.get("fueltype")), "other"), v)
    for at, r in await get("region-data", [("facets[type][]", "D"), ("facets[type][]", "DF")]):
        v = number(r.get("value"))
        if v is None:
            continue
        if r.get("type") == "D":
            t.load[at] = v
        elif r.get("type") == "DF":
            t.forecast.setdefault("load", {})[at] = v
    # demand is published ahead of the mix or behind it: the mix decides the time, the load only when it has one
    t.at = newest_complete(t.rows, t.load) or newest_complete(t.rows)
    if not t.load:
        t.share_of = "generation"
    return t


# ---- Hydro-Québec --------------------------------------------------------------------------------------------------

HQ_URL = "https://donnees.hydroquebec.com"
HQ = "Hydro-Québec"
HQ_FIELDS = {"valeurs_hydraulique": "hydro", "valeurs_eolien": "wind", "valeurs_solaire": "solar",
             "valeurs_autres": "other_renewable", "valeurs_thermique": "gas"}


async def hydroquebec(ctx: Context, polite: PoliteFetch, base: str, now: float) -> Table:
    """The last day of Québec's generation, hourly. The dataset holds rows for hours to come (empty), and thermal
    arrives hours after the rest: an empty value is no value."""
    q = urlencode({"limit": 100, "order_by": "date desc"})
    doc = await fetch_json(ctx, polite, f"{base}/api/explore/v2.1/catalog/datasets/production-electricite-quebec/records?{q}", HQ)
    results = doc.get("results") if isinstance(doc, Mapping) else None
    if not isinstance(results, list):
        raise ValueError(f"{HQ}: the answer has no records")
    t = Table(region="Québec", tz="America/Toronto")
    for r in results[:200]:
        if not isinstance(r, Mapping) or number(r.get("valeurs_hydraulique")) is None:
            continue
        at = epoch(r.get("date"))
        if at is None or at > now:
            continue
        for name, key in HQ_FIELDS.items():
            v = number(r.get(name))
            if v is not None:
                _add(t.rows, at, key, v)
    t.at = newest_complete(t.rows)
    return t
