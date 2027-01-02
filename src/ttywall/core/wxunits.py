"""Display units of the weather scene (#587). The scene's data step converts every source into one set of design units
(deg C, km/h, hPa, mm, km); thresholds, colours and bands are decided there. A ``Units`` object, made from the page's
options, converts a design value **once** where it is written as text or placed on a scale, and gives each unit its
label, decimals and fixed scales. The default (no option) is the design units themselves: a value comes back untouched.
Pure Python."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

PRESETS = {"metric": ("c", "kmh", "hpa", "mm", "km"), "imperial": ("f", "mph", "inhg", "in", "mi")}
# option name -> (value -> (label, factor from the design unit, offset, decimals of a reading))
CHOICES: dict[str, dict[str, tuple[str, float, float, int]]] = {
    "temperature_unit": {"c": ("°C", 1.0, 0.0, 1), "f": ("°F", 1.8, 32.0, 1)},
    "wind_unit": {"kmh": ("km/h", 1.0, 0.0, 0), "mph": ("mph", 1 / 1.609344, 0.0, 0), "kn": ("kn", 1 / 1.852, 0.0, 0),
                  "ms": ("m/s", 1 / 3.6, 0.0, 1)},
    "pressure_unit": {"hpa": ("hPa", 1.0, 0.0, 1), "inhg": ("inHg", 1 / 33.8639, 0.0, 2), "mmhg": ("mmHg", 1 / 1.33322, 0.0, 1)},
    "rain_unit": {"mm": ("mm", 1.0, 0.0, 1), "in": ("in", 1 / 25.4, 0.0, 2)},
    "distance_unit": {"km": ("km", 1.0, 0.0, 0), "mi": ("mi", 1 / 1.609344, 0.0, 0)},
}
OPTION_KEYS = tuple(CHOICES)          # in the order of a preset
QUANTITIES = ("temp", "wind", "press", "rain", "dist")      # the fields of ``Units``, in the order of ``OPTION_KEYS``

# a source's unit text (lower case) -> factor to the design unit (temperature has its own rule, ``from_source``)
TO_KMH = {"km/h": 1.0, "kmh": 1.0, "kph": 1.0, "m/s": 3.6, "ms": 3.6, "mph": 1.609344, "kn": 1.852, "kt": 1.852,
          "kts": 1.852, "knots": 1.852}
TO_HPA = {"hpa": 1.0, "mbar": 1.0, "mb": 1.0, "kpa": 10.0, "inhg": 33.8639, "mmhg": 1.33322, "pa": 0.01}
TO_KM = {"km": 1.0, "": 1.0, "mi": 1.609344, "m": 0.001, "nmi": 1.852}
TO_MM = {"mm": 1.0, "": 1.0, "in": 25.4, "cm": 10.0}
# other spellings of a unit that a choice already names
_SAME = {"km/h": "kmh", "kph": "kmh", "m/s": "ms", "kt": "kn", "kts": "kn", "knots": "kn", "mbar": "hpa", "mb": "hpa",
         "mi/h": "mph", "inch": "in", "miles": "mi", "mile": "mi"}


@dataclass(frozen=True)
class Scale:
    """The fixed scales of a unit, in that unit (see ``SCALES``): ``lo``/``hi`` the ends, ``ticks`` the tick or label
    values, ``step`` the grid step of an axis that snaps to the data."""
    lo: float
    hi: float
    ticks: tuple[float, ...]
    step: float = 0.0


@dataclass(frozen=True)
class Unit:
    key: str
    label: str
    factor: float
    offset: float
    digits: int
    chosen: bool = False              # the page names it (else it is the design unit, by default)

    @property
    def native(self) -> bool:
        """The design unit itself."""
        return self.factor == 1.0 and self.offset == 0.0

    def v(self, x: Any) -> Any:
        """A reading in design units, in this unit (None stays None)."""
        return x if x is None or self.native else x * self.factor + self.offset

    def diff(self, x: Any) -> Any:
        """A difference or a rate (a 3 h pressure change, a temperature trend): the factor without the offset."""
        return x if x is None or self.factor == 1.0 else x * self.factor

    def design(self, x: float) -> float:
        """Back from this unit to the design unit (a scale end, to compare with readings)."""
        return x if self.native else (x - self.offset) / self.factor

    def f(self, x: float, digits: int | None = None) -> str:
        """A reading in design units as text of this unit, without the label."""
        return f"{self.v(x):.{self.digits if digits is None else digits}f}"

    def limit(self, x: float) -> str:
        """A limit given in design units (the wind limits): as configured, or rounded like a reading."""
        return f"{x:g}" if self.native else f"{self.v(x):.{self.digits}f}"


@dataclass(frozen=True)
class Units:
    temp: Unit
    wind: Unit
    press: Unit
    rain: Unit
    dist: Unit


def _unit(option: str, value: str) -> Unit:
    table = CHOICES[option]
    chosen = value in table
    key = value if chosen else next(iter(table))
    return Unit(key, *table[key], chosen=chosen)


def make(chosen: Sequence[str] | None = None) -> Units:
    """``chosen``: the tuple ``normalise`` gave (temperature, wind, pressure, rain, distance; "" = not set)."""
    values = tuple(chosen or ()) + ("",) * len(OPTION_KEYS)
    return Units(*(_unit(option, value) for option, value in zip(OPTION_KEYS, values)))


METRIC = make()


def normalise(g: Mapping[str, Any], where: str = "graphics") -> tuple[str, ...]:
    """The page's ``units`` preset and single ``*_unit`` choices (they win over the preset) as a hashable tuple for
    ``make``. ``ValueError`` with the option's path on a bad value."""
    preset = g.get("units")
    if preset is not None and preset not in PRESETS:
        raise ValueError(f"{where}.units: one of {', '.join(PRESETS)}")
    out = list(PRESETS.get(preset, ("",) * len(OPTION_KEYS)))
    for i, option in enumerate(OPTION_KEYS):
        value = g.get(option)
        if value is None:
            continue
        if value not in CHOICES[option]:
            raise ValueError(f"{where}.{option}: one of {', '.join(CHOICES[option])}")
        out[i] = value
    return tuple(out)


