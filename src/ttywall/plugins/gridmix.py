"""gridmix plugin: how the electricity of a country or zone is made, by source (docs/plugins/gridmix.md, #808).

Read-only, ``GET`` only. Four providers behind one row model (``plugins/_gridmix.py``): Energy-Charts (Europe),
Carbon Intensity API (Great Britain), EIA (USA, free key) and Hydro-Québec (non-commercial licence). The day's history
comes with every answer, so nothing is kept in the plugin state.
"""

from __future__ import annotations

import bisect
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Mapping

from ttywall.plugin_api import (AuthError, Canvas, Context, Plugin, Series, SizeHints, Snapshot, SourceView,
                                TermProfile)
import ttywall.plugins._gridmix as G
from ttywall.plugins._grid_box import MixPicture
from ttywall.plugins._common import (C_BLUE, C_CYAN, C_DIM, C_GREEN, C_GREY, C_WHITE, C_YELLOW, PoliteFetch,
                                     draw_big, meter_row, notice, zone as zoneinfo)

PROVIDERS = ("energy_charts", "carbon_intensity", "eia", "hydroquebec")
# never ask more often than the provider's own step (seconds)
STEP = {"energy_charts": 900, "carbon_intensity": 1800, "eia": 3600, "hydroquebec": 3600}
FORECAST_EVERY = 3600
GREENEST_HOURS = 4
CREDITS = {"energy_charts": ("Energy-Charts.info", "CC BY 4.0"),
           "carbon_intensity": ("National Energy System Operator, Carbon Intensity API", "CC BY 4.0"),
           "eia": ("Source: U.S. Energy Information Administration", "public domain"),
           "hydroquebec": ("Hydro-Québec", "CC BY-NC 4.0")}
URLS = {"energy_charts": G.EC_URL, "carbon_intensity": G.CI_URL, "eia": G.EIA_URL, "hydroquebec": G.HQ_URL}
COUNTRIES = {
    "de": "Germany", "ch": "Switzerland", "eu": "European Union", "all": "Europe", "at": "Austria",
    "ba": "Bosnia-Herzegovina", "be": "Belgium", "bg": "Bulgaria", "cy": "Cyprus", "cz": "Czech Republic",
    "dk": "Denmark", "ee": "Estonia", "es": "Spain", "fi": "Finland", "fr": "France", "ge": "Georgia",
    "gr": "Greece", "hr": "Croatia", "hu": "Hungary", "ie": "Ireland", "it": "Italy", "lt": "Lithuania",
    "lu": "Luxembourg", "lv": "Latvia", "md": "Moldova", "me": "Montenegro", "mk": "North Macedonia",
    "nl": "Netherlands", "no": "Norway", "pl": "Poland", "pt": "Portugal", "ro": "Romania", "rs": "Serbia",
    "se": "Sweden", "si": "Slovenia", "sk": "Slovakia", "ua": "Ukraine", "uk": "United Kingdom", "xk": "Kosovo"}
ZONE_HELP = {"energy_charts": "a country code such as de, fr, es or eu",
             "carbon_intensity": "empty (all of Great Britain) or a region number 1 to 18",
             "eia": "a balancing authority such as CISO, ERCO, PJM or US48",
             "hydroquebec": "empty (there is only Québec)"}
SHARE_WORDS = {"load": "share of load", "generation": "share of generation", "supply": "share of supply"}
COLOURS = {"wind": C_CYAN, "solar": C_YELLOW, "hydro": C_BLUE, "biomass": C_GREEN, "geothermal": C_GREEN,
           "other_renewable": C_GREEN, "load": C_WHITE, "renewable": C_GREEN}


def zone_of(options: Mapping[str, Any]) -> str:
    """The zone as the provider writes it ("" when none is set)."""
    z = str(options.get("zone") or "").strip()
    provider = str(options.get("provider") or "energy_charts")
    if provider == "eia":
        return z.upper()
    z = z.lower()
    if provider == "energy_charts":
        return z or "de"
    return "" if z == "gb" else z


def zone_ok(provider: str, zone: str) -> bool:
    if provider == "energy_charts":
        return zone in COUNTRIES
    if provider == "carbon_intensity":
        return zone == "" or (zone.isdigit() and 1 <= int(zone) <= 18)
    if provider == "eia":
        return 2 <= len(zone) <= 6 and zone.isascii() and zone.isalnum()
    return zone in ("", "qc")


