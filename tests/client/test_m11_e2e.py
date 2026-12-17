"""M11 acceptance with the real server and the real client over TLS: two displays with different dashboards and
sizes, a console font changed from the web interface (within 3 s, layout reflows), a theme change on the
framebuffer console palette and in xterm, and schedules across a server restart."""

from __future__ import annotations

import asyncio
import os
import stat
import sys
import time
from datetime import datetime, timedelta, timezone

import pytest

from tests.client.harness import drain, pty_pair, start_server, stop_server, until
from tests.render.termmodel import TermModel
from ttywall.render.layout import box_rects, parse_page

CONFIG = {
    "general": {"timezone": "UTC"},
    "plugins": [{"id": "clock", "type": "clock"}],
    "pages": {
        "overview": {"title": "Overview", "grid": {"cols": 12, "rows": 12},
                     "boxes": [{"widget": "clock.clock", "at": [0, 0, 6, 4], "title": "CLOCK"},
                               {"widget": "problems", "at": [0, 4, 12, 8]}]},
        "wide": {"title": "Wide", "grid": {"cols": 12, "rows": 6},
                 "boxes": [{"widget": "problems", "at": [0, 0, 12, 6], "title": "ONLY PROBLEMS"}]},
    },
    "dashboards": {"ops": {"pages": ["overview"], "every": 0}, "plain": {"pages": ["wide"], "every": 0}},
    "displays": {"wall-a": {"dashboard": "ops"}, "wall-b": {"dashboard": "plain"}},
}

FONTS = {"Uni2-Terminus16": (240, 67), "Uni2-Terminus24x12": (160, 45), "Uni2-Terminus32x16": (120, 33)}


class Screen:
    def __init__(self, master):
        self.master, self.buf = master, b""

    def pump(self) -> bytes:
        self.buf += drain(self.master)
        return self.buf

    def mark(self) -> None:
        self.pump()
        self.buf = b""


@pytest.fixture
async def srv(tmp_path, monkeypatch):
    s = await start_server(tmp_path, monkeypatch, CONFIG)
    yield s
    await stop_server(s)


async def settle(scr, seconds: float) -> None:
    """Wait while emptying the pty (a full one would block the client's writes)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        scr.pump()
        await asyncio.sleep(0.05)


@pytest.fixture
async def srv_ui(tmp_path, monkeypatch):
    """The same layout, but the displays are not declared in the file: their settings are edited in the web UI."""
    s = await start_server(tmp_path, monkeypatch, {k: v for k, v in CONFIG.items() if k != "displays"})
    yield s
    await stop_server(s)


def make_pty(tmp_path, name, rows, cols):
    master, slave, path = pty_pair(rows=rows, cols=cols)
    return Screen(master), master, slave, path, str(tmp_path / f"state-{name}")


async def stop(client, task):
    await client.shutdown()
    await asyncio.wait_for(task, 5)


def mirror_text(doc) -> list[str]:
    return ["".join(r[0] for r in line) for line in doc["lines"]]


async def mirror(srv, did):
    return (await srv.api("GET", f"displays/{did}/screen"))[1]


async def test_two_displays_show_different_dashboards_at_different_sizes(srv, tt, tmp_path):
    a = make_pty(tmp_path, "a", 45, 160)
    b = make_pty(tmp_path, "b", 24, 80)
    pin = await srv.pin()
    ca, ta = await srv.pair("wall-a", a[3], tt, a[4], pin=pin)
    await until(lambda: ca.connected, 15, "wall-a connected")
    cb, tb = await srv.pair("wall-b", b[3], tt, b[4], pin=pin)
    try:
        await until(lambda: cb.connected, 15, "wall-b connected")
        await until(lambda: (a[0].pump() and b[0].pump()) is not None and b"CLOCK" in a[0].buf and b"ONLY PROBLEMS" in b[0].buf, 15, "frames")
        ma, mb = await mirror(srv, "wall-a"), await mirror(srv, "wall-b")
        assert (ma["cols"], ma["rows"], ma["page"]) == (160, 45, "overview")
        assert (mb["cols"], mb["rows"], mb["page"]) == (80, 24, "wide")
        assert any("CLOCK" in l for l in mirror_text(ma)) and not any("ONLY PROBLEMS" in l for l in mirror_text(ma))
        assert any("ONLY PROBLEMS" in l for l in mirror_text(mb)) and not any("CLOCK" in l for l in mirror_text(mb))
        # per-display state in the display documents
        _, docs = await srv.api("GET", "displays")
        by = {d["id"]: d for d in docs["displays"]}
        assert by["wall-a"]["effective"]["dashboard"] == "ops" and by["wall-b"]["effective"]["dashboard"] == "plain"
        # a command switches one display's dashboard without touching its assignment
        st, _ = await srv.api("POST", "displays/wall-b/command", {"command": "dashboard", "dashboard": "ops"})
        assert st == 200
        await until(lambda: (a[0].pump(), b[0].pump()) and b"CLOCK" in b[0].buf, 10, "wall-b shows the other dashboard")
        assert (await mirror(srv, "wall-b"))["page"] == "overview"
        _, docs = await srv.api("GET", "displays")
        by = {d["id"]: d for d in docs["displays"]}
        assert by["wall-b"]["dashboard"] == "plain" and by["wall-b"]["effective"]["dashboard"] == "ops"  # assignment untouched
    finally:
        await stop(ca, ta)
        await stop(cb, tb)


def fake_setfont(tmp_path) -> str:
    """A ``setfont`` that resizes the console (here a pty) the way the real font would at 1920x1080."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    exe = bindir / "setfont"
    exe.write_text(f"""#!{sys.executable}
import fcntl, os, struct, sys, termios
FONTS = {FONTS!r}
args = sys.argv[1:]
tty, face = args[args.index("-C") + 1], args[-1]
cols, rows = FONTS[face]
fd = os.open(tty, os.O_RDWR | os.O_NOCTTY)
fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
""")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return str(bindir)


