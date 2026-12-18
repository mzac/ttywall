"""Options of the studio clock page (issue #164): ``graphics: {scene: clock, ...}``. One place that knows the colour
names, the presets and the rules, used by the configuration check (``config.build_config``), the scene
(``render/gfx/studioclock.py``) and the text version (``render/studiotext.py``). Pure Python, no Pillow."""
from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any, Mapping
from zoneinfo import ZoneInfo

RGB = tuple[int, int, int]

NAMED: dict[str, RGB] = {
    "red": (255, 40, 30), "amber": (255, 176, 0), "orange": (255, 110, 0), "yellow": (255, 230, 40),
    "green": (40, 240, 80), "cyan": (40, 220, 255), "blue": (50, 120, 255), "magenta": (255, 60, 220),
    "white": (245, 245, 235), "black": (0, 0, 0), "grey": (110, 110, 110),
}
PRESETS = ("red", "amber", "green", "blue", "white")
STYLES = ("studio", "analog")
FACES = ("round", "square")
SECONDS = ("ring", "hand", "off")
COLOUR_KEYS = ("digits", "seconds_ring", "hour_markers", "seconds_digits", "unlit", "background", "ampm")
# the AM / PM indicator stands out from the rest: green, or amber when the preset itself is green
AMPM_ACCENT = {"red": "green", "amber": "green", "green": "amber", "blue": "green", "white": "green"}
MAX_ZONES = 4
MAX_LAMPS = 4
HOUR_FORMATS = ("inherit", "24h", "12h")
LAMP_SEVERITIES = ("info", "warn", "crit", "unknown")
_HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


def parse_colour(v: Any, where: str = "colour") -> RGB:
    """A colour name (``NAMED``) or ``#rrggbb`` / ``#rgb`` -> (r, g, b); ``ValueError`` naming ``where``."""
    if isinstance(v, str):
        s = v.strip()
        if s.lower() in NAMED:
            return NAMED[s.lower()]
        if _HEX.match(s):
            h = s[1:]
            if len(h) == 3:
                h = "".join(c * 2 for c in h)
            return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    raise ValueError(f"{where}: a colour name ({', '.join(sorted(NAMED))}) or #rrggbb")


def scale(c: RGB, k: float) -> RGB:
    return (round(c[0] * k), round(c[1] * k), round(c[2] * k))


def preset(name: str) -> dict[str, RGB]:
    """The colours a preset sets at once: lit parts in the colour, unlit ticks a dim shade of it, black background."""
    c = NAMED[name]
    return {"digits": c, "seconds_ring": c, "hour_markers": c, "seconds_digits": c, "unlit": scale(c, 0.16),
            "background": (0, 0, 0), "ampm": NAMED[AMPM_ACCENT[name]]}


def _tz(name: Any, where: str) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{where}: an IANA time zone name such as Europe/Berlin")
    try:
        ZoneInfo(name.strip())
    except Exception:  # noqa: BLE001 - unknown key, bad file, no tzdata
        raise ValueError(f"{where}: unknown time zone {name[:40]!r}") from None
    return name.strip()


def _label(v: Any, where: str, default: str = "") -> str:
    s = str(v if v is not None else default).strip()
    if len(s) > 16:
        raise ValueError(f"{where}: at most 16 characters")
    return "".join(c for c in s if c.isprintable())