def gridmix_region(provider: str, zone: str, table: G.Table) -> str:
    return COUNTRIES.get(zone, zone.upper()) if provider == "energy_charts" else table.region


def renewable_pct(table: G.Table, t: float, renewable: tuple[str, ...]) -> tuple[float, str] | None:
    """``(percent, what it is a share of)`` of the period at ``t``, or None."""
    row = table.rows.get(t)
    if not row:
        return None
    ren = sum(max(0.0, v) for k, v in row.items() if k in renewable)
    if table.unit == "%":
        return ren, table.share_of
    load = table.load.get(t)
    if load and load > 0:
        return 100.0 * ren / load, "load"
    total = sum(max(0.0, v) for v in row.values())
    return (100.0 * ren / total, "generation") if total > 0 else None


def not_published(table: G.Table) -> list[str]:
    """The sources the provider publishes that the period shown does not have yet: they are unknown there, not zero.
    Such a source is in at least half of the periods sent and had no gaps (nine of ten periods) up to its last value:
    one that comes and goes, like solar left out at night, is not late."""
    past = [table.rows[t] for t in sorted(table.rows) if t <= table.at]
    late = []
    for k in G.KEYS:
        has = [i for i, row in enumerate(past) if k in row]
        if has and has[-1] < len(past) - 1 and 2 * len(has) >= len(past) and 10 * len(has) >= 9 * (has[-1] + 1):
            late.append(k)
    return late


def greenest(points: Mapping[float, float], now: float, lowest: bool = False) -> tuple[float, float, float] | None:
    """``(start, end, mean)`` of the best ``GREENEST_HOURS`` in a row within the next 24 hours; None without enough
    forecast."""
    every = sorted(points)
    if len(every) < 2:
        return None
    step = min(b - a for a, b in zip(every, every[1:]))
    times = [t for t in every if now - step < t < now + 86400]      # from the running period on
    n = int(GREENEST_HOURS * 3600 // step) if step > 0 else 0
    best: tuple[float, float, float] | None = None
    for i in range(len(times) - n + 1):
        run = times[i:i + n]
        if not n or run[-1] - run[0] > (n - 1) * step + 1:
            continue
        mean = sum(points[t] for t in run) / n
        if best is None or (mean < best[2] if lowest else mean > best[2]):
            best = (run[0], run[-1] + step, mean)
    return best


def build(table: G.Table, *, provider: str, zone: str, renewable: tuple[str, ...], tz: str, now: float) -> Snapshot:
    """The facts and series of a table."""
    at = table.at
    row = table.rows[at]
    total = sum(max(0.0, v) for v in row.values())

    def order(key: str) -> tuple[int, float, int]:
        rank = 0 if key in ("wind", "solar") else 1 if key in renewable else 2
        return rank, -row[key] if rank else 0.0, G.KEYS.index(key)

    names = {**G.NAMES, **G.PROVIDER_NAMES.get(provider, {})}
    mix = []
    for key in sorted(row, key=order):
        v = max(0.0, row[key])
        pct = v if table.unit == "%" else 100.0 * v / total if total > 0 else 0.0
        mix.append({"key": key, "name": names[key], "mw": None if table.unit == "%" else round(v, 1),
                    "pct": round(pct, 1), "renewable": key in renewable})
    credit, licence = CREDITS[provider]
    facts: dict[str, Any] = {
        "provider": provider, "zone": zone, "region": gridmix_region(provider, zone, table), "unit": table.unit,
        "tz": tz, "at": int(at), "mix": mix, "credit": credit, "licence": licence, "credit_required": True}
    for m in mix:
        if m["key"] in ("wind", "solar"):
            facts[f"{m['key']}_pct"] = m["pct"]
            if m["mw"] is not None:
                facts[f"{m['key']}_mw"] = m["mw"]
    if at in table.load:
        facts["load_mw"] = round(table.load[at], 1)
    missing = not_published(table)
    if missing:
        facts["missing"] = [{"key": k, "name": names[k], "renewable": k in renewable} for k in missing]
    share = renewable_pct(table, at, renewable)
    if share:
        facts["renewable_pct"], facts["share_of"] = round(share[0], 1), share[1]
        left_out = [names[k] for k in missing if share[1] != "load" or k in renewable]
        if left_out:
            facts["share_without"] = [n.lower() for n in left_out]
        earlier = renewable_pct(table, at - 3600, renewable)
        # a source not published yet changes what the share is of: then only a share against the load compares
        if earlier and earlier[1] == share[1] and (
                share[1] == "load" or set(table.rows[at - 3600]) == set(row)):
            facts["renewable_change_1h"] = round(share[0] - earlier[0], 1)
    carbon = table.carbon.get(at)
    if carbon is not None:
        facts["carbon_g_kwh"] = round(carbon)

    ahead = table.forecast.get("renewable") or {}
    best, measure = greenest(ahead, now), "renewable_pct"
    if table.forecast.get("carbon"):
        best, measure = greenest(table.forecast["carbon"], now, lowest=True), "carbon_g_kwh"
    if best:
        where = zoneinfo(tz) if tz else None
        start, end = (datetime.fromtimestamp(t, where) for t in best[:2])
        facts.update(greenest_from=f"{start:%H:%M}", greenest_to=f"{end:%H:%M}", greenest_start=int(best[0]),
                     greenest_value=round(best[2], 1), greenest_measure=measure)

    past = sorted(t for t in table.rows if t <= at)
    series = [Series(f"day.{k}", table.unit, tuple((t, table.rows[t][k]) for t in past if k in table.rows[t]))
              for k in G.KEYS if any(k in table.rows[t] for t in past)]
    series.append(Series("day.renewable", "%", tuple(
        (t, round(s[0], 1)) for t in past if (s := renewable_pct(table, t, renewable)))))
    if table.load:
        series.append(Series("day.load", "MW", tuple((t, v) for t, v in table.load.items() if t <= at)))
    if table.carbon:
        series.append(Series("day.carbon", "g/kWh", tuple((t, v) for t, v in table.carbon.items() if t <= at)))
    units = {"renewable": "%", "carbon": "g/kWh", "load": "MW"}
    for name, points in sorted(table.forecast.items()):
        later = tuple((t, v) for t, v in points.items() if t > at)
        if later:
            series.append(Series(f"forecast.{name}", units.get(name, table.unit), later))
    return Snapshot(facts=facts, series=tuple(s for s in series if s.points))


# ---- widgets -------------------------------------------------------------------------------------------------------


def fmt_power(mw: float) -> str:
    if mw >= 10_000:
        return f"{mw / 1000:.1f} GW"
    if mw >= 1000:
        return f"{mw / 1000:.2f} GW"
    return f"{mw:.0f} MW"


def fmt_value(v: float, unit: str) -> str:
    return fmt_power(v) if unit == "MW" else f"{v:.0f}%"


class _Widget:
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {}}
    size_hints = SizeHints((40, 8), (60, 16), None, "both")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if not view.facts.get("mix"):
            notice(canvas, view, "waiting for data" if view.status.state.value == "fresh" else "no data")
            return
        self.draw(view, canvas)

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        raise NotImplementedError


