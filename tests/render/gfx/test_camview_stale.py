"""A stale camera tile: the picture under the text is built once, only the 'STALE m:ss' text changes (perf)."""
from __future__ import annotations

from PIL import Image, ImageChops

from ttywall.core.cameras import CameraFrame, CameraState
from ttywall.render.gfx import camview


def _state() -> CameraState:
    img = Image.new("RGB", (320, 180))
    img.putdata([((x * 3) % 256, (y * 5) % 256, (x + y) % 256) for y in range(180) for x in range(320)])
    return CameraState(frame=CameraFrame(image=img, t=1000.0, size=img.size, seq=1), interval=5.0)


def test_stale_tile_reuses_the_resized_picture(monkeypatch) -> None:
    camview._STALE_BASE.clear()
    st = _state()
    calls = []
    real = camview.fit_image
    monkeypatch.setattr(camview, "fit_image", lambda *a, **k: calls.append(1) or real(*a, **k))
    t0 = 1000.0 + camview.stale_after(5.0) + 10
    a = camview.tile(st, "cam", 200, 120, now=t0)
    b = camview.tile(st, "cam", 200, 120, now=t0 + 3)
    assert len(calls) == 1
    assert a.size == b.size == (200, 120)
    assert ImageChops.difference(a, b).getbbox() is not None          # the STALE text changed
    # the area above the caption strip is identical, and a cache miss gives the same bytes
    top = (0, 0, 200, 120 - camview.CAPTION_H)
    assert ImageChops.difference(a.crop(top), b.crop(top)).getbbox() is None
    camview._STALE_BASE.clear()
    assert camview.tile(st, "cam", 200, 120, now=t0 + 3).tobytes() == b.tobytes()


def test_stale_cache_is_bounded() -> None:
    camview._STALE_BASE.clear()
    st = _state()
    t0 = 1000.0 + camview.stale_after(5.0) + 10
    for w in range(100, 100 + camview._STALE_BASE_MAX + 5):
        camview.tile(st, "cam", w, 90, now=t0)
    assert len(camview._STALE_BASE) == camview._STALE_BASE_MAX
