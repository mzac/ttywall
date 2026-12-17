"""Graphics pages end to end: the real server over TLS, the real client, a fake display (file-backed framebuffer and a
fake VT, no ioctls) and a synthetic scene. Plus the compatibility cases: a client without the capability, a server
that does not know it, malformed frames."""
from __future__ import annotations

import asyncio
import os
import struct

import pytest

pytest.importorskip("PIL")

from PIL import Image  # noqa: E402

from tests.client.gfxfake import expect, make_display  # noqa: E402
from tests.client.harness import drain, pty_pair, start_server, stop_server, until  # noqa: E402
from tests.client.test_e2e import Screen, _close_code, _raw_session  # noqa: E402
from tests.client.test_e2e import stop as _stop  # noqa: E402
from ttywall.transport import displayws  # noqa: E402

W, H = 96, 64


class FrozenScene:
    """A picture that depends on ``self.phase`` only (frames can be dropped freely)."""

    def __init__(self, w, h, fmt):
        self.size, self.fmt, self.phase = (w, h), fmt, 0
        self.pal = bytes((i * 5 + c * 17) % 256 for i in range(256) for c in range(3))

    def palette(self):
        return self.pal

    def picture(self) -> Image.Image:
        w, h = self.size
        im = Image.frombytes("L", (w, h), bytes((x + 2 * y) % 251 for y in range(h) for x in range(w)))
        k = self.phase * 9
        im.paste(255 - self.phase, (k % (w - 12), 8, k % (w - 12) + 12, 20))
        return im

    def render(self, t):
        return self.picture()

    def set_alert(self, *a, **k):
        pass


@pytest.fixture
def hubs(monkeypatch):
    seen: list = []
    init = displayws.DisplayHub.__init__

    def spy(self):
        init(self)
        seen.append(self)

    monkeypatch.setattr(displayws.DisplayHub, "__init__", spy)
    return seen


@pytest.fixture
async def srv(tmp_path, monkeypatch, hubs):
    s = await start_server(tmp_path, monkeypatch)
    yield s
    await stop_server(s)


@pytest.fixture
def term(tmp_path):
    master, slave, path = pty_pair()
    yield Screen(master), path, str(tmp_path / "state")
    os.close(master)
    os.close(slave)


def fb_pixels(path, w=W, h=H, B=2) -> bytes:
    return path.read_bytes()[: w * h * B]


async def _drain(screen):
    while True:                         # a full pty would block the client's writes
        screen.pump()
        await asyncio.sleep(0.05)


async def stop(client, task):
    d = getattr(client, "drainer", None)
    try:
        await _stop(client, task)
    finally:
        if d:
            d.cancel()


async def connect(srv, term, tt, graphics, name="wall-1"):
    screen, tty, state = term
    client, task = await srv.pair(name, tty, tt, state, pin=await srv.pin(), graphics=graphics)
    client.drainer = asyncio.ensure_future(_drain(screen))
    await until(lambda: client.connected, 15, "connected")
    return client, task


async def settle(screen, seconds=0.3):
    for _ in range(int(seconds / 0.05)):
        screen.pump()
        await asyncio.sleep(0.05)