async def test_font_change_from_the_web_interface_reflows_within_3_seconds(srv_ui, tt, tmp_path, monkeypatch):
    monkeypatch.setattr(tt, "list_fonts", lambda directory=None: sorted(FONTS))
    monkeypatch.setattr(tt, "font_file", lambda face, directory=None: f"/nonexistent/{face}" if face in sorted(FONTS) else "")
    monkeypatch.setenv("PATH", fake_setfont(tmp_path) + os.pathsep + os.environ["PATH"])
    scr, master, slave, tty, state = make_pty(tmp_path, "a", 67, 240)
    client, task = await srv_ui.pair("wall-a", tty, tt, state, pin=await srv_ui.pin())
    try:
        await until(lambda: client.connected, 15, "connected")
        await until(lambda: scr.pump() and b"CLOCK" in scr.buf, 15, "first frame")
        _, doc = await srv_ui.api("GET", "displays/wall-a")
        assert doc["fonts"]["assumed"] is True  # the device runs a font it never named: 8x16 is assumed
        # the device reported its fonts; the page offers only those, each with the grid it would give
        assert [o["file"] for o in doc["fonts"]["options"]] == sorted(FONTS)
        assert {o["file"]: tuple(o["grid"]) for o in doc["fonts"]["options"]} == {
            "Uni2-Terminus16": (240, 67), "Uni2-Terminus24x12": (160, 45), "Uni2-Terminus32x16": (120, 33)}
        for face, (cols, rows) in (("Uni2-Terminus24x12", (160, 45)), ("Uni2-Terminus32x16", (120, 33)),
                                   ("Uni2-Terminus16", (240, 67))):
            scr.mark()
            t0 = time.monotonic()
            st, d = await srv_ui.api("PUT", "displays/wall-a/assignment", {"font": face})
            assert st == 200 and d["font"] == face
            await until(lambda: client.font == face and (client.cols, client.rows) == (cols, rows), 3, f"{face} loaded")
            m = None
            for _ in range(60):
                m = await mirror(srv_ui, "wall-a")
                if (m["cols"], m["rows"]) == (cols, rows):
                    break
                await asyncio.sleep(0.05)
            took = time.monotonic() - t0
            assert (m["cols"], m["rows"]) == (cols, rows) and took < 3.0, (face, took)
            # the layout reflowed to the new grid: boxes tile the area without overlap or gaps
            page = parse_page("overview", CONFIG["pages"]["overview"])
            rects = box_rects(page, cols, rows - 2)
            for i, (_, x, y, w, h) in enumerate(rects):
                assert w > 0 and h > 0 and x + w <= cols and y + h <= rows - 2
                for _, x2, y2, w2, h2 in rects[i + 1:]:
                    assert x + w <= x2 or x2 + w2 <= x or y + h <= y2 or y2 + h2 <= y, (face, "boxes overlap")
            # and what the device was sent paints exactly that grid (replayed on a terminal model of the biggest size)
            await settle(scr, 1.2)
            model = TermModel(240, 67, linux=True)
            fed = 0
            for _attempt in range(4):
                # the footer clock ("connected 00:00:02") can tick between the bytes and the mirror: read again
                data = scr.buf
                assert b"\n" not in data.replace(b"\r\n", b"")
                model.feed(data[fed:])
                fed = len(data)
                want = mirror_text(await mirror(srv_ui, "wall-a"))
                got = [row[:cols] for row in model.grid.text_lines()[:rows]]
                if got == want:
                    break
                await settle(scr, 1.2)
            assert got == want, face
        # the setting is kept: a reconnecting client is asked once, before the first paint
        _, doc = await srv_ui.api("GET", "displays/wall-a")
        assert doc["font"] == "Uni2-Terminus16"
    finally:
        await stop(client, task)
        os.close(master)
        os.close(slave)


