"""A fake Open-Meteo /v1/forecast and NWS /alerts/active (synthetic data, coordinates 0,0). Only GET is allowed."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

TODAY = date(2026, 12, 17)
NOW_HOUR = 14  # local time of the synthetic place: 2026-12-17 14:xx
CODES = [2, 3, 61, 63, 80, 0, 71]


def forecast(days: int = 7, hours: int = 24, imperial: bool = False, past: int = 0) -> dict[str, Any]:
    t = (lambda c: round(c * 9 / 5 + 32, 1)) if imperial else (lambda c: c)
    htimes, hours_rows = [], []
    for n in range(-past, hours):
        h = NOW_HOUR + n
        htimes.append(f"{(TODAY + timedelta(days=h // 24)).isoformat()}T{h % 24:02d}:00")
    return {
        "latitude": 0.0, "longitude": 0.0, "utc_offset_seconds": 0, "timezone": "GMT",
        "current": {"time": f"{TODAY.isoformat()}T{NOW_HOUR:02d}:00", "interval": 900, "temperature_2m": t(21.4),
                    "relative_humidity_2m": 63, "apparent_temperature": t(20.1), "is_day": 1, "precipitation": 0.2,
                    "weather_code": 2, "pressure_msl": 1016.3, "wind_speed_10m": 14.4 if not imperial else 8.9,
                    "wind_direction_10m": 315, "wind_gusts_10m": 31.0 if not imperial else 19.3},
        "hourly": {"time": htimes, "temperature_2m": [t(20 + (n % 6) - n // 8) for n in range(-past, hours)],
                   "is_day": [int(6 <= (NOW_HOUR + n) % 24 < 20) for n in range(-past, hours)],
                   "precipitation_probability": [min(100, max(0, n) * 5) for n in range(-past, hours)],
                   "weather_code": [CODES[n % len(CODES)] for n in range(-past, hours)],
                   "pressure_msl": [round(1016.3 + 0.5 * min(n, 0), 1) for n in range(-past, hours)],
                   "apparent_temperature": [t(19 + (n % 6) - n // 8) for n in range(-past, hours)],
                   "precipitation": [round(max(0, 6 - abs(n - 9)) * 0.3, 1) for n in range(-past, hours)],
                   "wind_speed_10m": [8 + (n % 9) * 2 for n in range(-past, hours)],
                   "wind_gusts_10m": [14 + (n % 9) * 3 for n in range(-past, hours)]},
        "daily": {"time": [(TODAY + timedelta(days=n)).isoformat() for n in range(days)],
                  "weather_code": [CODES[n % len(CODES)] for n in range(days)],
                  "temperature_2m_max": [t(22 - n) for n in range(days)], "temperature_2m_min": [t(12 - n) for n in range(days)],
                  "precipitation_sum": [round(n * 1.5, 1) for n in range(days)],
                  "precipitation_probability_max": [10 * n for n in range(days)],
                  "sunrise": [f"{(TODAY + timedelta(days=n)).isoformat()}T07:{51 + n % 2:02d}" for n in range(days)],
                  "sunset": [f"{(TODAY + timedelta(days=n)).isoformat()}T16:{22 + 3 * n % 30:02d}" for n in range(days)]},
    }


def alert(n: int, severity: str = "Severe", status: str = "Actual") -> dict[str, Any]:
    return {"id": f"https://api.example.com/alerts/urn-{n}", "type": "Feature", "properties": {
        "id": f"urn:example:alert:{n}", "event": f"Synthetic Warning {n}", "severity": severity, "status": status,
        "headline": f"Synthetic Warning {n} issued for node1 County", "effective": "2026-12-17T12:00:00+00:00"}}


def ca_alert(n: int, *, kind: str = "warning", colour: str | None = None, status: str = "issued", box=(-1, -1, 1, 1),
             code: str | None = None, published: str = "2026-12-17T12:00:00.000Z",
             expires: str = "2026-12-18T12:00:00.000Z") -> dict[str, Any]:
    """One Environment Canada feature over an invented area around (0,0)."""
    w, s, e, nth = box
    return {"type": "Feature", "id": f"synthetic{n}_area{n}", "geometry": {
        "type": "Polygon", "coordinates": [[[w, s], [e, s], [e, nth], [w, nth], [w, s]]]}, "properties": {
        "alert_code": code or f"X{n}", "alert_type": kind, "alert_name_en": f"synthetic warning {n}",
        "alert_name_fr": f"avertissement synthetique {n}", "feature_name_en": f"Node{n} County",
        "feature_name_fr": f"Comte Node{n}", "feature_id": f"area{n}", "risk_colour_en": colour, "status_en": status,
        "publication_datetime": published, "expiration_datetime": expires}}


def atom_entry(n: int, *, colour: str = "Yellow", area: str = "Node1 Valley", code: str = "XX001",
               severity: str = "Moderate", message_type: str = "Alert", status: str = "Actual",
               sent: str = "2026-12-17T12:00:00+00:00", expires: str = "2026-12-18T12:00:00+00:00",
               onset: str = "2026-12-17T12:00:00+00:00",
               event: str | None = None, title: str | None = None) -> str:
    """One entry of a MeteoAlarm Atom feed for an invented area."""
    event = event or f"synthetic event {n}"
    title = title or f"{colour} Synthetic Warning {n} issued for Testland - {area}"
    return f"""<entry>
