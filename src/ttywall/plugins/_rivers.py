"""The data adapters of the ``rivers`` source (#810): each provider's answers as one ``Station`` and its readings.

Read-only: ``GET`` only, through one ``PoliteFetch``. Levels are metres and flows cubic metres per second, whatever the
provider sends (USGS gauge height in feet and discharge in cubic feet per second are converted here, once). Nothing of an
answer is trusted: only numbers, timestamps and cleaned names are taken.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from ttywall.plugin_api import AuthError, Context
from ttywall.plugins._common import PoliteError, PoliteFetch, parse_iso, sanitize

URLS = {"ea": "https://environment.data.gov.uk/flood-monitoring",
        "pegelonline": "https://www.pegelonline.wsv.de/webservices/rest-api/v2",
        "wsc": "https://api.weather.gc.ca",
        "usgs": "https://api.waterdata.usgs.gov/ogcapi/v1"}
NAMES = {"ea": "Environment Agency", "pegelonline": "PEGELONLINE", "wsc": "Water Survey of Canada",
         "usgs": "U.S. Geological Survey"}
MARK_NAMES = {"M_I": "WSV flood mark I", "M_II": "WSV flood mark II"}
SEARCH_MAX = 8


@dataclass
class Station:
    name: str = ""
    river: str = ""
    typical_low: float | None = None
    typical_high: float | None = None
    record: float | None = None
    record_year: int | None = None
    marks: tuple[tuple[float, str], ...] = ()   # the provider's own marks: (metres, name with the provider's name)
    level_id: str = ""                          # EA measure id
    flow_id: str = ""                           # EA measure id, "Q" for PEGELONLINE and WSC
    datum: bool = False                         # the level is above a survey datum, not above the gauge's zero
    latest: dict[float, float] = field(default_factory=dict)   # the newest level the station answer carried


def number(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and abs(f) < 1e7 else None


def epoch(v: Any) -> float | None:
    dt = parse_iso(v) if isinstance(v, str) else None
    return dt.timestamp() if dt else None


def iso_z(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def text(v: Any, n: int = 60) -> str:
    if isinstance(v, list):                     # the Environment Agency gives some names as lists
        v = v[0] if v else ""
    return " ".join(sanitize(v).split())[:n] if isinstance(v, str) else ""


def title_case(s: str) -> str:
    """``KOBLENZ UP`` -> ``Koblenz Up``; a name that has small letters stays as it is."""
    if s != s.upper():
        return s
    return re.sub(r"[^\W\d_]+", lambda m: m.group(0).capitalize(), s)


async def fetch_json(ctx: Context, polite: PoliteFetch, url: str, what: str) -> Any:
    body = await polite.get(ctx.http(), url, headers={"Accept": "application/json"}, what=what)
    try:
        return json.loads(body)
    except ValueError:
        raise ValueError(f"{what} answered non-JSON") from None


def _items(doc: Any, what: str) -> Any:
    if not isinstance(doc, dict) or "items" not in doc:
        raise ValueError(f"unexpected answer from {what}")
    return doc["items"]


# ---- Environment Agency (England) ----------------------------------------------------------------------------------

def _latest(measure: Mapping[str, Any]) -> tuple[float, float] | None:
    r = measure.get("latestReading")
    if not isinstance(r, dict):
        return None
    t, v = epoch(r.get("dateTime")), number(r.get("value"))
    return None if t is None or v is None else (t, v)


def _measure(measures: list, parameter: str) -> dict[str, Any] | None:
    """The measure to read: the one that reported last, the stage (not a downstream one), on the gauge's own zero."""
    found = [m for m in measures if isinstance(m, dict) and m.get("parameter") == parameter
             and re.fullmatch(r"[A-Za-z0-9_.-]{3,120}", str(m.get("notation") or ""))]

    def rank(m: Mapping[str, Any]) -> tuple:
        latest = _latest(m)
        return (latest[0] // 86400 if latest else 0.0, str(m.get("qualifier") or "") in ("Stage", ""),
                m.get("unitName") != "mAOD", str(m.get("valueType") or "") == "instantaneous")

    return max(found, key=rank, default=None)


