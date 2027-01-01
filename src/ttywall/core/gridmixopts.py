"""Options of the Grid now page (#809): ``graphics: {scene: gridmix, source, title, tz, hour_format, hero, stack,
alerts}``. ``source`` is a ``gridmix`` source. Pure Python, no Pillow."""
from __future__ import annotations

from typing import Any, Mapping

HOUR_FORMATS = ("inherit", "24h", "12h")
HEROES = ("renewable", "wind_solar", "carbon")
# the sources of a mix (plugins/_gridmix.KEYS) from the bottom of the stack to its top: renewables below, fossil on top
STACK = ("biomass", "geothermal", "other_renewable", "hydro", "wind", "solar", "nuclear", "storage", "imports",
         "waste", "other", "gas", "coal", "oil")
NO_FORECAST = ("hydroquebec",)          # providers that publish no forecast of any kind (#958)
# what a provider calls a source, where the general word would be wrong
PROVIDER_NAMES = {"hydroquebec": {"gas": "Thermal"}}


def without_words(names: Any) -> str:
    """``without thermal, published later``: what a share leaves out, for sources not published yet ("" for none)."""
    n = [str(x).lower() for x in names]
    if not n:
        return ""
    listed = " and ".join(n) if len(n) < 3 else f"{n[0]}, {n[1]} and more"
    return f"without {listed}, published later"


def normalise(g: Mapping[str, Any], default_tz: str = "UTC", where: str = "graphics") -> dict[str, Any]:
    src = g.get("source")
    if not isinstance(src, str) or not src.strip():
        raise ValueError(f"{where}.source: the id of a gridmix source")
    title = g.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ValueError(f"{where}.title: at most 40 characters")
    hf = str(g.get("hour_format", "inherit"))
    if hf not in HOUR_FORMATS:
        raise ValueError(f"{where}.hour_format: one of {', '.join(HOUR_FORMATS)}")
    tz = g.get("tz") or ""
    if not isinstance(tz, str) or len(tz) > 64:
        raise ValueError(f"{where}.tz: an IANA time zone name such as Europe/Berlin")
    hero = g.get("hero") or "renewable"
    if hero not in HEROES:
        raise ValueError(f"{where}.hero: one of {', '.join(HEROES)}")
    stack = g.get("stack") or []
    if not isinstance(stack, (list, tuple)) or any(k not in STACK for k in stack) or len(set(stack)) != len(stack):
        raise ValueError(f"{where}.stack: a list of sources from the bottom up, of {', '.join(STACK)}")
    # tz "": the zone of the source's region
    return {"source": src.strip(), "title": " ".join(title.split()), "tz": "" if tz == "inherit" else tz,
            "server_tz": default_tz, "hour_format": hf, "hero": hero, "stack": tuple(stack),
            "alerts": bool(g.get("alerts", True))}


def widget_options(widget: str, options: Mapping[str, Any]) -> dict[str, Any]:
    return {}
