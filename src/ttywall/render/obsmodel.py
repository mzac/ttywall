"""What the observatory page shows (#802), read from the facts and items of an ``observatory`` source. Hashable, so a
card is drawn again only when what it shows changes. Pure: no Pillow, no I/O.

Severity is the source's: a card or tile is tinted only by an item the source published. The ``sequence.*``,
``frame.*`` and ``target.*`` facts are read when a source publishes them; the Alpaca and PHD2 adapters do not."""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ttywall.core.skycalc import separation

ORDER = ("crit", "unknown", "warn", "info", "ok")       # worst first
GRAPH_MAX_S = 600
# degrees within which an object of the sky source names the telescope's target; the Moon is wide and near
NEAR_DEG, NEAR_MOON_DEG = 1.0, 1.5
COMPASS = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")


@dataclass(frozen=True)
class Mount:
    state: str                              # tracking | slewing | parked | idle | disconnected | unreachable
    alt: float | None = None
    az: float | None = None
    ra: float | None = None
    dec: float | None = None
    h: float | None = None                  # hour angle, hours; only while it tracks
    pier: str = ""
    rate: str = ""
    meridian_min: int | None = None         # minutes until the meridian, negative: past it
    meridian_at: str = ""
    target: str = ""
    target_note: str = ""
    level: str = "ok"


@dataclass(frozen=True)
class Guide:
    present: bool                           # a guider is configured
    down: bool = False                      # ... and cannot be reached
    state: str = ""
    settling: bool = False
    unit: str = "arcsec"
    total: float | None = None
    ra: float | None = None
    dec: float | None = None
    samples: int = 0
    dithers: int = 0
    lost: int = 0
    lost_for: int | None = None
    level: str = "ok"
    span: int = 120                         # seconds the graph covers
    history: tuple[tuple[float, float, float, int], ...] = ()      # (seconds before the newest publish, ra, dec, mark)


@dataclass(frozen=True)
class Tile:
    kind: str                               # camera | focuser | filter | dome | ... : chooses nothing but the glyph
    label: str
    value: str
    sub: str = ""
    level: str = "ok"
    good: bool = False                      # a tick: the device says all is well


@dataclass(frozen=True)
class Sequence_:
    name: str
    index: int | None
    total: int | None
    filter: str
    elapsed: int | None
    exposure: int | None
    ends_at: str
    left_min: int | None
    meridian_left_min: int | None
    rows: tuple[tuple[str, int, int, int | None], ...]     # filter, done, planned, seconds


@dataclass(frozen=True)
class Frame:
    note: str
    hfr: float | None
    stars: int | None
    background: int | None
    history: tuple[float, ...]


@dataclass(frozen=True)
class Model:
    reason: str                             # "" = current data; else why nothing can be said
    source: str
    clock: str
    weekday: str
    date: str
    tz: str
    age: int | None = None
    mount: Mount | None = None              # None: there is no telescope to show
    guide: Guide = Guide(False)
    tiles: tuple[Tile, ...] = ()
    alpaca_down: bool = False
    sequence: Sequence_ | None = None
    frame: Frame | None = None
    alarms: tuple[tuple[str, str], ...] = ()
    word: str = ""                          # ``reason`` in a few words, for the header
    sky: tuple[tuple[str, str, int, int], ...] = ()        # (name, moon | planet, alt, az) of the sky source
    sky_note: str = ""                      # why a named sky source shows nothing


def num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        return None
    return float(v)


def whole(v: Any) -> int | None:
    n = num(v)
    return None if n is None else int(round(n))


def text(v: Any, limit: int = 40) -> str:
    if not isinstance(v, str):
        return ""
    return " ".join("".join(c if c.isprintable() else " " for c in v[:4 * limit]).split())[:limit]


