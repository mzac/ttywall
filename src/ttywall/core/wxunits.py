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