async def test_font_the_device_does_not_have_is_never_requested(srv_ui, tt, tmp_path, monkeypatch):
    monkeypatch.setattr(tt, "list_fonts", lambda directory=None: ["Uni2-Terminus16"])
    monkeypatch.setattr(tt, "font_file", lambda face, directory=None: f"/nonexistent/{face}" if face in ["Uni2-Terminus16"] else "")
    scr, master, slave, tty, state = make_pty(tmp_path, "a", 67, 240)
    client, task = await srv_ui.pair("wall-a", tty, tt, state, pin=await srv_ui.pin())
    try:
        await until(lambda: client.connected, 15, "connected")
        scr.pump()
        await srv_ui.api("PUT", "displays/wall-a/assignment", {"font": "Uni2-Terminus32x16"})
        await settle(scr, 1.5)
        assert client.font in ("", "Uni2-Terminus16") and (client.cols, client.rows) == (240, 67)
        assert not getattr(client, "_font_error", "")
    finally:
        await stop(client, task)
        os.close(master)
        os.close(slave)


async def test_theme_change_repaints_with_the_new_palette_on_linux_and_xterm(srv, tt, tmp_path):
    lin = make_pty(tmp_path, "lin", 30, 100)
    xt = make_pty(tmp_path, "xt", 30, 100)
    pin = await srv.pin()
    cl, tl = await srv.pair("wall-a", lin[3], tt, lin[4], pin=pin)
    await until(lambda: cl.connected, 15, "wall-a")
    cx, tx = await srv.pair("wall-b", xt[3], tt, xt[4], pin=pin, term="xterm")
    try:
        await until(lambda: cx.connected, 15, "wall-b")
        await until(lambda: (lin[0].pump(), xt[0].pump()) and b"Problems" in lin[0].buf + xt[0].buf or b"PROBLEMS" in lin[0].buf, 15, "frames")
        assert b"\x1b]P" in lin[0].buf  # attach sets the palette on the framebuffer console
        assert b"\x1b]4;" not in xt[0].buf  # a terminal window keeps its own colours by default
        lin[0].mark(), xt[0].mark()
        for did in ("wall-a", "wall-b"):
            st, _ = await srv.api("POST", f"displays/{did}/command", {"command": "theme", "theme": "amber"})
            assert st == 200
        await until(lambda: (lin[0].pump(), xt[0].pump()) and b"\x1b]P0" in lin[0].buf and b"\x1b]4;0;" in xt[0].buf, 3,
                    "new palette on both")
        assert b"\x1b]P0000000" in lin[0].buf and b"\x1b]P7" in lin[0].buf
        await asyncio.sleep(1.2)
        # the palette comes BEFORE the repaint
        raw = lin[0].pump()
        after = raw[raw.rindex(b"\x1b]PF"):]
        assert len(after) > 1000 and b"PROBLEMS" in after.upper()  # a full repaint follows the palette
        m = await mirror(srv, "wall-a")
        from ttywall.render.themes import BUILTIN

        amber = BUILTIN["amber"].palette
        assert m["palette"] == list(amber)  # the mirror shows the new palette too
        # the console got exactly the amber palette, every slot, and xterm the same 16 colours with OSC 4
        for n, rgb in enumerate(amber):
            assert f"\x1b]P{n:X}{rgb}".encode() in raw + lin[0].buf
            assert f"\x1b]4;{n};rgb:{rgb[0:2]}/{rgb[2:4]}/{rgb[4:6]}".encode() in xt[0].buf
        # back to the assigned theme: the console gets the default palette again, xterm is reset
        lin[0].mark(), xt[0].mark()
        for did in ("wall-a", "wall-b"):
            await srv.api("POST", f"displays/{did}/command", {"command": "theme", "theme": None})
        await until(lambda: (lin[0].pump(), xt[0].pump()) and b"\x1b]P00b0e14" in lin[0].buf and b"\x1b]104" in xt[0].buf, 3,
                    "default palette again")
    finally:
        await stop(cl, tl)
        await stop(cx, tx)