def lamp_spec(i: int, raw: Any, where: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise ValueError(f"{where}[{i}]: a mapping with label, source and fact or item")
    if True in raw and "on" not in raw:          # YAML 1.1 reads an unquoted ``on:`` key as true
        raw = {("on" if k is True else k): v for k, v in raw.items()}
    unknown = {str(k) for k in raw} - {"label", "source", "fact", "item", "on", "colour", "color"}
    if unknown:
        raise ValueError(f"{where}[{i}]: unknown key {sorted(unknown)[0]!r} (label, source, fact, item, on, colour)")
    src = str(raw.get("source") or "").strip()
    if not src:
        raise ValueError(f"{where}[{i}].source: the source id to read")
    fact, item = raw.get("fact"), raw.get("item")
    if (fact is None) == (item is None):
        raise ValueError(f"{where}[{i}]: give fact or item (one of them)")
    on = raw.get("on")
    if item is not None:
        on = "warn" if on is None else str(on).strip().lower()
        if on not in LAMP_SEVERITIES:
            raise ValueError(f"{where}[{i}].on: a severity for an item ({', '.join(LAMP_SEVERITIES)})")
    else:
        on = True if on is None else on
        if isinstance(on, bool):
            on = "true" if on else "false"
        on = str(on).strip()
    col = raw.get("colour", raw.get("color"))
    return {"label": _label(raw.get("label"), f"{where}[{i}].label", str(fact if fact is not None else item)),
            "source": src, "fact": None if fact is None else str(fact), "item": None if item is None else str(item),
            "on": on, "colour": parse_colour(col if col is not None else "amber", f"{where}[{i}].colour")}


def countdown_spec(raw: Any, where: str, tz: str) -> dict[str, Any]:
    if not isinstance(raw, Mapping) or set(raw) - {"to", "label"}:
        raise ValueError(f"{where}: a mapping with to ('top-of-hour' or an ISO time) and label")
    to = raw.get("to")
    label = _label(raw.get("label"), f"{where}.label", "")
    if isinstance(to, str) and to.strip().lower() in ("top-of-hour", "top_of_hour"):
        return {"label": label or "TOP OF HOUR", "to": "top-of-hour", "at": None}
    if isinstance(to, datetime):
        dt = to
    elif isinstance(to, str):
        try:
            dt = datetime.fromisoformat(to.strip())
        except ValueError:
            raise ValueError(f"{where}.to: 'top-of-hour' or an ISO time such as 2030-01-01T12:00:00") from None
    else:
        raise ValueError(f"{where}.to: 'top-of-hour' or an ISO time such as 2030-01-01T12:00:00")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo(tz))
    return {"label": label or "COUNTDOWN", "to": "at", "at": round(dt.timestamp(), 3)}


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    """The scene's options from the page's ``graphics`` mapping (defaults filled in, colours resolved). Everything
    in the result is hashable (it is part of the pump's key). ``ValueError`` with the option's path on a bad value."""
    style = str(g.get("style", "studio"))
    if style not in STYLES:
        raise ValueError(f"{where}.style: one of {', '.join(STYLES)}")
    face = str(g.get("face", "round"))
    if face not in FACES:
        raise ValueError(f"{where}.face: one of {', '.join(FACES)}")
    seconds = g.get("seconds", "ring")
    seconds = "off" if seconds is False else str(seconds)   # YAML reads an unquoted off as false
    if seconds not in SECONDS:
        raise ValueError(f"{where}.seconds: one of {', '.join(SECONDS)}")
    base = g.get("colour", g.get("color", "red"))
    if base not in PRESETS:
        raise ValueError(f"{where}.colour: one of {', '.join(PRESETS)} (single colours go in digits, seconds_ring, ...)")
    cols: dict[str, RGB | None] = dict(preset(str(base)))
    for k in COLOUR_KEYS:
        if k in g and g[k] is not None:
            v = g[k]
            if k == "seconds_digits" and (v is False or (isinstance(v, str) and v.strip().lower() == "off")):
                cols[k] = None
                continue
            cols[k] = parse_colour(v, f"{where}.{k}")
    if "unlit" not in g and "seconds_ring" in g and cols["seconds_ring"] is not None:   # the dim tick follows the ring colour
        cols["unlit"] = scale(cols["seconds_ring"], 0.16)
    tz = _tz(g["tz"], f"{where}.tz") if g.get("tz") else default_tz
    zones = g.get("zones") or []
    if not isinstance(zones, (list, tuple)) or len(zones) > MAX_ZONES:
        raise ValueError(f"{where}.zones: a list of at most {MAX_ZONES} entries {{label, tz}}")
    zs = []
    for i, z in enumerate(zones):
        if not isinstance(z, Mapping) or set(z) - {"label", "tz"}:
            raise ValueError(f"{where}.zones[{i}]: a mapping with label and tz")
        ztz = _tz(z.get("tz"), f"{where}.zones[{i}].tz")
        zs.append((_label(z.get("label"), f"{where}.zones[{i}].label", ztz.rsplit("/", 1)[-1].replace("_", " ")), ztz))
    lamps = g.get("lamps") or []
    if not isinstance(lamps, (list, tuple)) or len(lamps) > MAX_LAMPS:
        raise ValueError(f"{where}.lamps: a list of at most {MAX_LAMPS} entries")
    ls = [lamp_spec(i, lp, f"{where}.lamps") for i, lp in enumerate(lamps)]
    cd = countdown_spec(g["countdown"], f"{where}.countdown", tz) if g.get("countdown") else None
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    return {
        "style": style, "face": face, "seconds": seconds, "date": bool(g.get("date", True)), "tz": tz,
        "tz_label": bool(g.get("tz_label", True)),
        "digits": cols["digits"], "seconds_ring": cols["seconds_ring"], "hour_markers": cols["hour_markers"],
        "seconds_digits": cols["seconds_digits"], "unlit": cols["unlit"], "background": cols["background"],
        "ampm": cols["ampm"],
        "ghost": bool(g.get("ghost", False)), "glow": bool(g.get("glow", True)), "alerts": bool(g.get("alerts", True)),
        "zones": tuple(zs),
        "lamps": tuple((lp["label"], lp["source"], lp["fact"], lp["item"], lp["on"], lp["colour"]) for lp in ls),
        "countdown": None if cd is None else (cd["label"], cd["to"], cd["at"]),
        "hour_format": hf,
    }