# ---- the fixed scales of each unit (#587) ----------------------------------------------------------------------------

# thermometers: the same range for both styles; ``ticks`` of the labelled one (pro) and of the dashboard
TEMP_SCALE = {"c": Scale(-10, 40, (-10, 0, 10, 20, 30, 40), 5), "f": Scale(10, 110, (10, 30, 50, 70, 90, 110), 10)}
TEMP_MARKS = {"c": (-10, 0, 10, 20, 30, 40), "f": (10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110)}
# wind rings: the end and the labels of the dashboard (three) and pro (up to five); ``step``: the lower end of the meteogram axis
WIND_RING = {"kmh": Scale(0, 100, (0, 50, 100)), "mph": Scale(0, 60, (0, 30, 60)), "kn": Scale(0, 60, (0, 30, 60)),
             "ms": Scale(0, 30, (0, 15, 30))}
WIND_PRO = {"kmh": Scale(0, 100, (0, 25, 50, 75, 100), 50), "mph": Scale(0, 60, (0, 15, 30, 45, 60), 30),
            "kn": Scale(0, 60, (0, 15, 30, 45, 60), 30), "ms": Scale(0, 30, (0, 10, 20, 30), 15)}
# barometers: ends, ticks and the ticks drawn longer (``PRESS_MAJOR``); ``step``: the meteogram axis
PRESS_SCALE = {"hpa": Scale(950, 1050, tuple(range(950, 1051, 10)), 5),
               "inhg": Scale(28.0, 31.0, tuple(round(28 + i * 0.25, 2) for i in range(13)), 0.2),
               "mmhg": Scale(710, 790, tuple(range(710, 791, 10)), 5)}
