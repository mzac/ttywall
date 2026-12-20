"""hazards plugin: earthquakes near you and space weather (docs/plugins/hazards.md).

Read-only, public feeds, no keys: the USGS earthquake GeoJSON summary feed (``<usgs>/earthquakes/feed/v1.0/summary/
<feed>_<period>.geojson``) and three NOAA SWPC JSON products (``noaa-scales.json``, ``noaa-planetary-k-index.json``,
``alerts.json``). Nothing is a problem unless a threshold is set: quakes are ``ok`` rows until ``warn_magnitude`` /
``crit_magnitude`` say otherwise, the Kp index and the G/R/S scales likewise (``warn_kp``, ``warn_scale``, ...).

Privacy: the optional ``location`` secret ("lat,lon") is used for the distance only. Quake rows carry the distance
rounded to 5 km and never a bearing or a coordinate of yours; the feed's own epicentre is not published either.
"""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from typing import Any, Callable, Mapping

from ttywall.plugin_api import Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREY, C_WHITE, SEV_FG, Cell, ProblemsWidget, draw_table, fmt_age,
                                     meter_row, notice, read_capped)

SEV_CHOICES = ["ok", "info", "warn", "crit"]
FEEDS = ["significant", "4.5", "2.5", "1.0", "all"]
PERIODS = ["hour", "day", "week"]
MAX_BYTES = 8_000_000
USER_AGENT = "ttywall (+https://github.com/mzac/ttywall)"
SCALES = (("G", "Geomagnetic storm"), ("R", "Radio blackout"), ("S", "Solar radiation storm"))
EARTH_KM = 6371.0
PART_TITLES = {"quakes": "Earthquakes (USGS)", "kp": "Kp index (SWPC)", "scales": "NOAA scales (SWPC)",
               "alerts": "SWPC alerts"}
ALERT_PREFIXES = ("EXTENDED WARNING", "CONTINUED ALERT", "ALERT", "WARNING", "WATCH", "SUMMARY")


def clean(v: Any, n: int) -> str:
    """Untrusted text from a feed: printable ASCII, single spaces, at most ``n`` characters."""
    if not isinstance(v, str):
        return ""
    return " ".join("".join(c if " " <= c <= "~" else " " for c in v).split())[:n]


class LocationError(ValueError):
    """The location secret is malformed: a configuration error that fails the source (never a grey row)."""


def parse_location(text: str) -> tuple[float, float]:
    """``"lat,lon"`` in decimal degrees. The message never quotes the value."""
    try:
        a, b = (float(x) for x in text.strip().split(","))
    except ValueError:
        raise LocationError("the location secret must be 'lat,lon' in decimal degrees") from None
    if not (math.isfinite(a) and math.isfinite(b)) or not (-90 <= a <= 90 and -180 <= b <= 180):
        raise LocationError("the location secret is outside -90..90, -180..180")
    return a, b


def distance_km(lat0: float, lon0: float, lat: float, lon: float) -> float:
    p1, p2 = math.radians(lat0), math.radians(lat)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon - lon0) / 2) ** 2)
    return 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(a)))


def _num(v: Any, lo: float, hi: float) -> float | None:
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and lo <= f <= hi else None


def _utc(text: Any) -> float | None:
    """SWPC time stamps ('2026-12-19 09:00:00.000' or ISO, UTC) -> epoch seconds."""
    if not isinstance(text, str):
        return None
    try:
        d = datetime.fromisoformat(text.strip().replace(" ", "T").rstrip("Z"))
    except ValueError:
        return None
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).timestamp()


def _threshold(value: float, warn: float | None, crit: float | None) -> Severity:
    if crit is not None and value >= crit:
        return Severity.CRIT
    if warn is not None and value >= warn:
        return Severity.WARN
    return Severity.OK


def _thr(config: Mapping[str, Any], key: str) -> float | None:
    v = config.get(key)
    return None if v is None or isinstance(v, bool) else float(v)


