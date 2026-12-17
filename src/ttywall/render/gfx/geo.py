"""Geometry of the graphics radar's map: the azimuthal equidistant projection centred on the receiver (the same one
the blips use: ``plugins._adsb.offset_km`` = great-circle distance and initial bearing) and Web Mercator tiles.
Positions of the globe exist only here and in ``map.py``; nothing in this module logs or stores a position."""
from __future__ import annotations

import math

from ttywall.plugins._adsb import EARTH_KM, offset_km  # noqa: F401  (offset_km: the blips' own forward projection)

MAX_LAT = 85.0511287798


class Proj:
    """Azimuthal equidistant projection centred on (lat0, lon0): ``fwd`` (lat, lon) -> (east, north) km and ``inv``."""
    __slots__ = ("lat0", "lon0", "sp", "cp")

    def __init__(self, lat0: float, lon0: float) -> None:
        self.lat0, self.lon0 = lat0, lon0
        self.sp, self.cp = math.sin(math.radians(lat0)), math.cos(math.radians(lat0))

    def fwd(self, lat: float, lon: float) -> tuple[float, float]:
        p2 = math.radians(lat)
        dl = math.radians(lon - self.lon0)
        sp2, cp2 = math.sin(p2), math.cos(p2)
        s_h = math.sin((p2 - math.radians(self.lat0)) / 2)
        a = s_h * s_h + self.cp * cp2 * math.sin(dl / 2) ** 2
        d = 2 * EARTH_KM * math.asin(min(1.0, math.sqrt(a)))
        b = math.atan2(math.sin(dl) * cp2, self.cp * sp2 - self.sp * cp2 * math.cos(dl))
        return d * math.sin(b), d * math.cos(b)

    def inv(self, e: float, n: float) -> tuple[float, float]:
        d = math.hypot(e, n) / EARTH_KM
        if d == 0:
            return self.lat0, self.lon0
        b = math.atan2(e, n)
        sd, cd = math.sin(d), math.cos(d)
        sl = max(-1.0, min(1.0, self.sp * cd + self.cp * sd * math.cos(b)))
        lat = math.asin(sl)
        lon = math.radians(self.lon0) + math.atan2(math.sin(b) * sd * self.cp, cd - self.sp * sl)
        return math.degrees(lat), (math.degrees(lon) + 180.0) % 360.0 - 180.0


# ---- Web Mercator (XYZ tiles, 256 px) ---------------------------------------------------------------------------
def merc_px(lat: float, lon: float, z: int) -> tuple[float, float]:
    """Pixel position in the world picture of zoom ``z`` (256 * 2**z wide)."""
    n = 256 * (1 << z)
    lat = max(-MAX_LAT, min(MAX_LAT, lat))
    s = math.sin(math.radians(lat))
    return (lon + 180.0) / 360.0 * n, (0.5 - math.log((1 + s) / (1 - s)) / (4 * math.pi)) * n


def merc_res_km(lat: float, z: int) -> float:
    """Kilometres per pixel at ``lat`` and zoom ``z``."""
    return 40075.016686 * math.cos(math.radians(max(-MAX_LAT, min(MAX_LAT, lat)))) / (256 * (1 << z))
