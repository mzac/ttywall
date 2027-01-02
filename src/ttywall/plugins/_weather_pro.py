"""Professional weather panels (#568, docs/weather-pro.md): ``meteogram``, ``station_plot``, ``metar_line``,
``obs_table``, ``wind_limits`` and ``wind_components``. Every one is a pixel box on graphics displays
(``render/gfx/weatherpro.py``) and has a full text version that is the same view, not a fallback.

They read the weather data contract (``_weather.py``: ``wx.get``) plus the wind statistics and hourly rows a source
that provides ``weather`` may add (``wind_2min``, ``wind_10min_max``, ``obs_history``, ... as ``weatherflow`` does).
A source that keeps all of them registers ``PRO_WIDGETS``; any other weather source registers
``widgets_for(weather_fields)`` (the panels its contract fields can feed). The rules of docs/design/weather-graphics.md 10.4 hold in
all of them: the unit and the statistic next to every number, the observation time and age, ``---`` instead of a stale
value, colour only for a threshold state (grey = unknown), derived values marked, fixed scales.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from ttywall.plugin_api import Canvas, SizeHints, SourceView, TermProfile
import ttywall.plugins._weather as wx
from ttywall.render import boxunits
from ttywall.plugins._common import C_CYAN, C_DIM, C_GREY, C_RED, C_WHITE, C_YELLOW, fmt_age, spark, zone

KN_PER_UNIT = {"km/h": 1 / 1.852, "m/s": 1.9438445, "mph": 0.8689762, "kn": 1.0, "kt": 1.0}
LEVEL_FG = {0: C_WHITE, 1: C_YELLOW, 2: C_RED, -1: C_GREY}
TEND_ASCII = {0: "/\\", 1: "/-", 2: "/", 3: "\\/", 4: "--", 5: "\\/", 6: "\\_", 7: "\\", 8: "-\\"}
PIXELS = ("auto", "off")
_PIXELS_OPTION = {"enum": list(PIXELS), "default": "auto", "title": "Pixels",
                  "description": "auto: drawn in pixels on graphics displays; off: always text"}

Parts = Sequence[tuple[str, int, bool]]


# ---- data ----------------------------------------------------------------------------------------------------------


def is_live(view: SourceView) -> bool:
    """Fresh data from a station that is online; anything else is blanked to ``---`` (rule 2)."""
    f = view.facts
    return bool(f) and view.status.state.value == "fresh" and f.get("online") is not False


def num(f: Mapping[str, Any], name: str) -> float | None:
    v = wx.get(f, name)
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def fnum(v: float | None, d: int = 1) -> str:
    if v is None:
        return "---"
    s = f"{v:.{d}f}"
    return "0" + s[2:] if s.startswith("-0") and float(s) == 0 else s


def kn_factor(f: Mapping[str, Any]) -> float | None:
    return KN_PER_UNIT.get(str(f.get("wind_unit", "")))


def _hm(ts: float | None, tz: Any) -> str:
    return "--:--" if ts is None else datetime.fromtimestamp(ts, tz).strftime("%H:%M")


def age_text(view: SourceView, tzname: str) -> str:
    """``obs 14:52:10, 10 s`` (the age in steps of ten seconds, so a picture is not redrawn every second)."""
    f = view.facts
    ts = wx.get(f, "observed_ts")
    when = datetime.fromtimestamp(ts, zone(tzname)).strftime("%H:%M:%S") if isinstance(ts, (int, float)) else "--:--:--"
    age = view.age
    if isinstance(ts, (int, float)):
        age = max(0.0, view.now - ts)
    if age is None:
        return f"obs {when}"
    a = int(age)
    return f"obs {when}, {f'{a // 10 * 10} s' if a < 60 else fmt_age(a)}"


def _hpa(f: Mapping[str, Any], v: float | None) -> float | None:
    if v is None:
        return None
    return v * {"inHg": 33.8639, "mmHg": 1.33322}.get(str(f.get("pressure_unit")), 1.0)


def _celsius(f: Mapping[str, Any], v: float | None) -> float | None:
    if v is None:
        return None
    return (v - 32) * 5 / 9 if "F" in str(f.get("temp_unit", "C")) else v


def kn_speed(f: Mapping[str, Any], v: float) -> float:
    """``v`` in knots (an unknown unit is taken as it is: only used for the calm test)."""
    return v * (kn_factor(f) or 1.0)


def limit_level(v: float | None, warn: Any, alarm: Any) -> int:
    if v is None:
        return -1
    return 2 if alarm and v >= alarm else 1 if warn and v >= warn else 0


def mean_wind(f: Mapping[str, Any]) -> tuple[float | None, float | None, str, str]:
    """The main wind number (rule 10.4: the 2-min mean when the source has it, else the contract ``wind`` over the
    source's own ``wind_period``): (speed, from-direction or None when calm/unknown, words, short label)."""
    if f.get("wind_2min") is not None:
        return num(f, "wind_2min"), num(f, "wind_2min_dir"), "2-min mean", "2m"
    p = wx.get(f, "wind_period")
    p = float(p) if isinstance(p, (int, float)) and not isinstance(p, bool) and p > 0 else None
    words = "mean" if p is None else f"{p / 60:g}-min mean" if p >= 60 else f"{p:g}-s mean"
    short = "mean" if p is None else f"{p / 60:g}m" if p >= 60 else f"{p:g}s"
    return num(f, "wind"), num(f, "wind_dir"), words, short


def gust_wind(f: Mapping[str, Any]) -> tuple[float | None, str, str]:
    """The gust next to the mean: the 10-minute maximum when the source has it, else the contract ``wind_gust``."""
    if f.get("wind_10min_max") is not None:
        return num(f, "wind_10min_max"), "10-min max gust", "G10m"
    return num(f, "wind_gust"), "gust", "G"


def tendency_info(f: Mapping[str, Any]) -> tuple[int | None, float | None]:
    """(WMO code 0-8, 3-hour change in hPa); derived values, from the source."""
    code = wx.get(f, "pressure_tendency")
    code = int(code) if isinstance(code, (int, float)) and 0 <= code <= 8 else None
    ch = num(f, "pressure_trend")
    return code, _hpa(f, ch)


def meteo_data(view: SourceView, tzname: str) -> dict[str, Any]:
    f = view.facts
    tz = zone(tzname)
    live = is_live(view)
    hours = int(f.get("history_hours") or 6)
    now = view.now
    d: dict[str, Any] = {"live": live, "now": now, "hours": hours, "tz": tzname,
                         "tu": str(f.get("temp_unit", "")), "pu": str(f.get("pressure_unit", "")),
                         "wu": str(f.get("wind_unit", "")), "ru": str(f.get("rain_unit", "")),
                         "obs_text": age_text(view, tzname), "kn_per_unit": kn_factor(f),
                         "warn": f.get("wind_limit_warn"), "alarm": f.get("wind_limit_alarm")}
    if not live:
        d["stale_text"] = "--- " + ("station offline" if f.get("online") is False else
                                    f"no data, last {fmt_age(view.age)} ago" if view.age is not None else "no data yet")
        return d
    rows = []
    for r in f.get("obs_history") or []:
        if r.get("ts", 0) >= now - hours * 3600 - 3600:
            rows.append({"ts": r["ts"], "dew": r.get("dew_point"), "wind": r.get("wind"), "gust": r.get("wind_gust"),
                         "dir": r.get("wind_dir"), "rain": r.get("rain")})
    code, ch = tendency_info(f)[0], num(f, "pressure_trend")      # the change in the unit the panel names
    pd = _digits(d["pu"])
    gust_rows = [r for r in rows if r["gust"] is not None]
    gmax = max(gust_rows, key=lambda r: r["gust"]) if gust_rows else None
    wind, _, _, w_short = mean_wind(f)
    g10, _, g_short = gust_wind(f)
    td = num(f, "dew_point")
    d.update(temp=f.get("temp_history") or [], press=f.get("pressure_history") or [], wind=f.get("wind_history") or [],
             rows=rows, t_now=fnum(num(f, "temperature")), td_now="" if td is None else fnum(td),
             hi=fnum(num(f, "temp_high")), hi_t=str(f.get("temp_high_time") or "--:--"),
             lo=fnum(num(f, "temp_low")), lo_t=str(f.get("temp_low_time") or "--:--"),
             p_now=fnum(num(f, "pressure"), pd), code=code, word=str(f.get("trend_word") or ""),
             code_text=("" if code is None else f"a={code} ") + ("" if ch is None else f"{ch:+.{pd}f}/3h") + " derived",
             w_now=fnum(wind, 0), g_now="" if g10 is None else f"G{fnum(g10, 0)}", w_lab=f"{w_short}/{g_short[1:] or 'gust'}",
             g_level=limit_level(g10, d["warn"], d["alarm"]) if g10 is not None else 0,
             gmax=fnum(gmax["gust"], 0) if gmax else "---", gmax_t=_hm(gmax["ts"] + 1800, tz) if gmax else "--:--",
             rain_total=fnum(sum(r["rain"] or 0 for r in rows if r["rain"] is not None), _digits(d["ru"])))
    return d


def _wind_state(kn: float | None, direction: float | None) -> str:
    """``barb``, ``calm`` (under 2.5 kt, a barb rounds to nothing) or ``missing`` (no speed, or no direction)."""
    if kn is None:
        return "missing"
    if kn < 2.5:
        return "calm"
    return "barb" if direction is not None else "missing"


def plot_data(view: SourceView, tzname: str) -> dict[str, Any]:
    f = view.facts
    live = is_live(view)
    d: dict[str, Any] = {"live": live}
    if not live:
        d["stale_text"] = "---"
        return d
    kf = kn_factor(f)
    spd, direction, words, _ = mean_wind(f)
    code, ch = tendency_info(f)
    hpa = _hpa(f, num(f, "pressure"))
    ww = None
    if (wx.get(f, "lightning_count") or 0) > 0 and (f.get("lightning_age") is not None and f["lightning_age"] <= 15):
        ww = "ts"
    elif "hail" in str(f.get("precip_type", "")):
        ww = "hail"
    elif f.get("raining"):
        ww = "rain"
    t, td = num(f, "temperature"), num(f, "dew_point")
    d.update(t="---" if t is None else f"{t:.0f}", td="---" if td is None else f"{td:.0f}",
             slp="---" if hpa is None else f"{round(hpa * 10) % 1000:03d}",
             chg="---" if ch is None else f"{'+' if ch >= 0 else '-'}{round(abs(ch) * 10):02d}", code=code,
             wind_kn=None if spd is None or kf is None else spd * kf, dir=direction, ww=ww,
             wind_state=_wind_state(None if spd is None or kf is None else spd * kf, direction),
             key=[f"T, Td {f.get('temp_unit', '')} | SLP tens, units, tenths of hPa",
                  f"barb kt ({words}) | a = {'-' if code is None else code} | ww derived"])
    return d


def metar_text(view: SourceView, tzname: str, *, mps: bool = False, inhg: bool = False) -> str:
    """A METAR-style summary, clearly not a METAR: it starts with ``OBS``, the ident is made up from the place."""
    f = view.facts
    if not is_live(view):
        return "OBS ---"
    kf = kn_factor(f)
    ident = "".join(ch for ch in str(f.get("place", "")).upper() if ch.isalpha())[:4] or "STN"
    ts = wx.get(f, "observed_ts")
    when = datetime.fromtimestamp(ts, timezone.utc).strftime("%d%H%MZ") if isinstance(ts, (int, float)) else "------Z"
    mean, direction, _, _ = mean_wind(f)
    if mps and kf is not None:
        kf /= 1.9438445                                              # the group in metres a second (MPS)
    unit = "MPS" if mps else "KT"
    spd = None if mean is None or kf is None else mean * kf          # an unknown wind unit is not guessed
    parts = ["OBS", ident, when]
    if spd is None:
        parts.append("/////" + unit)
    else:
        gust = gust_wind(f)[0]
        g = "" if gust is None or gust * kf - spd < (5 if mps else 10) else f"G{round(gust * kf):02d}"
        if round(spd) < 1:
            parts.append("00000" + unit)                             # calm
        elif direction is None or (f.get("wind_variable_text") == "VRB" and spd <= 3):
            parts.append(f"VRB{round(spd):02d}{g}{unit}")
        else:
            parts.append(f"{round(direction) % 360 or 360:03d}{round(spd):02d}{g}{unit}")
            if f.get("wind_variable") and f.get("wind_variable_text") not in ("", "VRB", None):
                parts.append(str(f["wind_variable_text"]))
    t, td = _celsius(f, num(f, "temperature")), _celsius(f, num(f, "dew_point"))

    def tt(v: float | None) -> str:
        return "//" if v is None else ("M" if round(v) < 0 else "") + f"{abs(round(v)):02d}"

    parts.append(f"{tt(t)}/{tt(td)}")
    hpa = _hpa(f, num(f, "pressure"))
    if inhg:                                                         # altimeter group in hundredths of inHg
        parts.append("A////" if hpa is None else f"A{round(hpa / 33.8639 * 100):04d}")
    else:
        parts.append("Q////" if hpa is None else f"Q{round(hpa):04d}")
    code, ch = tendency_info(f)
    if code is not None and ch is not None:
        parts += ["RMK", f"5{code}{round(abs(ch) * 10):03d}"]
    return " ".join(parts)


def _digits(unit: Any) -> int:
    """Decimals of a pressure or a rain amount: a tenth of an inch is too coarse."""
    return 2 if str(unit) in ("inHg", "in") else 1


OBS_COLS = (("TIME", 6, "l"), ("WIND", 10, "l"), ("T", 5, "r"), ("Td", 5, "r"), ("RH", 3, "r"), ("QNH", 6, "r"),
            ("3h", 5, "r"), ("RAIN", 5, "r"))


def obs_rows(view: SourceView, n: int) -> tuple[list[str], list[list[tuple[str, int]]]]:
    """Header and rows of the hourly observation table (newest first); (text, level) per cell. The hour in progress is
    blanked to ``---`` when the data is stale."""
    f = view.facts
    live = is_live(view)
    warn, alarm = f.get("wind_limit_warn"), f.get("wind_limit_alarm")
    src = list(f.get("obs_history") or [])
    pd, rd = _digits(f.get("pressure_unit")), _digits(f.get("rain_unit"))
    header = ["TIME", "WIND", "T", "Td", "RH", "QNH", "3h", "RAIN"]
    out: list[list[tuple[str, int]]] = []
    for i, r in enumerate(src[:n]):
        if i == 0 and not live:
            out.append([(r.get("time", "--:--"), 0)] + [("---", -1)] * 7)
            continue
        wd = r.get("wind_dir")
        wnd = "---" if r.get("wind") is None else (
            f"{round(wd) % 360 or 360:03d}/{r['wind']:.0f}" if wd is not None else f"VRB/{r['wind']:.0f}")
        if r.get("wind_gust") is not None:
            wnd += f"G{r['wind_gust']:.0f}"
        glvl = limit_level(r.get("wind_gust"), warn, alarm) if (warn or alarm) else 0
        p, p3 = r.get("pressure"), src[i + 3].get("pressure") if i + 3 < len(src) else None
        chg = "---" if p is None or p3 is None else f"{p - p3:+.{pd}f}"
        out.append([(r.get("time", "--:--") + ("*" if r.get("partial") else ""), 0), (wnd, max(glvl, 0)),
                    (fnum(r.get("temp")), 0), (fnum(r.get("dew_point")), 0), (fnum(r.get("humidity"), 0), 0),
                    (fnum(p, pd), 0), (chg, 0), (fnum(r.get("rain"), rd), 0)])
    return header, out


def obs_units(view: SourceView) -> str:
    f = view.facts
    return (f"wind {f.get('wind_unit', '')}  T {f.get('temp_unit', '')}  QNH {f.get('pressure_unit', '')}  "
            f"rain {f.get('rain_unit', '')}  (G = hourly gust)")


def limits_data(view: SourceView) -> dict[str, Any]:
    f = view.facts
    live = is_live(view)
    warn, alarm = f.get("wind_limit_warn"), f.get("wind_limit_alarm")
    d: dict[str, Any] = {"live": live, "configured": "wind_limit_level" in f}
    if not d["configured"]:
        d["state"] = "no wind_limit set on this source"
        return d
    wu = str(f.get("wind_unit", ""))
    top = max(x for x in (alarm, warn, f.get("wind_limit_value") or 0) if x is not None)
    from ttywall.render.gfx.weatherpro import nice_top
    lvl = int(f["wind_limit_level"]) if live else -1
    v = f.get("wind_limit_value") if live else None
    since = f.get("wind_limit_since")
    word = "---" if not live else ("OK", "WARN", "ALARM")[lvl]
    d.update(title=f"WIND LIMITS ({f.get('wind_limit_label', '')})", scale=nice_top(top * 1.25, (1, 2, 2.5, 5)),
             warn=warn, alarm=alarm, value=v, level=lvl, wu=wu,
             limits="  ".join(x for x in (f"warn {warn:g}" if warn is not None else "", f"alarm {alarm:g}" if alarm is not None else "") if x) + f" {wu}",
             state=(f"{word} {fnum(v, 0)} {wu}" if live else "---") + (f"  since {since}" if live and since else ""))
    return d


def components(view: SourceView, o: Mapping[str, Any]) -> dict[str, Any]:
    f = view.facts
    live = is_live(view)
    axis = float(o["axis"])
    speed, direction, words, m_short = mean_wind(f)
    gust, _, g_short = gust_wind(f)
    d: dict[str, Any] = {"live": live, "title": f"{o.get('label') or 'AXIS'} {axis:g} deg T   wind from {words}",
                         "cols": [f"{m_short} mean" if m_short != "mean" else "mean", g_short if g_short != "G" else "gust"]}
    wu = str(f.get("wind_unit", ""))
    if not live or speed is None or (direction is None and kn_speed(f, speed) >= 1):
        d.update(live=False, calm=False, rel=None, rows=[], note="")   # no wind or no direction: ---
        return d
    if direction is None or kn_speed(f, speed) < 1:
        d.update(calm=True, rel=None, rows=[], note="calm")
        return d
    rel = (direction - axis + 180) % 360 - 180
    cl, tl = o.get("cross_limit"), o.get("tail_limit")

    def row(speed: float) -> dict[str, Any]:
        head, cross = speed * math.cos(math.radians(rel)), speed * math.sin(math.radians(rel))
        hv = f"{'HEAD' if head >= 0 else 'TAIL'} {abs(head):.0f}"
        cv = f"{'R' if cross >= 0 else 'L'} {abs(cross):.0f}"
        return {"head": (hv, 1 if head < 0 and tl is not None and -head >= tl else 0),
                "cross": (cv, 1 if cl is not None and abs(cross) >= cl else 0)}

    m, g = row(speed), row(gust if gust is not None else speed)
    d["rel"] = rel
    d["rows"] = [{"name": "head/tail", "mean": m["head"], "gust": g["head"]},
                 {"name": f"cross {wu}", "mean": m["cross"], "gust": g["cross"]}]
    d["note"] = "derived" + (f", limit X {cl:g}" if cl is not None else "")
    d["wu"] = wu
    return d


# ---- widgets -------------------------------------------------------------------------------------------------------


def _put(canvas: Canvas, x: int, y: int, parts: Parts) -> None:
    if y >= canvas.h or y < 0:
        return
    for text, fg, bold in parts:
        if x >= canvas.w:
            break
        x += canvas.text_ellipsis(x, y, text, canvas.w - x, fg, bold=bold)


def _pal(env: Any) -> Any:
    from ttywall.render.gfx.weatherpro import Pal
    return Pal(env.fg, env.bg, env.accent)


def _schema(*quantities: str) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False,
            "properties": {"pixels": _PIXELS_OPTION, **boxunits.unit_options(*quantities)}}


