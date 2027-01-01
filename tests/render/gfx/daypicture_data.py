"""An invented week for "The day as a picture" (#827): the numbers of each day are seeded by its date, the incidents go
into a real incident timeline, at an invented place. Tuesday 22 December 2026, 14:27 UTC."""
from __future__ import annotations

import math
import random
from datetime import date, datetime, timedelta, timezone

from ttywall.core import astro
from ttywall.core import daylog as DL
from ttywall.core.daypictureopts import ROLES
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.core.timeline import CRIT, STALE, WARN, Timeline
from ttywall.render import gfx

UTC = timezone.utc
NOW = datetime(2026, 12, 22, 14, 27, tzinfo=UTC).timestamp()
HOME = (47.0, 0.0)          # invented
KEY = "weather|UTC"


def _smooth(rng: random.Random, n: int = 4):
    ph = [(rng.uniform(0, 6.28), rng.uniform(0.6, 1.0) / (k + 1), rng.choice([1, 2, 3, 5, 7])) for k in range(n)]
    return lambda h: sum(a * math.sin(h / 24 * 6.2832 * f + p) for p, a, f in ph) / 1.6


def day(d: date, t_mean: float, t_amp: float, cloud: float, wind: float, rain=(), nodata=(), messages=(),
        wind_peak=None, clear=()) -> DL.Day:
    rng = random.Random(d.toordinal())
    n_t, n_c, n_w, n_u = _smooth(rng), _smooth(rng, 5), _smooth(rng, 5), _smooth(rng, 6)
    out = DL.Day()
    for i in range(DL.SLOTS):
        h = i / 12
        out.ran[i] = 1
        if any(_slot(a) <= i <= _slot(b) for a, b in nodata):
            continue
        when = datetime(d.year, d.month, d.day, tzinfo=UTC) + timedelta(minutes=5 * i + 2.5)
        alt = astro.sun_altitude(HOME[0], HOME[1], astro.sun_point(when.timestamp()))
        cl = max(0.0, min(1.0, cloud + 0.35 * n_c(h)))
        for a, b, v in clear:
            if a <= h < b:
                cl = max(0.0, min(1.0, v + 0.12 * n_c(h * 3)))
        r = 0.0
        for a, b, rate in rain:
            if a <= h < b:
                r = rate * (0.55 + 0.45 * math.sin((h - a) / (b - a) * math.pi)) * (0.7 + 0.5 * abs(n_c(h * 5)))
                cl = max(cl, 0.9)
        t = t_mean + t_amp * math.cos((h - 15) / 24 * 6.2832) * (1 - 0.45 * cl) + 0.8 * n_t(h * 2) - (1.2 if r else 0)
        w = max(0.0, wind * (1 + 0.6 * n_w(h))
                + (wind_peak[1] * math.exp(-((h - wind_peak[0]) / 2.6) ** 2) if wind_peak else 0))
        sun = 6.5 * max(0.0, math.sin(math.radians(alt))) ** 1.15 * (1 - 0.86 * cl ** 1.4) if alt > 0 else 0.0
        use = (0.32 + 1.5 * math.exp(-((h - 7.1) / .7) ** 2) + 1.1 * math.exp(-((h - 12.6) / .5) ** 2)
               + 2.3 * math.exp(-((h - 19.2) / 1.3) ** 2) + 0.25 * abs(n_u(h * 6)))
        for role, v in zip(ROLES, (t, w, 100 * cl, r, sun, use)):
            out.values[role][i] = round(v * DL.SCALE[role])
    out.messages = {_slot(m) for m in messages}
    return out


def _slot(hm: str) -> int:
    h, m = hm.split(":")
    return (int(h) * 60 + int(m)) // 5


