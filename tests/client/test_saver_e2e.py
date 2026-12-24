"""A pixel screensaver end to end: the real server over TLS, the real client, a fake display (#793)."""
from __future__ import annotations

import asyncio
import os

from tests.client.gfxfake import make_display
from tests.client.test_e2e import stop
from tests.client.test_gfx_e2e import connect, hubs, srv, term  # noqa: F401  fixtures
from tests.client.harness import until
from ttywall.core import screensaver as ss
from ttywall.transport import displayws

W, H = 192, 108


async def test_pixel_saver_end_to_end(srv, term, tt, tmp_path, hubs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ss, "FORCED_AFTER", 0.5)
    screen, tty, state = term
    gfx, vt, fbpath, _ = make_display(tt, tmp_path, W, H)
    gfx.rotate_path = str(tmp_path / "no-rotation")
    client, task = await connect(srv, term, tt, lambda: (gfx, ""))
    hub = hubs[0]
    assert client.start_keys()      # as amain does

    async def command(**body):
        st, doc = await srv.api("POST", f"displays/{did}/command", body)
        assert st == 200, doc

    try:
        sess = hub.sessions[next(iter(hub.sessions))]
        did = sess.row.id
        assert sess.viewer.pixel_savers == frozenset(ss.PIXEL_SAVERS)
        await command(command="mode", mode="graphics")
        await screen.wait("TTYWALL", 15)
        await command(command="screensaver", screensaver="starfield")
        await until(lambda: client.saver is not None and vt.mode == "graphics", 15, "saver drawn")
        frame = fbpath.read_bytes()
        await until(lambda: fbpath.read_bytes() != frame, 5, "it moves")
        await asyncio.sleep(1.5)                                        # heartbeats are served while it draws
        assert client.connected and client.saver is not None
        st, doc = await srv.api("GET", f"displays/{did}")
        assert doc["effective"]["screensaver"]["showing"] is True

        screen.mark()
        await command(command="identify")                              # ends it on both sides
        await until(lambda: client.saver is None and vt.mode == "text", 10, "saver ended")
        assert not any(fbpath.read_bytes())

        await until(lambda: client.saver is not None and vt.mode == "graphics", 20, "it starts again")
        await until(lambda: client.keys_any, 5, "asked for every key")
        os.write(screen.master, b"z")                                   # any key on the display ends it
        await until(lambda: client.saver is None and vt.mode == "text", 10, "a key ends it")

        st, doc = await srv.api("GET", f"displays/{did}")
        assert doc["effective"]["screensaver"]["style"] == "off"         # the key took the command back (#902)
        await command(command="screensaver", screensaver="starfield")
        await until(lambda: client.saver is not None and vt.mode == "graphics", 20, "and again")
        client.frame_timeout = 3.0                                      # for the next session
        n = client.connections
        assert hub.close_display(did, 4400, "test")
        await screen.wait("DISCONNECTED", 10)
        assert client.saver is None and vt.mode == "text" and not any(fbpath.read_bytes())
        await until(lambda: client.connected and client.connections > n, 15, "reconnected")

        # the server goes silent (no heartbeats) while the saver draws: the frame timeout still ends it
        await until(lambda: client.saver is not None and vt.mode == "graphics", 20, "drawn on the new connection")
        screen.mark()
        monkeypatch.setattr(displayws, "TICK", 60.0)
        await screen.wait("DISCONNECTED", 15)
        assert client.saver is None and vt.mode == "text" and not any(fbpath.read_bytes())
    finally:
        client.stop_keys()
        await stop(client, task)
        client.close_graphics()
    assert vt.mode == "text"


async def test_a_client_without_the_capability_gets_the_text_saver(srv, term, tt, tmp_path, hubs, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ss, "FORCED_AFTER", 0.5)
    monkeypatch.setattr(tt, "SAVER_STYLES", ())        # a client that can draw none
    screen, tty, state = term
    gfx, vt, fbpath, _ = make_display(tt, tmp_path, W, H)
    client, task = await connect(srv, term, tt, lambda: (gfx, ""))
    hub = hubs[0]
    try:
        did = next(iter(hub.sessions))
        await srv.api("POST", f"displays/{did}/command", {"command": "mode", "mode": "graphics"})
        await screen.wait("TTYWALL", 15)
        screen.mark()
        await srv.api("POST", f"displays/{did}/command", {"command": "screensaver", "screensaver": "starfield"})
        await screen.wait("all clear", 15)
        assert client.saver is None and vt.mode != "graphics"
    finally:
        await stop(client, task)
        client.close_graphics()