PRESS_MAJOR = {"hpa": (950, 1000, 1050), "inhg": (28.0, 29.0, 30.0, 31.0), "mmhg": (750,)}
# rain: the gauge tube's full marks and the meteogram's tops
RAIN_STEPS = {"mm": (5, 10, 25, 50, 100, 200, 500), "in": (0.25, 0.5, 1, 2, 4, 8, 20)}
RAIN_TOPS = {"mm": (10, 25, 50), "in": (0.5, 1, 2)}
# lightning distance rings (dashboard)
DIST_RINGS = {"km": (10, 20, 30, 40), "mi": (5, 10, 15, 20, 25)}


# ---- from a source's unit (the boxes of ordinary pages, render/boxunits.py) ------------------------------------------


@dataclass(frozen=True)
class Conversion:
    """From a source's unit to a chosen unit, through the design unit. ``label`` is written as the sources write units
    (``F``, ``km/h``, ``inHg``). Results are rounded to the unit's decimals (at least one; one more for differences)."""
    factor: float
    offset: float
    to: Unit

    @property
    def label(self) -> str:
        return self.to.label.replace("°", "")

    def v(self, x: Any) -> Any:
        """A reading or a limit; anything that is not a number comes back as it is."""
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            return x
        return round(self.to.v(x * self.factor + self.offset), max(1, self.to.digits))

    def point(self, x: Any) -> Any:
        """A value of a series (a graph, sums of hours): as ``v``, one decimal more for the coarse units (inHg, in)."""
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            return x
        return round(self.to.v(x * self.factor + self.offset), 3 if self.to.digits >= 2 else 1)

    def diff(self, x: Any) -> Any:
        """A difference or a rate of change: no offset."""
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            return x
        return round(self.to.diff(x * self.factor), max(1, self.to.digits) + 1)


def source_conversion(quantity: str, text: Any, units: Units) -> Conversion | None:
    """The conversion of a value of ``quantity`` that a source gives in ``text``; ``None`` (leave the value and its
    label alone) when the quantity is not chosen, the unit is not known, or it is the chosen one already."""
    to: Unit = getattr(units, quantity)
    if not to.chosen:
        return None
    u = str(text or "").replace("°", "").replace(" ", "").lower()
    if u.endswith("/h") and u not in ("km/h", "mi/h"):
        u = u[:-2]
    if not u or _SAME.get(u, u) == to.key:
        return None
    if quantity == "temp":
        pair = {"c": (1.0, 0.0), "f": (1 / 1.8, -32 / 1.8), "k": (1.0, -273.15)}.get(u)
    else:
        table = {"wind": TO_KMH, "press": TO_HPA, "rain": TO_MM, "dist": TO_KM}[quantity]
        k = table.get(_SAME.get(u, u), table.get(u))
        pair = None if k is None else (k, 0.0)
    return None if pair is None else Conversion(pair[0], pair[1], to)


def quantity_of(text: Any) -> str | None:
    """The quantity a unit text measures (for a graph row that only has its unit), None when it is not a weather unit.
    Texts that usually mean something else on a graph of any source (``ms`` milliseconds, ``MB`` megabytes, ``m`` a
    length or a level, ``K`` thousands) are not taken for one."""
    u = str(text or "").replace("°", "").replace(" ", "").lower()
    if u in ("ms", "mb", "m", "k"):
        return None
    if u in ("c", "f"):
        return "temp"
    if u.endswith("/h") and u not in ("km/h", "mi/h"):
        u = u[:-2]
    u = _SAME.get(u, u)
    if u in ("kmh", "ms", "mph", "kn"):
        return "wind"
    if u in ("hpa", "kpa", "inhg", "mmhg"):
        return "press"
    if u in ("mm", "cm", "in"):
        return "rain"
    return "dist" if u in ("km", "mi", "nmi") else None