class ProWidget:
    """Base: a pixel box whose picture is a function of ``data`` (a plain dict) and the colours."""

    name = ""
    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {"pixels": _PIXELS_OPTION}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = dict(options or {})
        px = o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"
        self.o = o

    def data(self, view: SourceView, tzname: str) -> dict[str, Any]:
        raise NotImplementedError

    def draw(self, w: int, h: int, d: dict[str, Any], pal: Any, tz: Any) -> Any:
        raise NotImplementedError

    def missing(self, view: SourceView) -> str | None:
        """Why there is nothing to draw (then the text says so, also on a graphics display), else None."""
        return None if view.facts else f"{self.name.replace('_', ' ')}: waiting for data"

    def pixel_state(self, view: SourceView, env: Any, now: float) -> Any:
        if self.pixels == "off" or self.missing(view) is not None:
            return None
        d = self.data(view, env.timezone)
        return (self.name, json.dumps(d, sort_keys=True, default=str), env.fg, env.bg, env.accent)

    def render_pixels(self, view: SourceView, env: Any, w: int, h: int, now: float) -> Any:
        return self.draw(w, h, self.data(view, env.timezone), _pal(env), zone(env.timezone))


def _waiting(canvas: Canvas, view: SourceView, text: str) -> None:
    canvas.text_ellipsis(0, 0, text, canvas.w, C_GREY)


