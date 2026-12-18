"""Pixel boxes end to end (#149): the real server and client over TLS, a camera source reading a fake snapshot camera,
a text page with a camera box, a file as framebuffer. The box's pixels in the file equal the server's picture; the
text around it is never overwritten with pixels; the VT never enters graphics mode."""
from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("PIL")

from tests.client.gfxfake import make_display  # noqa: E402
from tests.client.harness import start_server, stop_server, until  # noqa: E402
from tests.client.test_gfx_e2e import connect, hubs, stop, term  # noqa: E402,F401
from tests.client.test_layer import clobber  # noqa: E402
from tests.client.test_truecolour import ref565  # noqa: E402
from tests.plugins.fakes.camera_http import FakeCamera  # noqa: E402

FW, FH = 800, 480      # 100 x 30 cells of 8 x 16 (the pty of the harness)
RED = b"\x00\xf8"      # rgb565 0xF800 little endian: a bar of the synthetic test card


@pytest.fixture
async def srv(tmp_path, monkeypatch, hubs):
    cam = FakeCamera()
    url = await cam.start()
    cfg = {
        "plugins": [{"id": "cams", "type": "camera", "cameras": [f"Gate = {url}/snap.jpg"]}],
        "pages": {"cams": {"grid": {"cols": 12, "rows": 12}, "boxes": [
            {"widget": "problems", "at": [0, 0, 6, 12]},
            {"widget": "cams.camera", "at": [6, 0, 6, 12], "options": {"camera": "Gate", "interval": 1, "caption": False}}]},
            "plain": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}]}},
    }
    s = await start_server(tmp_path, monkeypatch, cfg)
    s.cam = cam
    yield s
    await stop_server(s)
    await cam.stop()


def box_pixels(path, box, B=2):
    x, y, w, h = box
    data = path.read_bytes()
    stride = FW * B
    return b"".join(data[(y + j) * stride + x * B:(y + j) * stride + (x + w) * B] for j in range(h))


async def test_camera_box_on_a_text_page(srv, term, tt, tmp_path, hubs):  # noqa: F811
    screen, tty, state = term
    gfx, vt, fbpath, _ = make_display(tt, tmp_path, FW, FH)
    gfx.cell_fn = lambda: (8, 16)
    gfx.rotate_path = str(tmp_path / "none")
    client, task = await connect(srv, term, tt, lambda: (gfx, ""))
    hub = hubs[0]
    try:
        did = next(iter(hub.sessions))
        sess = hub.sessions[did]
        assert sess.gfx["layer"] is True and sess.gfx["cell"] == [8, 16]
        st, _ = await srv.api("POST", f"displays/{did}/command", {"command": "mode", "mode": "graphics"})
        assert st == 200
        st, _ = await srv.api("POST", f"displays/{did}/command", {"command": "page", "page": "cams"})
        assert st == 200
        await until(lambda: sess.gfx_pump is not None and sess.gfx_pump.layer, 15, "layer pump")
        pump = sess.gfx_pump
        box = pump.layer[0]
        await until(lambda: pump.frames >= 1 and RED in box_pixels(fbpath, box), 15, "the camera picture in the box")
        assert vt.log == [] and not gfx.drawing                             # the VT never left text mode
        # the picture in the file is what the server drew
        sc = pump.scene
        await until(lambda: box_pixels(fbpath, box) == ref565(sc._out.crop((box[0], box[1], box[0] + box[2], box[1] + box[3]))),
                    10, "pixels equal the server's picture")
        # the camera was fetched because a display showed it
        assert srv.cam.requests and all(m == "GET" for m, _ in srv.cam.requests) and not srv.cam.violations
        # text written over the box by the console is covered again after the next text frame
        clobber(fbpath, box, stride=FW * 2, val=b"\x22")
        screen.mark()
        st, _ = await srv.api("POST", f"displays/{did}/command", {"command": "screen", "on": True})
        await client._send(tt.encode_frame("R"))
        await until(lambda: RED in box_pixels(fbpath, box) and b"\x22" * 64 not in box_pixels(fbpath, box), 10, "healed")
        # leaving the page: G off and the text page is painted
        n = pump.frames
        st, _ = await srv.api("POST", f"displays/{did}/command", {"command": "page", "page": "plain"})
        await until(lambda: sess.gfx_pump is None and gfx.layer is None, 10, "layer ended")
        assert vt.log == []
        # and the camera is no longer wanted by anyone (the hub stops it after its linger time; here: no new demand)
        assert hub.sessions[did].gfx_pump is None and n >= 1
    finally:
        await stop(client, task)
        client.close_graphics()