def _head(view: SourceView, canvas: Canvas) -> None:
    f = view.facts
    where = zoneinfo(f.get("tz") or view.tz)
    when = f"{datetime.fromtimestamp(f['at'], where):%H:%M}"
    if view.now - f["at"] > 86400:
        when = f"{datetime.fromtimestamp(f['at'], where):%d %b %H:%M}"
    canvas.text_ellipsis(0, 0, str(f.get("region") or ""), canvas.w - len(when) - 1, C_WHITE, bold=True)
    canvas.text_ellipsis(max(0, canvas.w - len(when)), 0, when, len(when), C_DIM)


def _share_words(f: Mapping[str, Any]) -> str:
    return SHARE_WORDS.get(str(f.get("share_of")), "")


class NowWidget(_Widget):
    """One line per source (power, share, bar), wind and solar first; then load and the renewable share."""

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        _head(view, canvas)
        foot = []
        if f.get("renewable_pct") is not None:
            out = f.get("share_without")
            of = "without " + " and ".join(out[:2]) if out else _share_words(f).replace('share ', '')
            foot.append(f"Renewable {f['renewable_pct']:.0f}% {of}")
        if f.get("load_mw") is not None:
            foot.append(f"Load {fmt_power(f['load_mw'])}")
        if f.get("carbon_g_kwh") is not None:
            foot.append(f"{f['carbon_g_kwh']} g CO2/kWh")
        rows = list(f["mix"])
        late = list(f.get("missing") or ())
        room = canvas.h - 1 - (1 if foot else 0) - len(late)
        shown = rows if len(rows) <= room else rows[:max(0, room - 1)]
        texts = [f"{m['pct']:.0f}%" if m["mw"] is None else f"{fmt_power(m['mw'])} {m['pct']:3.0f}%" for m in shown]
        name_w = max((len(m["name"]) for m in shown), default=0)
        val_w = max((len(t) for t in texts), default=0)
        y = 1
        for m, text in zip(shown, texts):
            meter_row(canvas, y, m["name"], m["pct"] / 100.0, text, COLOURS.get(m["key"], C_GREY),
                      min(name_w, 16), val_w)
            y += 1
        if len(rows) > len(shown) and y < canvas.h:
            canvas.text_ellipsis(0, y, f"+{len(rows) - len(shown)} more", canvas.w, C_DIM)
            y += 1
        left = max(min(name_w, 16), max((len(m["name"]) for m in late), default=0)) + 1
        for m in late:
            if y < canvas.h - (1 if foot else 0):
                canvas.text_ellipsis(0, y, m["name"], left - 1, COLOURS.get(m["key"], C_GREY))
                canvas.text_ellipsis(left, y, "---  not published yet", canvas.w - left, C_GREY)
                y += 1
        if foot:
            line = "  ".join(foot)
            while len(line) > canvas.w and len(foot) > 1:
                foot.pop()
                line = "  ".join(foot)
            canvas.text_ellipsis(0, canvas.h - 1, line, canvas.w, C_WHITE, bold=True)


