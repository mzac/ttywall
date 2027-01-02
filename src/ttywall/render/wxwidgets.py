"""The pixel weather widgets (#564, docs/design/weather-graphics.md, docs/weather-widgets.md): ``wind_compass``,
``thermometer``, ``wind_sock``, ``barometer``, ``humidity``, ``rain_gauge``, ``uv_meter`` and ``anemometer``; set 2 (#565): ``wind_rose``, ``wind_trace``, ``lightning``, ``sun_arc``
and ``forecast_strip``; set 3 (#565): ``light_gauge``, ``sky_strip``, ``precip`` and ``today``; set 4 (#565): ``comfort`` and ``air_quality`` and the
``span`` option of ``wind_rose`` (pictures in ``render/gfx/wxextra.py``).

Each is a core widget (box ``source`` = any weather source) that reads the weather data contract through
``plugins/_weather.get`` and is a ``PixelBox``: on a graphics display whose client shows pixel boxes it is a picture
(``render/gfx/wx.py``), everywhere else (text displays, the mirror, ``/view``) ``render`` draws its text version, which
keeps the number and the word down to 40x8. Values stay in the source's units (wind labels in the source's wind unit;
the sock's 15 kt and the Beaufort force are converted from it). Past ``stale`` seconds the values blank to ``---``.

Motion (``pixel_motion``, #562): the windsock sways (6 fps, more when gusty), the anemometer spins (8 fps, the step is
capped at 40 degrees a frame against the wagon-wheel effect, the phase is integrated so the rotor never jumps), the
rain gauge drops fall (4 fps, only while it rains). Every one has a still frame; ``motion: off`` on the display or an
overloaded link shows it.
"""

from __future__ import annotations

import math
import threading
from typing import Any, Mapping

from ttywall.core.state import SourceView
from ttywall.core.wxkinds import WX_KINDS
from ttywall.plugins import _weather as wx
from ttywall.render import bignum
from ttywall.render import weatherwidgets as WW
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas
from ttywall.render.gfx import wx as G
from ttywall.render.gfx import wxextra as GX
from ttywall.render.tempramp import temp_colour
from ttywall.render.term import TermProfile

KINDS = WX_KINDS
MOTION_FPS = {"wind_sock": 6.0, "anemometer": 8.0, "rain_gauge": 4.0, "lightning": 2.0, "precip": 2.0}
PULSE_S = 8.0          # a new strike pulses (two frames, 2 per second) for this long (#565)
RAIN_START_S = 8.0     # rain that starts while a precip box is shown flashes for this long (#565)
LIGHT_WORDS = ((0.0, "Night"), (10.0, "Twilight"), (400.0, "Dim"), (5000.0, "Overcast day"), (25000.0, "Daylight"),
               (60000.0, "Bright sun"))
LUX_PER_WM2 = 115.0   # the usual factor for sunlight, used only when a source has radiation but no illuminance
CLOUD_WORDS = ((0.0, "Clear"), (10.0, "Few clouds"), (30.0, "Scattered"), (55.0, "Broken"), (90.0, "Overcast"))
VIS_WORDS = ((0.0, "Fog"), (1.0, "Poor"), (5.0, "Moderate"), (10.0, "Good"), (20.0, "Excellent"))
TO_KM = {"km": 1.0, "m": 0.001, "mi": 1.609344, "miles": 1.609344, "ft": 0.0003048, "nmi": 1.852, "nm": 1.852}
PRECIP_KINDS = {"drizzle": "drizzle", "rain": "rain", "heavy_rain": "rain", "thunderstorm": "rain", "snow": "snow",
                "sleet": "sleet", "hail": "hail"}
PRECIP_WORDS = {"drizzle": "Drizzle", "rain": "Rain", "snow": "Snow", "sleet": "Sleet", "hail": "Hail", "rain+hail": "Rain and hail",
                "none": "No precipitation"}
# the observed type (``precip_type``: the Tempest's none/rain/hail/rain+hail, other sources may say snow etc.) wins over
# the condition, which can come from a forecast
PRECIP_TYPES = {"none": "none", "rain": "rain", "hail": "hail", "rain+hail": "rain+hail", "drizzle": "drizzle", "snow": "snow",
                "sleet": "sleet"}
RAIN_LOOK_S = 120.0    # a dry look older than this (nobody showed the source) does not make a later wet one "starting"
PULSE_NEW_S = 30.0     # a strike older than this when first seen (a restart, a page change) does not pulse
SPAN_HOURS = {"1h": 1.0, "6h": 6.0, "24h": 24.0}   # wind_rose ``span`` (the default, 10m, is the 10 minute counts of the contract)
COVER = 0.9            # a history that covers this share of the span is "the span"
GOOD, WARM, HOT, COLD = (96, 214, 128), (255, 176, 60), (255, 84, 72), (96, 196, 255)
AQ_BANDS = {"us": ((50, 100, 150, 200, 300, 500), ("Good", "Moderate", "Sensitive groups", "Unhealthy", "Very unhealthy", "Hazardous")),
            "eu": ((20, 40, 60, 80, 100, 150), ("Good", "Fair", "Moderate", "Poor", "Very poor", "Extremely poor"))}
AQ_GASES = (("pm2_5", "PM2.5", 15.0), ("pm10", "PM10", 45.0), ("ozone", "O3", 100.0), ("no2", "NO2", 25.0), ("so2", "SO2", 40.0))  # WHO 2021 guidelines, ug/m3
POLLEN_LEVELS = (1.0, 10.0, 50.0, 200.0)      # grains/m3 where the 1st to 4th dot lights (a generic scale)
KT = 0.514444                         # m/s per knot
MAX_STEP = 40.0                       # degrees a frame: three cups look like turning backwards from 60
HPA = {"hpa": 1.0, "mbar": 1.0, "mb": 1.0, "kpa": 10.0, "inhg": 33.8639, "mmhg": 1.33322}
PRESS_RANGE_HPA = (950.0, 1050.0)
PRESS_RANGE = {"inhg": (28.0, 31.0), "mmhg": (710.0, 790.0), "kpa": (95.0, 105.0)}
RAIN_STEPS_MM = (5.0, 10.0, 25.0, 50.0, 100.0, 200.0, 500.0)
RAIN_STEPS_IN = (0.2, 0.5, 1.0, 2.0, 4.0, 8.0, 20.0)
BFT_NAMES = WW.BEAUFORT
# 16-colour mapping of the scales (design section 5)
BFT_TEXT = (W.C_DIM, W.C_DIM, W.C_CYAN, W.C_CYAN, W.C_GREEN, W.C_GREEN, W.C_AMBER, W.C_AMBER, W.C_RED, W.C_RED,
            W.C_MAGENTA, W.C_MAGENTA, W.C_MAGENTA)
UV_TEXT = (W.C_GREEN, W.C_AMBER, W.C_BROWN, W.C_RED, W.C_MAGENTA)
RAIN_TEXT = {"Light": W.C_CYAN, "Moderate": W.C_BLUE, "Heavy": W.C_AMBER, "Violent": W.C_MAGENTA}

_phase_lock = threading.Lock()
_phases: dict[tuple[str, str], tuple[float, float, float]] = {}     # (source, kind) -> (time, phase, rate)
# precip (#565): source -> (pump time of the last look, wet then, pump time rain was seen starting or None). Kept here,
# not in the box: the page's render pass makes a new box on every data change, which is when rain starts.
_rain_seen: dict[str, tuple[float, bool, float | None]] = {}
_rain_seen_lock = threading.Lock()


def _f(x: Any) -> float | None:
    return WW.num(x)


def _round(v: float | None, n: int = 1) -> float | None:
    return None if v is None else round(v, n)


def spread_arc(counts: Any) -> tuple[float, float] | None:
    """The smallest arc (degrees, from, to) that covers the sectors of ``wind_dir_hist`` (eight counts of 45 degrees
    each, N first) that were visited; None when there is no such list or nothing was seen."""
    if not isinstance(counts, (list, tuple)) or len(counts) != 8:
        return None
    on = [i for i, n in enumerate(counts) if WW.num(n)]
    if not on:
        return None
    if len(on) == 8:
        return (0.0, 359.9)
    gaps = [((on[(j + 1) % len(on)] - on[j]) % 8, j) for j in range(len(on))]
    gap, j = max(gaps) if len(on) > 1 else (8, 0)
    start, end = on[(j + 1) % len(on)], on[j]
    return ((start * 45 - 22.5) % 360, (end * 45 + 22.5) % 360)