async def ea_station(ctx: Context, polite: PoliteFetch, base: str, sid: str) -> Station:
    doc = _items(await fetch_json(ctx, polite, f"{base}/id/stations/{quote(sid, safe='')}", NAMES["ea"]), NAMES["ea"])
    if isinstance(doc, list):
        doc = doc[0] if doc else {}
    measures = doc.get("measures") if isinstance(doc, dict) else None
    if isinstance(measures, dict):
        measures = [measures]
    level = _measure(measures or [], "level")
    if level is None:
        raise ValueError("this station has no water level")
    flow = _measure(measures or [], "flow")
    st = Station(name=text(doc.get("label")) or sid, river=text(doc.get("riverName")), level_id=level["notation"],
                 flow_id=flow["notation"] if flow else "", datum=level.get("unitName") == "mAOD")
    latest = _latest(level)
    if latest:
        st.latest = {latest[0]: latest[1]}
    scale = doc.get("stageScale")
    if isinstance(scale, dict) and not st.datum:       # the scale is on the gauge's zero
        low, high = number(scale.get("typicalRangeLow")), number(scale.get("typicalRangeHigh"))
        if low is not None and high is not None and high > low:
            st.typical_low, st.typical_high = low, high
        top = scale.get("maxOnRecord")
        if isinstance(top, dict):
            st.record = number(top.get("value"))
            when = epoch(top.get("dateTime"))
            if when is not None:
                st.record_year = datetime.fromtimestamp(when, timezone.utc).year
    return st


async def ea_readings(ctx: Context, polite: PoliteFetch, base: str, measure: str, since: float) -> dict[float, float]:
    url = f"{base}/id/measures/{quote(measure, safe='')}/readings?_sorted&_limit=1500&since={iso_z(since)}"
    rows = _items(await fetch_json(ctx, polite, url, NAMES["ea"]), NAMES["ea"])
    out = {}
    for r in rows:
        t, v = epoch(r.get("dateTime")), number(r.get("value"))
        if t is not None and v is not None:
            out[t] = v
    return out


async def ea_search(ctx: Context, polite: PoliteFetch, base: str, words: str) -> list[tuple[str, str, str]]:
    url = f"{base}/id/stations?{urlencode({'search': words, 'parameter': 'level', 'qualifier': 'Stage', '_limit': SEARCH_MAX})}"
    rows = _items(await fetch_json(ctx, polite, url, NAMES["ea"]), NAMES["ea"])
    return [(text(r.get("stationReference") or r.get("notation"), 20), text(r.get("label")), text(r.get("riverName")))
            for r in rows if isinstance(r, dict)][:SEARCH_MAX]


# ---- PEGELONLINE (German federal waterways) ------------------------------------------------------------------------

def _factor(unit: Any) -> float | None:
    """PEGELONLINE levels are centimetres (some are metres above a datum)."""
    u = str(unit or "").strip().lower()
    return 0.01 if u == "cm" else 1.0 if u.startswith("m") else None


async def peg_station(ctx: Context, polite: PoliteFetch, base: str, sid: str) -> Station:
    what = NAMES["pegelonline"]
    url = (f"{base}/stations/{quote(sid, safe='')}.json?includeTimeseries=true&includeCurrentMeasurement=true"
           "&includeCharacteristicValues=true")
    doc = await fetch_json(ctx, polite, url, what)
    if not isinstance(doc, dict) or not isinstance(doc.get("timeseries"), list):
        raise ValueError(f"unexpected answer from {what}")
    by = {str(s.get("shortname")): s for s in doc["timeseries"] if isinstance(s, dict)}
    w = by.get("W")
    factor = _factor(w.get("unit")) if w else None
    if w is None or factor is None:
        raise ValueError("this station has no water level")
    water = doc.get("water") if isinstance(doc.get("water"), dict) else {}
    st = Station(name=title_case(text(doc.get("longname")) or sid), river=title_case(text(water.get("longname"))),
                 level_id="W", flow_id="Q" if "Q" in by else "", datum=str(w.get("unit")).strip().lower() != "cm")
    cur = w.get("currentMeasurement")
    if isinstance(cur, dict):
        t, v = epoch(cur.get("timestamp")), number(cur.get("value"))
        if t is not None and v is not None:
            st.latest = {t: v * factor}
    marks = []
    for c in w.get("characteristicValues") or []:
        if not isinstance(c, dict):
            continue
        code, v = str(c.get("shortname")), number(c.get("value"))
        f = _factor(c.get("unit"))
        if v is None or f is None:
            continue
        if code in MARK_NAMES:
            marks.append((v * f, MARK_NAMES[code]))
        elif code == "HHW":
            st.record = v * f
            days = c.get("occurrences")
            if isinstance(days, list) and days and str(days[0])[:4].isdigit():
                st.record_year = int(str(days[0])[:4])
    st.marks = tuple(sorted(marks))
    return st


