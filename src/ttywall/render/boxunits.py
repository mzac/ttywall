"""Display units of the weather boxes on ordinary pages (#587): the box options ``units`` and ``*_unit`` (the names and
values of the weather page's ``graphics``, ``core/wxunits.py``). A box converts what its source gives **once**, here,
before the widget reads it: the facts (with their unit facts) and the limits in the box options, which are entered in
the source's units like the facts themselves. The widget then works as for a source that uses these units natively, in
text and in pixels. Without an option nothing is touched. Sources, problems and thresholds stay in the source's units.

A widget says what it can convert with ``unit_quantities`` and offers the options with ``unit_options`` in its
``options_schema``."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping, Sequence

from ttywall.core import wxunits
from ttywall.plugins import _weather as wx

UNIT_KEYS = ("units", *wxunits.OPTION_KEYS)
OF_UNIT_FACT = {"temp_unit": "temp", "wind_unit": "wind", "pressure_unit": "press", "rain_unit": "rain", "dist_unit": "dist"}
_TITLES = {"temp": "Temperature unit", "wind": "Wind unit", "press": "Pressure unit", "rain": "Rain unit",
           "dist": "Distance unit"}


def unit_options(*quantities: str) -> dict[str, Any]:
    """The ``options_schema`` properties of a box that shows these quantities."""
    out: dict[str, Any] = {"units": {
        "enum": list(wxunits.PRESETS), "title": "Units",
        "description": "show the values in these units (unset: the source's). Limits in the options stay in the source's units"}}
    for quantity, key in zip(wxunits.QUANTITIES, wxunits.OPTION_KEYS):
        if quantity in quantities:
            out[key] = {"enum": list(wxunits.CHOICES[key]), "title": _TITLES[quantity],
                        "description": "wins over Units"}
    return out


def chosen(options: Mapping[str, Any] | None, quantities: Sequence[str] = wxunits.QUANTITIES) -> wxunits.Units | None:
    """The units a box asks for, None when it asks for none (a wrong value counts as none: the configuration check
    already reported it)."""
    o = options or {}
    if not any(o.get(k) for k in UNIT_KEYS):
        return None
    try:
        tup = wxunits.normalise(o, "options")
    except (ValueError, TypeError):
        return None
    tup = tuple(v if q in quantities else "" for q, v in zip(wxunits.QUANTITIES, tup))
    return wxunits.make(tup) if any(tup) else None


def conversion(options: Mapping[str, Any] | None, quantity: str, text: Any) -> wxunits.Conversion | None:
    """For a widget that reads single values: how to show one given in the unit ``text``; None = as it is."""
    units = chosen(options, (quantity,))
    return None if units is None else wxunits.source_conversion(quantity, text, units)


# facts a source publishes that are not contract fields: name -> unit fact
_MORE = {
    "apparent": "temp_unit", "high": "temp_unit", "low": "temp_unit",
    "precipitation": "rain_unit", "rain_1h": "rain_unit", "rain_hourly_24h": "rain_unit",
    "wind_now": "wind_unit", "wind_2min": "wind_unit", "wind_10min": "wind_unit", "wind_10min_max": "wind_unit",
    "wind_10min_min": "wind_unit", "wind_gust_history": "wind_unit", "wind_limit_value": "wind_unit",
    "wind_limit_warn": "wind_unit", "wind_limit_alarm": "wind_unit",
    "pressure_high": "pressure_unit", "pressure_low": "pressure_unit", "pressure_3h_ago": "pressure_unit",
}
_DIFFS = {"pressure_trend": "pressure_unit", "pressure_change_3h": "pressure_unit", "temp_trend": "temp_unit",
          "temp_change_24h": "temp_unit"}
# the lists of rows: fact -> {row key: unit fact}
_ROWS = {
    "hourly": {"temp": "temp_unit", "feels": "temp_unit", "rain": "rain_unit", "wind": "wind_unit", "gust": "wind_unit"},
    "daily": {"high": "temp_unit", "low": "temp_unit", "rain": "rain_unit"},
    "obs_history": {"temp": "temp_unit", "dew_point": "temp_unit", "wind": "wind_unit", "wind_gust": "wind_unit",
                    "pressure": "pressure_unit", "rain": "rain_unit"},
}
# the ring edges the lightning box uses when a source does not name them (wxwidgets ``_lightning``), by the source's unit
_BANDS_KM, _BANDS_MI = (5, 10, 20, 40), (3, 6, 12, 25)


def facts(source: Mapping[str, Any], units: wxunits.Units | None) -> Mapping[str, Any]:
    """``source`` with every value of a chosen quantity, and its unit fact, in the chosen unit. A group whose unit the
    source does not name, or names in a way that is not known, stays as it is."""
    if units is None:
        return source
    conv = {u: c for u, q in OF_UNIT_FACT.items() if (c := wxunits.source_conversion(q, source.get(u), units))}
    if not conv:
        return source
    out = dict(source)
    names = {**{n: u for n, (u, _what) in wx.FIELDS.items() if u}, **_MORE}
    for name, value in source.items():
        if name in _ROWS and isinstance(value, list):
            keys = _ROWS[name]
            out[name] = [{k: conv[keys[k]].point(v) if keys.get(k) in conv else v for k, v in row.items()}
                         if isinstance(row, Mapping) else row for row in value]
            continue
        unit = _DIFFS.get(name) or names.get(name)
        if unit not in conv:
            continue
        c = conv[unit]
        if name in _DIFFS:
            out[name] = c.diff(value)
        elif name == "strikes" and isinstance(value, list):       # [minutes ago, distance]
            out[name] = [[r[0], c.v(r[1])] if isinstance(r, (list, tuple)) and len(r) == 2 else r for r in value]
        elif name == "lightning_bands":                           # counts, not distances
            continue
        elif isinstance(value, list):
            out[name] = [c.point(v) for v in value]
        else:
            out[name] = c.v(value)
    if "dist_unit" in conv and "lightning_bands" in source and "lightning_band_edges" not in source:
        miles = str(source["dist_unit"]).lower() in ("mi", "mile", "miles")
        out["lightning_band_edges"] = [conv["dist_unit"].v(e) for e in (_BANDS_MI if miles else _BANDS_KM)]
    for unit, c in conv.items():
        out[unit] = c.label
    return out


def view(source: Any, units: wxunits.Units | None) -> Any:
    """A ``SourceView`` with converted facts (the same object when nothing changes)."""
    if source is None or units is None:
        return source
    converted = facts(source.facts, units)
    return source if converted is source.facts else replace(source, facts=converted)


# the limits a box takes in the source's unit: widget -> (unit fact, options)
_LIMITS = {"wind_compass": ("wind_unit", ("max",)), "thermometer": ("temp_unit", ("min", "max")),
           "barometer": ("pressure_unit", ("min", "max")), "rain_gauge": ("rain_unit", ("max",)),
           "wind_components": ("wind_unit", ("cross_limit", "tail_limit"))}


def box(widget: str, source: Any, options: Mapping[str, Any], quantities: Sequence[str]) -> tuple[Any, Mapping[str, Any]]:
    """(view, options) for one box of ``widget`` (a name without the source id): the converted view, and the options
    with their limits converted and without the unit options (so nothing converts a second time)."""
    units = chosen(options, quantities)
    if units is None or source is None:
        return source, options
    out = {k: v for k, v in options.items() if k not in UNIT_KEYS}
    unit_fact, limits = _LIMITS.get(widget, ("", ()))
    if unit_fact:
        c = wxunits.source_conversion(OF_UNIT_FACT[unit_fact], source.facts.get(unit_fact), units)
        if c is not None:
            out.update({k: c.v(out[k]) for k in limits if out.get(k) is not None})
    return view(source, units), out
