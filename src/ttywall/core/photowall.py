"""The geometry of the photo layouts that show several photos at once (``collage``, ``polaroids``, ``filmstrip``,
#905): which arrangement of tiles cuts the least, and which photo may go where. Pure Python, no Pillow; the
``PhotoHub`` (``core/photos.py``) decides what changes, the scene (``render/gfx/photos.py``) draws it."""
from __future__ import annotations

import functools
import itertools
from typing import Sequence

WALLS = ("collage", "polaroids", "filmstrip")
PLACES = {"collage": 5, "polaroids": 4, "filmstrip": 5}       # tiles; for filmstrip the small ones beside the large
FEWEST = 3                          # a collage drops tiles down to this to avoid cutting too much
GAP = 10                            # between the tiles of a collage, in pixels on a screen 1080 wide or high
CROP_MAX = 0.18                     # the owner's rule: at most this much of a photo is cut away to fill a place
PANORAMA = 2.4                      # this wide (or 1 / this tall) is always shown whole
COLLAGE_MIN_LONG = 600              # smaller photos would be enlarged too much in a tile
POLAROID_MIN_SIDE = 280             # the square picture of a print is about 425 pixels
#: the long side a tile's decoded picture is reduced to (memory); the large photo of a filmstrip stays whole
TILE_SIDE = {"collage": 1280, "polaroids": 1280, "filmstrip": 640}

# the photo boxes of ordinary pages (``<source>.photo``, ``<source>.strip``): ``row<n>``, n photos side by side in a
# box of a page. Like the polaroids, the oldest is replaced, one at a time; every photo may have a place.
ROW_MAX = 6
for _n in range(1, ROW_MAX + 1):
    PLACES[f"row{_n}"] = _n
    TILE_SIDE[f"row{_n}"] = 1280 if _n == 1 else 960

Box = tuple[float, float, float, float]          # x, y, width, height as fractions of the screen

H, V = "H", "V"                                  # H = side by side, V = one above the other
_TREES = {
    2: [(H, 0, 1), (V, 0, 1)],
    3: [(H, 0, (V, 1, 2)), (H, (V, 0, 1), 2), (H, 0, 1, 2)],
    4: [(H, 0, (V, 1, (H, 2, 3))), (H, 0, (V, (H, 1, 2), 3)), (V, (H, 0, 1), (H, 2, 3)), (H, (V, 0, 1), (V, 2, 3)),
        (H, (V, (H, 0, 1), 2), 3)],
    5: [(H, 0, (V, (H, 1, 2), (H, 3, 4))), (H, (V, 0, 1), 2, (V, 3, 4)), (H, 0, (V, 1, 2), (V, 3, 4)),
        (V, (H, 0, 1), (H, 2, 3, 4)), (H, (V, 0, 1), (V, 2, (H, 3, 4)))],
}


def lost_by_filling(iw: float, ih: float, w: float, h: float) -> float:
    """The share of a photo that is cut away when it fills a place of w x h."""
    a, b = iw / ih, w / h
    return 1.0 - min(a, b) / max(a, b)


def is_panorama(iw: int, ih: int) -> bool:
    return max(iw, ih) >= PANORAMA * min(iw, ih)


def eligible(wall: str, iw: int, ih: int) -> bool:
    """May a photo of this size have a tile (collage, polaroids), be the large one (filmstrip) or a small one of its
    strip (``strip``: any)."""
    if wall == "strip" or wall.startswith("row"):
        return True
    if is_panorama(iw, ih):
        return False
    if wall == "collage":
        return max(iw, ih) >= COLLAGE_MIN_LONG
    return wall != "polaroids" or min(iw, ih) >= POLAROID_MIN_SIDE


def reference(shape: float) -> tuple[float, float]:
    """A screen of shape ``shape`` (width / height) whose short side is 1080."""
    return (1080.0 * shape, 1080.0) if shape >= 1.0 else (1080.0, 1080.0 / shape)


def box_shape(box: Box, shape: float) -> tuple[float, float]:
    w, h = reference(shape)
    return box[2] * w, box[3] * h


def _mirrored(t):
    return t if isinstance(t, int) else (V if t[0] == H else H, *(_mirrored(x) for x in t[1:]))


def _ratio(t, rs: Sequence[float]) -> float:
    if isinstance(t, int):
        return rs[t]
    k = [_ratio(x, rs) for x in t[1:]]
    return sum(k) if t[0] == H else 1 / sum(1 / x for x in k)


def _slots(t, rs, x: float, y: float, w: float, h: float, out: dict) -> None:
    if isinstance(t, int):
        out[t] = (x, y, w, h)
        return
    k = [_ratio(q, rs) for q in t[1:]]
    if t[0] == H:
        room = w - GAP * (len(k) - 1)
        for q, r in zip(t[1:], k):
            ww = room * r / sum(k)
            _slots(q, rs, x, y, ww, h, out)
            x += ww + GAP
    else:
        room, s = h - GAP * (len(k) - 1), sum(1 / r for r in k)
        for q, r in zip(t[1:], k):
            hh = room / r / s
            _slots(q, rs, x, y, w, hh, out)
            y += hh + GAP


@functools.lru_cache(maxsize=256)
def arrange(sizes: tuple[tuple[int, int], ...], shape: float) -> tuple[tuple[Box, ...], float]:
    """A collage of 2 to 5 photos of these pixel sizes: (their places, in the order given; the largest share cut from
    one). Every order in every arrangement is tried; the least cutting wins, tiles of similar size are preferred."""
    w, h = reference(shape)
    trees = list(_TREES[len(sizes)])
    if h > w:
        trees += [_mirrored(t) for t in trees]
    best = None
    for t in trees:
        for perm in itertools.permutations(range(len(sizes))):
            rs = [sizes[i][0] / sizes[i][1] for i in perm]
            out: dict = {}
            _slots(t, rs, 0.0, 0.0, w, h, out)
            losses = [lost_by_filling(*sizes[perm[i]], b[2], b[3]) for i, b in out.items()]
            areas = [b[2] * b[3] for b in out.values()]
            cost = max(losses) * 2 + sum(losses) + 0.06 * max(areas) / min(areas)
            if best is None or cost < best[0]:
                best = (cost, out, perm, max(losses))
    assert best is not None
    _cost, out, perm, worst = best
    boxes: list[Box] = [(0.0, 0.0, 1.0, 1.0)] * len(sizes)
    for slot, (x, y, bw, bh) in out.items():
        boxes[perm[slot]] = (x / w, y / h, bw / w, bh / h)
    return tuple(boxes), worst