async def peg_readings(ctx: Context, polite: PoliteFetch, base: str, sid: str, series: str, since: float,
                       factor: float) -> dict[float, float]:
    what = NAMES["pegelonline"]
    url = f"{base}/stations/{quote(sid, safe='')}/{series}/measurements.json?{urlencode({'start': iso_z(since)})}"
    rows = await fetch_json(ctx, polite, url, what)
    if not isinstance(rows, list):
        raise ValueError(f"unexpected answer from {what}")
    out = {}
    for r in rows:
        t, v = epoch(r.get("timestamp")), number(r.get("value"))
        if t is not None and v is not None:
            out[t] = v * factor
    return out


async def peg_search(ctx: Context, polite: PoliteFetch, base: str, words: str) -> list[tuple[str, str, str]]:
    """Stations by name, else the stations on a river of that name."""
    what = NAMES["pegelonline"]
    rows: Any = []
    for query in ({"fuzzyId": words}, {"waters": words.upper()}):
        rows = await fetch_json(ctx, polite, f"{base}/stations.json?{urlencode(query)}", what)
        if not isinstance(rows, list):
            raise ValueError(f"unexpected answer from {what}")
        if rows:
            break
    return [(text(r.get("shortname"), 64), title_case(text(r.get("longname"))),
             title_case(text((r.get("water") or {}).get("longname")))) for r in rows[:SEARCH_MAX]]


# ---- Water Survey of Canada (MSC GeoMet) ---------------------------------------------------------------------------

def _wsc_names(full: str) -> tuple[str, str]:
    """``OTTAWA RIVER AT BRITANNIA`` -> (name, river)."""
    m = re.match(r"^(.*?)\s+(AT|NEAR|ABOVE|BELOW)\s+(.*)$", full, re.I)
    if not m:
        return title_case(full), ""
    place = m.group(3) if m.group(2).upper() in ("AT", "NEAR") else f"{m.group(2)} {m.group(3)}"
    return title_case(place), title_case(m.group(1))


def _features(doc: Any) -> list[Mapping[str, Any]]:
    what = NAMES["wsc"]
    if not isinstance(doc, dict) or not isinstance(doc.get("features"), list):
        raise ValueError(f"unexpected answer from {what}")
    return [f["properties"] for f in doc["features"] if isinstance(f, dict) and isinstance(f.get("properties"), dict)]


async def wsc_station(ctx: Context, polite: PoliteFetch, base: str, sid: str) -> Station:
    query = urlencode({"f": "json", "STATION_NUMBER": sid.upper(), "skipGeometry": "true", "limit": 1})
    rows = _features(await fetch_json(ctx, polite, f"{base}/collections/hydrometric-stations/items?{query}",
                                      NAMES["wsc"]))
    if not rows:
        raise PoliteError(f"{NAMES['wsc']} knows no station with this number", 404)
    name, river = _wsc_names(text(rows[0].get("STATION_NAME")) or sid)
    return Station(name=name, river=river, level_id="LEVEL", flow_id="DISCHARGE", datum=True)


async def wsc_readings(ctx: Context, polite: PoliteFetch, base: str, sid: str,
                       since: float) -> tuple[dict[float, float], dict[float, float]]:
    """Level and flow in one answer (five minutes apart, the last 30 days at most)."""
    query = urlencode({"f": "json", "STATION_NUMBER": sid.upper(), "datetime": f"{iso_z(since)}/..",
                       "sortby": "-DATETIME", "limit": 5000, "properties": "DATETIME,LEVEL,DISCHARGE",
                       "skipGeometry": "true"}, safe=":/,")
    rows = _features(await fetch_json(ctx, polite, f"{base}/collections/hydrometric-realtime/items?{query}",
                                      NAMES["wsc"]))
    level, flow = {}, {}
    for r in rows:
        t = epoch(r.get("DATETIME"))
        if t is None:
            continue
        v, q = number(r.get("LEVEL")), number(r.get("DISCHARGE"))
        if v is not None:
            level[t] = v
        if q is not None:
            flow[t] = q
    return level, flow


