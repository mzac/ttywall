"""Options of "The day as a picture" (#827): ``graphics: {scene: daypicture, source, title, inputs, keep_days, day,
temp_min, temp_max, power_max, tz, hour_format, alerts}``. ``source`` is the source of the outside air (a weather
source or station); ``inputs`` names, per role, the ``<source>.<fact>`` that feeds it instead of the defaults. Pure
Python, no Pillow."""
from __future__ import annotations

import math
from typing import Any, Mapping
from zoneinfo import ZoneInfo

HOUR_FORMATS = ("inherit", "24h", "12h")
ROLES = ("temperature", "wind", "cloud", "rain", "solar", "load")
OUTSIDE = ("temperature", "wind", "cloud", "rain")      # read from ``source`` when ``inputs`` does not name them
MAX_KEEP = 7
LABELS = {"temperature": "Outside", "wind": "Wind", "cloud": "Cloud", "rain": "Rain", "solar": "Sun power",
          "load": "House uses"}


def _number(g: Mapping[str, Any], key: str, default: float, lo: float, hi: float, where: str) -> float:
    v = g.get(key, default)
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError(f"{where}.{key}: a number from {lo:g} to {hi:g}")
    return float(v)


def _whole(g: Mapping[str, Any], key: str, default: int, lo: int, hi: int, where: str) -> int:
    v = g.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ValueError(f"{where}.{key}: a whole number from {lo} to {hi}")
    return v


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a weather source or station")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or ""
    if tz == "inherit":
        tz = ""
    if tz:
        try:
            ZoneInfo(str(tz))
        except Exception:  # noqa: BLE001
            raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin") from None
    raw = g.get("inputs") or {}
    if not isinstance(raw, Mapping):
        raise ValueError(f"{where}.inputs: a mapping of role to source.fact")
    inputs = []
    for role, v in raw.items():
        if role not in ROLES:
            raise ValueError(f"{where}.inputs: the roles are {', '.join(ROLES)}")
        if v in (None, ""):
            continue
        sid, dot, fact = str(v).partition(".")
        if not isinstance(v, str) or not dot or not sid or not fact or len(v) > 128:
            raise ValueError(f"{where}.inputs.{role}: <source>.<fact>, such as roof.pv_w")
        inputs.append((str(role), v))
    low = _number(g, "temp_min", -10.0, -80, 60, where)
    high = _number(g, "temp_max", 35.0, -80, 70, where)
    if high - low < 5:
        raise ValueError(f"{where}.temp_max: at least 5 degrees above temp_min")
    return {"source": src.strip(), "title": " ".join(title.split()), "hour_format": hf,
            "tz": str(tz), "server_tz": default_tz, "inputs": tuple(sorted(inputs)),
            "keep_days": _whole(g, "keep_days", 6, 1, MAX_KEEP, where), "day": _whole(g, "day", 0, 0, MAX_KEEP, where),
            "temp_min": low, "temp_max": high, "power_max": _number(g, "power_max", 7.0, 0.1, 1000, where),
            "alerts": bool(g.get("alerts", True))}


def roles(o: Mapping[str, Any]) -> dict[str, tuple[str, str]]:
    """``{role: (source id, fact)}`` that ``inputs`` names; ``fact`` "" = the default facts of ``source``."""
    out = {r: (str(o["source"]), "") for r in OUTSIDE}
    for role, ref in o["inputs"]:
        sid, _, fact = ref.partition(".")
        out[role] = (sid, fact)
    return out


def log_key(o: Mapping[str, Any], default_tz: str = "") -> str:
    """What is recorded for these options: pages with the same data share one record."""
    tz = o.get("tz") or default_tz or o.get("server_tz") or "UTC"
    return "|".join((str(o["source"]), str(tz), *(f"{r}={v}" for r, v in o["inputs"])))


def text_boxes(o: Mapping[str, Any]) -> list[tuple[str, str, int, int, int, int, dict[str, Any]]]:
    """The text version: the incident timeline of the day and the facts as ``value`` tiles (core widgets: no source)."""
    values = []
    for role, (sid, fact) in roles(o).items():
        if role == "cloud" and not fact:
            continue
        spec = {"source": sid, "label": LABELS[role], "fact": fact}
        if not fact:
            spec.update({"temperature": {"fact": "temperature", "unit_fact": "temp_unit"},
                         "wind": {"fact": "wind", "unit_fact": "wind_unit"},
                         "rain": {"fact": "rain_today", "unit_fact": "rain_unit", "label": "Rain today"}}[role])
        values.append(spec)
    return [("", "timeline", 0, 0, 12, 8, {"hours": 24}), ("", "value", 0, 8, 12, 4, {"values": values})]
