"""#243: the page editor's preview as a graphics display shows it (``POST /api/v1/pages/preview``, mode graphics):
role, size limits, unknown displays, scene options, one render per session, and no camera picture without permission.
Synthetic data only."""
from __future__ import annotations

import asyncio
import base64
import io
import time

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.web.test_m11 import call, wenv  # noqa: E402,F401 - the fixture
from ttywall.core.cameras import CameraFrame, CameraState  # noqa: E402
from ttywall.web import gfxpreview  # noqa: E402

PROBLEMS = {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "problems", "at": [0, 0, 6, 12]}]}
CAMERA = (250, 10, 250)     # a colour no theme has


def picture(d):
    head, data = d["image"].split(",", 1)
    assert head in ("data:image/png;base64", "data:image/jpeg;base64")
    return Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")


def magenta(img):
    return sum(1 for r, g, b in img.resize((160, 90), Image.Resampling.NEAREST).get_flattened_data()
               if r > 200 and g < 80 and b > 200)


class Hub:
    max_streams = 8

    def __init__(self):
        self.asked = []
        frame = CameraFrame(Image.new("RGB", (640, 360), CAMERA), time.time(), (640, 360), 1)
        self.state = CameraState(frame=frame)

    def active(self):
        return []

    def want(self, source, camera, interval):
        self.asked.append((source, camera))
        return self.state


def cameras_env(e):
    """A camera source and a hub that has one picture."""
    from ttywall.plugins._camera import CameraWidget

    e.store.register_source("cams", widgets={"camera": CameraWidget})
    e.registry.cameras = Hub()
    return e.registry.cameras


async def test_a_text_page_is_drawn_at_the_screen_size(wenv):  # noqa: F811
    st, d = await call(wenv, "post", "pages/preview", {"page": PROBLEMS, "mode": "graphics", "width": 1280, "height": 720})
    assert st == 200, d
    assert (d["width"], d["height"], d["cols"], d["rows"], d["cell"]) == (1280, 720, 160, 45, [8, 16])
    assert d["scene"] == "text" and d["cameras"] is None and d["region"] == [0, 16, 1280, 688]
    assert picture(d).size == (1280, 720) and d["lines"]


async def test_text_mode_is_unchanged(wenv):  # noqa: F811
    st, d = await call(wenv, "post", "pages/preview", {"page": PROBLEMS, "cols": 160, "rows": 45})
    assert st == 200 and "image" not in d


async def test_a_scene_page_is_the_scene(wenv):  # noqa: F811
    page = {"grid": {"cols": 1, "rows": 1}, "boxes": [], "graphics": {"scene": "clock", "colour": "blue"}}
    st, d = await call(wenv, "post", "pages/preview", {"page": page, "mode": "graphics", "width": 800, "height": 480})
    assert st == 200 and d["scene"] == "clock"
    assert (50, 120, 255) in set(picture(d).get_flattened_data())
    page["graphics"]["tz"] = "Mars/Base"
    st, d = await call(wenv, "post", "pages/preview", {"page": page, "mode": "graphics"})
    assert st == 422


@pytest.mark.parametrize("body,status", [
    ({"width": 100000, "height": 720}, 422), ({"width": 10, "height": 10}, 422), ({"width": "1280", "height": 720}, 422),
    ({"display": "no-such-display"}, 404), ({"mode": "video"}, 422)])
async def test_size_limits_and_stale_ids(wenv, body, status):  # noqa: F811
    st, d = await call(wenv, "post", "pages/preview", {"page": PROBLEMS, "mode": "graphics", **body})
    assert st == status, d
    st, _ = await call(wenv, "post", "pages/preview", {"page": "no-such-page", "mode": "graphics"})
    assert st == 404


async def test_a_viewer_gets_nothing(wenv):  # noqa: F811
    from aiohttp.test_utils import TestClient, TestServer

    wenv.add_user("vera", "viewer", "viewer-password-1")
    async with TestClient(TestServer(wenv.app)) as c2:
        d = await wenv.login("vera", "viewer-password-1", c2)
        r = await c2.post("/api/v1/pages/preview", json={"page": PROBLEMS, "mode": "graphics", "cameras": "live"},
                          headers={"X-CSRF-Token": d["csrf_token"]})
        assert r.status == 403


