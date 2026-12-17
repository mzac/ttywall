"""A real ttywall server (``app.run``) with its TLS listener, and helpers to drive it as an administrator."""

from __future__ import annotations

import asyncio
import fcntl
import os
import socket
import struct
import termios
from dataclasses import dataclass, field
from typing import Any

import aiohttp
import yaml

from ttywall import app

ADMIN_PW = "e2e-admin-password"
CONFIG = {
    "plugins": [{"id": "clock", "type": "clock"}],
    "pages": {"overview": {"grid": {"cols": 12, "rows": 12},
                           "boxes": [{"widget": "clock.clock", "at": [0, 0, 6, 4]}, {"widget": "problems", "at": [0, 4, 12, 8]}]}},
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class Server:
    data: Any
    http_port: int
    https_port: int
    task: asyncio.Task
    settings: Any
    http: aiohttp.ClientSession = None  # signed-in administrator, plain HTTP
    csrf: str = ""
    extra: list = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"https://127.0.0.1:{self.https_port}"

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.http_port}"

    async def api(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        async with self.http.request(method, self.base + "/api/v1/" + path, json=body,
                                     headers={"X-CSRF-Token": self.csrf}) as r:
            try:
                return r.status, await r.json()
            except aiohttp.ContentTypeError:
                return r.status, None

    async def pin(self) -> str:
        code, doc = await self.api("GET", "pairing/requests")
        return doc["server"]["pin"]

    async def pair(self, name: str, tty, tt, state_dir: str, *, pin: str | None = None, term: str = "linux", **kw):
        """Open a window, start a client, approve its request. Returns (client, run task)."""
        await self.api("POST", "pairing/window", {"open": True})
        s = tt.Settings(server=self.url, pin=pin or "", tty=tty, blank_method="black", state_dir=state_dir, term=term)
        client = tt.Client(s, tt.Tty(tty, "black"), probes=False, backoff=lambda n: 0.3, **kw)
        task = asyncio.ensure_future(client.run())
        for _ in range(100):
            code, doc = await self.api("GET", "pairing/requests")
            if doc["requests"]:
                st, d = await self.api("POST", f"pairing/requests/{doc['requests'][0]['id']}/approve", {"name": name})
                assert st == 200, d
                return client, task
            await asyncio.sleep(0.1)
        raise AssertionError("no pairing request arrived")


async def start_server(tmp_path, monkeypatch, config: dict | None = None) -> Server:
    monkeypatch.setattr(app, "WATCH_INTERVAL", 0.2)
    monkeypatch.setenv("TTYWALL_SECRET_KEY", "d" * 64)
    monkeypatch.setenv("TTYWALL_ADMIN_PASSWORD", ADMIN_PW)
    for v in ("TTYWALL_DATA_DIR", "TTYWALL_CONFIG", "TTYWALL_ADMIN_PASSWORD_FILE"):
        monkeypatch.delenv(v, raising=False)
    http_port, https_port = free_port(), free_port()
    cfg = dict(config or CONFIG)
    cfg["server"] = {"http": {"listen": f"127.0.0.1:{http_port}"}, "https": {"listen": f"127.0.0.1:{https_port}"}}
    cfgfile = tmp_path / "c.yaml"
    cfgfile.write_text(yaml.safe_dump(cfg))
    data = tmp_path / "data"
    settings, config_ = app.open_settings(str(cfgfile), str(data))
    task = asyncio.create_task(app.run(config_, str(cfgfile), settings))
    srv = Server(data, http_port, https_port, task, settings)
    srv.http = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
    for _ in range(100):
        try:
            async with srv.http.post(srv.base + "/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PW}) as r:
                srv.csrf = (await r.json())["csrf_token"]
                break
        except aiohttp.ClientConnectionError:
            await asyncio.sleep(0.05)
    else:
        raise AssertionError("server did not start")
    for _ in range(100):  # the TLS listener comes up with the rest
        try:
            _, w = await asyncio.open_connection("127.0.0.1", https_port)
            w.close()
            break
        except OSError:
            await asyncio.sleep(0.05)
    return srv


async def stop_server(srv: Server) -> None:
    await srv.http.close()
    srv.task.cancel()
    await asyncio.gather(srv.task, return_exceptions=True)


def pty_pair(rows: int = 30, cols: int = 100):
    master, slave = os.openpty()
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    os.set_blocking(master, False)
    return master, slave, os.ttyname(slave)


def drain(master) -> bytes:
    out = b""
    while True:
        try:
            chunk = os.read(master, 65536)
        except (BlockingIOError, OSError):
            return out
        if not chunk:
            return out
        out += chunk


async def until(pred, timeout: float = 10.0, what: str = "condition"):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if pred():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"{what} not reached within {timeout} s")