class ShareWidget(_Widget):
    """The renewable share as one big number, with what it changed in the last hour."""

    size_hints = SizeHints((40, 8), (48, 12), None, "both")

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        _head(view, canvas)
        if f.get("renewable_pct") is None:
            canvas.text_ellipsis(0, 2, "no renewable share", canvas.w, C_GREY)
            return
        digits = f"{f['renewable_pct']:.0f}"
        lines: list[tuple[str, int]] = [(f"renewable, {_share_words(f)}", C_GREY)]
        if f.get("share_without"):
            lines.append((G.without_words(f["share_without"]), C_WHITE))
        change = f.get("renewable_change_1h")
        if change is not None:
            up, down, level = ("↑", "↓", "→") if canvas.glyphs.arrows else ("^", "v", "=")
            mark = up if change >= 0.5 else down if change <= -0.5 else level
            lines.append((f"{mark} {change:+.0f} points in 1 h", C_WHITE))
        if f.get("greenest_from"):
            where = zoneinfo(f.get("tz") or view.tz)
            first, today = (datetime.fromtimestamp(t, where).date() for t in (f["greenest_start"], view.now))
            day = "tomorrow " if first > today else ""
            lines.append((f"greenest {day}{f['greenest_from']}-{f['greenest_to']}", C_GREEN))
        room = canvas.h - 1 - len(lines)
        drawn = draw_big(canvas, 0, 1, digits, C_GREEN, canvas.w - 3, room, max_scale=8) if room >= 3 else None
        if drawn:
            canvas.text(drawn[0] + 1, drawn[1], "%", C_GREEN, bold=True)
            y = 1 + drawn[1]
        else:
            canvas.text_ellipsis(0, 1, f"{digits} %", canvas.w, C_GREEN, bold=True)
            y = 2
        for text, fg in lines:
            if y >= canvas.h:
                break
            canvas.text_ellipsis(0, y, text, canvas.w, fg)
            y += 1