async def test_graphics_page_end_to_end(srv, term, tt, tmp_path, hubs):
    screen, tty, state = term
    gfx, vt, fbpath, _ = make_display(tt, tmp_path, W, H)
    client, task = await connect(srv, term, tt, lambda: (gfx, ""))
    hub = hubs[0]
    try:
        sess = hub.sessions[next(iter(hub.sessions))]
        assert sess.gfx == {"w": W, "h": H, "bpp": 16, "fmt": "rgb565", "scale": [1, 2], "fps": 20.0,
                        "enc": ["idx8z", "rgb565z"]}
        assert "gfx" in sess.caps and sess.hello["gfx"]["fmt"] == "rgb565"
        did = sess.row.id
        await screen.wait("TTYWALL", 15)                                   # text first: the dashboard
        assert vt.log == ["text"] or vt.log == []                          # nothing entered graphics yet
        pump = hub.start_graphics(did, lambda w, h, f: FrozenScene(w, h, f), fps=20)
        assert pump is not None
        scene = pump.scene
        await until(lambda: vt.mode == "graphics" and fb_pixels(fbpath) == expect("rgb565", scene.pal, scene.picture().tobytes()),
                    10, "first picture")
        assert gfx.drawing
        await until(lambda: pump.inflight is None and pump.last_ack_ms >= 0 and pump.frames >= 1, 5, "ack")
        first_bytes = pump.bytes
        # a changed picture arrives as a delta and the window keeps turning
        pump.with_scene(lambda s: setattr(s, "phase", 3))
        await until(lambda: fb_pixels(fbpath) == expect("rgb565", scene.pal, scene.picture().tobytes()), 10, "delta")
        assert 0 < pump.bytes - first_bytes < first_bytes
        assert pump.keys == 1 and pump.inflight in (None, pump._enc.seq)
        # status says it is drawing
        await until(lambda: sess.viewer.status.get("gfx") is True, 5, "S gfx")

        # the client leaves by itself (a VT switch, an exception it survived): R brings the picture back
        fbpath.write_bytes(bytes([0x11]) * len(fbpath.read_bytes()))
        gfx.leave()
        assert vt.mode == "text"
        await client._send(tt.encode_frame("R"))
        await until(lambda: vt.mode == "graphics" and fb_pixels(fbpath) == expect("rgb565", scene.pal, scene.picture().tobytes()),
                    10, "key picture after R")
        assert pump.keys == 2

        # screen off: text mode first, then nothing is drawn; on: graphics again with a key picture
        st, _ = await srv.api("POST", f"displays/{did}/command", {"command": "screen", "on": False})
        assert st == 200
        await until(lambda: vt.mode == "text" and not client.screen_on, 5, "screen off")
        frames = pump.frames
        await asyncio.sleep(0.5)
        assert pump.frames == frames
        st, _ = await srv.api("POST", f"displays/{did}/command", {"command": "screen", "on": True})
        await until(lambda: vt.mode == "graphics" and pump.keys == 3, 10, "screen on")

        # leaving the page: text paint (D) and then G off; the console is in text mode
        screen.mark()
        hub.stop_graphics(did)
        await until(lambda: vt.mode == "text" and not gfx.on, 5, "G off")

        # and back on the page, then the network goes: DISCONNECTED in text, graphics restored by the client
        pump = hub.start_graphics(did, lambda w, h, f: FrozenScene(w, h, f), fps=20)
        await until(lambda: vt.mode == "graphics", 10, "graphics again")
        screen.mark()
        n = client.connections
        assert hub.close_display(did, 4400, "test")
        await until(lambda: vt.mode == "text", 5, "text after the disconnect")
        await screen.wait("DISCONNECTED", 10)
        await until(lambda: client.connected and client.connections > n, 15, "reconnected")
        assert vt.mode == "text"                                            # a page is shown by the server again, not by us
    finally:
        await stop(client, task)
        client.close_graphics()
    assert vt.mode == "text"                                                # closed: always KD_TEXT last


async def test_server_stops_rendering_and_g_off_when_the_session_ends(srv, term, tt, tmp_path, hubs):
    screen, tty, state = term
    gfx, vt, fbpath, _ = make_display(tt, tmp_path, W, H)
    client, task = await connect(srv, term, tt, lambda: (gfx, ""))
    hub = hubs[0]
    try:
        did = next(iter(hub.sessions))
        pump = hub.start_graphics(did, lambda w, h, f: FrozenScene(w, h, f), fps=20)
        await until(lambda: vt.mode == "graphics", 10, "graphics")
        hub.sessions[did].close(1001, "bye")
        await until(lambda: pump._task is None or pump._task.done() or hub.sessions.get(did) is None, 5, "pump gone")
        await until(lambda: vt.mode == "text", 5, "text")
    finally:
        await stop(client, task)
        client.close_graphics()


async def test_identify_leaves_graphics_and_comes_back_by_r(srv, term, tt, tmp_path, hubs):
    screen, tty, state = term
    gfx, vt, fbpath, _ = make_display(tt, tmp_path, W, H)
    client, task = await connect(srv, term, tt, lambda: (gfx, ""))
    hub = hubs[0]
    try:
        did = next(iter(hub.sessions))
        pump = hub.start_graphics(did, lambda w, h, f: FrozenScene(w, h, f), fps=20)
        await until(lambda: vt.mode == "graphics", 10, "graphics")
        await srv.api("POST", f"displays/{did}/command", {"command": "identify"})
        await until(lambda: vt.mode == "text" and gfx.hold, 5, "identify in text")
        await asyncio.sleep(1.0)
        assert vt.mode == "text"                                            # no picture over the name screen
        await until(lambda: vt.mode == "graphics" and not gfx.hold, 12, "back after identify")
    finally:
        await stop(client, task)
        client.close_graphics()


