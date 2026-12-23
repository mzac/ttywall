"""#283 on a display: an uploaded picture as a camera entry, several cameras on a video page, and the half-block
thumbnails of a text display (off by default, never in the web mirror)."""
from __future__ import annotations

import io

from PIL import Image

from tests.transport.test_camera_control import NOW, cfg, rig  # noqa: F401 the fixtures
from ttywall.core import camctl
from ttywall.core.cameras import CameraFrame, CameraState
from ttywall.core.pictures import PICTURE_SOURCE, PictureStore, process
from ttywall.render.cells import ATTR_PICTURE
from ttywall.render.layout import render_page
from ttywall.render.term import LINUX, XTERM
from ttywall.render.widgets import HeaderInfo
from ttywall.settings.db import Database
from ttywall.web.api_write import grid_runs


def pictures(store):
    buf = io.BytesIO()
    Image.new("RGB", (64, 36), (220, 30, 30)).save(buf, "PNG")
    store.pictures = PictureStore(Database(":memory:"))
    store.pictures.put("Floor plan", process(buf.getvalue()))


def test_a_picture_is_a_camera_entry_and_a_camera_choice(rig):
    r = rig(cfg(cams=["cams/Gate", f"{PICTURE_SOURCE}/Floor plan"]))
    pictures(r.store)
    r.reg.render_pass()
    assert (PICTURE_SOURCE, "Floor plan") in {(s, c) for s, c, _i in r.hub.wanted}
    assert "Floor plan" in camctl.options(r.reg.config, r.store, "d1")
    c = camctl.resolve(r.reg.config, r.store, "d1", "Floor plan")
    assert (c.source, c.camera) == (PICTURE_SOURCE, "Floor plan")
    r.store.pictures.delete("Floor plan")
    assert "Floor plan" not in camctl.options(r.reg.config, r.store, "d1")


def test_four_cameras_on_a_video_page(rig):
    cams = ["cams/Gate", "cams/Rack", "cams/Porch", "cams/Yard"]
    r = rig(cfg(cams=cams, g={"video": True, "interval": 0.1}))
    assert {(c, i) for _s, c, i in r.hub.wanted} >= {(c.split("/")[1], 0.1) for c in cams}
    r.key("down", "enter")                        # full screen keeps the page's rate
    assert r.hub.wanted[-1][2] == 0.1


class Hub:
    def __init__(self):
        self.wanted = []
        img = Image.new("RGB", (640, 360), (220, 30, 30))
        self.state = CameraState(frame=CameraFrame(img, NOW, img.size, 1))

    def want(self, source, camera, interval):
        self.wanted.append((source, camera, interval))
        return self.state

    def peek(self, source, camera):
        return self.state


def page(rig, thumbnail, profile=XTERM, **info):
    conf = cfg(g={"thumbnail": thumbnail} if thumbnail is not None else None)
    r = rig(conf)
    r.store.pages, r.store.cameras = conf.pages, Hub()
    hi = HeaderInfo(display_id="d1", page_name="cams", page_index=0, page_count=2, now=NOW, timezone="UTC",
                    connected_since=None, screen_on=True, **info)
    return r.store.cameras, render_page(r.store, "cams", 120, 40, profile, 0, hi)


def test_thumbnails_are_off_by_default_and_a_text_page_fetches_nothing(rig):
    for thumbnail, profile, shown in ((None, XTERM, True), (False, XTERM, True), (True, XTERM, False),
                                      (True, LINUX, True)):              # no half blocks in the stock console font
        hub, grid = page(rig, thumbnail, profile, thumbnails=shown)
        assert not hub.wanted and not any(a & ATTR_PICTURE for a in grid.attrs)
        assert "[camera Front gate]" in "\n".join(grid.text_lines())


def test_thumbnails_on_a_display_are_drawn_and_the_web_mirror_leaves_them_out(rig):
    hub, grid = page(rig, True, thumbnails=True)
    assert {(c, i) for _s, c, i in hub.wanted} == {(c, 5.0) for c in ("Gate", "Rack", "Porch", "Yard")}
    assert any(a & ATTR_PICTURE for a in grid.attrs)
    assert "[camera Front gate]" in "\n".join(grid.text_lines())
    cells = [run for row in grid_runs(grid) for run in row]
    assert not any(ch in "▀▄█" for text, fg, bg, _b in cells for ch in text if fg in (1, 9) or bg == 1)
    assert not any(bg == 1 or fg == 9 for _t, fg, bg, _b in cells if "▀" in _t or "▄" in _t)
    red = [i for i, a in enumerate(grid.attrs) if a & ATTR_PICTURE and 1 in (grid.fg[i] & 7, grid.bg[i])]
    assert red                                                       # the display itself gets the red picture


def test_the_thumbnail_option_is_checked():
    import pytest

    from ttywall.config import ConfigError

    with pytest.raises(ConfigError, match="thumbnail"):
        cfg(g={"thumbnail": "yes"})


def test_a_thumbnail_is_bounded():
    from ttywall.render.cells import Canvas, Grid
    from ttywall.render.thumbnail import MAX_H, MAX_W, draw

    img = Image.new("RGB", (1920, 1080), (250, 250, 250))
    g = Grid(240, 67)
    draw(Canvas(g, glyphs=XTERM.glyphs), CameraFrame(img, NOW, img.size, 1))
    n = sum(1 for a in g.attrs if a & ATTR_PICTURE)
    assert 0 < n <= MAX_W * MAX_H


def test_full_screen_on_a_slow_video_page_still_refreshes_every_second(rig):
    r = rig(cfg(cams=["cams/Gate", "cams/Rack"], g={"video": True, "interval": 3}))
    r.key("down", "enter")
    assert r.hub.wanted[-1][2] == 1.0


def test_a_wall_in_text_draws_the_thumbnails_too_and_its_mirror_leaves_them_out():
    from tests.transport.test_walls import BASE, Rig
    from ttywall.config import build_config

    for on in (True, False):
        page = {"graphics": {"scene": "cameras", "cameras": ["nas/Gate", "nas/Rack"], "thumbnail": on}}
        r = Rig(build_config({**BASE, "pages": {**BASE["pages"], "p1": page},
                              "walls": {"w": {"grid": [["d1", "d2"]]}}}), ["d1", "d2"], size=(80, 30))
        hub = r.store.cameras = Hub()
        r.pass_(1.0)
        for d in ("d1", "d2"):
            grid = r.v[d].last_grid
            assert any(a & ATTR_PICTURE for a in grid.attrs) is on
            assert not any("▀" in run[0] or "▄" in run[0] or run[2] == 1 for row in grid_runs(grid) for run in row)
        assert bool(hub.wanted) is on