CAMERA_PAGES = [
    {"grid": {"cols": 12, "rows": 12}, "boxes": [], "graphics": {"scene": "cameras", "cameras": ["cams/door"]}},
    {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "cams.camera", "at": [0, 0, 6, 6], "options": {"camera": "door"}}]},
]


@pytest.mark.parametrize("page", CAMERA_PAGES)
async def test_camera_pictures_only_when_asked_by_a_signed_in_admin(wenv, page):  # noqa: F811
    e = wenv
    hub = cameras_env(e)
    body = {"page": page, "mode": "graphics", "width": 1280, "height": 720}
    st, d = await call(e, "post", "pages/preview", body)
    assert st == 200 and d["cameras"] == "placeholder", d
    assert not hub.asked and magenta(picture(d)) == 0            # nothing fetched, nothing sent

    token = e.add_token("admin")                                  # an API token is not a signed-in person
    e.client.session.cookie_jar.clear()
    r = await e.client.post("/api/v1/pages/preview", json={**body, "cameras": "live"},
                            headers={"Authorization": f"Bearer {token}"})
    d = await r.json()
    assert r.status == 200 and d["cameras"] == "placeholder" and not hub.asked and magenta(picture(d)) == 0

    await e.login()
    st, d = await call(e, "post", "pages/preview", {**body, "cameras": "live"})
    assert st == 200 and d["cameras"] == "live" and d["image"].startswith("data:image/jpeg"), d
    assert hub.asked and magenta(picture(d)) > 100
    assert not e.ctx.preview._cache or all(v[1]["cameras"] != "live" for v in e.ctx.preview._cache.values())


async def test_one_render_per_session_and_an_older_wait_is_dropped():
    s = gfxpreview.PreviewService()
    gate, ran = asyncio.Event(), []

    async def job(n):
        ran.append(n)
        await gate.wait()
        return n

    a = asyncio.create_task(s.turn("x", "page", lambda: job(1)))
    await asyncio.sleep(0)
    b = asyncio.create_task(s.turn("x", "page", lambda: job(2)))
    await asyncio.sleep(0)
    c = asyncio.create_task(s.turn("x", "page", lambda: job(3)))
    await asyncio.sleep(0)
    other = asyncio.create_task(s.turn("x", "clock", lambda: job(4)))   # another kind does not supersede
    await asyncio.sleep(0)
    assert ran == [1]
    gate.set()
    assert await a == 1 and await c == 3 and await other == 4 and ran == [1, 3, 4]
    with pytest.raises(gfxpreview.Superseded):
        await b
    assert not s._locks and not s._latest


def reported(e, name, gfx, **hello):
    """A paired display that is offline: only what its client last reported."""
    row, _ = e.ctx.displays.create(name)
    e.ctx.displays.record_seen(row.id, "192.0.2.9", hello={"client": "t", "gfx": gfx, **hello})
    return row.id


CLOCK_BOX = {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "clk.clock", "at": [0, 0, 6, 6]}]}


def clock_source(e):
    from ttywall.plugins.clock import ClockWidget

    from ttywall.core.state import Snapshot

    e.store.register_source("clk", widgets={"clock": ClockWidget})
    e.store.publish("clk", Snapshot(facts={"time": "12:34:56", "time_24": "12:34:56", "date": "2026-01-02",
                                             "weekday": "Friday", "tz_abbr": "UTC"}))


