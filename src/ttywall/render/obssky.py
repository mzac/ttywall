"""The sky of the observatory page (#802): where the bright stars are around the spot the telescope points at. Pure
Python, no I/O.

The source never reads the observatory's position, and none is configured. What a star chart needs follows from one
pointing of a tracking mount (hour angle, declination, altitude, azimuth): the tilt of the sky (``tilt``) and, from
the right ascension, the sky's rotation. Both live only in the memory of the scene that draws the picture: they are
never written, published or logged.

Angles: hour angle and right ascension in hours (hour angle positive west), everything else in degrees; azimuth from
north through east."""
from __future__ import annotations

import math

SIDEREAL_HOURS_PER_S = 1.00273791 / 3600.0


def altaz(h: float, dec: float, tilt: float) -> tuple[float, float]:
    """(altitude, azimuth) of the point at hour angle ``h`` and declination ``dec``."""
    hr, d, p = math.radians(h * 15), math.radians(dec), math.radians(tilt)
    east = -math.cos(d) * math.sin(hr)
    north = math.sin(d) * math.cos(p) - math.cos(d) * math.cos(hr) * math.sin(p)
    up = math.sin(d) * math.sin(p) + math.cos(d) * math.cos(hr) * math.cos(p)
    return math.degrees(math.asin(max(-1.0, min(1.0, up)))), math.degrees(math.atan2(east, north)) % 360


def tilt(h: float, dec: float, alt: float, az: float) -> float | None:
    """The tilt of the sky that puts (``h``, ``dec``) at (``alt``, ``az``); None when this pointing cannot tell (near
    the two points where the celestial equator meets the horizon) or the four numbers do not agree."""
    hr, d = math.radians(h * 15), math.radians(dec)
    u, w = math.cos(d) * math.cos(hr), math.sin(d)
    up = math.sin(math.radians(alt))
    north = math.cos(math.radians(alt)) * math.cos(math.radians(az))
    if math.hypot(u, w) < 0.25 or abs(math.hypot(u, w) - math.hypot(up, north)) > 0.05:
        return None
    p = math.degrees(math.atan2(w, u) - math.atan2(north, up))
    p = (p + 180) % 360 - 180
    return p if -90 <= p <= 90 else None


# name, right ascension (h), declination (deg), magnitude. J2000, rounded: a background, not an ephemeris.
STARS: tuple[tuple[str, float, float, float], ...] = (
    ("Sirius", 6.752, -16.72, -1.46), ("Canopus", 6.399, -52.70, -0.72), ("Arcturus", 14.261, 19.18, -0.05),
    ("Alpha Centauri", 14.660, -60.83, -0.1), ("Vega", 18.616, 38.78, 0.03), ("Capella", 5.278, 46.00, 0.08),
    ("Rigel", 5.242, -8.20, 0.13), ("Procyon", 7.655, 5.22, 0.34), ("Betelgeuse", 5.919, 7.41, 0.5),
    ("Achernar", 1.629, -57.24, 0.46), ("Hadar", 14.064, -60.37, 0.6), ("Altair", 19.846, 8.87, 0.77),
    ("Acrux", 12.443, -63.10, 0.8), ("Aldebaran", 4.599, 16.51, 0.85), ("Antares", 16.490, -26.43, 1.06),
    ("Spica", 13.420, -11.16, 0.97), ("Pollux", 7.755, 28.03, 1.14), ("Fomalhaut", 22.961, -29.62, 1.16),
    ("Deneb", 20.690, 45.28, 1.25), ("Mimosa", 12.795, -59.69, 1.25), ("Regulus", 10.140, 11.97, 1.36),
    ("Adhara", 6.977, -28.97, 1.5), ("Castor", 7.577, 31.89, 1.58), ("Gacrux", 12.519, -57.11, 1.63),
    ("Shaula", 17.560, -37.10, 1.62), ("Bellatrix", 5.419, 6.35, 1.64), ("Elnath", 5.438, 28.61, 1.65),
    ("Alnilam", 5.604, -1.20, 1.69), ("Alnitak", 5.679, -1.94, 1.77), ("Alioth", 12.900, 55.96, 1.77),
    ("Mirfak", 3.405, 49.86, 1.8), ("Dubhe", 11.062, 61.75, 1.79), ("Kaus Australis", 18.403, -34.38, 1.85),
    ("Alkaid", 13.792, 49.31, 1.86), ("Menkalinan", 5.992, 44.95, 1.9), ("Alhena", 6.629, 16.40, 1.93),
    ("Polaris", 2.530, 89.26, 1.98), ("Mirzam", 6.378, -17.96, 1.98), ("Alphard", 9.460, -8.66, 2.0),
    ("Hamal", 2.120, 23.46, 2.0), ("Diphda", 0.726, -17.99, 2.04), ("Nunki", 18.921, -26.30, 2.05),
    ("Mizar", 13.399, 54.93, 2.23), ("Saiph", 5.796, -9.67, 2.09), ("Mintaka", 5.533, -0.30, 2.23),
    ("Alpheratz", 0.140, 29.09, 2.06), ("Mirach", 1.162, 35.62, 2.05), ("Algieba", 10.333, 19.84, 2.08),
    ("Kochab", 14.845, 74.16, 2.08), ("Rasalhague", 17.582, 12.56, 2.08), ("Algol", 3.136, 40.96, 2.1),
    ("Denebola", 11.818, 14.57, 2.14), ("Sadr", 20.371, 40.26, 2.2), ("Schedar", 0.675, 56.54, 2.24),
    ("Caph", 0.153, 59.15, 2.27), ("Gamma Cas", 0.945, 60.72, 2.4), ("Merak", 11.031, 56.38, 2.37),
    ("Phecda", 11.897, 53.69, 2.44), ("Megrez", 12.257, 57.03, 3.3), ("Ruchbah", 1.430, 60.24, 2.7),
    ("Segin", 1.906, 63.67, 3.4), ("Markab", 23.079, 15.21, 2.49), ("Scheat", 23.063, 28.08, 2.42),
    ("Algenib", 0.221, 15.18, 2.83), ("Zosma", 11.235, 20.52, 2.56), ("Chertan", 11.237, 15.43, 3.3),
    ("Gienah Cyg", 20.770, 33.97, 2.46), ("Delta Cyg", 19.750, 45.13, 2.87), ("Albireo", 19.512, 27.96, 3.1),
    ("Sheliak", 18.835, 33.36, 3.5), ("Sulafat", 18.982, 32.69, 3.25), ("Tarazed", 19.771, 10.61, 2.72),
    ("Dschubba", 16.006, -22.62, 2.3), ("Sargas", 17.622, -43.00, 1.86), ("Delta Cru", 12.252, -58.75, 2.8),
    ("Ascella", 19.044, -29.88, 2.6), ("Kaus Media", 18.350, -29.83, 2.7), ("Wezen", 7.140, -26.39, 1.83),
)