<cap:geocode><valueName>NUTS3</valueName><value>ZZ{code[-3:]}</value></cap:geocode>
<link title="{area}" href="https://example.com?geocode=EMMA_ID:{code}" hreflang="en"/>
<cap:areaDesc>{area}</cap:areaDesc><cap:event>{event}</cap:event><cap:sent>{sent}</cap:sent>
<cap:expires>{expires}</cap:expires><cap:onset>{onset}</cap:onset>
<cap:severity>{severity}</cap:severity><cap:message_type>{message_type}</cap:message_type>
<cap:status>{status}</cap:status><title>{title}</title></entry>"""


def atom_feed(entries: list[str]) -> str:
    return ('<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom" '
            'xmlns:cap="urn:oasis:names:tc:emergency:cap:1.2"><title>synthetic</title>' + "".join(entries) + "</feed>")


# Fixed redirect targets, one per endpoint (never built from the request, code scanning py/url-redirection). Each
# redirects to itself, so it loops, and carries a synthetic place that must not reach an error message.
REDIRECT_TARGETS = {
    "/v1/forecast": "/v1/forecast?latitude=12.3456&longitude=65.4321",
    "/v1/air-quality": "/v1/air-quality?latitude=12.3456&longitude=65.4321",
    "/alerts/active": "/alerts/active?point=12.3456,65.4321",
}


class FakeWeather(FakeBase):
    def __init__(self) -> None:
        super().__init__()
        self.alerts: list[dict[str, Any]] = []
        self.raw: str | None = None
        self.status_override: int | None = None
        self.reason = "Latitude must be in range of -90 to 90."
        self.nws_status: int | None = None
        self.nws_raw: str | None = None
        self.ca: list[dict[str, Any]] = []
        self.ca_status: int | None = None
        self.ca_raw: str | None = None
        self.atom: list[str] = []
        self.atom_status: int | None = None
        self.atom_raw: str | None = None
        self.user_agents: list[str] = []
        self.air_status: int | None = None
        self.air_current: dict[str, Any] | None = None
        self.air_queries: list[dict[str, str]] = []
        self.redirect: set[str] = set()  # paths that loop

    async def handle(self, request: web.Request) -> web.StreamResponse:
        self.user_agents.append(request.headers.get("User-Agent", ""))
        q = request.query
        if request.path in self.redirect:
            raise web.HTTPFound(REDIRECT_TARGETS[request.path])
        if request.path == "/v1/forecast":
            if self.status_override:
                return web.json_response({"error": True, "reason": self.reason},
                                         status=self.status_override)
            if self.raw is not None:
                return web.Response(text=self.raw, content_type="application/json")
            return web.json_response(forecast(int(q.get("forecast_days", 7)), int(q.get("forecast_hours", 24)),
                                              q.get("temperature_unit") == "fahrenheit",
                                              int(q.get("past_hours", 0))))
        if request.path == "/v1/air-quality":
            self.air_queries.append(dict(q))
            if self.air_status:
                return web.Response(status=self.air_status)
            cur = self.air_current if self.air_current is not None else {
                "time": "2026-12-17T14:00", "european_aqi": 34, "us_aqi": 61, "pm10": 18.2, "pm2_5": 9.4, "ozone": 71.0,
                "nitrogen_dioxide": 12.5, "sulphur_dioxide": 3.1, "alder_pollen": 2.0, "birch_pollen": 14.0,
                "olive_pollen": None, "grass_pollen": 55.0, "mugwort_pollen": None, "ragweed_pollen": None}
            return web.json_response({"latitude": 0.0, "longitude": 0.0, "current": cur})
        if request.path == "/alerts/active":
            if self.nws_status:
                return web.Response(status=self.nws_status)
            if self.nws_raw is not None:
                return web.Response(text=self.nws_raw, content_type="application/geo+json")
            return web.json_response({"type": "FeatureCollection", "features": self.alerts})
        if request.path == "/collections/weather-alerts/items":
            if self.ca_status:
                return web.Response(status=self.ca_status)
            if self.ca_raw is not None:
                return web.Response(text=self.ca_raw, content_type="application/geo+json")
            off, limit = int(q.get("offset", 0)), int(q.get("limit", 500))
            return web.json_response({"type": "FeatureCollection", "features": self.ca[off:off + limit]})
        if request.path.startswith("/feeds/meteoalarm-legacy-atom-"):
            if "*/*" not in request.headers.get("Accept", ""):
                return web.Response(status=406)  # as the real server does without it
            if self.atom_status:
                return web.Response(status=self.atom_status)
            return web.Response(text=self.atom_raw if self.atom_raw is not None else atom_feed(self.atom),
                                content_type="application/atom+xml")
        return web.json_response({"error": "not found"}, status=404)
