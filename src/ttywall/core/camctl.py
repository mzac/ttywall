"""Camera control (docs/plugins/camera.md "Showing a camera by command"): the cameras a display can be told to
show, and how a name from MQTT, the API or the web is turned into ``(source, camera)``. Names only: no picture, no
URL and no credential ever passes through here. The facts ``camera/<id>/name`` of the sources are the list."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from ttywall.core.camentry import parse_entry
from ttywall.core.pictures import PICTURE_SOURCE

DEFAULT_SECONDS = 120.0
MAX_SECONDS = 3600.0
NONE = "none"
_NAME = re.compile(r"^camera/(.+)/name$")


class CameraRefused(Exception):
    """A camera command that cannot be done; ``code`` is the API error code, ``status`` its HTTP status."""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


@dataclass(frozen=True)
class Choice:
    name: str          # what is shown (and what the MQTT select offers)
    source: str
    camera: str


def check_seconds(seconds: Any) -> float:
    """``seconds`` as a duration: None = the default (2 min), 0 = until cleared, at most one hour."""
    if seconds is None:
        return DEFAULT_SECONDS
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds != seconds \
            or not 0 <= seconds <= MAX_SECONDS:
        raise CameraRefused("invalid", f"seconds: 0 (until cleared) to {int(MAX_SECONDS)}", 422)
    return float(seconds)


def _source_cameras(store: Any, source: str) -> list[tuple[str, str]]:
    out = []
    for key, value in store.view(source).facts.items():
        m = _NAME.match(str(key))
        if m and isinstance(value, str) and value:
            out.append((m.group(1), value))
    return out


def choices(config: Any, store: Any, display: str) -> list[Choice]:
    """Every camera of the display's camera pages, then every other camera of the sources that have cameras, with a
    name each. A name two cameras share gets ``" (source)"`` added; order is stable."""
    sources = set(store.source_ids())
    found: list[tuple[str, str, str]] = []                   # (name, source, camera)
    seen: set[tuple[str, str]] = set()
    cams: dict[str, dict[str, str]] = {}                     # one scan of each source's facts
    pictures = getattr(store, "pictures", None)              # uploaded still pictures are cameras too (#283)
    if pictures is not None and (stills := pictures.list()):
        sources.add(PICTURE_SOURCE)
        cams[PICTURE_SOURCE] = {p.name: p.name for p in stills}

    def known_cameras(source: str) -> dict[str, str]:
        if source not in cams:
            cams[source] = dict(_source_cameras(store, source))
        return cams[source]

    def add(source: str, camera: str, label: str) -> None:
        if source in sources and (source, camera) not in seen:
            seen.add((source, camera))
            known = known_cameras(source)
            if source == PICTURE_SOURCE and camera not in known:
                seen.discard((source, camera))
                return
            name = label or known.get(camera) or camera.split(".", 1)[-1]
            found.append((name, source, camera))

    for page in config.page_names_for(display, store.display_state(display).get("dashboard")):
        g = (config.pages.get(page) or {}).get("graphics")
        if isinstance(g, dict) and g.get("scene") == "cameras":
            for raw in g.get("cameras") or []:
                try:
                    e = parse_entry(raw, video=True)   # names only; intervals were checked at load (#283)
                except ValueError:
                    continue
                add(e.source, e.camera, e.label)
    for source in sorted(sources, key=lambda s: (s == PICTURE_SOURCE, s)):
        for cid, name in sorted(known_cameras(source).items(), key=lambda kv: kv[1].lower()):
            add(source, cid, name)
    counts: dict[str, int] = {}
    for name, _s, _c in found:
        counts[name.lower()] = counts.get(name.lower(), 0) + 1
    # a camera named like the clear option gets its source added, so the select can tell them apart
    return [Choice(f"{n} ({s})" if counts[n.lower()] > 1 or n.strip().lower() == NONE else n, s, c)
            for n, s, c in found]


def options(config: Any, store: Any, display: str) -> list[str]:
    """The MQTT select's options: ``none`` first, then the camera names in alphabetical order (case ignored)."""
    return [NONE] + sorted((c.name for c in choices(config, store, display)), key=lambda n: (n.lower(), n))


def resolve(config: Any, store: Any, display: str, text: Any) -> Choice:
    """The camera a command names: a name as shown (case does not matter), ``<source>/<camera>`` or a camera id
    that only one source has. Raises ``CameraRefused`` (422 ``unknown_camera``) otherwise."""
    if not isinstance(text, str) or not text.strip():
        raise CameraRefused("invalid", "name a camera: its name as shown, or <source>/<camera>", 422)
    t = text.strip()
    cs = choices(config, store, display)
    for test in (lambda c: c.name == t, lambda c: f"{c.source}/{c.camera}" == t,
                 lambda c: c.name.lower() == t.lower(), lambda c: c.camera == t):
        hit = [c for c in cs if test(c)]
        if len(hit) == 1:
            return hit[0]
        if len(hit) > 1:
            raise CameraRefused("ambiguous_camera", f'"{t}" names more than one camera: use <source>/<camera>', 422)
    raise CameraRefused("unknown_camera", f'no camera "{t}" (the sources list their cameras as facts camera/<id>/name)',
                        422)