def days() -> dict[str, DL.Day]:
    made = [
        day(date(2026, 12, 22), 0.5, 3.0, 0.25, 9, clear=[(0, 9.5, 0.08), (12.5, 24, 0.85)], messages=["12:00"]),
        day(date(2026, 12, 21), 3.0, 2.2, 0.7, 16, rain=[(4.5, 9.5, 2.6), (16, 17.5, 0.9)], wind_peak=(7, 22),
            clear=[(19, 24, 0.1)], messages=["08:15", "17:40"]),
        day(date(2026, 12, 20), -2.0, 3.5, 0.1, 5, messages=["10:30"]),
        day(date(2026, 12, 19), -1.0, 2.0, 0.9, 12, rain=[(9, 20, 1.8)]),
        day(date(2026, 12, 18), 4.0, 2.0, 0.8, 30, wind_peak=(15, 26), rain=[(13, 18, 5.0)],
            nodata=[("15:10", "16:20")]),
        day(date(2026, 12, 17), 6.0, 3.0, 0.45, 14),
        day(date(2026, 12, 16), 5.0, 4.0, 0.2, 8, clear=[(11, 16, 0.6)], messages=["09:00", "18:30"]),
    ]
    dates = ["2026-12-22", "2026-12-21", "2026-12-20", "2026-12-19", "2026-12-18", "2026-12-17", "2026-12-16"]
    return dict(zip(dates, made))


INCIDENTS = (("ups-rack", WARN, "2026-12-22 09:10", "2026-12-22 09:45"),
             ("wan", WARN, "2026-12-21 06:40", "2026-12-21 07:05"),
             ("node1", WARN, "2026-12-21 15:20", "2026-12-21 15:30"),
             ("node2", CRIT, "2026-12-19 13:00", "2026-12-19 14:10"),
             ("weather", STALE, "2026-12-18 15:10", "2026-12-18 16:20"))


def timeline(rows=INCIDENTS) -> Timeline:
    tl = Timeline()
    for sid, level, a, b in sorted(rows, key=lambda r: r[2]):
        ta, tb = (datetime.fromisoformat(x).replace(tzinfo=UTC).timestamp() for x in (a, b))
        tl.observe(sid, level, ta)
        tl.observe(sid, 0, tb)
    return tl


def log(kept: dict[str, DL.Day] | None = None) -> DL.DayLog:
    out = DL.DayLog()
    out.logs[KEY] = days() if kept is None else kept
    return out


def record(now: float = NOW, kept: dict[str, DL.Day] | None = None, rows=INCIDENTS, tz: str = "UTC"):
    return log(kept).record(KEY, tz, timeline(rows), now)


def view(state: SourceState = SourceState.FRESH, now: float = NOW) -> SourceView:
    facts = {"temperature": 2.0, "temp_unit": "°C", "wind": 11.0, "wind_unit": "km/h", "precipitation": 0.0,
             "rain_unit": "mm", "rain_today": 0.0, "cloud_cover": 85}
    return SourceView("weather", (), facts, SourceStatus(state=state, last_ok=now - 30), now)


def picture(now: float = NOW, w: int = 1920, h: int = 1080, *, state: SourceState = SourceState.FRESH,
            kept: dict[str, DL.Day] | None = None, rows=INCIDENTS, home=HOME, **options):
    sc = gfx.make_scene("daypicture", w, h, fmt="xrgb8888", source="weather", **{"tz": "UTC", **options})
    sc.set_data(view(state, now))
    sc.set_record(record(now, kept, rows, options.get("tz", "UTC")))
    sc.set_home(home)
    return sc.render(now)


def storm() -> tuple[dict[str, DL.Day], tuple]:
    kept = days()
    kept["2026-12-21"] = day(date(2026, 12, 21), 0.5, 1.6, 0.92, 26, wind_peak=(18.5, 36), rain=[(11, 23.9, 5.5)],
                             messages=["12:05", "17:45", "19:10"], nodata=[("17:45", "18:35")])
    rows = (("wan", WARN, "2026-12-21 14:20", "2026-12-21 14:50"), ("ups-rack", CRIT, "2026-12-21 17:40", "2026-12-21 19:05"),
            ("node1", WARN, "2026-12-21 21:10", "2026-12-21 21:25"))
    return kept, rows