# ---- compatibility ---------------------------------------------------------------------------------------------


async def test_client_without_a_framebuffer_stays_text_and_says_why(srv, term, tt, hubs):
    screen, tty, state = term
    client, task = await connect(srv, term, tt, lambda: (None, "no usable framebuffer /dev/fb0: No such file"))
    hub = hubs[0]
    try:
        did = next(iter(hub.sessions))
        sess = hub.sessions[did]
        assert sess.gfx is None and "gfx" not in sess.caps
        assert sess.hello["gfx_error"].startswith("no usable framebuffer")
        assert hub.start_graphics(did, lambda w, h, f: FrozenScene(w, h, f)) is None   # the text layout stays
        await screen.wait("TTYWALL", 15)
    finally:
        await stop(client, task)


async def test_old_client_hello_gets_no_graphics_frames(srv, tt, hubs):
    st, doc = await srv.api("POST", "displays", {"name": "old-1"})
    key = doc["api_key"]
    hello = tt.encode_json("J", {"proto": 2, "client": "ttywall-tty/0.2.0", "cols": 80, "rows": 24, "term": "linux",
                                 "caps": ["blank", "font", "rekey"]})
    m = os.urandom(4)
    st, got = await _raw_session(srv, key, [tt.ws_frame(2, hello, mask=m)])
    assert st == 101 and len(got) > 200 and _close_code(got) is None
    assert b"\x82" in got and b"G{" not in got


async def test_a_bogus_gfx_capability_is_ignored_not_an_error(srv, tt, hubs):
    st, doc = await srv.api("POST", "displays", {"name": "odd-1"})
    key = doc["api_key"]
    m = os.urandom(4)
    for gfx in ({"w": -1}, "yes", {"w": 99999, "h": 10, "bpp": 16, "fmt": "rgb565", "enc": ["idx8z"]}):
        hello = tt.encode_json("J", {"proto": 2, "cols": 80, "rows": 24, "term": "linux", "caps": ["gfx"], "gfx": gfx})
        st, got = await _raw_session(srv, key, [tt.ws_frame(2, hello, mask=m)])
        assert st == 101 and len(got) > 200 and _close_code(got) is None, gfx


async def test_a_frame_of_the_wrong_size_closes_with_protocol_error(srv, tt):
    st, doc = await srv.api("POST", "displays", {"name": "odd-2"})
    key = doc["api_key"]
    m = os.urandom(4)
    hello = tt.encode_json("J", {"proto": 2, "cols": 80, "rows": 24, "term": "linux", "caps": []})
    st, got = await _raw_session(srv, key, [tt.ws_frame(2, hello, mask=m), tt.ws_frame(2, b"A" + b"xx", mask=m)])
    assert _close_code(got) == 4400
    # a well-formed ack nobody asked for is simply ignored
    ack = tt.encode_frame("A", struct.pack("<IH", 5, 1))
    st, got = await _raw_session(srv, key, [tt.ws_frame(2, hello, mask=m), tt.ws_frame(2, ack, mask=m)])
    assert _close_code(got) is None and len(got) > 200


async def test_new_client_against_a_server_that_does_not_know_graphics(srv, term, tt, tmp_path, hubs, monkeypatch):
    """The old server ignores the capability: it never sends G or P, the client keeps drawing text."""
    monkeypatch.setattr(displayws, "_clean_gfx", lambda g: None)
    screen, tty, state = term
    gfx, vt, fbpath, _ = make_display(tt, tmp_path, W, H)
    client, task = await connect(srv, term, tt, lambda: (gfx, ""))
    try:
        await screen.wait("TTYWALL", 15)
        sess = hubs[0].sessions[next(iter(hubs[0].sessions))]
        assert sess.gfx is None and hubs[0].start_graphics(sess.row.id, lambda w, h, f: None) is None
        assert vt.mode != "graphics" and not gfx.on
        assert fbpath.read_bytes() == bytes([0x5A]) * len(fbpath.read_bytes())   # the framebuffer is never written
    finally:
        await stop(client, task)
        client.close_graphics()