def compass(az: float) -> str:
    return COMPASS[int((az % 360 + 22.5) // 45) % 8]


def duration(minutes: int) -> str:
    m = abs(int(minutes))
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d}"


def hm(t: datetime, twelve: bool) -> str:
    if twelve:
        return f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"
    return f"{t.hour:02d}:{t.minute:02d}"


def _zone(tz: str) -> Any:
    try:
        return ZoneInfo(tz)
    except (KeyError, ValueError, OSError):
        return timezone.utc


def _level(levels: dict[str, str], *keys: str) -> str:
    return min((levels.get(k, "ok") for k in keys), key=ORDER.index, default="ok")


def _dots(view: Any) -> list[dict[str, Any]] | None:
    """What the sky source says is above the horizon; None when it has nothing current to say."""
    if view is None or view.status.state.value != "fresh":
        return None
    raw = view.facts.get("sky")
    if not isinstance(raw, (list, tuple)):
        return None
    return [d for d in raw[:80] if isinstance(d, dict) and d.get("kind") in ("moon", "planet", "target")]


def nearest(view: Any, ra_hours: float, dec: float) -> tuple[str, str]:
    """``(name, note)`` of the sky source's object closest to where the telescope points, ("", "") when none is
    close."""
    best: tuple[float, dict[str, Any]] | None = None
    for d in _dots(view) or ():
        ra, de = num(d.get("ra")), num(d.get("dec"))
        if ra is None or de is None:
            continue
        sep = separation(ra_hours * 15, dec, ra, de)
        if sep <= (NEAR_MOON_DEG if d["kind"] == "moon" else NEAR_DEG) and (best is None or sep < best[0]):
            best = sep, d
    if best is None:
        return "", ""
    d = best[1]
    name = text(d.get("name"))
    if d["kind"] != "target":
        return ("Moon", "") if d["kind"] == "moon" else (name, "planet")
    rows = view.facts.get("targets")
    for row in rows if isinstance(rows, (list, tuple)) else ():
        if isinstance(row, dict) and row.get("id") == d.get("name"):
            kind = " in ".join(b for b in (text(row.get("type")), text(row.get("const"))) if b)
            return name, "  ·  ".join(b for b in (text(row.get("name")), kind) if b)
    return name, ""


def build(view: Any, t: float, *, tz: str = "UTC", hour_format: str = "24h", source: str = "", sky_source: str = "",
          sky_view: Any = None) -> Model:
    zone, twelve = _zone(tz), hour_format == "12h"
    now = datetime.fromtimestamp(t, zone)
    base = dict(source=text(view.source_id if view is not None else source), clock=hm(now, twelve),
                weekday=now.strftime("%A"), date=f"{now.day} {now.strftime('%B %Y')}", tz=text(tz, 32))
    if view is None:
        return Model("there is no source with this id", word="source not found", **base)
    last = view.status.last_ok
    age = None if last is None else max(0, int((t - last) // 5) * 5)
    state = view.status.state.value
    if state != "fresh" or last is None:
        word = {"auth_failed": "sign-in failed", "failed": "the source cannot be read"}.get(state, "data is stale")
        if last is None and state == "stale":
            return Model("waiting for the first data", word="waiting for data", age=age, **base)
        return Model(word, word=word.removeprefix("the "), age=age, **base)
    f = view.facts
    if not any(str(k).startswith("adapters.") for k in f):
        return Model("this is not an observatory source", word="not an observatory source", age=age, **base)
    elapsed = max(0.0, t - last)
    levels = {i.key: i.severity.label for i in view.items}
    alpaca_down = f.get("adapters.alpaca") == "down"

    def at(epoch: float) -> str:
        try:
            return hm(datetime.fromtimestamp(epoch, zone), twelve)
        except (OverflowError, ValueError, OSError):
            return ""

    mount = None
    left = num(f.get("mount.meridian_in_s"))
    if left is not None:
        left -= elapsed
    meridian_min = None if left is None else int(left // 60) if left >= 0 else -int(-left // 60)
    if alpaca_down:
        mount = Mount("unreachable", level=_level(levels, "adapter/alpaca"))
    elif f.get("mount.connected") is False:
        mount = Mount("disconnected")
    elif f.get("mount.state") in ("tracking", "slewing", "parked", "idle"):
        ra, dec, alt, az = (num(f.get(f"mount.{k}")) for k in ("ra", "dec", "alt", "az"))
        mount = Mount(str(f["mount.state"]), alt=alt, az=az, ra=ra, dec=dec, h=num(f.get("mount.hour_angle")),
                      pier=text(f.get("mount.pier_side"), 8), rate=text(f.get("mount.tracking_rate"), 10),
                      meridian_min=meridian_min,
                      meridian_at="" if left is None else at(t + left + 30),
                      target=text(f.get("target.name")), target_note=text(f.get("target.note"), 60),
                      level=_level(levels, "mount/tracking"))

    if mount is not None and mount.state == "tracking" and not mount.target and mount.ra is not None \
            and mount.dec is not None:
        name, note = nearest(sky_view, mount.ra, mount.dec)
        if name:
            mount = replace(mount, target=name, target_note=note)
    dots = _dots(sky_view)
    above = []
    for d in dots or ():
        alt, az = whole(d.get("alt")), whole(d.get("az"))
        if d["kind"] != "target" and alt is not None and az is not None and alt > 0:
            above.append((text(d.get("name"), 12), str(d["kind"]), min(90, alt), az % 360))

    guide = Guide("adapters.phd2" in f, level=_level(levels, "guiding/rms", "guiding/star", "adapter/phd2"))
    if f.get("adapters.phd2") == "down":
        guide = Guide(True, down=True, level=_level(levels, "adapter/phd2"))
    elif guide.present:
        lists = [f.get(f"guide.history_{k}") for k in ("t", "ra", "dec", "mark")]
        history = []
        if all(isinstance(x, (list, tuple)) for x in lists):
            for when, ra, dec, mark in zip(*lists):
                w, a, d = num(when), num(ra), num(dec)
                if w is not None and a is not None and d is not None and -GRAPH_MAX_S <= w <= 0:
                    history.append((w, a, d, int(num(mark) or 0)))
        oldest = -history[0][0] if history else 0
        span = max(120, min(GRAPH_MAX_S, int(math.ceil(oldest / 60)) * 60))
        lost_for = whole(f.get("guide.lost_for_s"))
        guide = Guide(True, state=text(f.get("guide.state"), 20), settling=f.get("guide.settling") is True,
                      unit="arcsec" if f.get("guide.unit") == "arcsec" else "px",
                      total=num(f.get("guide.rms_total")), ra=num(f.get("guide.rms_ra")),
                      dec=num(f.get("guide.rms_dec")), samples=whole(f.get("guide.samples")) or 0,
                      dithers=whole(f.get("guide.dithers")) or 0, lost=whole(f.get("guide.star_lost")) or 0,
                      lost_for=None if lost_for is None else lost_for + int(elapsed), level=guide.level,
                      span=span, history=tuple(history))

    alarms = sorted(((i.severity.label, text(f"{i.title}: {i.detail}" if i.detail else i.title, 48))
                     for i in view.items if i.severity.label != "ok"), key=lambda a: ORDER.index(a[0]))
    if f.get("safe") is True:
        alarms.append(("ok", "Safe to observe"))
    return Model("", age=age, mount=mount, guide=guide, tiles=tuple(_tiles(f, levels)), alpaca_down=alpaca_down,
                 sequence=_sequence(f, elapsed, at, last, t, left), frame=_frame(f, at),
                 alarms=tuple(alarms[:8]), sky=tuple(above[:12]),
                 sky_note="the sky source has no data" if sky_source and dots is None else "", **base)


def _sequence(f: Any, elapsed: float, at: Any, last: float, t: float, meridian: float | None) -> Sequence_ | None:
    if not any(str(k).startswith("sequence.") for k in f):
        return None

    def items(k: str) -> list[Any]:
        v = f.get(f"sequence.{k}")
        return list(v)[:12] if isinstance(v, (list, tuple)) else []

    names, done, planned, seconds = items("filters"), items("done"), items("planned"), items("seconds")
    rows = []
    for i, name in enumerate(names):
        p = whole(planned[i]) if i < len(planned) else None
        if p and p > 0:
            rows.append((text(name, 3), max(0, whole(done[i]) or 0) if i < len(done) else 0, p,
                         whole(seconds[i]) if i < len(seconds) else None))
    exposure, so_far = whole(f.get("sequence.exposure_s")), num(f.get("sequence.elapsed_s"))
    if so_far is not None and exposure:
        so_far = min(float(exposure), so_far + elapsed)
    ends = num(f.get("sequence.ends_at"))
    return Sequence_(text(f.get("sequence.name")), whole(f.get("sequence.exposure")), whole(f.get("sequence.total")),
                     text(f.get("sequence.filter"), 12), None if so_far is None else int(so_far), exposure,
                     "" if ends is None else at(ends), None if ends is None else max(0, int((ends - t) // 60)),
                     None if meridian is None or meridian < 0 else int(meridian // 60), tuple(rows))


def _frame(f: Any, at: Any) -> Frame | None:
    hfr, stars, background = num(f.get("frame.hfr")), whole(f.get("frame.stars")), whole(f.get("frame.background"))
    raw = f.get("frame.hfr_history")
    history = tuple(v for v in (num(x) for x in (raw if isinstance(raw, (list, tuple)) else ())[-24:]) if v is not None)
    if hfr is None and stars is None and background is None and not history:
        return None
    exposure, when = whole(f.get("frame.exposure_s")), num(f.get("frame.at"))
    note = [text(f.get("frame.filter"), 12), "" if exposure is None else f"{exposure} s",
            "" if when is None else at(when)]
    return Frame("  ·  ".join(n for n in note if n), hfr, stars, background, history)


def _tiles(f: Any, levels: dict[str, str]) -> list[Tile]:
    out: list[Tile] = []
    if "safe" in f:
        safe = f["safe"]
        out.append(Tile("safety", "safety monitor", "Safe" if safe is True else "Not safe" if safe is False else "Unknown",
                        level=_level(levels, "safety/monitor"), good=safe is True))
    for base in ("dome", "camera", "focuser", "filter", "rotator", "cover"):
        for p in (base, *(f"{base}{i}" for i in range(2, 17))):
            if f"{p}.connected" not in f:
                continue
            plain = "roof" if p == "dome" else p.replace("filter", "filter wheel")
            label = text(f.get(f"{p}.label") or (f.get(f"{p}.device") if p != base else ""), 24) or plain
            level = _level(levels, f"{p}/cooler", f"{p}/temperature", f"{p}/roof")
            if not f[f"{p}.connected"]:
                out.append(Tile(base, label, "Not connected", level=level))
                continue
            value, sub, good = "-", "", False
            if base == "camera":
                temp, power = num(f.get(f"{p}.ccd_temperature")), num(f.get(f"{p}.cooler_power"))
                state = text(f.get(f"{p}.state"), 12)
                value = f"{temp:.1f} °C" if temp is not None else state.capitalize() or "-"
                bits = [state] if temp is not None else []
                if f.get(f"{p}.cooler_on") is False:
                    bits.append("cooler off")
                elif power is not None:
                    bits.append(f"cooler {power:.0f} %")
                sub = " · ".join(b for b in bits if b)
            elif base == "focuser":
                pos, temp = num(f.get(f"{p}.position")), num(f.get(f"{p}.temperature"))
                value = "-" if pos is None else f"{pos:,.0f}".replace(",", " ")
                sub = " · ".join(b for b in ("moving" if f.get(f"{p}.moving") else "",
                                             "" if temp is None else f"{temp:.1f} °C") if b)
            elif base == "filter":
                value = "Moving" if f.get(f"{p}.moving") else text(f.get(f"{p}.name"), 16)
                if not value:
                    pos = whole(f.get(f"{p}.position"))
                    value = "-" if pos is None else f"position {pos}"
            elif base == "rotator":
                pos = num(f.get(f"{p}.position"))
                value = "-" if pos is None else f"{pos:.1f}°"
            elif base == "dome":
                shutter, az = text(f.get(f"{p}.shutter"), 10), num(f.get(f"{p}.azimuth"))
                value = shutter.capitalize() or "-"
                sub = "" if az is None else f"az {az:.0f}°"
            else:
                value = text(f.get(f"{p}.state"), 12).capitalize() or "-"
            out.append(Tile(base, label, value, sub, level, good))
    names, values, binary = (v if isinstance(v, (list, tuple)) else () for v in
                             (f.get(f"switches.{k}") for k in ("names", "values", "on_off")))
    for name, value, on_off in zip(names, values, binary):
        v = num(value)
        if v is not None:
            out.append(Tile("switch", text(name, 24) or "switch", ("On" if v else "Off") if on_off else f"{v:g}"))
    temp, hum, cloud, wind = (num(f.get(f"conditions.{k}")) for k in ("temperature", "humidity", "cloudcover",
                                                                      "windspeed"))
    if any(v is not None for v in (temp, hum, cloud, wind)):
        bits = [("" if hum is None else f"humidity {hum:.0f} %"), ("" if cloud is None else f"cloud {cloud:.0f} %"),
                ("" if wind is None else f"wind {wind:.1f} m/s")]
        if temp is None:
            out.append(Tile("conditions", "conditions", next(b for b in bits if b),
                            " · ".join([b for b in bits if b][1:])))
        else:
            out.append(Tile("conditions", "conditions", f"{temp:.1f} °C", " · ".join(b for b in bits if b)))
    return out