async def test_a_reported_display_is_drawn_with_its_own_cells_and_abilities(wenv):  # noqa: F811
    clock_source(wenv)
    fb = {"w": 1920, "h": 1080, "bpp": 32, "fmt": "xrgb8888", "tc": True, "layer": True}
    # the stored hello has no cell size: it follows from the grid (or the font), never the 8x16 default
    did = reported(wenv, "rack", fb, cols=120, rows=33)
    st, d = await call(wenv, "post", "pages/preview", {"page": CLOCK_BOX, "mode": "graphics", "display": did})
    assert st == 200 and (d["cols"], d["rows"], d["cell"], d["scene"]) == (120, 33, [16, 32], "boxes"), d
    # a console turned on its side: the picture is upright, and its client has no pixel boxes
    did = reported(wenv, "side", {**fb, "layer": False, "rotate": 1}, cols=135, rows=120)
    st, d = await call(wenv, "post", "pages/preview", {"page": CLOCK_BOX, "mode": "graphics", "display": did})
    assert st == 200 and (d["width"], d["height"], d["cell"], d["scene"]) == (1080, 1920, [8, 16], "text"), d
    # no true colour: a clock scene shows as text on that display
    did = reported(wenv, "old", {**fb, "layer": False, "tc": False}, cols=240, rows=67)
    page = {"grid": {"cols": 1, "rows": 1}, "boxes": [], "graphics": {"scene": "clock"}}
    st, d = await call(wenv, "post", "pages/preview", {"page": page, "mode": "graphics", "display": did})
    assert st == 200 and d["scene"] == "text", d


async def test_a_real_display_called_preview_does_not_change_the_preview(wenv):  # noqa: F811
    wenv.store.set_display_state("preview", mode="text")
    page = {"grid": {"cols": 1, "rows": 1}, "boxes": [], "graphics": {"scene": "clock"}}
    st, d = await call(wenv, "post", "pages/preview", {"page": page, "mode": "graphics", "width": 800, "height": 480})
    assert st == 200 and d["scene"] == "clock"
    assert "~preview" not in wenv.store.display_ids()


def test_a_radar_page_waits_for_its_map_tiles(tmp_path):
    from tests.render.gfx.test_map import EGLL, Fake
    from ttywall.render.gfx.radar import RadarScene

    f = Fake()
    try:
        sc = RadarScene(640, 360, range_km=60, map="tiles", map_tiles=f.url, tile_cache=str(tmp_path))
        sc.set_home(EGLL)
        gfxpreview._scene_picture(sc, 1.0)
        assert f.hits and sc.map_drawn
    finally:
        f.close()


def test_the_chosen_theme_reaches_text_scenes_and_boxes(wenv):  # noqa: F811
    """#799 split the theme a display shows from the one its pictures take their accents from: the preview sets both."""
    from ttywall.render import themes as T

    amber = T.BUILTIN["amber"]
    reg = gfxpreview._Registry(wenv.store, wenv.ctx.config_getter(), amber, None, time.time)
    for theme_of in (reg.base_theme_for, reg.theme_for, reg.pixel_theme_for):
        assert theme_of(gfxpreview.DISPLAY_ID) is amber


async def test_photo_boxes_show_drawn_placeholders_only(wenv):  # noqa: F811
    """#905: the boxes ask the preview's stand-in, never the real photo hub."""
    from ttywall.plugins._photobox import PhotoWidget, StripWidget

    wenv.store.register_source("album", widgets={"photo": PhotoWidget, "strip": StripWidget})
    wenv.store.photos = wenv.registry.photos = None
    page = {"grid": {"cols": 12, "rows": 12}, "boxes": [
        {"widget": "album.photo", "at": [0, 0, 6, 12]}, {"widget": "album.strip", "at": [6, 0, 6, 12], "options": {"count": 4}}]}
    st, d = await call(wenv, "post", "pages/preview", {"page": page, "mode": "graphics", "width": 1280, "height": 720})
    assert st == 200, d
    img = picture(d)
    for box in ((8, 24, 632, 696), (648, 24, 1272, 696)):
        assert (206, 150, 120) in set(img.crop(box).get_flattened_data())      # the sky of the first placeholder


def test_the_stand_in_has_every_method_the_registry_and_the_boxes_call():
    from ttywall.core.photos import PhotoHub

    for name in ("want", "peek", "drawn", "end_view", "picture_set"):
        assert callable(getattr(PhotoHub, name)) and callable(getattr(gfxpreview._PlaceholderPhotos, name))