# stars whose names are written on the chart, brightest first
NAMED = ("Sirius", "Canopus", "Arcturus", "Vega", "Capella", "Rigel", "Procyon", "Betelgeuse", "Altair", "Aldebaran",
         "Antares", "Spica", "Pollux", "Fomalhaut", "Deneb", "Regulus", "Polaris", "Acrux", "Achernar")

LINES: tuple[tuple[str, str], ...] = (
    ("Betelgeuse", "Bellatrix"), ("Bellatrix", "Mintaka"), ("Mintaka", "Alnilam"), ("Alnilam", "Alnitak"),
    ("Alnitak", "Betelgeuse"), ("Mintaka", "Rigel"), ("Alnitak", "Saiph"), ("Saiph", "Rigel"),
    ("Dubhe", "Merak"), ("Merak", "Phecda"), ("Phecda", "Megrez"), ("Megrez", "Dubhe"), ("Megrez", "Alioth"),
    ("Alioth", "Mizar"), ("Mizar", "Alkaid"),
    ("Caph", "Schedar"), ("Schedar", "Gamma Cas"), ("Gamma Cas", "Ruchbah"), ("Ruchbah", "Segin"),
    ("Regulus", "Algieba"), ("Algieba", "Zosma"), ("Zosma", "Denebola"), ("Denebola", "Chertan"),
    ("Chertan", "Regulus"), ("Zosma", "Chertan"),
    ("Deneb", "Sadr"), ("Sadr", "Albireo"), ("Delta Cyg", "Sadr"), ("Sadr", "Gienah Cyg"),
    ("Vega", "Sheliak"), ("Sheliak", "Sulafat"), ("Sulafat", "Vega"), ("Tarazed", "Altair"),
    ("Capella", "Menkalinan"), ("Menkalinan", "Elnath"), ("Elnath", "Aldebaran"), ("Castor", "Pollux"),
    ("Pollux", "Alhena"), ("Sirius", "Mirzam"), ("Sirius", "Wezen"), ("Wezen", "Adhara"),
    ("Alpheratz", "Scheat"), ("Scheat", "Markab"), ("Markab", "Algenib"), ("Algenib", "Alpheratz"),
    ("Alpheratz", "Mirach"), ("Dschubba", "Antares"), ("Antares", "Sargas"), ("Sargas", "Shaula"),
    ("Acrux", "Gacrux"), ("Mimosa", "Delta Cru"), ("Kaus Australis", "Kaus Media"), ("Kaus Media", "Nunki"),
    ("Nunki", "Ascella"), ("Ascella", "Kaus Australis"),
)
