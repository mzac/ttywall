"""M6 acceptance through the real entry points: ``ttywall config`` CLI and the server process."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import socket
import sqlite3

import aiohttp
import pytest
import yaml

from ttywall import app
from ttywall.settings import SchemaTooNew

SECRET = "s3cr3t-token-for-e2e-9981"
KEY = "c" * 64
ADMIN_PW = "e2e-admin-password"


async def signed_in(base: str) -> aiohttp.ClientSession:
    """A session signed in as the administrator (preset by TTYWALL_ADMIN_PASSWORD); waits for the server."""
    http = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
    for _ in range(100):
        try:
            async with http.post(base + "/api/v1/auth/login", json={"username": "admin", "password": ADMIN_PW}) as r:
                assert r.status == 200
                return http
        except aiohttp.ClientConnectionError:
            await asyncio.sleep(0.05)
    await http.close()
    raise AssertionError("server did not come up")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setenv("TTYWALL_SECRET_KEY", KEY)
    monkeypatch.delenv("TTYWALL_DATA_DIR", raising=False)
    monkeypatch.delenv("TTYWALL_CONFIG", raising=False)
    monkeypatch.setenv("TTYWALL_ADMIN_PASSWORD", ADMIN_PW)  # the API is behind sign-in (M7)


def cli(tmp_path, *args, stdin=None, monkeypatch=None):
    from ttywall.settings import cli as c

    out = io.StringIO()
    if stdin is not None:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    rc = c.main(["--data-dir", str(tmp_path), *args], out)
    return rc, out.getvalue()


# ---- CLI ---------------------------------------------------------------------------------------


def test_cli_set_get_export_delete_roundtrip(tmp_path, capsys):
    assert cli(tmp_path, "set", "plugins/clk", '{"id": "clk", "type": "clock"}')[0] == 0
    assert cli(tmp_path, "set", "problems", "ack_ttl: 2h")[0] == 0
    rc, out = cli(tmp_path, "get")
    assert "plugins/clk\tui" in out and "problems\tui" in out
    rc, out = cli(tmp_path, "get", "plugins/clk")
    assert "# origin: ui" in out and yaml.safe_load(out)["type"] == "clock"
    rc, out = cli(tmp_path, "export")
    assert yaml.safe_load(out) == {"problems": {"ack_ttl": "2h"}, "plugins": [{"id": "clk", "type": "clock"}]}
    assert cli(tmp_path, "delete", "plugins/clk")[0] == 0
    assert cli(tmp_path, "get", "plugins/clk")[0] == 2
    assert cli(tmp_path, "set", "plugins/clk", '{"id": "clk"}')[0] == 2  # invalid: rejected
    assert "type" in capsys.readouterr().err
    assert cli(tmp_path, "history")[1].count("\n") >= 3


def test_cli_import_and_locked(tmp_path, capsys):
    f = tmp_path / "in.yaml"
    f.write_text(yaml.safe_dump({"plugins": [{"id": "a", "type": "clock"}], "pages": {"p": {}}}))
    rc, out = cli(tmp_path, "import", str(f))
    assert rc == 0 and "added: plugins/a" in out
    # a file-managed object
    from ttywall.settings import SettingsStore
    from ttywall.settings.process import ProcessSettings

    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    st.import_bootstrap({"plugins": [{"id": "a", "type": "clock", "interval": 5}]})
    st.close()
    rc, out = cli(tmp_path, "get", "plugins/a")
    assert "locked" in out
    assert cli(tmp_path, "set", "plugins/a", '{"id": "a", "type": "clock"}')[0] == 3
    assert cli(tmp_path, "delete", "plugins/a")[0] == 3
    assert "locked" in capsys.readouterr().err
    rc, out = cli(tmp_path, "import", str(f))
    assert "skipped (managed by the configuration file): plugins/a" in out


def test_cli_secret_never_printed_or_in_argv(tmp_path, monkeypatch):
    cli(tmp_path, "set", "plugins/clk", '{"id": "clk", "type": "clock"}')
    rc, out = cli(tmp_path, "secret", "set", "plugins/clk", "token", stdin=SECRET + "\n", monkeypatch=monkeypatch)
    assert rc == 0 and SECRET not in out
    rc, out = cli(tmp_path, "secret", "list")
    assert "plugins/clk\ttoken\tset" in out and SECRET not in out
    rc, out = cli(tmp_path, "get", "plugins/clk")
    assert "# secret token: set" in out and SECRET not in out
    assert SECRET not in cli(tmp_path, "export")[1] and "token_file: /secrets/clk/token" in cli(tmp_path, "export")[1]
    for p in tmp_path.iterdir():
        if p.name != "secret.key" and p.is_file():
            assert SECRET.encode() not in p.read_bytes()
    assert cli(tmp_path, "secret", "delete", "plugins/clk", "token")[0] == 0
    assert cli(tmp_path, "secret", "set", "plugins/nope", "token", stdin="x", monkeypatch=monkeypatch)[0] == 1


def test_cli_wrong_key_shows_needs_reentry(tmp_path, monkeypatch):
    cli(tmp_path, "set", "plugins/clk", '{"id": "clk", "type": "clock"}')
    cli(tmp_path, "secret", "set", "plugins/clk", "token", stdin=SECRET, monkeypatch=monkeypatch)
    monkeypatch.setenv("TTYWALL_SECRET_KEY", "d" * 64)
    rc, out = cli(tmp_path, "secret", "list")
    assert rc == 0 and "needs re-entry" in out


def test_main_dispatches_config(tmp_path, capsys):
    assert app.main(["config", "--data-dir", str(tmp_path), "get"]) == 0


# ---- startup ------------------------------------------------------------------------------------


def test_newer_database_refuses_to_start_with_message(tmp_path, capsys):
    cli(tmp_path, "get")
    c = sqlite3.connect(tmp_path / "ttywall.db")
    c.execute("PRAGMA user_version = 99")
    c.commit()
    c.close()
    assert app.main(["--data-dir", str(tmp_path)]) == 2
    assert "newer ttywall" in capsys.readouterr().err
    with pytest.raises(SchemaTooNew):
        app.open_settings(None, str(tmp_path))


def test_open_settings_imports_bootstrap_and_state(tmp_path):
    cfgfile = tmp_path / "c.yaml"
    cfgfile.write_text(yaml.safe_dump({"plugins": [{"id": "clk", "type": "clock"}],
                                       "server": {"state_file": str(tmp_path / "state.json")}}))
    (tmp_path / "state.json").write_text(json.dumps({"version": 1, "acks": {}, "mute": None, "displays": {"d": {"page": 2}}}))
    st, cfg = app.open_settings(str(cfgfile))
    assert [p.id for p in cfg.plugins] == ["clk"] and cfg.data_dir == str(tmp_path)
    assert (tmp_path / "state.json.imported").exists()
    assert st.runtime_read()["displays"] == {"d": {"page": 2}}
    st.close()


# ---- the running server ---------------------------------------------------------------------------


PLUGIN_V2 = '''
from ttywall.plugin_api import Plugin, Snapshot

class FuturePlugin(Plugin):
    api = 2
    name = "future"
    async def poll(self, ctx):
        return Snapshot(items=[])
'''


async def test_server_end_to_end(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(app, "WATCH_INTERVAL", 0.1)
    plugdir = tmp_path / "plugins"
    plugdir.mkdir()
    (plugdir / "future.py").write_text(PLUGIN_V2)
    data = tmp_path / "data"
    http_port = free_port()
    cfgfile = tmp_path / "c.yaml"
    cfgfile.write_text(yaml.safe_dump({
        "server": {"ssh": {"listen": f"127.0.0.1:{free_port()}"}, "http": {"listen": f"127.0.0.1:{http_port}"},
                   "https": {"listen": f"127.0.0.1:{free_port()}"}},
        "plugin_dirs": [str(plugdir)],
        "plugins": [{"id": "clk", "type": "clock"}, {"id": "fut", "type": "future"}],
    }))
    settings, config = app.open_settings(str(cfgfile), str(data))
    task = asyncio.create_task(app.run(config, str(cfgfile), settings))
    base = f"http://127.0.0.1:{http_port}"
    try:
        async with await signed_in(base) as http:
            async def state():
                async with http.get(base + "/api/v1/state") as r:
                    return await r.text()

            text = await state()
            doc = json.loads(text)
            srcs = doc["sources"]
            by_id = {s["id"]: s for s in srcs} if isinstance(srcs, list) else srcs
            assert "clk" in by_id and "fut" in by_id
            assert by_id["fut"]["state"] == "failed" and by_id["clk"]["state"] == "fresh"
            assert "refused: written for plugin API 2" in caplog.text  # the message; the rest runs

            # a change made by the CLI (another process) is applied by the running server
            from ttywall.settings import cli as c

            c.main(["--data-dir", str(data), "set", "plugins/extra", '{"id": "extra", "type": "clock"}'], io.StringIO())
            for _ in range(100):
                if "extra" in json.dumps(json.loads(await state())):
                    break
                await asyncio.sleep(0.1)
            else:
                raise AssertionError("CLI change not applied")

            # secrets: nothing in /api/v1/state, nothing in the log
            monkeypatch.setenv("E2E_SECRET", SECRET)
            c.main(["--data-dir", str(data), "secret", "set", "plugins/extra", "token", "--from-env", "E2E_SECRET"],
                   io.StringIO())
            await asyncio.sleep(0.5)
            assert SECRET not in await state()
            assert SECRET not in caplog.text
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert SECRET not in caplog.text
    for p in data.iterdir():
        if p.name != "secret.key" and p.is_file():
            assert SECRET.encode() not in p.read_bytes()


async def test_sighup_reimports_file_and_removal_removes(tmp_path):
    import os
    import signal

    data = tmp_path / "data"
    http_port = free_port()
    base_cfg = {"server": {"ssh": {"listen": f"127.0.0.1:{free_port()}"}, "http": {"listen": f"127.0.0.1:{http_port}"},
                   "https": {"listen": f"127.0.0.1:{free_port()}"}}}
    cfgfile = tmp_path / "c.yaml"
    cfgfile.write_text(yaml.safe_dump({**base_cfg, "plugins": [{"id": "a", "type": "clock"}, {"id": "b", "type": "clock"}]}))
    settings, config = app.open_settings(str(cfgfile), str(data))
    task = asyncio.create_task(app.run(config, str(cfgfile), settings))

    async def ids():
        base = f"http://127.0.0.1:{http_port}"
        async with await signed_in(base) as http:
            async with http.get(base + "/api/v1/state") as r:
                s = (await r.json())["sources"]
                return (set(x["id"] for x in s) if isinstance(s, list) else set(s)) - {"self"}  # #445: built-in source

    try:
        assert await ids() == {"a", "b"}
        cfgfile.write_text(yaml.safe_dump({**base_cfg, "plugins": [{"id": "a", "type": "clock"}]}))
        os.kill(os.getpid(), signal.SIGHUP)
        for _ in range(100):
            if await ids() == {"a"}:
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("removal from the file was not applied")
        assert settings.get_object("plugins", "b") is None
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
