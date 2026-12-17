"""The real server process (app.run): first run, sign-in over HTTP, the web shell."""

from __future__ import annotations

import asyncio
import logging
import socket

import aiohttp
import yaml

from ttywall import app


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_first_run_on_the_real_server(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.delenv("TTYWALL_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("TTYWALL_ADMIN_PASSWORD_FILE", raising=False)
    monkeypatch.delenv("TTYWALL_DATA_DIR", raising=False)
    monkeypatch.delenv("TTYWALL_CONFIG", raising=False)
    port = free_port()
    cfg = tmp_path / "c.yaml"
    cfg.write_text(yaml.safe_dump({"server": {"ssh": {"listen": f"127.0.0.1:{free_port()}"},
                                              "http": {"listen": f"127.0.0.1:{port}"}},
                                   "plugins": [{"id": "clk", "type": "clock"}]}))
    settings, config = app.open_settings(str(cfg), str(tmp_path / "data"))
    task = asyncio.create_task(app.run(config, str(cfg), settings))
    base = f"http://127.0.0.1:{port}"
    try:
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as http:
            for _ in range(100):
                try:
                    async with http.get(base + "/login") as r:
                        html = await r.text()
                    break
                except aiohttp.ClientConnectionError:
                    await asyncio.sleep(0.05)
            assert "Fill in for me" in html and 'href="static/logo.svg"' in html
            assert "DEFAULT password" in caplog.text
            async with http.get(base + "/api/state") as r:
                assert r.status == 401
            async with http.get(base + "/livez") as r:
                assert r.status == 200
            async with http.post(base + "/api/v1/auth/login", json={"username": "admin", "password": "admin"}) as r:
                d = await r.json()
            assert d["must_change"]
            async with http.post(base + "/api/v1/auth/password", headers={"X-CSRF-Token": d["csrf_token"]},
                                 json={"current_password": "admin", "new_password": "long enough password"}) as r:
                assert r.status == 200
            async with http.get(base + "/") as r:
                page = await r.text()
            assert r.status == 200 and "clk" in page  # the clock source from the bootstrap file
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
