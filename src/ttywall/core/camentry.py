"""One camera of a camera page (``graphics.cameras``, docs/plugins/camera.md "Camera pages"): the entry may be a
string ``"<source>/<camera>"`` or a mapping with the per-camera settings. ``parse_entry`` checks and normalises it
(config load, web writes and the renderer all use it), so the rest of the code sees one shape only."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

ROTATIONS = (0, 90, 180, 270)
KEYS = ("source", "camera", "label", "interval", "fit", "rotate", "crop", "sharpen", "caption")
MIN_INTERVAL, MAX_INTERVAL = 0.5, 60.0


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

    def tile_opts(self) -> tuple:
        """What the scene needs per tile (hashable: part of the scene's cache key)."""
        return (self.fit, self.rotate, self.crop, self.sharpen, self.caption)


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def parse_entry(raw: Any, where: str = "camera") -> CamEntry:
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
    if interval is not None and (not _num(interval) or not MIN_INTERVAL <= interval <= MAX_INTERVAL):
        raise ValueError(f"{where}.interval: seconds from {MIN_INTERVAL:g} to {MAX_INTERVAL:g}")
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
    return CamEntry(source, camera, label, None if interval is None else float(interval), fit, int(rot), crop,
                    raw.get("sharpen"), raw.get("caption"))


def parse_entries(raw: Any, where: str = "cameras") -> list[CamEntry]:
    return [parse_entry(c, f"{where}.{i}") for i, c in enumerate(raw or [])]
