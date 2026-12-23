"""One camera of a camera page (``graphics.cameras``, docs/plugins/camera.md "Camera pages"): the entry may be a
string ``"<source>/<camera>"`` or a mapping with the per-camera settings. ``parse_entry`` checks and normalises it
(config load, web writes and the renderer all use it), so the rest of the code sees one shape only."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

ROTATIONS = (0, 90, 180, 270)
KEYS = ("source", "camera", "label", "interval", "fit", "rotate", "crop", "sharpen", "caption", "at")
GRID_DEFAULT = (12, 8)
GRID_MAX = 24
MIN_INTERVAL, MAX_INTERVAL = 0.5, 60.0
VIDEO_MIN_INTERVAL = 0.1     # page option ``video: true`` (docs/design/camera-video.md): up to 10 pictures a second
VIDEO_MAX_CAMERAS = 4        # measured there: four cameras at 10 a second


@dataclass(frozen=True)
class CamEntry:
    source: str
    camera: str
    label: str = ""
    interval: float | None = None                       # seconds; None = the page's interval
    fit: str | None = None                              # fit | fill; None = the page's
    rotate: int = 0                                     # degrees clockwise
    crop: tuple[float, float, float, float] | None = None   # x, y, w, h in percent of the (rotated) picture
    sharpen: bool | None = None
    caption: bool | None = None
    at: tuple[int, int, int, int] | None = None         # x, y, w, h in grid cells (layout: custom)

    def tile_opts(self) -> tuple:
        """What the scene needs per tile (hashable: part of the scene's cache key)."""
        return (self.fit, self.rotate, self.crop, self.sharpen, self.caption)


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def parse_entry(raw: Any, where: str = "camera", video: bool = False) -> CamEntry:
    """A ``CamEntry`` from a string or mapping. Raises ``ValueError`` with a message starting with ``where``."""
    if isinstance(raw, str):
        raw = {"camera": raw}
    if not isinstance(raw, Mapping):
        raise ValueError(f"{where}: give '<source>/<camera>' or a mapping")
    unknown = sorted(set(raw) - set(KEYS))
    if unknown:
        raise ValueError(f"{where}: unknown option {', '.join(map(str, unknown))} (known: {', '.join(KEYS)})")
    source, camera = str(raw.get("source") or ""), str(raw.get("camera") or "")
    if not source:
        source, _, camera = camera.partition("/")
    if not source or not camera:
        raise ValueError(f"{where}: name the camera as '<source>/<camera>' (or give source and camera)")
    label = raw.get("label", "")
    if not isinstance(label, str) or len(label) > 60:
        raise ValueError(f"{where}.label: text of at most 60 characters")
    interval = raw.get("interval")
    lo = VIDEO_MIN_INTERVAL if video else MIN_INTERVAL
    if interval is not None and (not _num(interval) or not lo <= interval <= MAX_INTERVAL):
        raise ValueError(f"{where}.interval: seconds from {lo:g} to {MAX_INTERVAL:g}"
                         + ("" if video else " (below 0.5 needs 'video: true', on a page with at most 4 cameras)"))
    fit = raw.get("fit")
    if fit is not None and fit not in ("fit", "fill"):
        raise ValueError(f"{where}.fit: allowed: fit, fill")
    rot = raw.get("rotate", 0)
    if isinstance(rot, bool) or rot not in ROTATIONS:
        raise ValueError(f"{where}.rotate: allowed: 0, 90, 180, 270 (degrees clockwise)")
    crop = raw.get("crop")
    if crop is not None:
        if not isinstance(crop, (list, tuple)) or len(crop) != 4 or not all(_num(c) for c in crop):
            raise ValueError(f"{where}.crop: four numbers [x, y, width, height] in percent")
        x, y, w, h = (float(c) for c in crop)
        if x < 0 or y < 0 or w < 1 or h < 1 or x + w > 100.001 or y + h > 100.001:
            raise ValueError(f"{where}.crop: x and y from 0, width and height from 1, and the area inside the picture "
                             "(x + width and y + height at most 100)")
        crop = (x, y, w, h)
    for k in ("sharpen", "caption"):
        if raw.get(k) is not None and not isinstance(raw[k], bool):
            raise ValueError(f"{where}.{k}: allowed: true, false")
    at = raw.get("at")
    if at is not None:
        if (not isinstance(at, (list, tuple)) or len(at) != 4 or not all(isinstance(c, int) and not isinstance(c, bool) for c in at)
                or at[0] < 0 or at[1] < 0 or at[2] < 1 or at[3] < 1):
            raise ValueError(f"{where}.at: four whole numbers [x, y, width, height] in grid cells "
                             "(x and y from 0, width and height from 1)")
        at = tuple(at)
    return CamEntry(source, camera, label, None if interval is None else float(interval), fit, int(rot), crop,
                    raw.get("sharpen"), raw.get("caption"), at)


def parse_entries(raw: Any, where: str = "cameras", video: bool = False) -> list[CamEntry]:
    return [parse_entry(c, f"{where}.{i}", video) for i, c in enumerate(raw or [])]


def parse_grid(raw: Any, where: str = "graphics.grid") -> tuple[int, int]:
    """(columns, rows) of the custom layout's grid; ``None`` = the default."""
    if raw is None:
        return GRID_DEFAULT
    if (not isinstance(raw, (list, tuple)) or len(raw) != 2
            or not all(isinstance(c, int) and not isinstance(c, bool) and 1 <= c <= GRID_MAX for c in raw)):
        raise ValueError(f"{where}: [columns, rows], whole numbers from 1 to {GRID_MAX}")
    return int(raw[0]), int(raw[1])


def parse_camera_page(g: Mapping[str, Any], where: str = "graphics") -> tuple[list[CamEntry], tuple[int, int]]:
    """The entries and grid of a camera page's ``graphics`` option, with the checks of ``layout: custom`` (every
    camera has ``at``, inside the grid, no two overlapping). Raises ``ValueError`` naming the entry."""
    video = g.get("video", False)
    if not isinstance(video, bool):
        raise ValueError(f"{where}.video: true or false")
    n = len(g.get("cameras") or [])
    if video and not 1 <= n <= VIDEO_MAX_CAMERAS:
        raise ValueError(f"{where}.video: smooth video is for a page with 1 to {VIDEO_MAX_CAMERAS} cameras "
                         f"(this one has {n})")
    if not isinstance(g.get("thumbnail", False), bool):
        raise ValueError(f"{where}.thumbnail: true or false")
    entries = parse_entries(g.get("cameras"), f"{where}.cameras", video)
    iv = g.get("interval")
    if iv is not None and not video and _num(iv) and iv < MIN_INTERVAL:
        raise ValueError(f"{where}.interval: at least {MIN_INTERVAL:g} seconds (below that needs 'video: true')")
    grid = parse_grid(g.get("grid"), f"{where}.grid")
    if g.get("layout") == "custom":
        for i, e in enumerate(entries):
            w = f"{where}.cameras.{i}.at"
            if e.at is None:
                raise ValueError(f"{w}: layout custom needs a place for every camera: [x, y, width, height] in grid cells")
            x, y, cw, ch = e.at
            if x + cw > grid[0] or y + ch > grid[1]:
                raise ValueError(f"{w}: outside the {grid[0]}x{grid[1]} grid")
            for j in range(i):
                ox, oy, ow, oh = entries[j].at  # type: ignore[misc]
                if x < ox + ow and ox < x + cw and y < oy + oh and oy < y + ch:
                    raise ValueError(f"{w}: overlaps the camera at cameras.{j}.at")
    return entries, grid


def reading_order(entries: list[CamEntry]) -> list[CamEntry]:
    """Custom layout: the keyboard walks the cameras by row, then column, of their place."""
    return sorted(entries, key=lambda e: (e.at[1], e.at[0]) if e.at else (0, 0))