def zone_text(dt: datetime) -> str:
    """The zone in short: ``EST UTC-5``, ``CEST UTC+2``, ``IST UTC+5:30``; just ``UTC+3`` when the zone has no letters
    for it (tzdata writes ``+03``), and ``UTC`` for UTC itself."""
    off = dt.utcoffset()
    mins = round(off.total_seconds() / 60) if off is not None else 0
    sign = "-" if mins < 0 else "+"
    h, m = divmod(abs(mins), 60)
    utc = "UTC" if mins == 0 else f"UTC{sign}{h}" + (f":{m:02d}" if m else "")
    abbr = (dt.tzname() or "").strip()
    return f"{abbr} {utc}" if abbr.isalpha() and abbr != "UTC" else utc


def local(t: float, tz: str) -> datetime:
    return datetime.fromtimestamp(t, ZoneInfo(tz))


def clock_texts(t: float, tz: str, hour_format: str) -> tuple[str, str, str]:
    """(``HH:MM`` or `` H:MM`` with a leading blank, ``SS``, ``AM``/``PM``/``""``) at epoch ``t``."""
    dt = local(t, tz)
    if hour_format == "12h":
        return f"{dt.hour % 12 or 12:2d}:{dt.minute:02d}", f"{dt.second:02d}", "AM" if dt.hour < 12 else "PM"
    return f"{dt.hour:02d}:{dt.minute:02d}", f"{dt.second:02d}", ""


def countdown_remaining(cd: tuple[str, str, float | None], t: float, tz: str) -> tuple[str, float]:
    """(label, seconds left; negative = counting up after the time passed)."""
    label, to, at = cd
    if to == "top-of-hour":
        dt = local(t, tz)
        nxt = dt.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        return label, nxt.timestamp() - t
    return label, float(at) - t


def fmt_countdown(left: float) -> str:
    n = int(abs(left) + (0.999 if left > 0 else 0))     # a countdown shows the second it is still inside
    sign = "-" if left > 0 else "+"
    h, r = divmod(n, 3600)
    m, s = divmod(r, 60)
    return f"{sign}{h}:{m:02d}:{s:02d}" if h else f"{sign}{m:02d}:{s:02d}"