class MixWidget(MixPicture, ShareWidget):
    """``share`` as text; on graphics displays the picture of the full-screen page's two main cards (#809): the share
    now and the stacked day with the forecast. Options: ``hour_format``, ``pixels``."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "hour_format": {"enum": ["24h", "12h"], "default": "24h", "title": "Clock"},
        "pixels": {"enum": ["auto", "off"], "default": "auto", "title": "Picture on graphics displays"}}}
    pixel_min = (48, 14)

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        super().__init__(options)
        self.init_pixels(options or {})


class DayWidget(_Widget):
    """Wind, solar and load (or the renewable share) from midnight to midnight; what is forecast is dim. A provider
    without a forecast: the last 24 hours up to its newest value, so that the chart is full."""

    def draw(self, view: SourceView, canvas: Canvas) -> None:
        f = view.facts
        _head(view, canvas)
        series = view.series
        names = ["wind", "solar"]
        names += ["load"] if "day.load" in series else ["renewable"] if f.get("unit") == "%" else ["hydro"]
        names = [n for n in names if f"day.{n}" in series or f"forecast.{n}" in series]
        if not names:
            canvas.text_ellipsis(0, 2, "no history yet", canvas.w, C_GREY)
            return
        where = zoneinfo(f.get("tz") or view.tz)
        local = datetime.fromtimestamp(view.now, where)
        first = local.replace(hour=0, minute=0, second=0, microsecond=0)
        start, end = first.timestamp(), (first + timedelta(days=1)).timestamp()
        recent = f.get("provider") in G.NO_FORECAST
        if recent:                                   # the 24 hours that end with the newest (hourly) period
            end = f["at"] + 3600
            start = end - 86400
        left = 15
        width = canvas.w - left
        axis = canvas.h - 1 - len(names) >= 2
        rows = max(1, (canvas.h - 1 - (1 if axis else 0)) // len(names))
        unit = str(f.get("unit") or "MW")
        lines = []
        for n in names:
            past = series.get(f"day.{n}")
            ahead = series.get(f"forecast.{n}")
            pts = [(t, v, True) for t, v in (past.points if past else ())]
            last = pts[-1][0] if pts else 0.0
            pts += [(t, v, False) for t, v in (ahead.points if ahead else ()) if t > last]
            lines.append((n, past.unit if past else ahead.unit, past.points[-1][1] if past else None, pts))
        top = {}
        for _, u, _, pts in lines:     # one scale per unit: the heights compare
            top[u] = max([top.get(u, 0.0), *(v for t, v, _ in pts if start <= t < end)])
        levels = canvas.glyphs.spark
        y = 1
        for n, u, now_value, pts in lines:
            if y >= canvas.h:
                break
            name = G.NAMES.get(n, n.capitalize())
            canvas.text_ellipsis(0, y, name, left - 1, COLOURS.get(n, C_GREY), bold=True)
            if now_value is not None:
                text = fmt_value(now_value, u if n in ("load", "renewable") else unit)
                if rows > 1 and y + 1 < canvas.h:
                    canvas.text_ellipsis(0, y + 1, text, left - 1, C_WHITE)
                else:
                    canvas.text_ellipsis(left - 1 - len(text), y, text, len(text), C_WHITE)
            times = [t for t, _, _ in pts]
            gap = max(3600.0, (end - start) / max(1, width))
            for x in range(width):
                t = start + (x + 0.5) * (end - start) / width
                i = bisect.bisect_right(times, t) - 1
                if i < 0 or t - times[i] > gap or not top[u]:
                    continue
                _, v, measured = pts[i]
                eighths = min(1.0, max(0.0, v / top[u])) * rows * len(levels)
                for r in range(rows):
                    fill = eighths - r * len(levels)
                    if y + rows - 1 - r >= canvas.h or (r and fill <= 0):
                        continue
                    glyph = levels[max(0, min(len(levels) - 1, int(fill + 0.5) - 1))]
                    canvas.text(left + x, y + rows - 1 - r, glyph, COLOURS.get(n, C_GREY) if measured else C_DIM)
            y += rows
        if axis and y < canvas.h and recent:
            canvas.text_ellipsis(0, y, "last 24 h", left - 1, C_DIM)
            for n in range(24):
                d = datetime.fromtimestamp(start + n * 3600, where)
                if d.hour % 6 == 0:
                    canvas.text_ellipsis(left + width * n // 24, y, f"{d.hour:02d}", 2, C_DIM)
        elif axis and y < canvas.h:
            for hour in (0, 6, 12, 18):
                canvas.text_ellipsis(left + width * hour // 24, y, f"{hour:02d}", 2, C_DIM)
            at_now = int((view.now - start) / (end - start) * width)
            if 0 <= at_now < width:
                canvas.text(left + at_now, y, "^", C_WHITE)


# ---- the plugin ----------------------------------------------------------------------------------------------------


class GridMixPlugin(Plugin):
    api = 1
    name = "gridmix"
    title = "Grid mix"
    category = "energy"
    summary = "How a country's electricity is made right now: wind, solar and the rest, by source."
    keywords = ("electricity", "renewable", "solar", "wind", "carbon", "eia", "energy-charts", "hydro-quebec", "co2")
    default_interval = 900.0
    page_scenes = ("gridmix",)
    secrets = {"api_key": "Only for provider eia: the free key from eia.gov/opendata (registration by e-mail)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "provider": {"type": "string", "enum": list(PROVIDERS), "default": "energy_charts", "title": "Provider",
                         "description": "energy_charts: European countries. carbon_intensity: Great Britain. eia: "
                                        "USA (needs a free API key). hydroquebec: Québec, for NON-COMMERCIAL use only "
                                        "(its data is CC BY-NC 4.0)", "x-ttywall": {"order": 1}},
            "zone": {"type": "string", "maxLength": 12, "title": "Zone",
                     "description": "Europe: a country code (de, fr, uk, eu; empty: de). Great Britain: empty, or a "
                                    "region number 1-18. USA: a balancing authority (CISO, ERCO, PJM, US48). "
                                    "Québec: empty", "x-ttywall": {"order": 2}},
            "renewable": {"type": "array", "uniqueItems": True, "minItems": 1,
                          "items": {"type": "string", "enum": list(G.KEYS)}, "default": list(G.RENEWABLE),
                          "title": "Counts as renewable", "x-ttywall": {"order": 3}},
            "stale_after": {"type": "integer", "minimum": 0, "maximum": 2880, "default": 0,
                            "title": "Too old after",
                            "description": "The source fails (a problem on the wall) when the provider's newest value "
                                           "is older than this; 0: never", "x-ttywall": {"order": 4, "unit": "minutes"}},
            "timezone": {"type": "string", "format": "timezone", "title": "Time zone",
                         "description": "For times and for where the day starts. Empty: the region's own where the "
                                        "provider says it, else the server's", "x-ttywall": {"order": 5}},
            "url": {"type": "string", "format": "uri", "title": "Service URL",
                    "description": "Only for a mirror of your own or a test server",
                    "x-ttywall": {"order": 6, "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._polite = PoliteFetch(per_hour=40, max_bytes=8_000_000)
        self._table: G.Table | None = None
        self._fetched = 0.0
        self._forecast: dict[str, dict[float, float]] = {}
        self._forecast_at = 0.0

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        provider = str(options.get("provider") or "energy_charts")
        if provider in ZONE_HELP and not zone_ok(provider, zone_of(options)):
            return ["zone"], f"the zone of {provider} is {ZONE_HELP[provider]}"
        return None

    async def _fetch(self, ctx: Context) -> G.Table:
        c = ctx.config
        provider = str(c.get("provider") or "energy_charts")
        zone, now = zone_of(c), self._now()
        base = str(c.get("url") or URLS[provider]).rstrip("/")
        if provider == "energy_charts":
            table = await G.energy_charts(ctx, self._polite, base, zone, now)
        elif provider == "carbon_intensity":
            table = await G.carbon_intensity(ctx, self._polite, base, zone, now, self._renewable(c))
        elif provider == "eia":
            table = await G.eia(ctx, self._polite, base, zone, now)
        else:
            table = await G.hydroquebec(ctx, self._polite, base, now)
        if not table.at:
            raise ValueError(f"the provider has no generation for this zone right now ({provider})")
        if provider == "energy_charts":      # the forecast changes slowly and its limits are tight
            if now - self._forecast_at >= FORECAST_EVERY - 60:
                got = await G.energy_charts_forecast(ctx, self._polite, base, zone, now)
                self._forecast_at = now
                self._forecast = {**self._forecast, **got}
            table.forecast = self._forecast
        return table

    @staticmethod
    def _renewable(c: Mapping[str, Any]) -> tuple[str, ...]:
        return tuple(c.get("renewable") or G.RENEWABLE)

    def _snapshot(self, ctx: Context, table: G.Table) -> Snapshot:
        c, now = ctx.config, self._now()
        limit = int(c.get("stale_after") or 0)
        if limit and now - table.at > limit * 60:
            raise ValueError(f"the provider's newest value is {int((now - table.at) // 60)} minutes old "
                             f"(stale_after: {limit})")
        return build(table, provider=str(c.get("provider") or "energy_charts"), zone=zone_of(c),
                     renewable=self._renewable(c), tz=str(c.get("timezone") or table.tz), now=now)

    async def poll(self, ctx: Context) -> Snapshot:
        now = self._now()
        step = STEP[str(ctx.config.get("provider") or "energy_charts")]
        if self._table is None or now - self._fetched >= step - 60:
            self._table = await self._fetch(ctx)
            self._fetched = now
        return self._snapshot(ctx, self._table)

    async def test(self, ctx: Context) -> str:
        snap = self._snapshot(ctx, await self._fetch(ctx))
        f = snap.facts
        share = f", renewable {f['renewable_pct']:.0f}% {_share_words(f)}" if "renewable_pct" in f else ""
        if f.get("share_without"):
            share += f" {G.without_words(f['share_without'])}"
        return f"connected; {f['region']}: {len(f['mix'])} sources{share}"


GridMixPlugin.widgets = {"now": NowWidget, "share": ShareWidget, "day": DayWidget, "mix": MixWidget}