class MeteogramWidget(ProWidget):
    """24 h stacked panels on one time axis, now at the right: temperature and dew point (with the day's high and low),
    pressure with the WMO tendency code and its words, wind (2-min mean, hourly gust, barbs) and hourly rain. The span is
    the source's ``history_hours`` (set it to 24)."""

    name = "meteogram"
    unit_quantities = ("temp", "press", "wind", "rain")
    options_schema = _schema(*unit_quantities)
    size_hints = SizeHints((40, 8), (100, 24), None, "both")

    def data(self, view: SourceView, tzname: str) -> dict[str, Any]:
        return meteo_data(view, tzname)

    def draw(self, w, h, d, pal, tz):  # noqa: ANN001
        from ttywall.render.gfx import weatherpro
        return weatherpro.meteogram(w, h, d, pal, tz)

    def missing(self, view: SourceView) -> str | None:
        f = view.facts
        if not f:
            return "meteogram: waiting for data"
        if not any(wx.get(f, k) for k in ("temp_history", "pressure_history", "wind_history")):
            return "meteogram: this source keeps no history" if "history_hours" not in f else "meteogram: waiting for data"
        return None

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        why = self.missing(view)
        if why:
            _waiting(canvas, view, why)
            return
        d = meteo_data(view, view.tz)
        live = d["live"]
        _put(canvas, 0, 0, [(f"{d['hours']} h, now at the right", C_DIM, False),
                            (f"   {d['obs_text']}", C_DIM if live else C_GREY, False)])
        rows = [
            ("T/Td " + d["tu"], d.get("temp"), f"{d.get('t_now', '---')}/{d.get('td_now', '---')}" if live else "---",
             f"max {d.get('hi')}@{d.get('hi_t')} min {d.get('lo')}@{d.get('lo_t')}" if live else ""),
            ("P " + d["pu"], d.get("press"), d.get("p_now", "---") if live else "---",
             (f"{TEND_ASCII.get(d['code'], '')} {d.get('code_text', '')} {d.get('word', '')}".strip()) if live else ""),
            ("Wind " + d["wu"], d.get("wind"), (f"{d.get('w_now')} {d.get('g_now')}".strip() + " " + d.get("w_lab", "")) if live else "---",
             f"max G{d.get('gmax')}@{d.get('gmax_t')}" if live else ""),
            ("Rain " + d["ru"] + "/h", [r.get("rain") or 0.0 for r in sorted(d.get("rows") or [], key=lambda r: r["ts"])] if live else [],
             f"{d.get('rain_total', '---')} in {d['hours']} h" if live else "---", "")]
        lab_w = min(12, max(6, canvas.w // 6))
        val_w = min(28, max(8, canvas.w // 3))
        spark_w = max(0, canvas.w - lab_w - val_w - 2)
        per = 2 if canvas.h >= 9 else 1
        y = 1
        for name, series, now_txt, sub in rows:
            if y >= canvas.h:
                break
            _put(canvas, 0, y, [(name[:lab_w], C_DIM, False)])
            vals = [v for v in (series or []) if v is not None]
            if live and vals:
                spark(canvas, lab_w + 1, y, spark_w, vals, unit=name.split()[-1] if name else "")
            canvas.text_ellipsis(canvas.w - val_w, y, now_txt, val_w, C_WHITE if live else C_GREY, bold=True)
            if per == 2 and sub and y + 1 < canvas.h:
                canvas.text_ellipsis(lab_w + 1, y + 1, sub, canvas.w - lab_w - 1, C_DIM)
            y += per
        if d.get("warn") or d.get("alarm"):
            if y < canvas.h:
                _put(canvas, 0, y, [(f"gust limits warn {d['warn']} alarm {d['alarm']} {d['wu']}", C_DIM, False)])


class StationPlotWidget(ProWidget):
    """The surface station model: temperature upper left, dew point lower left, sea-level pressure in three digits
    upper right with the 3-hour change in tenths and the tendency glyph, present weather (rain, hail, thunder: derived),
    a wind barb (2-min mean, knots) and the automatic-station triangle in place of the cloud cover."""

    name = "station_plot"
    unit_quantities = ("temp",)
    options_schema = _schema(*unit_quantities)
    size_hints = SizeHints((24, 9), (34, 11), (60, 24), "both")

    def data(self, view: SourceView, tzname: str) -> dict[str, Any]:
        return plot_data(view, tzname)

    def draw(self, w, h, d, pal, tz):  # noqa: ANN001
        from ttywall.render.gfx import weatherpro
        return weatherpro.station_plot(w, h, d, pal)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if not view.facts:
            _waiting(canvas, view, "station plot: waiting for data")
            return
        d = plot_data(view, view.tz)
        c = canvas
        if not d["live"]:
            c.text_ellipsis(0, 0, "station plot ---", c.w, C_GREY)
            return
        cx, cy = c.w // 2, c.h // 2
        mid = max(8, cx)
        _put(c, max(0, cx - 12), max(0, cy - 2), [(f"{d['t']:>4}", C_WHITE, True)])
        _put(c, max(0, cx - 12), cy + 2, [(f"{d['td']:>4}", C_WHITE, True)])
        _put(c, cx + 3, max(0, cy - 2), [(d["slp"], C_WHITE, True)])
        _put(c, cx + 3, cy, [(d["chg"], C_WHITE, False), (" " + TEND_ASCII.get(d["code"], "?") if d["code"] is not None else "", C_CYAN, False)])
        ww = {"ts": "TS", "rain": "RA", "hail": "GR"}.get(d.get("ww") or "", "")
        _put(c, max(0, cx - 6), cy, [(ww, C_WHITE, True)])
        kn, deg = d.get("wind_kn"), d.get("dir")
        _put(c, cx - 1, cy, [("A", C_WHITE, True)])
        state = d.get("wind_state")
        if state == "barb":
            comp = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")[int(((deg % 360) + 22.5) // 45) % 8]
            _put(c, cx - 4, cy + 1, [(f"{comp} {round(deg) % 360:03d}/{round(kn / 5) * 5:02d}kt", C_CYAN, False)])
        elif state == "calm":
            _put(c, cx - 1, cy, [("(A)", C_WHITE, True)])
            _put(c, cx - 2, cy + 1, [("CALM", C_CYAN, False)])
        else:
            _put(c, cx - 3, cy + 1, [("wind ---", C_GREY, False)])
        for i, line in enumerate(reversed(d["key"])):
            if c.h - 1 - i > cy + 2:
                _put(c, 0, c.h - 1 - i, [(line, C_DIM, False)])
        del mid


class MetarLineWidget(ProWidget):
    """A METAR-style summary of the station (``OBS`` + made-up ident, time UTC, 2-min wind, T/Td, QNH, tendency
    remark): not a real METAR."""

    name = "metar_line"
    # a METAR keeps its codes (deg C, KT, Q in hPa), so nothing is converted: as on the weather page, m/s gives the MPS
    # group and inHg the A group
    options_schema = _schema("wind", "press")
    size_hints = SizeHints((40, 1), (80, 2), (200, 4), "width")

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        super().__init__(options)
        units = boxunits.chosen(self.o, ("wind", "press"))
        self.codes = {"mps": units is not None and units.wind.chosen and units.wind.key == "ms",
                      "inhg": units is not None and units.press.chosen and units.press.key == "inhg"}

    def data(self, view: SourceView, tzname: str) -> dict[str, Any]:
        return {"text": metar_text(view, tzname, **self.codes), "live": is_live(view)}

    def draw(self, w, h, d, pal, tz):  # noqa: ANN001
        from ttywall.render.gfx import weatherpro
        return weatherpro.text_line(w, h, d["text"], pal, 0 if d["live"] else -1)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if not view.facts:
            _waiting(canvas, view, "OBS ---")
            return
        text = metar_text(view, view.tz, **self.codes)
        live = is_live(view)
        words, line, y = text.split(" "), "", 0
        for wd in words:
            if line and len(line) + 1 + len(wd) > canvas.w and y + 1 < canvas.h:
                _put(canvas, 0, y, [(line, C_WHITE if live else C_GREY, True)])
                line, y = wd, y + 1
            else:
                line = f"{line} {wd}".strip()
        _put(canvas, 0, y, [(line, C_WHITE if live else C_GREY, True)])


class ObsTableWidget(ProWidget):
    """Hourly observations, newest first (the hour in progress is starred): time, wind as ``ddd/ffGgg`` (2-min mean,
    hourly gust; colour only against the source's wind limit), T, Td, RH, QNH, the 3-hour pressure change, rain. Option
    ``rows`` (default 12)."""

    name = "obs_table"
    size_hints = SizeHints((50, 5), (60, 14), (80, 30), "both")
    unit_quantities = ("temp", "wind", "press", "rain")
    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "rows": {"type": "integer", "minimum": 1, "maximum": 24, "default": 12, "title": "Rows"}, "pixels": _PIXELS_OPTION,
        **boxunits.unit_options(*unit_quantities)}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        super().__init__(options)
        self.rows = int(self.o.get("rows", 12))

    def data(self, view: SourceView, tzname: str) -> dict[str, Any]:
        header, rows = obs_rows(view, self.rows)
        return {"header": header, "rows": rows, "title": f"OBSERVATIONS newest first  {age_text(view, tzname)}",
                "sub": obs_units(view)}

    def draw(self, w, h, d, pal, tz):  # noqa: ANN001
        from ttywall.render.gfx import weatherpro
        widths = [c[1] for c in OBS_COLS]
        return weatherpro.mono_rows(w, h, d["header"], d["rows"], widths, [c[2] for c in OBS_COLS], pal, d["title"], d["sub"])

    def missing(self, view: SourceView) -> str | None:
        f = view.facts
        if f.get("obs_history"):
            return None
        if f and "obs_history" not in f and "history_hours" not in f:
            return "observations: this source keeps no hourly history"
        return "observations: waiting for the first hour"

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        why = self.missing(view)
        if why:
            _waiting(canvas, view, why)
            return
        header, rows = obs_rows(view, self.rows)
        tail = age_text(view, view.tz)
        _put(canvas, 0, 0, [("OBSERVATIONS newest first  ", C_DIM, False), (tail, C_DIM if is_live(view) else C_GREY, False)])
        top = 1 if canvas.h > 8 else 0
        if top:
            _put(canvas, 0, 1, [(obs_units(view), C_DIM, False)])
        xs, x = [], 0
        for _, wd, _ in OBS_COLS:
            xs.append(x)
            x += wd + 1
        if canvas.h < 2 + top:
            return
        for i, (name, (_, wd, al)) in enumerate(zip(header, OBS_COLS)):
            _col(canvas, xs[i], wd, al, 1 + top, name[:wd + 1], C_DIM, False)
        for r, row in enumerate(rows):
            y = 2 + top + r
            if y >= canvas.h:
                break
            for i, ((txt, lv), (_, wd, al)) in enumerate(zip(row, OBS_COLS)):
                _col(canvas, xs[i], wd, al, y, txt, LEVEL_FG[lv] if lv else (C_WHITE), r == 0)


def _col(canvas: Canvas, x: int, wd: int, al: str, y: int, text: str, fg: int, bold: bool) -> None:
    if x >= canvas.w:
        return
    text = text[:wd + 1] if len(text) > wd else text
    px = x + (wd - len(text) if al == "r" else 0)
    canvas.text_ellipsis(px, y, text, canvas.w - px, fg, bold=bold)


class WindLimitsWidget(ProWidget):
    """A limit band on a fixed scale for the source's ``wind_limit`` option: warn and alarm on one named statistic
    (2-min mean, 10-min mean, 10-min max gust, 3-s). The same level is a problem (warn/alarm) in the problem model, so it
    flashes and can be acknowledged; this widget only shows it, with the time since the state started."""

    name = "wind_limits"
    unit_quantities = ("wind",)
    options_schema = _schema(*unit_quantities)
    size_hints = SizeHints((40, 4), (60, 5), (120, 8), "width")

    def missing(self, view: SourceView) -> str | None:
        return None if "wind_limit_level" in view.facts else "no wind_limit set on this source"

    def data(self, view: SourceView, tzname: str) -> dict[str, Any]:
        return limits_data(view)

    def draw(self, w, h, d, pal, tz):  # noqa: ANN001
        from ttywall.render.gfx import weatherpro
        return weatherpro.wind_limits(w, h, d, pal)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        d = limits_data(view)
        if not d["configured"]:
            _waiting(canvas, view, d["state"])
            return
        lvl = d["level"]
        _put(canvas, 0, 0, [(d["title"], C_DIM, True)])
        lim = d["limits"]
        if len(lim) + len(d["title"]) + 2 < canvas.w:
            _put(canvas, canvas.w - len(lim), 0, [(lim, C_DIM, False)])
        w = canvas.w
        if canvas.h > 1 and w > 4:
            scale = d["scale"]
            for x in range(w):
                v = x / max(1, w - 1) * scale
                lv = 2 if d["alarm"] is not None and v >= d["alarm"] else 1 if d["warn"] is not None and v >= d["warn"] else 0
                canvas.text(x, 1, "#" if lv == 2 else "=" if lv == 1 else "-", C_RED if lv == 2 else C_YELLOW if lv == 1 else C_DIM)
            if d["value"] is not None and canvas.h > 2:
                mx = int(min(d["value"], scale) / scale * (w - 1))
                canvas.text(mx, 2, "^", LEVEL_FG[lvl], bold=True)
        _put(canvas, 0, min(canvas.h - 1, 3), [(d["state"], LEVEL_FG[lvl], True)])


class WindComponentsWidget(ProWidget):
    """Head or tail wind and crosswind for one orientation (a runway, a valley, a sea wall) for the 2-min mean and the
    10-min max gust, derived and marked so. Option ``axis`` in degrees TRUE (runway headings are magnetic: convert),
    ``label``, ``cross_limit`` and ``tail_limit`` in the source's wind unit (amber when reached)."""

    name = "wind_components"
    size_hints = SizeHints((36, 6), (44, 8), (80, 20), "both")
    unit_quantities = ("wind",)
    options_schema = {"type": "object", "additionalProperties": False, "required": ["axis"], "properties": {
        "axis": {"type": "number", "minimum": 0, "maximum": 360, "title": "Axis (degrees true)"},
        "label": {"type": "string", "maxLength": 12, "title": "Label", "description": "e.g. RWY 24"},
        "cross_limit": {"type": "number", "minimum": 0, "title": "Crosswind limit"},
        "tail_limit": {"type": "number", "minimum": 0, "title": "Tailwind limit"}, "pixels": _PIXELS_OPTION,
        **boxunits.unit_options(*unit_quantities)}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        super().__init__(options)
        self.o.setdefault("axis", 0)

    def data(self, view: SourceView, tzname: str) -> dict[str, Any]:
        return components(view, self.o)

    def draw(self, w, h, d, pal, tz):  # noqa: ANN001
        from ttywall.render.gfx import weatherpro
        return weatherpro.wind_components(w, h, d, pal)

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if not view.facts:
            _waiting(canvas, view, "wind components: waiting for data")
            return
        d = components(view, self.o)
        _put(canvas, 0, 0, [(d["title"], C_DIM, True)])
        if not d["live"]:
            _put(canvas, 0, 2, [("---", C_GREY, True)])
            return
        if not d["rows"]:
            _put(canvas, 0, 2, [("CALM", C_WHITE, True)])
            return
        c1, c2 = d["cols"]
        _put(canvas, 14, 1, [(f"{c1.split()[0]:>9}", C_DIM, False), (f"{c2:>9}", C_DIM, False)])
        for i, r in enumerate(d["rows"]):
            parts: list[tuple[str, int, bool]] = [(f"{r['name']:<13}", C_DIM, False)]
            for key in ("mean", "gust"):
                txt, lv = r[key]
                parts.append((f"{txt:>9}", LEVEL_FG[lv], True))
            _put(canvas, 0, 2 + i, parts)
        _put(canvas, 0, 5, [(d["note"], C_DIM, False)])


PRO_WIDGETS = {"meteogram": MeteogramWidget, "station_plot": StationPlotWidget, "metar_line": MetarLineWidget,
               "obs_table": ObsTableWidget, "wind_limits": WindLimitsWidget, "wind_components": WindComponentsWidget}

# what a panel needs from a source's ``weather_fields`` (docs/weather-contract.md); ``obs_history`` and the wind limit
# are not contract fields: only a source that keeps them (``weatherflow``) registers ``obs_table`` and ``wind_limits``
NEEDS = {"meteogram": ("temp_history", "pressure_history", "wind_history"),
         "station_plot": ("temperature", "dew_point", "pressure", "wind"),
         "metar_line": ("temperature", "pressure", "wind"),
         "wind_components": ("wind",)}


def widgets_for(fields: Any) -> dict[str, Any]:
    """The panels a weather source can feed from the contract fields it declares (any one of a panel's ``NEEDS``;
    ``wind_components`` needs ``wind`` and ``wind_dir``). A source adds them with ``widgets = {..., **widgets_for(cls.weather_fields)}``."""
    fs = set(fields or ())
    out = {k: PRO_WIDGETS[k] for k, need in NEEDS.items() if fs & set(need)}
    if "wind_components" in out and "wind_dir" not in fs:
        del out["wind_components"]
    return out
