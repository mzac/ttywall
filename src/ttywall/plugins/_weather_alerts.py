"""Official weather alerts: the US National Weather Service (the ``weather`` and ``marine`` sources) and Environment
Canada and MeteoAlarm (``weather``; docs/plugins/weather.md).

All are public, keyless and read with plain ``GET``. NWS is asked for the alerts at a point (the caller fetches, the
answer is read here); the other two are never told where you are:

- Canada: the ``weather-alerts`` collection of MSC GeoMet is read for the whole country and the place is matched
  against the alert polygons here.
- MeteoAlarm: the Atom feed of one country (only the country is in the URL) and the warning areas are matched here
  against the secret ``alert_area``.

Everything a feed says is untrusted: sizes are capped, text is cleaned, XML with a DTD is refused.

Terms: ECCC Data Server End-use Licence (attribute ECCC, do not change what an alert says) and the MeteoAlarm terms
(CC BY 4.0 plus: name the national service, show the time of issue, link www.meteoalarm.org, at most 10 minutes
behind, publish their delay disclaimer).
"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Mapping
from urllib.parse import parse_qs, urlsplit

from ttywall.plugin_api import Context, Item, Severity

DEFAULT_NWS_URL = "https://api.weather.gov"
SEV_CHOICES = ["ok", "info", "warn", "crit"]
ALERT_DEFAULTS = {"extreme": "crit", "severe": "warn", "moderate": "info", "minor": "info"}   # CAP severity -> ours
MAX_ALERTS = 20
DEFAULT_CANADA_URL = "https://api.weather.gc.ca"
DEFAULT_METEOALARM_URL = "https://feeds.meteoalarm.org"
CANADA_PAGE = 500
CANADA_MAX_PAGES = 10
CANADA_MAX_BYTES = 16 * 1024 * 1024  # one page
METEOALARM_MAX_BYTES = 16 * 1024 * 1024
AREA_MAX = 200  # German area names exceed 60 characters and differ only at the end
CANADA_SOURCE = "Data Source: Environment and Climate Change Canada"

# feed slug -> the national service MeteoAlarm's terms want named
METEOALARM_COUNTRIES: dict[str, str] = {
    "andorra": "National Meteorological Service of Andorra", "austria": "GeoSphere Austria",
    "belgium": "Royal Meteorological Institute of Belgium",
    "bosnia-herzegovina": "Hydrometeorological services of Bosnia and Herzegovina", "bulgaria": "NIMH",
    "croatia": "DHMZ", "cyprus": "Cyprus Department of Meteorology", "czechia": "CHMI",
    "denmark": "Danish Meteorological Institute", "estonia": "Estonian Environment Agency",
    "finland": "Finnish Meteorological Institute", "france": "Meteo-France", "germany": "Deutscher Wetterdienst",
    "greece": "Hellenic National Meteorological Service", "hungary": "Hungarian Meteorological Service",
    "iceland": "Icelandic Meteorological Office", "ireland": "Met Eireann", "israel": "Israel Meteorological Service",
    "italy": "Italian Air Force Meteorological Service", "latvia": "Latvian Environment, Geology and Meteorology Centre",
    "lithuania": "Lithuanian Hydrometeorological Service", "luxembourg": "MeteoLux",
    "malta": "Malta Meteorological Office", "moldova": "Moldova Environment Agency (meteorology)",
    "montenegro": "Institute of Hydrometeorology and Seismology of Montenegro", "netherlands": "KNMI",
    "norway": "MET Norway", "poland": "IMGW-PIB", "portugal": "IPMA",
    "republic-of-north-macedonia": "National Hydrometeorological Service of North Macedonia",
    "romania": "Romanian National Meteorological Administration", "serbia": "RHMS Serbia", "slovakia": "SHMU",
    "slovenia": "ARSO", "spain": "AEMET", "sweden": "SMHI", "switzerland": "MeteoSwiss",
    "ukraine": "Ukrainian Hydrometeorological Center", "united-kingdom": "UK Met Office",
}

_ATOM = "{http://www.w3.org/2005/Atom}"
_CAP = "{urn:oasis:names:tc:emergency:cap:1.2}"
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2066-\u2069]+")
# MeteoAlarm awareness colours (the first word of an entry title) -> the CAP severity names of ``alert_severity``.
# The colour is used before cap:severity: services send "Minor" with a yellow warning, and green means no warning.
_COLOURS = {"green": "", "yellow": "moderate", "orange": "severe", "red": "extreme"}
_CANADA_COLOURS = {"yellow": "moderate", "orange": "severe", "red": "extreme"}
_CANADA_TYPES = {"warning": "severe", "watch": "moderate", "advisory": "moderate", "statement": "minor"}


def text(v: Any, limit: int) -> str:
    return " ".join(_CONTROL.sub(" ", str(v if v is not None else "")).split())[:limit]


def when(v: Any) -> float | None:
    if not isinstance(v, str):
        return None
    try:
        d = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def _issued(ts: float | None, word: str = "issued") -> str:
    if ts is None:
        return ""
    return f", {word} {datetime.fromtimestamp(ts, timezone.utc):%d %b %H:%M} UTC"


async def _read(ctx: Context, what: str, url: str, params: Mapping[str, str], accept: str, agent: str, cap: int) -> bytes:
    async with ctx.http().get(url, params=params, headers={"User-Agent": agent, "Accept": accept}) as r:
        if r.status != 200:
            raise ConnectionError(f"{what} answered HTTP {r.status}")
        buf = bytearray()
        async for chunk in r.content.iter_chunked(65536):
            buf += chunk
            if len(buf) > cap:
                raise ConnectionError(f"{what} answer is larger than {cap // (1024 * 1024)} MiB")
    return bytes(buf)


def _in_ring(x: float, y: float, ring: Any) -> bool:
    inside = False
    for i in range(len(ring)):
        x1, y1 = ring[i][0], ring[i][1]
        x2, y2 = ring[i - 1][0], ring[i - 1][1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def contains(geometry: Any, lat: float, lon: float) -> bool:
    """Is the place inside a GeoJSON Polygon or MultiPolygon (holes excluded)? Anything else: no."""
    try:
        kind, coords = geometry["type"], geometry["coordinates"]
        polys = [coords] if kind == "Polygon" else coords if kind == "MultiPolygon" else []
        for rings in polys:
            if sum(_in_ring(lon, lat, ring) for ring in rings) % 2:
                return True
    except (KeyError, TypeError, IndexError, ZeroDivisionError):
        return False
    return False


def _item(key: str, name: str, level: str, message: str, since: float | None, source: str) -> Item:
    aid = hashlib.sha1(key.encode()).hexdigest()[:12]
    return Item(f"alert/{aid}", name[:60], Severity.parse(level), message[:300], since=since,
                labels={"kind": "alert", "source": source})


def _canada_page(raw: bytes, lat: float, lon: float) -> tuple[int, list[Any]]:
    """How many alerts a page lists, and those whose area contains the place."""
    got = json.loads(raw)["features"]
    if not isinstance(got, list):
        raise ValueError("list expected")
    return len(got), [f for f in got if contains(f.get("geometry"), lat, lon)]


async def canada(ctx: Context, lat: float, lon: float, sev: Mapping[str, str], lang: str, now: float,
                 agent: str) -> list[Item]:
    base = str(ctx.config.get("canada_url") or DEFAULT_CANADA_URL).rstrip("/")
    features: list[Any] = []
    for page in range(CANADA_MAX_PAGES):
        raw = await _read(ctx, "Environment Canada", f"{base}/collections/weather-alerts/items",
                          {"f": "json", "limit": str(CANADA_PAGE), "offset": str(page * CANADA_PAGE)},
                          "application/geo+json", agent, CANADA_MAX_BYTES)
        listed, here = await asyncio.to_thread(_canada_page, raw, lat, lon)  # megabytes: not on the event loop
        features += here
        if listed < CANADA_PAGE:
            break
    else:
        raise ConnectionError("Environment Canada lists more alerts than can be read")
    suffix = "fr" if lang == "fr" else "en"

    def status(p: Mapping[str, Any]) -> str:
        return str(p.get("status_en") or "").lower()

    def published(p: Mapping[str, Any]) -> float:
        return when(p.get("publication_datetime")) or 0.0

    def rank(p: Mapping[str, Any]) -> tuple[float, bool]:
        return published(p), status(p) not in ("ended", "changed_from")  # one moment: the alert that goes on wins

    latest: dict[str, Mapping[str, Any]] = {}
    for f in features:
        p = f["properties"]
        code = str(p["alert_code"])
        key = f"{code}/{p.get('feature_id')}"
        if key not in latest or rank(p) >= rank(latest[key]):
            latest[key] = p
    active = [p for p in latest.values() if status(p) != "ended" and (when(p.get("expiration_datetime")) or now + 1) > now]
    # "changed_from" is an alert that was replaced: hidden when what replaced it is here (another alert, published no
    # earlier), kept otherwise, so that an older unrelated alert never hides a warning
    newest = max((published(p) for p in active if status(p) != "changed_from"), default=-1.0)
    active = [p for p in active if status(p) != "changed_from" or published(p) > newest]
    out: dict[str, Item] = {}
    for p in active:
        colour = str(p.get("risk_colour_en") or "").lower()
        severity = _CANADA_COLOURS.get(colour) or _CANADA_TYPES.get(str(p.get("alert_type") or "").lower(), "minor")
        level = sev.get(severity, "info")
        if level == "ok":
            continue
        name = text(p.get(f"alert_name_{suffix}") or p.get("alert_name_en") or p["alert_code"], 80)
        name = name[:1].upper() + name[1:]
        area = text(p.get(f"feature_name_{suffix}") or p.get("feature_name_en"), 60)
        issued = when(p.get("publication_datetime"))
        msg = f"{name}{' - ' + area if area else ''} - ECCC" \
              f"{_issued(issued, 'émis' if suffix == 'fr' else 'issued')}"
        item = _item(f"canada/{p['alert_code']}", name, level, msg, issued, "canada")
        if item.key not in out or item.severity > out[item.key].severity:
            out[item.key] = item
    return list(out.values())


async def meteoalarm(ctx: Context, country: str, areas: set[str], sev: Mapping[str, str], now: float,
                     agent: str) -> list[Item]:
    if country not in METEOALARM_COUNTRIES:
        raise ValueError("unknown country")
    base = str(ctx.config.get("meteoalarm_url") or DEFAULT_METEOALARM_URL).rstrip("/")
    raw = await _read(ctx, "MeteoAlarm", f"{base}/feeds/meteoalarm-legacy-atom-{country}", {}, "application/atom+xml, */*;q=0.8",
                      agent, METEOALARM_MAX_BYTES)
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw or raw[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\0" in raw:
        raise ValueError("plain XML expected")  # no entity tricks, and nothing that would hide them
    return await asyncio.to_thread(_meteoalarm_items, raw, country, areas, sev, now)  # megabytes: not on the event loop


def _meteoalarm_items(raw: bytes, country: str, areas: set[str], sev: Mapping[str, str], now: float) -> list[Item]:
    root = ET.fromstring(raw)
    if root.tag != f"{_ATOM}feed":
        raise ValueError("Atom feed expected")
    # The newest message of (area, event, period) wins: an update replaces, a cancellation removes. The period is the
    # onset of a warning still to come and empty once it is in force: some services set the onset of every update to
    # the time they send it, and the key (so an acknowledgement) must survive that.
    latest: dict[tuple[str, str, str], tuple[float, ET.Element, str]] = {}
    for e in root.iter(f"{_ATOM}entry"):
        ids = {(v.text or "").strip() for g in e.findall(f"{_CAP}geocode") for v in g if v.tag.endswith("value")}
        for link in e.findall(f"{_ATOM}link"):
            for code in parse_qs(urlsplit(link.get("href") or "").query).get("geocode", []):
                ids.add(code.rsplit(":", 1)[-1])
        area = text(e.findtext(f"{_CAP}areaDesc"), AREA_MAX)
        if not areas & {i.casefold() for i in (*ids, area) if i}:
            continue
        if (e.findtext(f"{_CAP}status") or "").strip() != "Actual":
            continue  # tests and exercises
        expires = when((e.findtext(f"{_CAP}expires") or "").strip())
        if expires is not None and expires <= now and (e.findtext(f"{_CAP}message_type") or "").strip() != "Cancel":
            continue
        onset = (e.findtext(f"{_CAP}onset") or "").strip()
        key = (area, text(e.findtext(f"{_CAP}event"), 60), onset if (when(onset) or 0.0) > now else "")
        sent = when(e.findtext(f"{_CAP}sent")) or 0.0
        if key not in latest or sent >= latest[key][0]:
            latest[key] = (sent, e, area)
    service = METEOALARM_COUNTRIES[country]
    out: dict[str, Item] = {}
    for (area, event, onset), (sent, e, _) in latest.items():
        if (e.findtext(f"{_CAP}message_type") or "").strip() == "Cancel":
            continue
        title = text(e.findtext(f"{_ATOM}title"), 150) or event
        first = title.split(" ", 1)[0].lower()
        severity = _COLOURS[first] if first in _COLOURS else (e.findtext(f"{_CAP}severity") or "").strip().lower()
        level = sev.get(severity, "info") if severity else "ok"
        if level == "ok":
            continue
        starts = when(onset)   # two periods of one warning read the same without it
        later = f" from {datetime.fromtimestamp(starts, timezone.utc):%d %b %H:%M} UTC" if starts else ""
        msg = f"{title}{later} - {service}, meteoalarm.org{_issued(sent or None)}"
        item = _item(f"meteoalarm/{country}/{area}/{event}/{onset}", event or title, level, msg, sent or None,
                     "meteoalarm")
        out[item.key] = item
    return list(out.values())


def severity_option(description: str, order: int = 10) -> dict[str, Any]:
    """The schema of an ``alert_severity`` option (CAP severity -> ours, ``ok`` hides)."""
    return {"type": "object", "additionalProperties": False, "title": "Alert severity mapping",
            "description": description,
            "properties": {k: {"enum": SEV_CHOICES, "default": d, "title": k} for k, d in ALERT_DEFAULTS.items()},
            "x-ttywall": {"order": order, "advanced": True}}


def worst_first(items: list[Item]) -> list[Item]:
    return sorted(items, key=lambda i: (-int(i.severity), i.key))[:MAX_ALERTS]


def nws_items(body: Any, sev: Mapping[str, str], only: list[str] = [], ignore: list[str] = []) -> list[Item]:
    """The items of an answer of NWS ``/alerts/active``. ``only`` and ``ignore`` are event names (``*`` allowed);
    ignore wins. A malformed answer raises KeyError, TypeError, AttributeError or ValueError."""
    feats = body["features"]
    if not isinstance(feats, list):
        raise ValueError("list expected")
    only, ignore = ([str(x).strip().casefold() for x in g if str(x).strip()] for g in (only, ignore))
    out: dict[str, Item] = {}
    for f in feats:
        p = f["properties"]
        if str(p.get("status") or "Actual") != "Actual":
            continue  # tests and exercises
        name = str(p["event"]).casefold()
        if (only and not any(fnmatch.fnmatchcase(name, g) for g in only)) or any(
                fnmatch.fnmatchcase(name, g) for g in ignore):
            continue
        level = sev.get(str(p.get("severity") or "").lower(), "info")
        if level == "ok":
            continue
        aid = hashlib.sha1(str(p.get("id") or f.get("id") or p["event"]).encode()).hexdigest()[:12]
        head = str(p.get("headline") or p.get("event"))
        out[aid] = Item(f"alert/{aid}", str(p["event"])[:60], Severity.parse(level), head[:200],
                        since=when(p.get("effective") or p.get("sent")),
                        labels={"kind": "alert", "nws_severity": str(p.get("severity") or "")[:16]})
    return worst_first(list(out.values()))


def source_line(provider: str, country: str) -> str:
    """The attribution shown with the alerts."""
    if provider == "canada":
        return CANADA_SOURCE
    return f"{METEOALARM_COUNTRIES.get(country, 'MeteoAlarm')}, www.meteoalarm.org"