class WxBox:
    """One of the pixel weather widgets (``kind``). ``options``: ``source``, ``stale``, ``pixels`` and the scale options."""

    def __init__(self, kind: str, options: Mapping[str, Any] | None = None) -> None:
        self.kind = kind
        self.o = dict(options or {})
        px = self.o.get("pixels", "auto")
        self.pixels = "off" if px is False or px == "off" else "auto"
        self.source = str(self.o.get("source") or "")
        self._pulse: tuple[float, float] | None = None      # (strike time, pump time it was first seen)
        self._asked = -1e9                                    # pump time pixel_motion was last asked (lightning)

    # ---- reading ------------------------------------------------------------------------------------------------

    def values(self, view: SourceView | None) -> dict[str, Any]:
        """What the widget shows, hashable (None = no value): the text version and the picture both read this."""
        stale = WW.STALE_FORECAST if self.kind == "forecast_strip" else WW.STALE_OBS
        live = WW.is_live(view, float(self.o.get("stale") or stale))
        f = view.facts if (view is not None and live) else {}

        def g(name: str) -> float | None:
            return _f(wx.get(f, name))

        d: dict[str, Any] = {"live": live}
        k = self.kind
        if k in ("wind_compass", "wind_sock", "anemometer"):
            self._wind(d, f, g)
        elif k == "thermometer":
            self._thermo(d, f, g)
        elif k == "barometer":
            self._baro(d, f, g)
        elif k == "humidity":
            self._humid(d, f, g)
        elif k == "rain_gauge":
            self._rain(d, f, g)
        elif k == "uv_meter":
            uv = g("uv")                                   # a negative index (a sensor offset) reads as 0
            d["uv"], d["solar"] = _round(None if uv is None else max(0.0, uv)), _round(g("solar"), 0)
        elif k == "wind_rose":
            self._rose(d, f, g)
        elif k == "wind_trace":
            self._trace(d, f, g)
        elif k == "lightning":
            self._lightning(d, f, g, view)
        elif k == "sun_arc":
            self._sun(d, f, view)
        elif k == "forecast_strip":
            self._forecast(d, f, view)
        elif k == "light_gauge":
            self._light(d, g)
        elif k == "sky_strip":
            self._sky(d, f, g)
        elif k == "precip":
            self._precip(d, f, g, view)
        elif k == "today":
            self._today(d, f, g, view)
        elif k == "comfort":
            self._comfort(d, f, g)
        elif k == "air_quality":
            self._air(d, f, g)
        return d

    # ---- set 4 (#565) ---------------------------------------------------------------------------------------------

    def _comfort(self, d: dict, f: Mapping[str, Any], g: Any) -> None:
        unit = str(f.get("temp_unit") or "").replace("°", "").strip()[:4]
        fahr = unit.upper().startswith("F")
        t, rh, dew = g("temperature"), g("humidity"), g("dew_point")
        d.update(temp=_round(t), rh=_round(rh, 0), dew=_round(dew), feels=_round(g("feels_like")), unit=unit or "C", fahr=fahr)
        if dew is None and t is not None and rh is not None and rh > 0:      # Magnus, when the source has no dew point
            c = (t - 32) * 5 / 9 if fahr else t
            gam = math.log(min(rh, 100.0) / 100.0) + 17.62 * c / (243.12 + c)
            dc = 243.12 * gam / (17.62 - gam)
            d["dew"] = _round(dc * 9 / 5 + 32 if fahr else dc)
        dew = d["dew"]
        if t is None or rh is None:
            d.update(word="", wcol=None, tone="")
            return
        tc = (t - 32) * 5 / 9 if fahr else t
        dc = None if dew is None else (dew - 32) * 5 / 9 if fahr else dew
        if tc < 5:
            word, col, tone = "Cold", COLD, "cold"
        elif tc > 32:
            word, col, tone = "Hot", HOT, "crit"
        elif dc is None:
            word, col, tone = ("Comfortable", GOOD, "good") if 18 <= tc <= 26 and 30 <= rh <= 60 else ("Mild", GOOD, "good")
        elif dc < 5:
            word, col, tone = "Dry", WARM, "warn"
        elif dc < 16:
            word, col, tone = ("Comfortable", GOOD, "good") if 30 <= rh <= 60 or tc < 18 else ("Fine", GOOD, "good")
        elif dc < 20:
            word, col, tone = "Humid", WARM, "warn"
        else:
            word, col, tone = "Oppressive", HOT, "crit"
        if rh >= 90 and tone == "good":      # saturated but not warm: damp (humid, oppressive and hot keep their word)
            word, col, tone = "Damp", COLD, "cold"
        d.update(word=word, wcol=col, tone=tone)

    def _air(self, d: dict, f: Mapping[str, Any], g: Any) -> None:
        scale = "us" if str(f.get("aqi_scale") or "eu").lower().startswith("us") else "eu"
        edges, words = AQ_BANDS[scale]
        aqi = g("aqi")
        aqi = None if aqi is None or aqi < 0 else aqi
        level = 0 if aqi is None else sum(1 for e in edges[:-1] if aqi > e)
        d.update(aqi=_round(aqi, 0), scale=scale, level=level, word="" if aqi is None else words[level], edges=edges)
        d["gases"] = tuple((lab, _round(v, 1), lim) for key, lab, lim in AQ_GASES if (v := g(key)) is not None and v >= 0)
        pol = []
        for key, lab in (("pollen_tree", "tree"), ("pollen_grass", "grass"), ("pollen_weed", "weed")):
            v = g(key)
            if v is not None and v >= 0:
                pol.append((lab, _round(v, 0), sum(1 for e in POLLEN_LEVELS if v >= e)))
        d["pollen"] = tuple(pol)

    # ---- set 2 (#565) ---------------------------------------------------------------------------------------------

    @staticmethod
    def _counts(v: Any, n: int) -> tuple[int, ...] | None:
        if not isinstance(v, (list, tuple)) or len(v) != n:
            return None
        return tuple(int(max(0.0, x)) if (x := WW.num(c)) is not None else 0 for c in v)

    def _rose(self, d: dict, f: Mapping[str, Any], g: Any) -> None:
        span = str(self.o.get("span") or "10m")
        petals: tuple = ()
        banded = False
        window = ""
        if span in SPAN_HOURS:
            petals, banded, window = self._rose_span(f, SPAN_HOURS[span])
        else:
            raw = f.get("wind_dir_bands")
            if isinstance(raw, (list, tuple)) and len(raw) == 16:
                rows = [self._counts(r, 4) for r in raw]
                if all(rows):
                    petals, banded = tuple(rows), True
            if not petals:
                c16 = self._counts(f.get("wind_dir_hist16"), 16)
                if c16:
                    petals = tuple((c, 0, 0, 0) for c in c16)
                else:
                    c8 = self._counts(f.get("wind_dir_hist"), 8)
                    if c8:
                        petals = tuple((c, 0, 0, 0) for c in c8)
            window = "last 10 minutes"
        n = sum(sum(p) for p in petals)
        d.update(petals=petals if n else (), n=n, banded=banded, window=window if n else "")
        bearing = g("wind_dir")
        d["dir"] = None if bearing is None else round(bearing % 360, 0)
        if n:
            tot = [sum(p) for p in petals]
            i = tot.index(max(tot))
            d["dom"] = WW.compass_name(i * 360.0 / len(tot))
            d["share"] = round(100.0 * tot[i] / n)

    @staticmethod
    def _rose_span(f: Mapping[str, Any], hours: float) -> tuple[tuple, bool, str]:
        """The rose over ``hours`` from the direction history lists (the ``_long`` ones, 48 h, when the span needs them):
        every list point counts once in its 22.5 degree sector, in the speed band of the speed at the same time. A
        source whose history is shorter shows what it has and says so in the window text."""
        options = []
        for dk, sk, hk in (("wind_dir_history_long", "wind_history_long", "history_long_hours"),
                           ("wind_dir_history", "wind_history", "history_hours")):
            dirs, hrs = f.get(dk), WW.num(f.get(hk))
            if isinstance(dirs, list) and len(dirs) >= 2 and hrs and hrs > 0:
                options.append((dirs, f.get(sk), hrs))
        if not options:
            return (), False, ""
        pick = next((o for o in reversed(options) if o[2] >= hours * COVER), None) or max(options, key=lambda o: o[2])
        dirs, spd, have = pick
        k = len(dirs) if have <= hours else max(1, round(len(dirs) * hours / have))
        dirs = dirs[-k:]
        covered = min(hours, have)
        speeds = [WW.num(v) for v in spd[-k:]] if isinstance(spd, list) else []
        speeds = [None] * (len(dirs) - len(speeds)) + speeds
        unit = str(f.get("wind_unit") or "").lower()
        factor = WW.TO_MS.get(unit)
        banded = bool(factor) and any(v is not None for v in speeds)
        rows = [[0, 0, 0, 0] for _ in range(16)]
        for deg, sp in zip(dirs, speeds):
            dv = WW.num(deg)
            if dv is None:
                continue
            band = 0
            if banded and sp is not None:
                bf = WW.beaufort(sp * factor)
                band = 0 if bf <= 2 else 1 if bf <= 4 else 2 if bf <= 6 else 3
            rows[int(((dv % 360) + 11.25) // 22.5) % 16][band] += 1
        text = f"last {hours:g} h" if covered >= hours * COVER else f"last {covered:.1f} h (of {hours:g} h)"
        return tuple(tuple(r) for r in rows), banded, text

    def _trace(self, d: dict, f: Mapping[str, Any], g: Any) -> None:
        unit = str(f.get("wind_unit") or "")[:16]
        factor = WW.TO_MS.get(unit.lower())
        dirs = wx.get(f, "wind_dir_history")
        spd = wx.get(f, "wind_history")
        dl = tuple(None if (x := WW.num(v)) is None else round(x % 360) for v in dirs[-120:]) if isinstance(dirs, list) else ()
        sl = tuple(_round(WW.num(v)) for v in spd[-120:]) if isinstance(spd, list) else ()
        hrs = WW.num(f.get("history_hours"))
        d.update(dirs=dl, speeds=sl, unit=unit, hours=hrs if hrs and hrs > 0 else None,
                 bft_edges=tuple(round(e / factor, 3) for e in WW._BFT_MS) if factor else (),
                 dir=_round(g("wind_dir"), 0), speed=_round(g("wind")))
        if d["dir"] is not None:
            d["point"] = WW.compass_name(d["dir"])

    def _lightning(self, d: dict, f: Mapping[str, Any], g: Any, view: SourceView | None) -> None:
        from ttywall.render.gfx.weatherdata import TO_KM

        unit = str(f.get("dist_unit") or "km")[:6]
        to_km = TO_KM.get(unit.lower(), 1.0)
        n1, n3, last = g("lightning_count"), _f(f.get("lightning_3h")), g("lightning_dist")
        ts, age = g("lightning_time"), _f(f.get("lightning_age"))
        ago = max(0.0, (view.now - ts) / 60) if ts is not None and view is not None else age
        edges = (3.0, 6.0, 12.0, 25.0) if unit.lower() in ("mi", "mile", "miles") else (5.0, 10.0, 20.0, 40.0)
        raw = f.get("lightning_band_edges")
        if (isinstance(raw, list) and 2 <= len(raw) <= 6 and all((x := WW.num(e)) is not None and x > 0 for e in raw)
                and list(raw) == sorted(raw) and len(set(raw)) == len(raw)):
            edges = tuple(float(x) for x in raw)            # ascending, distinct and positive, else the default rings
        bands = None
        braw = f.get("lightning_bands")
        if isinstance(braw, list) and len(braw) == len(edges) + 1 and all(WW.num(x) is not None for x in braw):
            bands = tuple(max(0, int(x)) for x in braw)
        elif isinstance(f.get("strikes"), list):
            acc = [0] * (len(edges) + 1)
            for st in f["strikes"]:
                if isinstance(st, (list, tuple)) and len(st) == 2 and WW.num(st[1]) is not None:
                    acc[sum(1 for e in edges if st[1] >= e)] += 1
            bands = tuple(acc)
        zone = None if last is None else sum(1 for e in edges if last >= e)
        km = None if last is None else last * to_km
        sev = 0 if not (n3 or n1) or km is None else 3 if km < 10 else 2 if km < 20 else 1
        d.update(n=_round(n1, 0), n3=_round(n3, 0), last=_round(last, 1), ago=None if ago is None else round(ago),
                 unit=unit, edges=edges, bands=bands, zone=zone, sev=sev)

    def _sun(self, d: dict, f: Mapping[str, Any], view: SourceView | None) -> None:
        from datetime import datetime, timedelta

        from ttywall.core.astro import moon_phase, moon_times
        from ttywall.render.gfx.weatherdata import zone

        d.update(rise=None, set=None, now=None, change=None)
        if view is None:
            return
        tz, t = view.tz, view.now
        z = zone(tz)
        dt = datetime.fromtimestamp(t, z)
        mid = datetime(dt.year, dt.month, dt.day, tzinfo=z).timestamp()
        today = dt.date()
        rise = WW.parse_time(f.get("sunrise_ts"), today, tz) or WW.parse_time(f.get("sunrise"), today, tz)
        sset = WW.parse_time(f.get("sunset_ts"), today, tz) or WW.parse_time(f.get("sunset"), today, tz)
        lat, lon = _f(self.o.get("latitude")), _f(self.o.get("longitude"))
        place = lat is not None and lon is not None
        if (rise is None or sset is None) and place:
            try:
                rise, sset = WW.sun_times(lat, lon, today, tz)
            except Exception:  # noqa: BLE001
                rise = sset = None
        if rise is not None and sset is not None:
            d.update(rise=round((rise - mid) / 60), set=round((sset - mid) / 60), now=int((t - mid) // 60))
            chg = _f(f.get("day_length_change"))
            if chg is None and place:
                try:
                    yr, ys = WW.sun_times(lat, lon, today - timedelta(days=1), tz)
                    if yr is not None and ys is not None:
                        chg = (sset - rise) / 60 - (ys - yr) / 60
                except Exception:  # noqa: BLE001
                    chg = None
            d["change"] = _round(chg, 0)
        lit, waxing, name = moon_phase(t)
        d.update(moon=round(lit, 2), waxing=waxing, moon_name=name, moonrise=None, moonset=None)
        mr = _f(f.get("moonrise_ts"))
        ms_ = _f(f.get("moonset_ts"))
        if (mr is None or ms_ is None) and place:
            try:
                cr, cs = moon_times(lat, lon, mid)
            except Exception:  # noqa: BLE001
                cr = cs = None
            mr = cr if mr is None else mr
            ms_ = cs if ms_ is None else ms_
        for key, v in (("moonrise", mr), ("moonset", ms_)):
            if v is not None and mid <= v < mid + 86400:
                d[key] = round((v - mid) / 60)

    def _forecast(self, d: dict, f: Mapping[str, Any], view: SourceView | None) -> None:
        from ttywall.render.gfx.weatherdata import ICONS, WEEKDAYS, night_kind

        hourly = self.o.get("mode") == "hourly"
        raw = f.get("hourly" if hourly else "daily")
        items = [x for x in raw if isinstance(x, Mapping)] if isinstance(raw, list) else []
        if hourly:
            items = items[:: max(1, int(WW.num(self.o.get("step")) or 3))]
        unit = str(f.get("temp_unit") or "").replace("°", "").strip()[:4]
        cols = []
        for it in items[:14]:
            when = WW._zoned(str(it.get("time" if hourly else "date") or ""), view.tz if view is not None else "UTC")
            label = when[11:16] if hourly else ""
            if not hourly:
                try:
                    label = WEEKDAYS[WW.date.fromisoformat(when[:10]).weekday()]
                except ValueError:
                    label = ""
            code = it.get("code")
            if isinstance(code, int) and not isinstance(code, bool):
                code = wx.condition_from_wmo(code)
            kind = ICONS.get(str(code))
            if hourly:      # each hour has its own day or night; a day's symbol stays the day one
                kind = night_kind(kind, wx.daylight_hour(f, it, view.tz if view is not None else "UTC"))
            cols.append((label, kind, _round(WW.num(it.get("high")), 0), _round(WW.num(it.get("low")), 0),
                         _round(WW.num(it.get("pop")), 0), _round(WW.num(it.get("temp")), 0)))
        cnt = WW.num(self.o.get("count"))
        d.update(cols=tuple(cols), unit=unit, fahr=unit.upper().startswith("F"), count=int(cnt) if cnt else None)

    # ---- set 3 (#565) ---------------------------------------------------------------------------------------------

    @staticmethod
    def _band(table: tuple, v: float | None) -> str:
        return "" if v is None else [w for edge, w in table if v >= edge][-1]

    def _light(self, d: dict, g: Any) -> None:
        lux, solar = g("illuminance"), g("solar")
        est = lux is None and solar is not None
        if est:
            lux = solar * LUX_PER_WM2
        lux = None if lux is None or lux < 0 else lux
        d.update(lux=_round(lux, 0), est=est, word=self._band(LIGHT_WORDS, lux), solar=_round(solar, 0))

    def _sky(self, d: dict, f: Mapping[str, Any], g: Any) -> None:
        cloud, vis = g("cloud_cover"), g("visibility")
        cloud = None if cloud is None else max(0.0, min(100.0, cloud))
        unit = str(f.get("dist_unit") or "km")[:6]
        fac = TO_KM.get(unit.lower())
        km = vis * fac if vis is not None and fac and vis >= 0 else None
        d.update(cloud=_round(cloud, 0), cword=self._band(CLOUD_WORDS, cloud), vis=_round(km, 2), vword=self._band(VIS_WORDS, km),
                 vtext="" if vis is None or km is None else f"{WW.fmt_num(vis, 1 if vis < 100 else 0)} {unit}")

    def _precip(self, d: dict, f: Mapping[str, Any], g: Any, view: SourceView | None) -> None:
        rate = g("rain_rate")
        unit = str(f.get("rain_unit") or "mm")[:8]
        to_mm = 25.4 if unit.lower().startswith("in") else 1.0
        ptype = str(f.get("precip_type") or "").lower()
        if ptype in PRECIP_TYPES:
            kind = PRECIP_TYPES[ptype]
        else:
            kind = PRECIP_KINDS.get(str(wx.get(f, "condition_code") or ""), "none")
        if kind == "none" and ((rate is not None and rate > 0) or f.get("raining") is True):
            kind = "rain"
        d.update(kind=kind, rate=_round(rate, 2), unit=unit, band="", bcol=None, next=None)
        d["word"] = PRECIP_WORDS[kind] if (kind != "none" or rate is not None or f) else ""
        if rate is not None and rate > 0:
            band, col = G.rain_band(rate * to_mm)
            d["band"], d["bcol"] = band, tuple(col)
        elif kind == "none":
            hourly = f.get("hourly")
            for it in (hourly[:12] if isinstance(hourly, list) else ()):
                if not isinstance(it, Mapping):
                    continue
                code = it.get("code")
                code = wx.condition_from_wmo(code) if isinstance(code, int) and not isinstance(code, bool) else str(code)
                pop = WW.num(it.get("pop"))
                if code in PRECIP_KINDS and (pop is None or pop >= 50):
                    when = WW._zoned(str(it.get("time") or ""), view.tz if view is not None else "UTC")[11:16]
                    d["next"] = f"next {PRECIP_WORDS[PRECIP_KINDS[code]].lower()} about {when}" + ("" if pop is None else f" ({pop:.0f}%)")
                    break

    def _today(self, d: dict, f: Mapping[str, Any], g: Any, view: SourceView | None) -> None:
        from ttywall.render.gfx.weatherdata import ICONS, night_kind

        unit = str(f.get("temp_unit") or "").replace("°", "").strip()[:4]
        code = wx.get(f, "condition_code")
        cond = str(f.get("condition") or wx.CONDITION_LABELS.get(str(code), "") or "")[:40]
        daily = f.get("daily")
        first = daily[0] if isinstance(daily, list) and daily and isinstance(daily[0], Mapping) else {}
        hi = g("temp_high") if g("temp_high") is not None else WW.num(first.get("high"))
        lo = g("temp_low") if g("temp_low") is not None else WW.num(first.get("low"))
        rain = g("rain_today")
        day = wx.daylight(f, view.now) if view is not None else None
        d.update(icon=night_kind(ICONS.get(str(code)), day), cond=cond, temp=_round(g("temperature"), 0), hi=_round(hi, 0), lo=_round(lo, 0),
                 unit=unit, fahr=unit.upper().startswith("F"), pop=_round(WW.num(first.get("pop")), 0), rain=_round(rain, 2 if str(f.get("rain_unit") or "").lower().startswith("in") else 1),
                 rain_unit=str(f.get("rain_unit") or "mm")[:8], rise=None, set=None)
        sun: dict[str, Any] = {}
        self._sun(sun, f, view)
        d.update(rise=sun.get("rise"), set=sun.get("set"))

    def _wind(self, d: dict, f: Mapping[str, Any], g: Any) -> None:
        unit = str(f.get("wind_unit") or "")[:16]
        factor = WW.TO_MS.get(unit.lower())
        sp, gust, lull, bearing = g("wind"), g("wind_gust"), g("wind_lull"), g("wind_dir")
        ms = sp * factor if sp is not None and factor else None
        kt = ms / KT if ms is not None else None
        calm = (ms < WW.CALM_MS) if ms is not None else (sp is not None and sp <= 0)
        spread = spread_arc(f.get("wind_dir_hist")) if not calm else None
        active = sum(1 for n in (f.get("wind_dir_hist") or []) if WW.num(n)) if isinstance(f.get("wind_dir_hist"), list) else 0
        d.update(speed=_round(sp), gust=_round(gust), lull=_round(lull), unit=unit, calm=bool(calm), kt=_round(kt),
                 bft=WW.beaufort(ms) if ms is not None else 0, ms=_round(ms, 2),
                 dir=None if calm or bearing is None else round(bearing % 360, 0),
                 spread=spread, vrb=bool(kt is not None and kt <= 6 and active >= 4 and not calm))
        d["name"] = BFT_NAMES[d["bft"]] if ms is not None else ""
        if d["dir"] is not None:
            d["point"] = WW.compass_name(d["dir"])
            d["to"] = WW.compass_name(d["dir"] + 180)
        if factor:
            d["bft_edges"] = tuple(round(e / factor, 3) for e in WW._BFT_MS)
            d["vmax"] = float(self.o.get("max") or round(40 * KT / factor, 1))
        else:
            d["bft_edges"] = ()
            d["vmax"] = float(self.o.get("max") or max(1.0, (gust or sp or 1.0) * 1.5))
        spread_kt = ((gust - lull) * factor / KT) if gust is not None and lull is not None and factor else 0.0
        d["sway"] = 0.0 if kt is None or kt < 1 else round(min(12.0, 2 + 0.8 * max(0.0, spread_kt)), 1)

    def _thermo(self, d: dict, f: Mapping[str, Any], g: Any) -> None:
        unit = str(f.get("temp_unit") or "").replace("°", "").strip()[:4]
        fah = unit.upper().startswith("F")
        d.update(temp=_round(g("temperature")), feels=_round(g("feels_like")), high=_round(g("temp_high")),
                 low=_round(g("temp_low")), dew=_round(g("dew_point")), unit=unit, fahr=fah)
        lo, hi = (0.0, 100.0) if fah else (-20.0, 40.0)
        vals = [v for v in (d["temp"], d["feels"], d["high"], d["low"]) if v is not None]
        if self.o.get("min") is not None and self.o.get("max") is not None and self.o["max"] > self.o["min"]:
            lo, hi = float(self.o["min"]), float(self.o["max"])
        elif vals:                                         # shifted in steps of 10 only when a value leaves the scale
            if min(vals) < lo:
                lo = math.floor(min(vals) / 10) * 10
            if max(vals) > hi:
                hi = math.ceil(max(vals) / 10) * 10
        d["lo"], d["hi"] = lo, hi

    def _baro(self, d: dict, f: Mapping[str, Any], g: Any) -> None:
        unit = str(f.get("pressure_unit") or "hPa")[:8]
        fac = HPA.get(unit.lower(), 1.0)
        p, tr = g("pressure"), g("pressure_trend")
        lo, hi = PRESS_RANGE.get(unit.lower()) or tuple(round(v / fac, 1) for v in PRESS_RANGE_HPA)
        if self.o.get("min") is not None and self.o.get("max") is not None and self.o["max"] > self.o["min"]:
            lo, hi = float(self.o["min"]), float(self.o["max"])
        dig = 2 if unit.lower() == "inhg" else 1
        d.update(p=_round(p, dig), unit=unit, lo=lo, hi=hi, digits=dig)
        d["p3"] = _round(p - tr, dig) if p is not None and tr is not None else None
        d["delta"] = _round(tr, dig) if tr is not None else None
        if tr is not None:
            dh = tr * fac
            ad = abs(dh)
            d["word"] = ("Steady" if ad < 0.1 else ("Rising" if dh > 0 else "Falling") +
                         (" slowly" if ad <= 1.5 else "" if ad <= 3.5 else " quickly" if ad <= 6 else " very rapidly"))
            d["dcol"] = "steady" if ad < 0.1 else "rise" if dh > 0 else "fast" if dh < -3.5 else "fall"

    def _humid(self, d: dict, f: Mapping[str, Any], g: Any) -> None:
        unit = str(f.get("temp_unit") or "").replace("°", "").strip()[:4]
        rh, dew = g("humidity"), g("dew_point")
        d.update(rh=_round(rh, 0), dew=_round(dew), unit=unit)
        if dew is not None:
            c = (dew - 32) * 5 / 9 if unit.upper().startswith("F") else dew
            word, col = (("Dry", "warn") if c < 5 else ("Comfortable", "good") if c < 16 else ("Humid", "warn") if c < 20
                         else ("Oppressive", "crit"))
            if rh is not None and rh >= 90:
                word, col = "Damp", "cold"
            d["word"], d["wcol"] = word, col

    def _rain(self, d: dict, f: Mapping[str, Any], g: Any) -> None:
        unit = str(f.get("rain_unit") or "mm")[:8]
        inch = unit.lower().startswith("in")
        today, rate = g("rain_today"), g("rain_rate")
        to_mm = 25.4 if inch else 1.0
        steps = RAIN_STEPS_IN if inch else RAIN_STEPS_MM
        full = float(self.o.get("max") or next((s for s in steps if (today or 0) <= s), steps[-1]))
        d.update(today=_round(today, 2), rate=_round(rate, 2), unit=unit, full=full, to_mm=to_mm)
        if rate is not None:
            band, col = G.rain_band(rate * to_mm)
            d["band"], d["bcol"] = band, col
            d["drops"] = 0 if rate <= 0 else 3 if rate * to_mm < 2.6 else 6 if rate * to_mm < 7.7 else 10
        hist = wx.get(f, "rain_history")
        if isinstance(hist, list) and hist:
            vals = [max(0.0, v) for v in (WW.num(x) for x in hist) if v is not None]
            n = 24
            if len(vals) > n:                              # sums of equal chunks, newest last
                size = len(vals) / n
                vals = [sum(vals[int(i * size):int((i + 1) * size)]) for i in range(n)]
            d["hours"] = tuple(round(v, 2) for v in vals)

    # ---- PixelBox -----------------------------------------------------------------------------------------------

    def pixel_state(self, view: SourceView | None, env: Any, now: float) -> Any:
        if self.pixels == "off" or view is None:
            return None
        d = self.values(view)
        return (self.kind, tuple(sorted(d.items())), env.fg, env.bg, env.accent)

    def pixel_motion(self, view: SourceView | None, env: Any, now: float) -> float:
        fps = MOTION_FPS.get(self.kind, 0.0)
        if not fps or view is None:
            return 0.0
        if self.kind == "lightning":
            self._asked = now           # motion runs: the pulse may show its bright frame (render_pixels)
            return fps if self._pulsing(view, now) is not None else 0.0
        if self.kind == "precip":
            self._asked = now
            return fps if self._rain_start(view, now) is not None else 0.0
        d = self.values(view)
        if self.kind == "rain_gauge":
            return fps if d.get("drops") else 0.0
        return fps if d.get("speed") and not d.get("calm") and d.get("ms") is not None else 0.0

    def _rain_start(self, view: SourceView | None, now: float) -> int | None:
        """The frame (0 or 1) of the flash of rain that began while the source was shown: from dry (seen within
        ``RAIN_LOOK_S``) to wet, where wet is a rate above 0 or the source's ``raining`` (the Tempest's rain-start
        event). A first look at a wet source never flashes; the flash lasts ``RAIN_START_S`` on the pump's clock."""
        if view is None or not WW.is_live(view, float(self.o.get("stale") or WW.STALE_OBS)):
            return None
        rate = _f(wx.get(view.facts, "rain_rate"))
        raining = view.facts.get("raining")
        if rate is None and not isinstance(raining, bool):
            return None
        wet = (rate is not None and rate > 0) or raining is True
        with _rain_seen_lock:
            if len(_rain_seen) > 64:
                _rain_seen.clear()
            last, prev, t = _rain_seen.get(self.source, (None, None, None))
            if not wet:
                t = None
            elif prev is False and last is not None and 0.0 <= now - last <= RAIN_LOOK_S:
                t = now
            if last is None or now >= last:          # (several pumps share it: keep the latest look)
                _rain_seen[self.source] = (now, wet, t)
        if t is None or not wet:
            return None
        age = now - t
        return int(age * 2) % 2 if 0 <= age < RAIN_START_S else None

    def _pulsing(self, view: SourceView | None, now: float) -> int | None:
        """The frame (0 or 1) of the pulse of a new strike, None when there is none: a strike seen for the first time
        within ``PULSE_NEW_S`` of its time pulses for ``PULSE_S`` seconds of the pump's clock."""
        if view is None or not WW.is_live(view, float(self.o.get("stale") or WW.STALE_OBS)):
            return None
        ts = _f(wx.get(view.facts, "lightning_time"))
        if ts is None:
            return None
        if self._pulse is None or self._pulse[0] != ts:
            self._pulse = (ts, now - PULSE_S) if view.now - ts >= PULSE_NEW_S else (ts, now)
        age = now - self._pulse[1]
        return int(age * 2) % 2 if 0 <= age < PULSE_S else None

    def render_pixels(self, view: SourceView | None, env: Any, w: int, h: int, now: float) -> Any:
        d = self.values(view)
        pal = G.Pal(env.fg, env.bg, env.accent)
        k = self.kind
        if k == "wind_rose":
            return GX.wind_rose(w, h, d, pal)
        if k == "wind_trace":
            return GX.wind_trace(w, h, d, pal)
        if k == "lightning":
            # the bright frame only while motion runs (a display with ``motion: off`` never asks pixel_motion): a
            # still picture drawn on a data change must not keep the pulse's frame
            pulse = self._pulsing(view, now) if 0.0 <= now - self._asked < 1.5 else None
            return GX.lightning(w, h, d, pal, pulse)
        if k == "precip":
            pulse = self._rain_start(view, now) if 0.0 <= now - self._asked < 1.5 else None
            return GX.precip_gauge(w, h, d, pal, pulse)
        if k == "comfort":
            return GX.comfort_chart(w, h, d, pal)
        if k == "air_quality":
            return GX.air_quality(w, h, d, pal)
        if k == "light_gauge":
            return GX.light_gauge(w, h, d, pal)
        if k == "sky_strip":
            return GX.sky_strip(w, h, d, pal)
        if k == "today":
            return GX.today_tile(w, h, d, pal)
        if k == "sun_arc":
            return GX.sun_arc(w, h, d, pal)
        if k == "forecast_strip":
            return GX.forecast_strip(w, h, d, pal)
        if k == "wind_compass":
            return G.compass(w, h, d, pal)
        if k == "thermometer":
            return G.thermometer(w, h, d, pal)
        if k == "wind_sock":
            return G.windsock(w, h, d, pal, now)
        if k == "barometer":
            return G.barometer(w, h, d, pal)
        if k == "humidity":
            return G.humidity(w, h, d, pal)
        if k == "rain_gauge":
            return G.rain_gauge(w, h, d, pal, now)
        if k == "uv_meter":
            return G.uv_meter(w, h, d, pal)
        return G.anemometer(w, h, d, pal, self._phase(env.source, d, now))

    def _phase(self, source: str, d: Mapping[str, Any], now: float) -> float:
        """The rotor angle: integrated over time, so a change of speed changes the rate and never the angle."""
        kt = d.get("kt")
        rate = 0.0 if kt is None or d.get("calm") else min(MAX_STEP * MOTION_FPS["anemometer"],
                                                           55.0 * math.log1p(kt) * 1.4) if d.get("bft", 0) < 8 else 300.0
        key = (source, self.kind)
        with _phase_lock:
            if len(_phases) > 64:
                _phases.clear()
            t0, ph0, r0 = _phases.get(key, (now, 0.0, rate))
            ph = (ph0 + r0 * max(0.0, now - t0)) % 360.0
            if r0 != rate or key not in _phases:
                _phases[key] = (now, ph, rate)
            return ph

    # ---- text -----------------------------------------------------------------------------------------------------

    def render(self, view: SourceView | None, canvas: Canvas, caps: TermProfile) -> None:
        if self.kind == "wind_compass":
            WW.draw_wind_view(canvas, view, self.o)
            return
        if self.kind == "forecast_strip":
            WW.draw_forecast_view(canvas, view, self.o, view.now if view is not None else 0.0)
            return
        if self.kind == "sun_arc":
            d = self.values(view)
            facts = view.facts if view is not None else {}
            o = {"sunrise": "sunrise_ts" if facts.get("sunrise_ts") is not None else "sunrise",
                 "sunset": "sunset_ts" if facts.get("sunset_ts") is not None else "sunset", **self.o}
            WW.draw_suntimes_view(canvas, view, o, view.now if view is not None else 0.0)
            if canvas.h >= 5 and d.get("moon") is not None and d["live"]:
                times = "".join(f" {lab} {d[key] // 60 % 24:02d}:{d[key] % 60:02d}"
                                for lab, key in (("rise", "moonrise"), ("set", "moonset")) if d.get(key) is not None)
                txt = f"moon {d['moon_name']} {d['moon'] * 100:.0f}%{times}"
                if len(txt) > canvas.w:                       # narrow: the times win over the phase's name
                    txt = f"moon {d['moon'] * 100:.0f}%{times}"
                canvas.text(0, 3, txt, W.C_DIM, max_w=canvas.w)
            return
        d = self.values(view)
        {"wind_rose": _t_rose, "wind_trace": _t_trace, "lightning": _t_lightning, "thermometer": _t_thermo, "wind_sock": _t_sock, "barometer": _t_baro, "humidity": _t_humid,
         "comfort": _t_comfort, "air_quality": _t_air, "light_gauge": _t_light, "sky_strip": _t_sky, "precip": _t_precip, "today": _t_today,
         "rain_gauge": _t_rain, "uv_meter": _t_uv, "anemometer": _t_anemo}[self.kind](canvas, d, caps)


def make(kind: str):  # noqa: ANN201
    """A ``WxBox`` factory for one kind."""
    return lambda options=None: WxBox(kind, options)


# ---- text versions ---------------------------------------------------------------------------------------------

NO = "---"


def _s(v: float | None, digits: int = 0) -> str:
    return NO if v is None else WW.fmt_num(v, digits)


def _bar(canvas: Canvas, x: int, y: int, w: int, frac: float | None, fg: int, marks: Mapping[int, str] | None = None) -> None:
    """A horizontal bar of ``w`` cells filled to ``frac`` (0..1), a mark glyph at cell positions in ``marks``."""
    full, light = canvas.glyphs.shades[-1], canvas.glyphs.shades[1]
    n = 0 if frac is None else round(max(0.0, min(1.0, frac)) * w)
    for i in range(w):
        canvas.text(x + i, y, full if i < n else light, fg if i < n else W.C_DIM)
    for i, ch in (marks or {}).items():
        if 0 <= i < w:
            canvas.text(x + i, y, ch, W.C_WHITE, bold=True)


def _vtube(canvas: Canvas, frac: float | None, fg: int, x: int = 0, width: int = 2) -> None:
    """A vertical tube in the first columns, filled from the bottom (eighths on a profile that has them)."""
    h = canvas.h
    full, light, spark = canvas.glyphs.shades[-1], canvas.glyphs.shades[1], canvas.glyphs.spark
    cells = 0.0 if frac is None else max(0.0, min(1.0, frac)) * h
    whole = int(cells)
    part = cells - whole
    for r in range(h):
        y = h - 1 - r
        if r < whole:
            ch, c = full, fg
        elif r == whole and part > 0.1:
            ch, c = (spark[min(len(spark) - 1, int(part * len(spark)))], fg) if len(spark) >= 8 else (canvas.glyphs.shades[2], fg)
        else:
            ch, c = light, W.C_DIM
        canvas.text(x, y, ch * width, c)


def _big(canvas: Canvas, x: int, y: int, text: str, fg: int, w: int, h: int, caps: TermProfile) -> int:
    """The big digits when they fit; the height used (0 when only a bold line fits: drawn on ``y``)."""
    k, st = bignum.fit_best(text, w, h, caps.glyphs, 4)
    if k:
        bw, bh = bignum.big_size(text, caps.glyphs, k, st)
        bignum.big_number(canvas, x, y, text, fg, k, style=st)
        return bh
    canvas.text(x, y, text, fg, bold=True, max_w=w)
    return 0


def _t_thermo(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    w, h = canvas.w, canvas.h
    t, unit = d["temp"], "°" + d["unit"]
    col = temp_colour(t, "F" if d["fahr"] else "C") if t is not None else W.C_DIM
    frac = None if t is None else (t - d["lo"]) / (d["hi"] - d["lo"])
    _vtube(canvas, frac, col)
    x = 3
    num = _s(t, 1)
    y = 1
    canvas.text(x, 0, f"{num}{unit if t is not None else ''}", col, bold=True, max_w=w - x)
    if h >= 9 and w - x >= 14:
        k, st = bignum.fit_best(num, w - x - len(unit) - 1, h - 4, caps.glyphs, 4)
        if k:
            canvas.fill(x, 0, w - x, 1)
            bw, bh = bignum.big_size(num, caps.glyphs, k, st)
            bignum.big_number(canvas, x, 0, num, col, k, style=st)
            canvas.text(x + bw + 1, 0, unit, col, bold=True)
            y = bh + 1
    lines = []
    if d["feels"] is not None or d["dew"] is not None:
        lines.append(f"feels {_s(d['feels'], 1)}  dew {_s(d['dew'], 1)}")
    if d["high"] is not None or d["low"] is not None:
        up, dn = ("▲", "▼") if caps.glyphs.arrows else ("^", "v")
        lines.append(f"{up}{_s(d['high'], 0)} {dn}{_s(d['low'], 0)}")
    for i, ln in enumerate(lines):
        if y + i < h:
            canvas.text(x, y + i, ln, W.C_GREY if d["live"] else W.C_DIM, max_w=w - x)


def _t_sock(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    w = canvas.w
    kt = d["kt"]
    lit = 0 if kt is None else min(5, int(kt / 3))
    canvas.text(0, 0, caps.glyphs.bullet, W.C_WHITE)
    full, limp = caps.glyphs.shades[-1], caps.glyphs.shades[1]
    for i in range(5):
        if kt is not None and i < lit or (kt is not None and kt >= 15):
            canvas.text(1 + i * 2, 0, full * 2, W.C_RED if i % 2 == 0 else W.C_WHITE)
        else:
            canvas.text(1 + i * 2, 0, limp * 2, W.C_DIM)
    arrow = "→" if caps.glyphs.arrows else ">"
    word = ("calm" if d["calm"] else f"{d['point']} {arrow} {d['to']}") if d.get("point") or d["calm"] else ""
    canvas.text(12, 0, f"{_s(d['speed'], 0)} {d['unit']}  {word}".rstrip(), W.C_WHITE if d["live"] else W.C_DIM, bold=True, max_w=max(0, w - 12))
    if canvas.h > 1:
        canvas.text(1, 1, f"gust {_s(d['gust'], 0)} · lull {_s(d['lull'], 0)}", W.C_GREY if d["live"] else W.C_DIM, max_w=w - 1)
    if canvas.h > 2 and kt is not None:
        canvas.text(1, 2, f"{d['name']} (Bft {d['bft']})", W.C_DIM, max_w=w - 1)


def _t_baro(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    w = canvas.w
    p = d["p"]
    dig = d["digits"]
    arrows = caps.glyphs.arrows
    sym = {"rise": "↑" if arrows else "^", "fall": "↓" if arrows else "v", "fast": "↓" if arrows else "v", "steady": "="}.get(d.get("dcol"), "")
    col = {"rise": W.C_GREEN, "fall": W.C_AMBER, "fast": W.C_RED}.get(d.get("dcol"), W.C_WHITE) if d["live"] else W.C_DIM
    canvas.text(0, 0, f"{_s(p, dig)} {d['unit']}", W.C_WHITE if p is not None else W.C_DIM, bold=True, max_w=w)
    if d.get("word") and canvas.h > 1:
        canvas.text(0, 1, f"{sym} {d['word'].lower()}", col, max_w=w)
    if canvas.h > 2:
        span = d["hi"] - d["lo"]
        lab = f"{d['lo']:g}"
        lab2 = f"{d['hi']:g}"
        bw = max(0, w - len(lab) - len(lab2) - 2)
        if bw >= 6:
            canvas.text(0, 2, lab, W.C_DIM)
            marks = {}
            if p is not None:
                if d["p3"] is not None:
                    marks[round((d["p3"] - d["lo"]) / span * (bw - 1))] = canvas.glyphs.shades[2]
                marks[round(max(0.0, min(1.0, (p - d["lo"]) / span)) * (bw - 1))] = canvas.glyphs.shades[-1]
            _bar(canvas, len(lab) + 1, 2, bw, None, W.C_DIM, marks)
            canvas.text(len(lab) + bw + 2, 2, lab2, W.C_DIM)
    if canvas.h > 3 and d["delta"] is not None:
        canvas.text(0, 3, f"{d['delta']:+.{dig}f} {d['unit']} / 3 h", W.C_GREY, max_w=w)


def _t_humid(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    w = canvas.w
    rh = d["rh"]
    canvas.text(0, 0, f"{_s(rh, 0)} %", W.C_WHITE if rh is not None else W.C_DIM, bold=True)
    if d["dew"] is not None:
        col = {"good": W.C_GREEN, "warn": W.C_AMBER, "crit": W.C_RED, "cold": W.C_CYAN}.get(d.get("wcol"), W.C_WHITE)
        canvas.text(6, 0, f"dew {d['dew']:.1f}°{d['unit']} {d.get('word', '')}", col, max_w=max(0, w - 6))
    if canvas.h > 1 and w >= 12:
        marks = {round(0.3 * (w - 1)): "[", round(0.6 * (w - 1)): "]"}
        _bar(canvas, 0, 1, w, None if rh is None else rh / 100, W.C_CYAN, marks)
    if canvas.h > 2 and w >= 12:
        canvas.text(0, 2, "0", W.C_DIM)
        canvas.text(max(2, round(0.3 * (w - 1))), 2, "comfort", W.C_GREEN, max_w=w)
        canvas.text(w - 3, 2, "100", W.C_DIM)


def _t_rain(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    w, h = canvas.w, canvas.h
    today, rate = d["today"], d["rate"]
    dig = 2 if d["unit"].lower().startswith("in") else 1          # a tenth of an inch is too coarse
    frac = None if today is None else today / d["full"]
    x = 0
    if h >= 4 and w >= 14:
        _vtube(canvas, frac, W.C_BLUE)
        x = 3
    canvas.text(x, 0, f"{_s(today, dig)} {d['unit']} today", W.C_WHITE if today is not None else W.C_DIM, bold=True, max_w=w - x)
    if h > 1:
        band = d.get("band", "")
        canvas.text(x, 1, f"rate {_s(rate, dig)} {d['unit']}/h", W.C_GREY if rate is not None else W.C_DIM, max_w=w - x)
        if band and rate:
            used = len(f"rate {_s(rate, dig)} {d['unit']}/h") + 1
            canvas.text(x + used, 1, band.upper(), RAIN_TEXT.get(band, W.C_CYAN), bold=True, max_w=max(0, w - x - used))
    hrs = d.get("hours")
    if h > 2 and hrs:
        spark = caps.glyphs.spark
        mx = max(max(hrs), 1e-9)
        line = "".join(spark[min(len(spark) - 1, int(v / mx * (len(spark) - 1) + 0.5))] if v > 0 else spark[0] for v in hrs)
        canvas.text(x, 2, line[-(w - x):], W.C_BLUE, max_w=w - x)


def _t_uv(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    uv = d["uv"]
    col, word = G.uv_band(uv) if uv is not None else (None, "")
    tcol = UV_TEXT[[0, 3, 6, 8, 11].index(max(b for b in (0, 3, 6, 8, 11) if uv >= b))] if uv is not None else W.C_DIM
    canvas.text(0, 0, f"UV {_s(uv, 0)} {word.upper()}", tcol, bold=True, max_w=canvas.w)
    if canvas.h > 1:
        full = caps.glyphs.shades[-1]
        cur = -1 if uv is None else min(10, int(uv))
        for i in range(min(11, canvas.w)):
            b = [0, 3, 6, 8, 11]
            c = UV_TEXT[max(j for j in range(5) if i >= b[j])]
            canvas.text(i, 1, full if i <= cur else caps.glyphs.shades[1], c if i <= cur else W.C_DIM)
    if canvas.h > 2 and d["solar"] is not None:
        canvas.text(0, 2, f"{d['solar']:.0f} W/m2", W.C_GREY, max_w=canvas.w)


def _t_anemo(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    w = canvas.w
    b = d["bft"]
    live = d["speed"] is not None
    col = BFT_TEXT[b] if live else W.C_DIM
    canvas.text(0, 0, f"Bft {b}  {d['name']}" if live else f"Bft {NO}", col, bold=True, max_w=w)
    if canvas.h > 1:
        bw = min(13, max(0, w - 12))
        if bw >= 6:
            _bar(canvas, 0, 1, bw, (b + 1) / 13 if live else None, col)
        canvas.text(bw + 1 if bw >= 6 else 0, 1, f"{_s(d['speed'], 1 if (d['speed'] or 0) < 10 else 0)} {d['unit']}".rstrip(), W.C_WHITE if live else W.C_DIM, max_w=max(0, w - bw - 1))


# ---- set 2 text versions (#565) ----------------------------------------------------------------------------------


def _spark(caps: TermProfile, v: float, top: float) -> str:
    sp = caps.glyphs.spark
    if v <= 0 or top <= 0:
        return sp[0]
    return sp[min(len(sp) - 1, int(v / top * (len(sp) - 1) + 0.5))]


def _t_rose(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    w = canvas.w
    petals = d["petals"]
    if not petals:
        canvas.text(0, 0, f"wind rose {NO}", W.C_DIM, max_w=w)
        return
    canvas.text(0, 0, f"{d['dom']} {d['share']}% of {d['n']} samples", W.C_WHITE if d["live"] else W.C_DIM, bold=True, max_w=w)
    if canvas.h > 1:
        m = len(petals)
        cw = max(1, min(4, w // m))
        tot = [sum(p) for p in petals]
        top = max(tot)
        for i, t in enumerate(tot):
            canvas.text(i * cw, 1, _spark(caps, t, top) * max(1, cw - (1 if cw > 1 else 0)), W.C_CYAN, max_w=max(0, w - i * cw))
        if canvas.h > 2:
            for lab, i in (("N", 0), ("E", m // 4), ("S", m // 2), ("W", 3 * m // 4)):
                canvas.text(i * cw, 2, lab, W.C_GREY, max_w=max(0, w - i * cw))
    if canvas.h > 3:
        canvas.text(0, 3, d["window"], W.C_DIM, max_w=w)


def _t_trace(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    w = canvas.w
    dirs, speeds = d["dirs"], d["speeds"]
    if not any(v is not None for v in dirs):
        canvas.text(0, 0, f"wind direction {NO}", W.C_DIM, max_w=w)
        return
    head = f"{d.get('point', NO)} {d['dir']:.0f}°  {_s(d['speed'], 0)} {d['unit']}" if d["dir"] is not None else "direction history"
    canvas.text(0, 0, head, W.C_WHITE if d["live"] else W.C_DIM, bold=True, max_w=w)
    if canvas.h > 1:
        sel = dirs[-w:]                                           # newest last, one cell each
        for x, v in enumerate(sel):
            if v is not None:
                canvas.text(x, 1, "NESW"[int((v + 45) // 90) % 4], W.C_GREY)
    if canvas.h > 2 and speeds:
        vals = [v for v in speeds if v is not None]
        top = max(vals) if vals else 0
        canvas.text(0, 2, "".join(_spark(caps, v or 0, top) for v in speeds[-w:]), W.C_CYAN, max_w=w)
    if canvas.h > 3:
        canvas.text(0, 3, f"-{d['hours']:g} h ... now" if d.get("hours") else "... now", W.C_DIM, max_w=w)


def _t_lightning(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    w = canvas.w
    n, last, unit = d["n"], d["last"], d["unit"]
    col = (W.C_DIM, W.C_AMBER, W.C_AMBER, W.C_RED)[d["sev"]] if d["live"] else W.C_DIM
    bolt = "*"
    if n is None and last is None and not d["bands"]:
        canvas.text(0, 0, f"{bolt} lightning {NO}", W.C_DIM, max_w=w)
        return
    line = f"{bolt} {_s(n, 0)} strikes/1 h"
    if last is not None:
        line += f", last {last:g} {unit}"
        if d["ago"] is not None:
            line += f" {d['ago']} min ago" if d["ago"] < 90 else f" {d['ago'] // 60} h ago"
    elif d["n3"] == 0:
        line += ", none in 3 h"
    canvas.text(0, 0, line, col, bold=True, max_w=w)
    bands = d["bands"]
    if canvas.h > 1 and bands:
        top = max(bands)
        cw = max(1, min(6, (w - 8) // len(bands)))
        for i, c in enumerate(bands):
            canvas.text(i * cw, 1, _spark(caps, c, top) * cw, W.C_AMBER if c else W.C_DIM, max_w=max(0, w - i * cw))
        if canvas.h > 2:
            for i, e in enumerate(d["edges"]):
                x = (i + 1) * cw - len(f"{e:g}")
                canvas.text(max(0, x), 2, f"{e:g}", W.C_DIM, max_w=max(0, w - max(0, x)))
            canvas.text(len(bands) * cw + 1, 1, unit, W.C_DIM, max_w=max(0, w - len(bands) * cw - 1))


def _t_light(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    lux = d["lux"]
    canvas.text(0, 0, f"{d['word'] or NO}  {'~' if d['est'] else ''}{_s(lux, 0)} lux", W.C_AMBER if lux and lux >= 400 else W.C_CYAN if lux is not None else W.C_DIM,
                bold=True, max_w=canvas.w)
    if canvas.h > 1:
        _bar(canvas, 0, 1, min(canvas.w, 30), None if lux is None else GX.light_frac(lux), W.C_AMBER)
    if canvas.h > 2:
        canvas.text(0, 2, f"solar {_s(d['solar'], 0)} W/m2", W.C_GREY, max_w=canvas.w)


def _t_sky(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    cloud = d["cloud"]
    canvas.text(0, 0, f"{d['cword'] or NO} {_s(cloud, 0)}%", W.C_WHITE if cloud is not None else W.C_DIM, bold=True, max_w=canvas.w)
    if canvas.h > 1:
        _bar(canvas, 0, 1, min(canvas.w, 24), None if cloud is None else cloud / 100.0, W.C_GREY)
    if canvas.h > 2:
        vis = d["vis"]
        col = W.C_DIM if vis is None else W.C_RED if vis < 1 else W.C_AMBER if vis < 5 else W.C_GREEN
        canvas.text(0, 2, f"visibility {d['vtext'] or NO} {d['vword']}", col, max_w=canvas.w)


def _t_precip(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    wet = d["kind"] != "none"
    col = RAIN_TEXT.get(d["band"], W.C_BLUE) if wet else W.C_DIM
    canvas.text(0, 0, f"{d['word'] or NO}" + (f"  {d['rate']:g} {d['unit']}/h {d['band']}" if d["rate"] is not None and wet else ""),
                col, bold=True, max_w=canvas.w)
    if canvas.h > 1 and d["next"]:
        canvas.text(0, 1, d["next"], W.C_CYAN, max_w=canvas.w)


def _t_today(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    w = canvas.w
    canvas.text(0, 0, f"Today {d['cond']}".strip(), W.C_WHITE, bold=True, max_w=w)
    if canvas.h > 1:
        t = _s(d["temp"], 0)
        canvas.text(0, 1, f"now {t}  high {_s(d['hi'], 0)}  low {_s(d['lo'], 0)} {d['unit']}", W.C_AMBER, max_w=w)
    if canvas.h > 2:
        bits = ([] if d["pop"] is None else [f"{d['pop']:.0f}%"]) + ([] if d["rain"] is None else [f"{d['rain']:g} {d['rain_unit']}"])
        canvas.text(0, 2, "rain " + (" ".join(bits) or NO), W.C_BLUE, max_w=w)
    if canvas.h > 3 and d["rise"] is not None and d["set"] is not None:
        canvas.text(0, 3, f"sun {d['rise'] // 60 % 24:02d}:{d['rise'] % 60:02d}-{d['set'] // 60 % 24:02d}:{d['set'] % 60:02d}", W.C_DIM, max_w=w)


def _t_comfort(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    w = canvas.w
    tone = {"good": W.C_GREEN, "warn": W.C_AMBER, "crit": W.C_RED, "cold": W.C_CYAN}.get(d.get("tone"), W.C_DIM)
    t, rh = d["temp"], d["rh"]
    head = f"{d['word'] or NO}  {_s(t, 0)}°{d['unit']} {_s(rh, 0)}%" if t is not None or rh is not None else f"comfort {NO}"
    canvas.text(0, 0, head, tone if d["live"] else W.C_DIM, bold=True, max_w=w)
    if canvas.h > 1:
        canvas.text(0, 1, f"dew {_s(d['dew'], 0)}°  feels {_s(d['feels'], 0)}°", W.C_GREY, max_w=w)
    if canvas.h > 2 and w >= 12:
        marks = {round(0.3 * (w - 1)): "[", round(0.6 * (w - 1)): "]"}
        _bar(canvas, 0, 2, w, None if rh is None else rh / 100, W.C_CYAN, marks)


def _t_air(canvas: Canvas, d: Mapping[str, Any], caps: TermProfile) -> None:
    w = canvas.w
    aqi = d["aqi"]
    if aqi is None and not d["gases"] and not d["pollen"]:
        canvas.text(0, 0, f"air quality {NO}", W.C_DIM, max_w=w)
        return
    col = (W.C_GREEN, W.C_AMBER, W.C_AMBER, W.C_RED, W.C_MAGENTA, W.C_MAGENTA)[d["level"]] if aqi is not None else W.C_DIM
    canvas.text(0, 0, f"AQI {_s(aqi, 0)} {d['word']}".strip(), col if d["live"] else W.C_DIM, bold=True, max_w=w)
    if canvas.h > 1 and d["gases"]:
        canvas.text(0, 1, "  ".join(f"{lab} {_s(v, 0)}" for lab, v, _ in d["gases"]), W.C_GREY, max_w=w)
    if canvas.h > 2 and d["pollen"]:
        canvas.text(0, 2, "pollen " + "  ".join(f"{lab} {'*' * lev or '-'}" for lab, _, lev in d["pollen"]), W.C_AMBER, max_w=w)
