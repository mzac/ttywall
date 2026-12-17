"""Camera pictures end to end (#150): the real server over TLS, the real client with a file framebuffer, a camera scene
fed with a synthetic picture: the pixels in the framebuffer file equal the server's picture in the client's format."""
from __future__ import annotations

import pytest

pytest.importorskip("PIL")

from tests.camfakes import card, gradient  # noqa: E402
from tests.client.gfxfake import make_display  # noqa: E402
from tests.client.test_gfx_e2e import connect, fb_pixels, hubs, srv, stop, term  # noqa: E402,F401
from tests.client.harness import until  # noqa: E402
from tests.client.test_truecolour import ref565, ref8888  # noqa: E402
from ttywall.core.cameras import CameraFrame, CameraState  # noqa: E402
from ttywall.render import gfx  # noqa: E402

W, H = 160, 96


@pytest.mark.parametrize("kind,ref,B,enc", [("rgb565", ref565, 2, "rgb565z"), ("xrgb8888", ref8888, 4, "xrgb8888z")])
async def test_camera_page_pixels_reach_the_framebuffer(srv, term, tt, tmp_path, hubs, kind, ref, B, enc):  # noqa: F811
    screen, tty, state = term
    gfxd, vt, fbpath, _ = make_display(tt, tmp_path, W, H, kind)
    client, task = await connect(srv, term, tt, lambda: (gfxd, ""))
    hub = hubs[0]
    try:
        sess = hub.sessions[next(iter(hub.sessions))]
        assert enc in sess.gfx["enc"]
        st = CameraState(frame=CameraFrame(card(160, 90, "e2e"), __import__("time").time(), (160, 90), 1), interval=60.0)
        made = []

        def make(w, h, fmt):
            sc = gfx.make_scene("cameras", w, h, fmt=fmt, cameras=[("c", "a", "A")], layout="1", captions=False)
            made.append(sc)
            return sc

        pump = hub.start_graphics(sess.row.id, make, fps=20, tolerance=0)
        pump.with_scene(lambda sc: sc.feed([st]))
        sc = made[0]
        expected = lambda: ref(sc.render(__import__("time").time()))      # what the server draws (the clock aside)
        await until(lambda: vt.mode == "graphics" and pump.frames >= 1, 10, "first picture")
        # the picture area under the header (no clock text there) is what the server's tile is
        x, y, w, h = sc.rects[0]
        img = sc.render(__import__("time").time())
        data = fbpath.read_bytes()
        stride = W * B
        row = lambda yy: data[yy * stride + x * B: yy * stride + (x + w) * B]
        want = ref(img.crop((x, y, x + w, y + h)))
        got = b"".join(row(y + j) for j in range(h))
        assert got == want
        # a new picture of the camera replaces it
        st.frame = CameraFrame(gradient(160, 90), st.frame.t, (160, 90), 2)
        await until(lambda: b"".join(
            fbpath.read_bytes()[(y + j) * stride + x * B:(y + j) * stride + (x + w) * B] for j in range(h)
        ) == ref(sc.render(__import__("time").time()).crop((x, y, x + w, y + h))), 10, "new picture")
    finally:
        await stop(client, task)