class HazardsPlugin(Plugin):
    api = 1
    name = "hazards"
    title = "Hazards (earthquakes, space weather)"
    category = "generic"
    summary = "Earthquakes near you (USGS) and space weather (NOAA SWPC): Kp index, storm and blackout scales."
    keywords = ("earthquake", "quake", "usgs", "space weather", "kp", "aurora", "geomagnetic", "noaa", "swpc", "radio")
    default_interval = 300.0
    secrets = {"location": "Your position as 'lat,lon', used only to filter quakes by distance and to show the distance "
                           "(never published, logged or shown). Without it quakes are worldwide, without a distance"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "quakes": {"type": "boolean", "default": True, "title": "Earthquakes (USGS)",
                       "x-ttywall": {"order": 1}},
            "space": {"type": "boolean", "default": True, "title": "Space weather (NOAA SWPC)",
                      "x-ttywall": {"order": 2}},
            "min_magnitude": {"type": "number", "minimum": 0, "maximum": 10, "default": 4.0, "title": "Smallest magnitude",
                              "description": "Quakes below this are not listed",
                              "x-ttywall": {"order": 3}},
            "radius_km": {"type": "integer", "minimum": 0, "maximum": 20000, "default": 500, "title": "Radius",
                          "description": "Only quakes this close to the location secret; 0 or no location = worldwide",
                          "x-ttywall": {"order": 4, "unit": "km"}},
            "warn_magnitude": {"type": "number", "minimum": 0, "maximum": 10, "title": "Warn from magnitude",
                               "description": "Unset: no quake is ever a problem",
                               "x-ttywall": {"order": 5}},
            "crit_magnitude": {"type": "number", "minimum": 0, "maximum": 10, "title": "Critical from magnitude",
                               "x-ttywall": {"order": 6}},
            "warn_kp": {"type": "number", "minimum": 0, "maximum": 9, "title": "Warn from Kp",
                        "description": "Unset: the Kp index is never a problem (Kp 5 is a G1 storm)",
                        "x-ttywall": {"order": 7}},
            "crit_kp": {"type": "number", "minimum": 0, "maximum": 9, "title": "Critical from Kp",
                        "x-ttywall": {"order": 8}},
            "warn_scale": {"type": "integer", "minimum": 1, "maximum": 5, "title": "Warn from NOAA scale",
                           "description": "G (geomagnetic), R (radio blackout) or S (radiation) level now in force, 1 to 5. "
                                          "Unset: never a problem",
                           "x-ttywall": {"order": 9}},
            "crit_scale": {"type": "integer", "minimum": 1, "maximum": 5, "title": "Critical from NOAA scale",
                           "x-ttywall": {"order": 10}},
            "alert_hours": {"type": "integer", "minimum": 0, "maximum": 72, "default": 12, "title": "Show SWPC alerts of the last",
                            "description": "0 shows none", "x-ttywall": {"order": 11, "unit": "hours"}},
            "alert_severity": {"enum": SEV_CHOICES, "default": "ok", "title": "Severity of a SWPC alert",
                               "x-ttywall": {"order": 12}},
            "feed": {"enum": FEEDS, "default": "2.5", "title": "USGS feed",
                     "description": "Minimum magnitude class of the USGS summary feed (or 'significant'); keep it at or "
                                    "below the smallest magnitude you want",
                     "x-ttywall": {"order": 13, "advanced": True}},
            "period": {"enum": PERIODS, "default": "day", "title": "USGS period",
                       "description": "How far back the feed reaches", "x-ttywall": {"order": 14, "advanced": True}},
            "max_quakes": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20, "title": "Most quakes listed",
                           "x-ttywall": {"order": 15, "advanced": True}},
            "usgs_url": {"type": "string", "format": "uri", "default": "https://earthquake.usgs.gov", "title": "USGS URL",
                         "description": "Change only for a mirror or a test server",
                         "x-ttywall": {"order": 16, "advanced": True}},
            "swpc_url": {"type": "string", "format": "uri", "default": "https://services.swpc.noaa.gov", "title": "SWPC URL",
                         "description": "Change only for a mirror or a test server",
                         "x-ttywall": {"order": 17, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now

    # ---- fetching ---------------------------------------------------------------------------------------------

    async def _get(self, ctx: Context, url: str, what: str) -> Any:
        async with ctx.http().get(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT}) as r:
            if r.status != 200:
                raise ConnectionError(f"{what} answered HTTP {r.status}")
            raw = await read_capped(r, MAX_BYTES, what)
        try:
            return json.loads(raw)
        except ValueError:
            raise ValueError(f"unexpected answer from {what}") from None

    @staticmethod
    def _base(ctx: Context, key: str, default: str) -> str:
        return str(ctx.config.get(key) or default).rstrip("/")

    # ---- quakes -----------------------------------------------------------------------------------------------

    async def _quakes(self, ctx: Context, facts: dict[str, Any]) -> list[Item]:
        cfg = ctx.config
        feed, period = str(cfg.get("feed") or "2.5"), str(cfg.get("period") or "day")
        if feed not in FEEDS or period not in PERIODS:
            raise ValueError("unknown USGS feed or period")
        home = None
        loc = ctx.secret("location")
        if loc:
            home = parse_location(loc)
        radius = float(cfg.get("radius_km", 500) or 0)
        min_mag = float(cfg.get("min_magnitude", 4.0))
        warn, crit = _thr(cfg, "warn_magnitude"), _thr(cfg, "crit_magnitude")
        url = f"{self._base(ctx, 'usgs_url', 'https://earthquake.usgs.gov')}/earthquakes/feed/v1.0/summary/{feed}_{period}.geojson"
        doc = await self._get(ctx, url, "the USGS feed")
        feats = doc.get("features") if isinstance(doc, dict) else None
        if not isinstance(feats, list):
            raise ValueError("unexpected answer from the USGS feed")
        found: list[dict[str, Any]] = []
        for f in feats:
            try:
                p, g = f["properties"], f["geometry"]["coordinates"]
                mag = _num(p.get("mag"), -2, 10)
                lon, lat = _num(g[0], -180, 180), _num(g[1], -90, 90)
                when = _num(p.get("time"), 0, 4e12)
                if mag is None or lat is None or lon is None or when is None or mag < min_mag:
                    continue
                if p.get("type", "earthquake") != "earthquake":
                    continue
                dist = distance_km(home[0], home[1], lat, lon) if home else None
                if home and radius > 0 and dist > radius:  # type: ignore[operator]
                    continue
                found.append({"id": clean(str(f.get("id") or ""), 40).replace(" ", "") or f"q{len(found)}",
                              "mag": mag, "at": when / 1000.0, "place": clean(p.get("place"), 60),
                              "dist": None if dist is None else int(round(dist / 5.0) * 5),
                              "depth": _num(g[2], -10, 1000) if len(g) > 2 else None,
                              "tsunami": bool(p.get("tsunami")), "pager": clean(p.get("alert"), 8)})
            except (KeyError, TypeError, AttributeError, IndexError):
                continue
        found.sort(key=lambda q: -q["at"])
        facts["quakes"] = len(found)
        if found:
            top = max(found, key=lambda q: q["mag"])
            facts.update(quake_max_mag=round(top["mag"], 1), quake_latest_mag=round(found[0]["mag"], 1),
                         quake_latest_at=int(found[0]["at"]))
            near = [q["dist"] for q in found if q["dist"] is not None]
            if near:
                facts["quake_nearest_km"] = min(near)
        items = []
        for q in found[: int(cfg.get("max_quakes") or 20)]:
            sev = _threshold(q["mag"], warn, crit)
            where = f"{q['dist']} km, " if q["dist"] is not None else ""
            depth = f", {q['depth']:.0f} km deep" if q["depth"] is not None else ""
            items.append(Item(f"quake/{q['id']}", f"M{q['mag']:.1f} {q['place']}".strip(), sev,
                              f"{where}magnitude {q['mag']:.1f}{depth}", since=q["at"],
                              labels={"kind": "quake", "mag": f"{q['mag']:.1f}", "place": q["place"],
                                      "distance_km": "" if q["dist"] is None else str(q["dist"]),
                                      "at": str(int(q["at"])), "tsunami": "1" if q["tsunami"] else "",
                                      "pager": q["pager"]}))
        return items

    # ---- space weather ----------------------------------------------------------------------------------------

    async def _kp(self, ctx: Context, facts: dict[str, Any]) -> list[Item]:
        doc = await self._get(ctx, f"{self._base(ctx, 'swpc_url', 'https://services.swpc.noaa.gov')}/products/noaa-planetary-k-index.json",
                              "the SWPC Kp index")
        if not isinstance(doc, list) or not doc:
            raise ValueError("unexpected answer from the SWPC Kp index")
        rows = []
        head: list[str] | None = None
        for r in doc:
            if isinstance(r, list) and r and all(isinstance(c, str) for c in r) and not head and not _utc(r[0]):
                head = [c.lower() for c in r]  # the header row of the table form
            elif isinstance(r, list) and len(r) >= 2:
                i = head.index("kp") if head and "kp" in head else 1
                rows.append((_utc(r[0]), _num(r[i] if i < len(r) else None, 0, 9)))
            elif isinstance(r, dict):
                rows.append((_utc(r.get("time_tag")), _num(r.get("Kp", r.get("kp_index")), 0, 9)))
        rows = [(t, k) for t, k in rows if t is not None and k is not None]
        if not rows:
            raise ValueError("unexpected answer from the SWPC Kp index")
        at, kp = max(rows)
        warn, crit = _thr(ctx.config, "warn_kp"), _thr(ctx.config, "crit_kp")
        facts.update(kp=round(kp, 2), kp_at=int(at))
        return [Item("space/kp", "Kp index", _threshold(kp, warn, crit), f"Kp {kp:.1f}", since=None,
                     labels={"kind": "kp", "kp": f"{kp:.2f}", "at": str(int(at))})]

    async def _scales(self, ctx: Context, facts: dict[str, Any]) -> list[Item]:
        doc = await self._get(ctx, f"{self._base(ctx, 'swpc_url', 'https://services.swpc.noaa.gov')}/products/noaa-scales.json",
                              "the SWPC scales")
        now = doc.get("0") if isinstance(doc, dict) else None
        if not isinstance(now, dict):
            raise ValueError("unexpected answer from the SWPC scales")
        warn, crit = _thr(ctx.config, "warn_scale"), _thr(ctx.config, "crit_scale")
        items = []
        for letter, name in SCALES:
            ent = now.get(letter)
            n = _num(ent.get("Scale") if isinstance(ent, dict) else None, 0, 5)
            if n is None:  # a scale missing from the answer is left out; none at all is a broken answer
                continue
            n = int(n)
            text = clean(ent.get("Text"), 40) if isinstance(ent, dict) else ""
            facts[letter.lower()] = n
            items.append(Item(f"space/{letter}", name, _threshold(n, warn, crit),
                              f"{letter}{n}" + (f" {text}" if text and text.lower() != "none" else " none"),
                              labels={"kind": "scale", "scale": letter, "level": str(n), "text": text}))
        if not items:
            raise ValueError("unexpected answer from the SWPC scales")
        return items

    async def _alerts(self, ctx: Context, facts: dict[str, Any]) -> list[Item]:
        hours = int(ctx.config.get("alert_hours", 12) or 0)
        if hours <= 0:
            return []
        doc = await self._get(ctx, f"{self._base(ctx, 'swpc_url', 'https://services.swpc.noaa.gov')}/products/alerts.json",
                              "the SWPC alerts")
        if not isinstance(doc, list):
            raise ValueError("unexpected answer from the SWPC alerts")
        sev = Severity.parse(ctx.config.get("alert_severity") or "ok")
        out: list[tuple[float, Item]] = []
        for a in doc:
            if not isinstance(a, dict):
                continue
            at = _utc(a.get("issue_datetime"))
            if at is None or self._now() - at > hours * 3600 or at > self._now() + 3600:
                continue
            code = clean(a.get("product_id"), 12).replace(" ", "")
            title = ""
            for line in str(a.get("message") or "").splitlines():
                if line.strip().upper().startswith(ALERT_PREFIXES):
                    title = clean(line, 60)
                    break
            title = title or code or "SWPC message"
            out.append((at, Item(f"alert/{code or 'msg'}-{int(at)}", title, sev, f"issued {clean(a.get('issue_datetime'), 16)} UTC",
                                 since=at, labels={"kind": "alert", "at": str(int(at))})))
        out.sort(key=lambda t: -t[0])
        facts["alerts"] = len(out)
        return [i for _, i in out[:8]]

    # ---- poll -------------------------------------------------------------------------------------------------

    async def poll(self, ctx: Context) -> Snapshot:
        cfg = ctx.config
        parts: list[tuple[str, Any]] = []
        if cfg.get("quakes", True):
            parts.append(("quakes", self._quakes))
        if cfg.get("space", True):
            parts += [("kp", self._kp), ("scales", self._scales), ("alerts", self._alerts)]
        if not parts:
            raise ValueError("nothing to watch: enable quakes or space")
        items: list[Item] = []
        facts: dict[str, Any] = {}
        errors: list[Exception] = []
        tried = 0
        for name, fn in parts:
            if name == "alerts" and int(cfg.get("alert_hours", 12) or 0) <= 0:
                continue
            tried += 1
            try:
                items += await fn(ctx, facts)
            except LocationError:  # a configuration error is loud, not a grey row
                raise
            except ValueError as e:
                errors.append(e)
                items.append(Item(f"{name}/error", PART_TITLES[name], Severity.UNKNOWN, "could not be read",
                                  labels={"kind": "error"}))
            except Exception as e:
                errors.append(e)
                items.append(Item(f"{name}/error", PART_TITLES[name], Severity.UNKNOWN, "could not be fetched",
                                  labels={"kind": "error"}))
        if len(errors) == tried:
            raise errors[0]
        return Snapshot(items=tuple(items), facts=facts)

    async def test(self, ctx: Context) -> str:
        snap = await self.poll(ctx)
        n = int(snap.facts.get("quakes", 0)) if "quakes" in snap.facts else None
        bad = sum(1 for i in snap.items if i.severity >= Severity.WARN)
        parts = ([f"{n} quakes in range"] if n is not None else []) + (["space weather read"] if "kp" in snap.facts else [])
        return "connected; " + ", ".join(parts) + f", {bad} need attention"


# ---- widgets ---------------------------------------------------------------------------------------------------

QUAKE_COLUMNS = (
    Column("MAG", 4, 10, "r"),
    Column("DIST", 6, 6, "r"),
    Column("AGE", 3, 7, "r"),
    Column("PLACE", 10, 3),
)


class QuakesWidget:
    """Magnitude, distance (rounded, never a position), age and place, newest first. Options: ``max`` (rows)."""

    size_hints = SizeHints((32, 4), (80, 20), None, "both")
    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "maximum": 100, "title": "Most rows"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if "quakes" not in view.facts and not any(i.labels.get("kind") == "quake" for i in view.items):
            notice(canvas, view, "no data")
            return
        quakes = sorted((i for i in view.items if i.labels.get("kind") == "quake"),
                        key=lambda i: -int(i.labels.get("at") or 0))
        if not quakes:
            notice(canvas, view, "no earthquakes in range")
            return
        rows = []
        for it in quakes[: self.max] if self.max else quakes:
            fg = SEV_FG.get(it.severity, C_GREY)
            d = it.labels.get("distance_km")
            rows.append((Cell(it.labels.get("mag", "?"), fg, it.severity >= Severity.WARN),
                         Cell(f"{d} km" if d else "-", C_WHITE),
                         Cell(fmt_age(view.now - int(it.labels.get("at") or 0)), C_GREY),
                         Cell(it.labels.get("place") or "-", C_WHITE)))
        draw_table(canvas, QUAKE_COLUMNS, rows)


class SpaceWidget:
    """The Kp index as a bar (0-9), the G/R/S scales now in force, and the recent SWPC alerts."""

    size_hints = SizeHints((32, 4), (60, 14), None, "both")
    options_schema = {"type": "object", "additionalProperties": False, "properties": {}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        by = {i.key: i for i in view.items}
        if not any(k in by for k in ("space/kp", "space/G", "space/R", "space/S")):
            notice(canvas, view, "no data")
            return
        y = 0
        kp = by.get("space/kp")
        if kp is not None and canvas.h > 0:
            v = float(kp.labels.get("kp") or 0)
            meter_row(canvas, y, "Kp", v / 9.0, f"{v:.1f}", SEV_FG.get(kp.severity, C_GREY), 3, 4)
            y += 1
        for letter, name in SCALES:
            it = by.get(f"space/{letter}")
            if it is None or y >= canvas.h:
                continue
            fg = SEV_FG.get(it.severity, C_GREY)
            canvas.text_ellipsis(0, y, f"{letter}{it.labels.get('level', '?')}", 3, fg, bold=it.severity >= Severity.WARN)
            canvas.text_ellipsis(3, y, name if it.labels.get("level") == "0" else f"{name}: {it.labels.get('text') or ''}",
                                 max(0, canvas.w - 3), C_WHITE if it.labels.get("level") != "0" else C_DIM)
            y += 1
        for it in sorted((i for i in view.items if i.labels.get("kind") == "alert"), key=lambda i: -int(i.labels["at"])):
            if y >= canvas.h:
                break
            fg = SEV_FG.get(it.severity, C_GREY)
            age = fmt_age(view.now - int(it.labels["at"]))
            canvas.text_ellipsis(0, y, f"{age:>3} {it.title}", canvas.w, fg if it.severity != Severity.OK else C_DIM)
            y += 1


HazardsPlugin.widgets = {"quakes": QuakesWidget, "space": SpaceWidget, "problems": ProblemsWidget}