async def wsc_search(ctx: Context, polite: PoliteFetch, base: str, words: str) -> list[tuple[str, str, str]]:
    query = urlencode({"f": "json", "q": words, "skipGeometry": "true", "limit": 40,
                       "properties": "STATION_NUMBER,STATION_NAME,REAL_TIME"}, safe=",")
    rows = _features(await fetch_json(ctx, polite, f"{base}/collections/hydrometric-stations/items?{query}",
                                      NAMES["wsc"]))
    return [(text(r.get("STATION_NUMBER"), 10), *_wsc_names(text(r.get("STATION_NAME"))))
            for r in rows if r.get("REAL_TIME") == 1][:SEARCH_MAX]


# ---- U.S. Geological Survey (Water Data API, OGC) ------------------------------------------------------------------

USGS_LEVEL, USGS_FLOW = "00065", "00060"             # gage height, discharge
USGS_UNITS = {USGS_LEVEL: ("ft", 0.3048), USGS_FLOW: ("ft^3/s", 0.028316846592)}     # to metres and m3/s
USGS_ID = r"(?:[Uu][Ss][Gg][Ss]-)?[0-9]{8,15}"
USGS_FIELDS = "time,value,parameter_code,unit_of_measure,time_series_id"
USGS_PAGE = 10_000
USGS_PAGES = 5
USGS_SEARCHED = 200                                  # names matched before those without a recent reading drop out


def usgs_number(sid: str) -> str:
    """``USGS-00000000`` and ``00000000`` are the same station."""
    return sid[5:] if sid[:5].upper() == "USGS-" else sid


async def _usgs(ctx: Context, polite: PoliteFetch, base: str, collection: str,
                query: Mapping[str, Any]) -> tuple[list[tuple[str, Mapping[str, Any]]], str]:
    """``([(feature id, properties)], cursor of the next page)``. The optional key goes in the ``X-Api-Key`` header,
    never in the address, and no redirect is followed with it."""
    what = NAMES["usgs"]
    url = (f"{base}/collections/{collection}/items?"
           f"{urlencode({'f': 'json', 'skipGeometry': 'true', **query}, quote_via=quote, safe=',:/')}")
    key = ctx.secret("api_key")
    headers = {"Accept": "application/geo+json", **({"X-Api-Key": key} if key else {})}
    try:
        body = await polite.get(ctx.http(), url, headers=headers, what=what, redirects=False)
    except PoliteError as e:
        if key and e.status in (401, 403):
            raise AuthError(f"{what} refused the api_key") from None
        raise
    try:
        doc = json.loads(body)
    except ValueError:
        raise ValueError(f"{what} answered non-JSON") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("features"), list):
        raise ValueError(f"unexpected answer from {what}")
    rows = [(str(f.get("id")), f["properties"]) for f in doc["features"]
            if isinstance(f, dict) and isinstance(f.get("properties"), dict)]
    cursor = ""
    for link in doc.get("links") or []:              # only the cursor is taken: the address stays ours
        if isinstance(link, dict) and link.get("rel") == "next":
            cursor = (parse_qs(urlsplit(str(link.get("href"))).query).get("cursor") or [""])[0]
    return rows, cursor


def _usgs_value(r: Mapping[str, Any]) -> float | None:
    """Metres or m3/s; None for no value, the "no data" number -999999 or a unit that was not expected."""
    unit = USGS_UNITS.get(str(r.get("parameter_code")))
    v = number(r.get("value"))
    if unit is None or v is None or v <= -999999 or r.get("unit_of_measure") != unit[0]:
        return None
    return v * unit[1]


def _usgs_names(full: str) -> tuple[str, str]:
    """``SALT RIVER NR TOWN, XX`` -> (name ``Town, XX``, river ``Salt River``)."""
    nice = lambda s: re.sub(r", ([A-Z][a-z])\b", lambda m: f", {m.group(1).upper()}", title_case(s))  # noqa: E731
    m = re.match(r"^(.*?)\s+(AT|NEAR|NR|ABOVE|ABV|AB|BELOW|BLW|BL|@)\.?\s+(.*)$", full, re.I)
    if not m:
        return nice(full), ""
    word = m.group(2).upper()
    before = "Above " if word in ("ABOVE", "ABV", "AB") else "Below " if word in ("BELOW", "BLW", "BL") else ""
    return before + nice(m.group(3)), nice(m.group(1))