@pytest.mark.parametrize("bad", ["g_too_big", "p_without_g", "p_bad_rect"])
async def test_malformed_graphics_frames_drop_the_connection_and_restore_text(srv, term, tt, tmp_path, hubs, bad):
    screen, tty, state = term
    gfx, vt, fbpath, _ = make_display(tt, tmp_path, W, H)
    client, task = await connect(srv, term, tt, lambda: (gfx, ""))
    try:
        sess = hubs[0].sessions[next(iter(hubs[0].sessions))]
        from ttywall.render.gfx import encoder

        n = client.connections
        if bad == "g_too_big":
            sess.send_frame("G", encoder.g_on(W + 1, H, 1, bytes(768)))
        elif bad == "p_without_g":
            sess.send_frame("P", encoder.PictureEncoder().key(Image.new("L", (W, H)))[0], check=False)
        else:
            sess.send_frame("G", encoder.g_on(W, H, 1, bytes(768)))
            sess.send_frame("P", encoder.encode(1, Image.new("L", (W + 16, H)), [(W, 0, 16, 16)], True)[0], check=False)
        await until(lambda: "protocol error" in client.last_error or client.connections > n, 10, "dropped")
        assert vt.mode != "graphics" and not gfx.drawing
        await until(lambda: client.connected and client.connections > n, 15, "reconnected")   # the normal back-off
    finally:
        await stop(client, task)
        client.close_graphics()


async def test_framebuffer_write_error_falls_back_to_text_for_good(srv, term, tt, tmp_path, hubs):
    screen, tty, state = term
    gfx, vt, fbpath, _ = make_display(tt, tmp_path, W, H)

    def boom(*a, **k):
        raise OSError(5, "Input/output error")

    gfx.fb.blit = boom
    client, task = await connect(srv, term, tt, lambda: (gfx, ""))
    try:
        did = next(iter(hubs[0].sessions))
        hubs[0].start_graphics(did, lambda w, h, f: FrozenScene(w, h, f), fps=20)
        await until(lambda: client.gfx is None, 10, "graphics given up")
        assert vt.mode == "text"
        await until(lambda: client.connected and hubs[0].sessions.get(did) is not None
                    and hubs[0].sessions[did].gfx is None, 15, "reconnected without the capability")
        assert "framebuffer" in hubs[0].sessions[did].hello.get("gfx_error", "")
    finally:
        await stop(client, task)


async def test_graphics_page_option_and_mode_through_the_real_server(tmp_path, monkeypatch, term, tt, hubs):
    """D26 step 3, nothing faked on the server: a page with a ``graphics`` option, a display set to mode graphics, a page
    change to it (pixels, the text version is never sent) and back (text first, then G off)."""
    from tests.client.harness import CONFIG
    cfg = dict(CONFIG)
    cfg["plugins"] = [*CONFIG["plugins"], {"id": "sky", "type": "adsb", "url": "http://127.0.0.1:9/", "interval": "1h"}]
    cfg["pages"] = {**CONFIG["pages"], "radar": {"boxes": [{"widget": "problems", "at": [0, 0, 12, 12]}],
                                                 "graphics": {"scene": "radar", "source": "sky"}}}
    srv = await start_server(tmp_path, monkeypatch, cfg)
    screen, tty, state = term
    gfx, vt, fbpath, _ = make_display(tt, tmp_path, W, H)
    client, task = await connect(srv, term, tt, lambda: (gfx, ""))
    hub = hubs[0]
    try:
        did = next(iter(hub.sessions))
        await screen.wait("TTYWALL", 15)
        st, _ = await srv.api("POST", f"displays/{did}/command", {"command": "page", "page": "radar"})
        await asyncio.sleep(1.0)
        assert vt.mode != "graphics"                               # mode text is the default: the text page
        st, d = await srv.api("PUT", f"displays/{did}/assignment", {"mode": "graphics", "fps": 10})
        assert st == 200
        await until(lambda: vt.mode == "graphics", 15, "the radar page in pixels")
        st, d = await srv.api("GET", f"displays/{did}")
        assert d["graphics"]["capable"] and d["graphics"]["active"] and d["graphics"]["stats"]["frames"] >= 1
        st, d = await srv.api("GET", f"displays/{did}/screen")
        assert d["graphics"] is True and d["lines"]                # the text mirror still shows the page's text version
        screen.mark()
        st, _ = await srv.api("POST", f"displays/{did}/command", {"command": "page", "page": "overview"})
        await until(lambda: vt.mode == "text" and not gfx.on, 10, "text page again")
        await screen.wait("TTYWALL", 10)
        st, d = await srv.api("GET", f"displays/{did}")
        assert d["graphics"]["active"] is False
    finally:
        await stop(client, task)
        client.close_graphics()
        await stop_server(srv)
