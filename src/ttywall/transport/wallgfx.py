"""Graphics pages across a video wall (#134): the scene is drawn ONCE at the combined pixel size and every member's
pump gets its own part of the picture, so each member keeps its own differ, ack window, rate and rotation.

``WallPumps`` stands where a single ``GfxPump`` stands for the registry's scene code (start, feed, stop); the members'
pumps are the real ones of their sessions. All pumps render in the one worker thread of ``gfxpump`` and share one lock,
because they share the scene.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, replace
from typing import Any, Callable

from ttywall.core import walls as W

log = logging.getLogger("ttywall.gfx")

MAX_PIXELS = 20_000_000  # combined pixels of a wall shown as pictures (3x3 of 1920x1080 fits); a larger wall shows text


def upright(gfx: dict) -> tuple[int, int]:
    """(w, h) of the picture a scene draws for this framebuffer: swapped on a console turned by 90 or 270 degrees."""
    w, h = int(gfx["w"]), int(gfx["h"])
    return (h, w) if int(gfx.get("rotate", 0)) % 2 else (w, h)


def pixel_layout(wall: W.Wall, members: "list[tuple[str, Any]]", scale: int = 1) -> W.Layout:
    """``members``: (display id, viewer) of the connected members. The text rule (``core.walls.layout``) applied to
    pixels; a bezel of N cells is N cells of the first member's console."""
    sizes = {d: (upright(v.gfx)[0] // scale, upright(v.gfx)[1] // scale) for d, v in members}
    first = members[0][1]
    cell = first.gfx.get("cell")
    if not cell:
        w, h = upright(first.gfx)
        cell = (w // max(1, first.cols), h // max(1, first.rows))
    px = replace(wall, bezel_cols=wall.bezel_cols * cell[0] // scale, bezel_rows=wall.bezel_rows * cell[1] // scale)
    lay = W.layout(px, sizes)
    assert lay is not None
    return lay


class SharedScene:
    """The one scene of a wall and its last picture: a member that asks within the same frame period gets it again."""

    def __init__(self, scene: Any, fps: Callable[[], float]) -> None:
        self.scene, self._fps = scene, fps
        self.t = 0.0
        self.image: Any = None
        self.renders = 0
        self.wishes: dict[str, dict[int, Any]] = {"cheap_fade": {}, "motion": {}}  # per member's pump

    def wish(self, name: str, who: int, value: Any) -> Any:
        """What the scene gets when its pumps ask for different things: the choice that costs least. Without this a pump
        with little to do would undo, every tick, what an overloaded one asked for."""
        w = self.wishes[name]
        w[who] = value
        return max(w.values()) if name == "cheap_fade" else min(w.values())

    def render(self, t: float) -> Any:
        if self.image is None or not 0.0 <= t - self.t < 0.75 / max(1.0, self._fps()):
            self.image, self.t = self.scene.render(t), t
            self.renders += 1
        return self.image


class SliceScene:
    """A member's scene: ``render`` is its part of the shared picture, everything else is the shared scene's."""

    _OWN = ("_shared", "_box", "_full", "_part")

    def __init__(self, shared: SharedScene, box: tuple[int, int, int, int]) -> None:
        self._shared, self._box = shared, box
        self._full: Any = None
        self._part: Any = None

    def render(self, t: float) -> Any:
        full = self._shared.render(t)
        if full is not self._full:  # the same shared picture = the same part, so the pump skips it without a diff
            self._full, self._part = full, full.crop(self._box)
        return self._part

    def __getattr__(self, name: str) -> Any:
        if name == "cheap_fade" and id(self) in self._shared.wishes[name]:
            return self._shared.wishes[name][id(self)]  # this pump's own choice, so it logs a change only once
        if name == "set_motion_scale":
            fn = getattr(self._shared.scene, name)
            return lambda scale: fn(self._shared.wish("motion", id(self), scale))
        return getattr(self._shared.scene, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in self._OWN:
            object.__setattr__(self, name, value)
        elif name == "cheap_fade":
            self._shared.scene.cheap_fade = self._shared.wish(name, id(self), value)
        elif name == "max_fps":
            self._shared.scene.max_fps = self._shared._fps()  # drawn at the slowest member's rate
        else:
            setattr(self._shared.scene, name, value)


@dataclass
class WallPumps:
    members: "list[tuple[Any, Any]]"  # (viewer, its GfxPump)

    def _live(self) -> "list[Any]":
        """The members' pumps still in use (the registry takes one away for a member's identify)."""
        return [p for v, p in self.members if v.gfx_pump is p] or [self.members[0][1]]

    @property
    def running(self) -> bool:
        # a session that is closing has ended its pump: that is no fault of the scene, the member leaves in a moment
        return all(p.running or getattr(p.session, "dead", False) for v, p in self.members if v.gfx_pump is p)

    @property
    def scene(self) -> Any:
        return self._live()[0].scene

    @property
    def night(self) -> bool:
        return self._live()[0].night

    def set_look(self, lk: Any) -> None:
        for _, p in self.members:
            p.set_look(lk)

    def with_scene(self, fn: Callable[[Any], Any]) -> Any:
        return self._live()[0].with_scene(fn)

    def with_scene_async(self, fn: Callable[[Any], Any]) -> None:
        self._live()[0].with_scene_async(fn)


def start(wall: W.Wall, members: "list[tuple[str, Any]]", make: Callable[[int, int, str], Any], **kw: Any
          ) -> WallPumps | None:
    """Start one pump per member over one shared scene (``kw``: what ``gfx_start`` takes). None when a member's
    session cannot; the ones already started are stopped."""
    scale = kw.get("scale", 1)
    lay = pixel_layout(wall, members, scale)
    scene = make(lay.cols, lay.rows, members[0][1].gfx["fmt"])
    pumps: list[tuple[Any, Any]] = []
    shared = SharedScene(scene, lambda: min((p.fps for _, p in pumps), default=kw.get("fps", 15.0)))
    lock = threading.Lock()
    try:
        for did, v in members:
            x, y = lay.origin[did]

            def part(w: int, h: int, fmt: str, _x: int = x, _y: int = y) -> Any:
                return SliceScene(shared, (_x, _y, _x + w, _y + h))

            pump = v.gfx_start(part, **kw)
            if pump is None:
                break
            pump.lock = lock  # before its task first runs: one scene, one lock
            pumps.append((v, pump))
    except Exception:
        _stop(pumps)
        raise
    if len(pumps) != len(members):
        _stop(pumps)
        return None
    return WallPumps(pumps)


def _stop(pumps: "list[tuple[Any, Any]]") -> None:
    for v, _ in pumps:
        try:
            v.gfx_stop()
        except Exception:  # noqa: BLE001
            log.exception("stopping graphics of %s failed", v.display_id)