async def usgs_station(ctx: Context, polite: PoliteFetch, base: str, sid: str) -> Station:
    what = NAMES["usgs"]
    loc = f"USGS-{usgs_number(sid)}"
    rows, _ = await _usgs(ctx, polite, base, "monitoring-locations",
                          {"id": loc, "properties": "monitoring_location_name"})
    if not rows:
        raise PoliteError(f"{what} knows no station with this number", 404)
    name, river = _usgs_names(text(rows[0][1].get("monitoring_location_name")) or usgs_number(sid))
    latest, _ = await _usgs(ctx, polite, base, "latest-continuous",
                            {"monitoring_location_id": loc, "parameter_code": f"{USGS_FLOW},{USGS_LEVEL}",
                             "properties": USGS_FIELDS})
    sensors: dict[str, list[tuple[float, str, float | None]]] = {}
    for _, r in latest:
        code, t, ts = str(r.get("parameter_code")), epoch(r.get("time")), str(r.get("time_series_id") or "")
        if code in USGS_UNITS and t is not None and ts:
            sensors.setdefault(code, []).append((t, ts, _usgs_value(r)))
    # A station may have two sensors with different zeros (above and below a weir): of those that still report, always
    # the same one, whatever the order of the answer or a few minutes between them.
    series = {code: min((s for s in found if s[0] > max(f[0] for f in found) - 86400), key=lambda s: s[1])
              for code, found in sensors.items()}
    if USGS_LEVEL not in series:
        raise ValueError("this station has no water level")
    at, level_id, value = series[USGS_LEVEL]
    return Station(name=name, river=river, level_id=level_id, flow_id=series.get(USGS_FLOW, (0, "", None))[1],
                   latest={at: value} if value is not None else {})


async def usgs_readings(ctx: Context, polite: PoliteFetch, base: str, sid: str, st: Station,
                        since: float) -> tuple[dict[float, float], dict[float, float]]:
    """Level and flow in one request (more pages only for a gauge that reads very often)."""
    codes = f"{USGS_FLOW},{USGS_LEVEL}" if st.flow_id else USGS_LEVEL
    query = {"monitoring_location_id": f"USGS-{usgs_number(sid)}", "parameter_code": codes,
             "datetime": f"{iso_z(since)}/..", "limit": USGS_PAGE, "properties": USGS_FIELDS}
    level: dict[float, float] = {}
    flow: dict[float, float] = {}
    tables = {st.level_id: level, st.flow_id: flow}
    cursor = ""
    for _ in range(USGS_PAGES):
        rows, cursor = await _usgs(ctx, polite, base, "continuous", {**query, **({"cursor": cursor} if cursor else {})})
        for _, r in rows:
            table = tables.get(str(r.get("time_series_id") or "-"))
            t, v = epoch(r.get("time")), _usgs_value(r)
            if table is not None and t is not None and v is not None:
                table[t] = v
        if not cursor:
            break
    return level, flow


async def usgs_search(ctx: Context, polite: PoliteFetch, base: str, words: str,
                      now: float) -> list[tuple[str, str, str]]:
    """Streams and lakes by name (or one station by number) that gave a gage height in the last 30 days."""
    if re.fullmatch(USGS_ID, words):
        query: dict[str, Any] = {"id": f"USGS-{usgs_number(words)}"}
    else:
        like = re.sub(r"[%_\\]", "", words).replace("'", "%")      # the service refuses a quote, even doubled
        query = {"filter-lang": "cql-text",
                 "filter": f"CASEI(monitoring_location_name) LIKE CASEI('%{like}%') AND agency_code='USGS' "
                           "AND site_type_code IN ('ST','ST-TS','LK')"}
    rows, _ = await _usgs(ctx, polite, base, "monitoring-locations",
                          {**query, "limit": USGS_SEARCHED, "properties": "monitoring_location_name"})
    ids = [i for i, _ in rows if re.fullmatch(r"USGS-[0-9]{8,15}", i)]
    if not ids:
        return []
    latest, _ = await _usgs(ctx, polite, base, "latest-continuous",
                            {"monitoring_location_id": ",".join(ids), "parameter_code": USGS_LEVEL,
                             "limit": 1000, "properties": "monitoring_location_id,time"})
    live = {str(r.get("monitoring_location_id")) for _, r in latest
            if (t := epoch(r.get("time"))) is not None and now - t < 30 * 86400}
    return [(usgs_number(i), *_usgs_names(text(r.get("monitoring_location_name"))))
            for i, r in rows if i in live][:SEARCH_MAX]