# ---- schedules across a restart -------------------------------------------------------------------------------


def window(now: datetime, before_min: int, after_min: int) -> dict:
    s, e = now - timedelta(minutes=before_min), now + timedelta(minutes=after_min)
    return {"start": s.strftime("%H:%M"), "end": e.strftime("%H:%M"), "set": {"screen": "off"}}


def sched_config(now: datetime) -> dict:
    return {**CONFIG, "schedules": {"night": window(now, 30, 30)}}


async def test_restart_inside_a_window_restores_the_scheduled_state_when_no_command_came(tmp_path, monkeypatch, tt):
    now = datetime.now(timezone.utc)
    if now.hour * 60 + now.minute < 31 or now.hour * 60 + now.minute > 24 * 60 - 31:
        pytest.skip("too close to midnight UTC for a window that does not cross it")
    s1 = await start_server(tmp_path, monkeypatch, sched_config(now))
    scr, master, slave, tty, state = make_pty(tmp_path, "a", 30, 100)
    client, task = await s1.pair("wall-a", tty, tt, state, pin=await s1.pin())
    try:
        await until(lambda: client.connected, 15, "connected")
        # the schedule's start was 30 minutes ago: the display is dark as soon as it is known
        await until(lambda: client.screen_on is False, 8, "dark by schedule")
        _, d = await s1.api("GET", "schedules/status")
        me = next(x for x in d["displays"] if x["display"] == "wall-a")
        assert me["properties"]["screen"]["set_by"] == "schedule night" and me["active"] == ["night"]
        # Home Assistant (here: the API) turns it on: the latest command wins, the schedule does not re-assert
        await s1.api("POST", "displays/wall-a/command", {"command": "screen", "on": True})
        await until(lambda: client.screen_on is True, 5, "on by command")
        await settle(scr, 3)
        assert client.screen_on is True
        _, d = await s1.api("GET", "schedules/status")
        assert next(x for x in d["displays"] if x["display"] == "wall-a")["properties"]["screen"]["set_by"].startswith("web")
    finally:
        await stop(client, task)
        os.close(master)
        os.close(slave)
        await stop_server(s1)
    # restart: no command was given after the boundary except the one that turned it on: it stays on
    s2 = await start_server(tmp_path, monkeypatch, sched_config(now))
    try:
        await asyncio.sleep(1.5)
        _, docs = await s2.api("GET", "displays")
        assert next(d for d in docs["displays"] if d["id"] == "wall-a")["screen_on"] is True
        _, d = await s2.api("GET", "schedules/status")
        assert next(x for x in d["displays"] if x["display"] == "wall-a")["properties"]["screen"]["set_by"].startswith("web")
    finally:
        await stop_server(s2)


async def test_restart_with_no_command_since_the_start_is_dark_after_reconnect(tmp_path, monkeypatch, tt):
    now = datetime.now(timezone.utc)
    if now.hour * 60 + now.minute < 31 or now.hour * 60 + now.minute > 24 * 60 - 31:
        pytest.skip("too close to midnight UTC for a window that does not cross it")
    s1 = await start_server(tmp_path, monkeypatch, CONFIG)  # no schedule yet: the display is paired and on
    scr, master, slave, tty, state = make_pty(tmp_path, "a", 30, 100)
    client, task = await s1.pair("wall-a", tty, tt, state, pin=await s1.pin())
    try:
        await until(lambda: client.connected, 15, "connected")
        assert client.screen_on is True
        await s1.api("POST", "displays/wall-a/command", {"command": "screen", "on": True})  # a command
    finally:
        await stop(client, task)
        os.close(master)
        os.close(slave)
        await stop_server(s1)
    # that command is older than the schedule's start (made two hours old in the kept runtime state), and the
    # server was down while the window opened: at start it works out the last boundary, which is the later one
    from ttywall.settings import SettingsStore
    from ttywall.settings.process import ProcessSettings

    st = SettingsStore.open(ProcessSettings(data_dir=str(s1.data)))
    data = st.runtime_read()
    data["provenance"]["wall-a"]["screen"]["at"] -= 7200
    st.runtime_write(data)
    st.close()
    s2 = await start_server(tmp_path, monkeypatch, sched_config(now))
    try:
        await asyncio.sleep(1.5)
        _, docs = await s2.api("GET", "displays")
        assert next(d for d in docs["displays"] if d["id"] == "wall-a")["screen_on"] is False
    finally:
        await stop_server(s2)


