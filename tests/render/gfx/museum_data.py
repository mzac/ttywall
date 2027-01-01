"""Synthetic data for the museum page: paintings that do not exist, painted here from simple shapes (titles, artists and
the museum are invented), and the states of a ``museum`` source."""
from __future__ import annotations

import math
import random
from datetime import datetime, timezone
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter

from ttywall.core.photos import PictureState
from ttywall.core.state import SourceState, SourceStatus, SourceView
from ttywall.plugins.base import Photo

NOW = datetime(2026, 12, 22, 14, 27, tzinfo=timezone.utc).timestamp()
NEXT = datetime(2026, 12, 22, 15, 0, tzinfo=timezone.utc).timestamp()


def _strokes(ref: Image.Image, size: tuple[int, int], seed: int) -> Image.Image:
    """``ref`` painted again with short brush strokes, big ones first."""
    out = ref.resize(size, Image.Resampling.BICUBIC)
    d = ImageDraw.Draw(out)
    px, rng = ref.load(), random.Random(seed)
    k = size[0] / 1320
    for count, length, width in ((2200, 80, 24), (7000, 44, 12), (12000, 22, 6)):
        for _ in range(count):
            x, y = rng.random() * size[0], rng.random() * size[1]
            r, g, b = px[min(ref.width - 1, int(x / size[0] * ref.width)),
                         min(ref.height - 1, int(y / size[1] * ref.height))]
            j = rng.randint(-14, 14)
            a = math.sin(x / (90 * k) + y / (60 * k)) * 0.5
            dx, dy = math.cos(a) * length * k / 2, -math.sin(a) * length * k / 2
            d.line([(x - dx, y - dy), (x + dx, y + dy)],
                   fill=tuple(max(0, min(255, v + j)) for v in (r, g, b)), width=max(1, round(width * k)))
    return out


def _evening() -> Image.Image:
    w, h = 480, 320
    rng = random.Random(8)
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    hz = 180
    for y in range(hz):
        t = y / hz
        d.line([(0, y), (w, y)], fill=(int(52 + 198 * t), int(78 + 136 * t), int(132 + 8 * t)))
    d.ellipse([295, 125, 345, 175], fill=(255, 234, 176))
    for _ in range(22):
        x, y = rng.uniform(0, w), rng.uniform(10, 120)
        d.ellipse([x - 45, y - 7, x + 45, y + 7], fill=(202, 130 + rng.randrange(20), 142))
    for base, colour in ((150, (112, 110, 160)), (168, (62, 82, 112))):
        pts = [(0, hz)] + [(x, base - 20 * math.sin(x / 55 + base) - 8 * math.sin(x / 19)) for x in range(0, w + 1, 6)]
        d.polygon(pts + [(w, hz)], fill=colour)
    d.rectangle([0, hz, w, 258], fill=(92, 108, 140))
    for _ in range(60):
        y = rng.uniform(hz + 3, 255)
        x = 320 + rng.uniform(-1, 1) * (y - hz) * 0.6
        d.line([(x - 10, y), (x + 10, y)], fill=(248, 218, 148), width=2)
    d.polygon([(0, 262), (w, 250), (w, h), (0, h)], fill=(96, 112, 54))
    for _ in range(90):
        x, y = rng.uniform(0, w), rng.uniform(268, h)
        d.ellipse([x - 2, y - 2, x + 2, y + 2], fill=rng.choice([(206, 64, 48), (236, 228, 208), (170, 150, 70)]))
    for x, tall, half in ((62, 150, 13), (86, 176, 15), (112, 138, 12), (400, 100, 12), (424, 116, 13)):
        d.ellipse([x - half, 272 - tall, x + half, 278], fill=(28, 50, 40))
    return img.filter(ImageFilter.GaussianBlur(1))


def _composition() -> Image.Image:
    img = Image.new("RGB", (330, 440), (224, 208, 176))
    d = ImageDraw.Draw(img)
    d.polygon([(0, 255), (330, 194), (330, 440), (0, 440)], fill=(196, 170, 128))
    d.ellipse([33, 35, 244, 246], fill=(26, 52, 110))
    d.ellipse([152, 132, 323, 303], fill=(206, 70, 44))
    d.ellipse([185, 167, 277, 260], fill=(238, 150, 60))
    d.polygon([(26, 409), (132, 220), (172, 409)], fill=(214, 164, 52))
    d.polygon([(205, 427), (257, 308), (317, 427)], fill=(34, 120, 112))
    d.line([(16, 53), (313, 378)], fill=(24, 24, 28), width=2)
    return img.filter(ImageFilter.GaussianBlur(0.8))


@lru_cache(maxsize=4)
def painting(upright: bool = False, scale: int = 2) -> Image.Image:
    if upright:
        return _strokes(_composition(), (345 * scale, 460 * scale), 9)
    return _strokes(_evening(), (660 * scale, 440 * scale), 5)


def facts(upright: bool = False, **kw):
    base = {"work": "w1", "title": "Evening over the Mill Pond", "artist": "Edmond Vauclair", "date": "1887",
            "medium": "oil on canvas", "museum": "Example Museum of Art", "next_at": NEXT, "works": 120,
            "credit": "Picture and data: Example Museum of Art, Open Access (CC0)", "credit_required": False}
    if upright:
        base.update(title="Composition with Blue Sun", artist="Ilse Korvanen", date="1924", medium="tempera on board")
    base.update(kw)
    return base


def view(upright: bool = False, state: SourceState = SourceState.FRESH, **kw) -> SourceView:
    return SourceView("museum", (), facts(upright, **kw), SourceStatus(state=state, last_ok=NOW - 1500), NOW, "UTC")


def pictures(upright: bool = False, error: str = "", image: bool = True) -> PictureState:
    """What the hub would hand the scene."""
    photo = Photo("w1")
    if not image:
        return PictureState(True, photo, None, None, error)
    return PictureState(True, photo, photo, painting(upright), error)
