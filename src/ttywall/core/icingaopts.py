"""Options of the Icinga page (#832): ``graphics: {scene: icinga, source, title, tz, hour_format, hours, ...}``.
Pure Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")
HOURS = (6, 12, 24)
# the numeric options: name -> (default, lowest, highest)
LIMITS = {"group_checks": (3, 2, 50), "agent_checks": (3, 2, 50),
          "outage_hosts": (10, 1, 10000), "outage_problems": (50, 2, 100000)}


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of an icinga source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or default_tz
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    hours = g.get("hours", 12)
    if hours not in HOURS:
        raise ValueError(f"{where}.hours: one of {', '.join(map(str, HOURS))}")
    out: dict[str, Any] = {"source": src.strip(), "title": " ".join(title.split()), "tz": tz, "hour_format": hf,
                           "hours": int(hours), "comments": bool(g.get("comments", True)),
                           "alerts": bool(g.get("alerts", True))}
    for name, (default, low, high) in LIMITS.items():
        v = g.get(name, default)
        if type(v) is not int or not low <= v <= high:
            raise ValueError(f"{where}.{name}: a whole number from {low} to {high}")
        out[name] = v
    return out


def widget_options(widget: str, o: Mapping[str, Any]) -> dict[str, Any]:
    """The options of the text version's boxes (never pixels: the picture of the page is the scene)."""
    if widget != "status":
        return {}
    return {"pixels": "off", "group_checks": o["group_checks"], "agent_checks": o["agent_checks"]}