async def test_a_reconnecting_client_gets_its_font_before_the_first_paint_and_remembers_it(srv_ui, tt, tmp_path,
                                                                                          monkeypatch):
    """17.4 (3)-(5): the font is sent at attach when it differs from the one the hello reports, the server waits
    for the new size before the first paint, and the client loads the remembered font at start."""
    monkeypatch.setattr(tt, "list_fonts", lambda directory=None: sorted(FONTS))
    monkeypatch.setattr(tt, "font_file", lambda face, directory=None: f"/nonexistent/{face}" if face in sorted(FONTS) else "")
    monkeypatch.setenv("PATH", fake_setfont(tmp_path) + os.pathsep + os.environ["PATH"])
    scr, master, slave, tty, state = make_pty(tmp_path, "a", 67, 240)
    client, task = await srv_ui.pair("wall-a", tty, tt, state, pin=await srv_ui.pin())
    try:
        await until(lambda: scr.pump() is not None and client.connected, 15, "connected")
        st, _ = await srv_ui.api("PUT", "displays/wall-a/assignment", {"font": "Uni2-Terminus24x12"})
        assert st == 200
        await until(lambda: scr.pump() is not None and client.font == "Uni2-Terminus24x12" and (client.cols, client.rows) == (160, 45), 3, "font")
        assert tt.load_font(state) == "Uni2-Terminus24x12"
        await settle(scr, 0.3)
    finally:
        scr.pump()
        await stop(client, task)
    # the device reboots: its console is back at the boot font (8x16, 240x67)
    import fcntl
    import struct
    import termios

    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 67, 240, 0, 0))
    # 1. a client that lost its memory of the font: the server asks before the first paint
    os.unlink(os.path.join(state, "font"))
    scr.mark()
    c2 = tt.Client(tt.Settings(server=srv_ui.url, tty=tty, blank_method="black", state_dir=state),
                   tt.Tty(tty, "black"), probes=False, backoff=lambda n: 0.3)
    t2 = asyncio.ensure_future(c2.run())
    try:
        await until(lambda: scr.pump() is not None and c2.connected and (c2.cols, c2.rows) == (160, 45), 10, "font at attach")
        m = None
        for _ in range(60):
            m = await mirror(srv_ui, "wall-a")
            if m.get("cols"):
                break
            scr.pump()
            await asyncio.sleep(0.05)
        assert (m["cols"], m["rows"]) == (160, 45)  # the first frame was laid out for the new grid
        await settle(scr, 1.0)
        model = TermModel(240, 67, linux=True)
        model.feed(scr.buf)
        got = model.grid.text_lines()
        assert all(not line[160:].strip() for line in got), "something was painted outside the 160x45 grid"
        assert not any(line.strip() for line in got[45:])
    finally:
        scr.pump()
        await stop(c2, t2)
    # 2. the client remembers it: loaded at start, before the first paint and before the hello
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 67, 240, 0, 0))
    assert tt.load_font(state) == "Uni2-Terminus24x12"
    c3 = tt.Client(tt.Settings(server=srv_ui.url, tty=tty, blank_method="black", state_dir=state),
                   tt.Tty(tty, "black"), probes=False, backoff=lambda n: 0.3)
    t3 = asyncio.ensure_future(c3.run())
    try:
        await until(lambda: scr.pump() is not None and (c3.cols, c3.rows) == (160, 45) and c3.font == "Uni2-Terminus24x12", 5, "remembered")
        await until(lambda: scr.pump() is not None and c3.connected, 10, "connected")
        await settle(scr, 0.5)
    finally:
        scr.pump()
        await stop(c3, t3)
        os.close(master)
        os.close(slave)
