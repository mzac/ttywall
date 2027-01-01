"""Synthetic data for the picture page: a globe drawn from the bundled coast lines (no real picture), and the states of
a ``picture`` source."""
from __future__ import annotations

import math
import random
from datetime import datetime, timezone

from PIL import Image, ImageDraw, ImageFilter

from ttywall.core.astro import sun_point
from ttywall.core.photos import PictureState, Still
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins.base import Photo
from ttywall.render.gfx.worldmap import land_rings

NOW = datetime(2026, 12, 22, 21, 30, tzinfo=timezone.utc).timestamp()
TAKEN = NOW - 600
LON = -75.2


def globe(side: int = 1808, lon0: float = LON, when: float = TAKEN) -> Image.Image:
    """A stand-in for a full-disk picture: sea, coast lines' land and soft cloud spots, shaded by the Sun of ``when``."""
    small = side // 2
    img = Image.new("RGB", (small, small))
    d = ImageDraw.Draw(img)
    r = small * 0.497
    cx = cy = small / 2
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(14, 46, 94))
    for ring in land_rings():
        pts = []
        seen = 0
        for lat, lon in ring:
            la, dl = math.radians(lat), math.radians(lon - lon0)
            x, y, z = math.cos(la) * math.sin(dl), math.sin(la), math.cos(la) * math.cos(dl)
            if z < 0:                                           # behind: pushed to the edge
                k = 1 / max(1e-6, math.hypot(x, y))
                x, y = x * k, y * k
            else:
                seen += 1
            pts.append((cx + r * x, cy - r * y))
        if seen and len(pts) > 2:
            d.polygon(pts, fill=(66, 100, 58))
    rng = random.Random(3)
    cloud = Image.new("L", (small, small), 0)
    cd = ImageDraw.Draw(cloud)
    for _ in range(420):
        a, q = rng.uniform(0, 6.283), math.sqrt(rng.random()) * r * 0.95
        x, y = cx + q * math.cos(a), cy + q * math.sin(a)
        w, h = rng.uniform(small / 90, small / 18), rng.uniform(small / 200, small / 60)
        cd.ellipse([x - w, y - h, x + w, y + h], fill=rng.randrange(70, 220))
    cloud = cloud.filter(ImageFilter.GaussianBlur(small / 200))
    img.paste((232, 236, 244), (0, 0), cloud)
    slat, slon = sun_point(when)
    sla, sdl = math.radians(slat), math.radians(slon - lon0)
    sun = (math.cos(sla) * math.sin(sdl), math.sin(sla), math.cos(sla) * math.cos(sdl))
    g = 96
    light = []
    for j in range(g):
        v = 1 - (j + 0.5) / g * 2
        for i in range(g):
            u = (i + 0.5) / g * 2 - 1
            z = math.sqrt(max(0.0, 1 - u * u - v * v))
            mu = u * sun[0] + v * sun[1] + z * sun[2]
            light.append(int(255 * max(0.16, min(1.0, 0.25 + mu))))
    shade = Image.frombytes("L", (g, g), bytes(light)).resize((small, small), Image.Resampling.BICUBIC)
    img = Image.composite(img, Image.new("RGB", img.size), shade)
    mask = Image.new("L", (small, small), 0)
    ImageDraw.Draw(mask).ellipse([cx - r, cy - r, cx + r, cy + r], fill=255)
    out = Image.new("RGB", (small, small))
    out.paste(img, (0, 0), mask)
    return out.resize((side, side), Image.Resampling.BICUBIC)


def facts(preset: str = "goes_east", **kw):
    base = {"preset": preset, "caption": "GOES-19 GeoColor, full disc", "satellite": "GOES-19", "frames": 1,
            "every": 600.0, "old_after": 3600.0, "credit": "NOAA / NESDIS / STAR", "credit_required": True,
            "taken": TAKEN, "stamp": "published", "view_lat": 0.0, "view_lon": LON}
    if preset == "epic":
        base.update(caption="The sunlit side of the Earth, from DSCOVR", satellite="", frames=11, old_after=345600.0,
                    credit="NASA EPIC / DSCOVR", stamp="taken", taken=NOW - 2 * 86400, view_lat=-23.0, view_lon=-40.0)
    if preset == "custom":
        base = {"preset": "custom", "caption": "The harbour at Northfield", "satellite": "", "frames": 1,
                "every": 600.0, "old_after": 0.0, "credit": "Northfield Harbour Office", "credit_required": True,
                "taken": TAKEN, "stamp": "published"}
    base.update(kw)
    return base


def view(preset: str = "goes_east", state: SourceState = SourceState.FRESH, now: float = NOW, **kw) -> SourceView:
    return SourceView("picture", (), facts(preset, **kw), SourceStatus(state=state, last_ok=now - 60), now, "UTC")


def pictures(preset: str = "goes_east", error: str = "", image: bool = True, side: int = 1808) -> PictureState:
    """What the hub would hand the scene."""
    if not image:
        return PictureState(True, Photo("a", taken=TAKEN), None, None, error)
    epic = preset == "epic"
    lon = -40.0 if epic else LON
    taken = NOW - 2 * 86400 if epic else TAKEN
    current = Photo("now", taken=taken)
    earlier = []
    if preset != "custom":
        for k in range(7, -1, -1):
            t = taken - k * 3 * 3600
            here = k == (3 if epic else 0)
            photo = Photo("now" if here else f"p{k}", taken=t)
            turn = lon - (k - 3) * 45 if epic else lon      # EPIC: the Earth turns through the day
            earlier.append(Still(photo, globe(330, turn, t)))
        if epic:
            current = next(e.photo for e in earlier if e.photo.id == "now")
            taken = current.taken
    full = globe(side, lon, taken)
    return PictureState(True, current, current, full, error, tuple(earlier), preset.startswith("goes"))
