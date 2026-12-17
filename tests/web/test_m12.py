"""M12 acceptance (web, CLI, server): backup and restore through the API and the settings page, the password
asked again, API-token download, restore staging and the restart, read-only refusal, ``ttywall backup``."""

from __future__ import annotations

import asyncio
import io
import json
import os
import zipfile

import aiohttp
import pytest

from tests.web.conftest import PRESET, build_env
from ttywall import backup_cli
from ttywall.settings import SettingsStore, backup
from ttywall.settings.process import ProcessSettings

PASS = "backup passphrase 1"
SECRET = "web-secret-value-31337"


@pytest.fixture
async def denv(tmp_path):
    e = await build_env(data_dir=str(tmp_path))
    await e.login()
    e.dd = tmp_path
    yield e
    await e.client.close()
    e.settings.close()


async def call(e, method, path, **kw):
    r = await getattr(e.client, method)("/api/v1/" + path, headers=e.hdr(), **kw)
    return r


def form(file: bytes | None, **fields) -> aiohttp.FormData:
    fd = aiohttp.FormData()
    for k, v in fields.items():
        fd.add_field(k, v)
    if file is not None:
        fd.add_field("file", file, filename="b.zip", content_type="application/zip")
    return fd


async def test_create_list_delete_and_schedule(denv):
    e = denv
    r = await call(e, "post", "system/backups")
    assert r.status == 201
    d = await r.json()
    assert d["kind"] == "manual" and d["name"].startswith("ttywall-backup-") and d["keys"] is False
    r = await call(e, "get", "system/backups")
    d2 = await r.json()
    assert [b["name"] for b in d2["backups"]] == [d["name"]]
    assert d2["schedule"] == {"enabled": True, "time": "03:00", "keep": 7} and d2["warning"] is None
    r = await call(e, "put", "system/backups/schedule", json={"time": "04:30", "keep": 3})
    assert r.status == 200 and (await r.json())["keep"] == 3
    assert (await call(e, "put", "system/backups/schedule", json={"time": "99:99"})).status == 422
    assert (await call(e, "delete", "system/backups/" + d["name"])).status == 200
    assert (await call(e, "delete", "system/backups/" + d["name"])).status == 404
    assert (await call(e, "delete", "system/backups/..%2Fttywall.db")).status == 404
    assert (await call(e, "post", "system/backups", json={"passphrase": "short"})).status == 422
    r = await call(e, "post", "system/backups", json={"passphrase": PASS})
    assert (await r.json())["keys"] is True


async def test_download_asks_for_the_password_again(denv):
    e = denv
    r = await call(e, "post", "system/backups/download", json={})
    assert r.status == 403 and (await r.json())["error"]["code"] == "password_required"
    r = await call(e, "post", "system/backups/download", json={"password": "wrong"})
    assert r.status == 403 and (await r.json())["error"]["code"] == "wrong_password"
    r = await call(e, "post", "system/backups/download", json={"password": PRESET})
    assert r.status == 200 and "attachment" in r.headers["Content-Disposition"]
    data = await r.read()
    assert backup.inspect(data).manifest["keys"] is False
    r = await call(e, "post", "system/backups/download", json={"password": PRESET, "passphrase": PASS})
    ins = backup.inspect(await r.read(), PASS)
    assert "secret.key" in ins.keys
    # a stored file
    name = (await (await call(e, "post", "system/backups")).json())["name"]
    r = await call(e, "post", "system/backups/download", json={"password": PRESET, "name": name})
    assert r.status == 200 and (await r.read()) == (e.dd / "backups" / name).read_bytes()
    assert (await call(e, "post", "system/backups/download", json={"password": PRESET, "name": "nope.zip"})).status == 404
    # audited
    assert e.settings.db.one("SELECT 1 FROM audit WHERE action='backup_download'")


async def test_latest_is_for_admin_tokens_only(denv):
    from aiohttp.test_utils import TestClient, TestServer

    e = denv
    assert (await call(e, "get", "system/backups/latest")).status == 403  # a browser session: use the page
    tok, ro = e.add_token("admin", "job"), e.add_token("read", "ro")
    c = TestClient(TestServer(e.app))  # no cookies: the token alone
    await c.start_server()
    try:
        url = "/api/v1/system/backups/latest"
        assert (await c.get(url, headers={"Authorization": "Bearer " + tok})).status == 404  # none yet
        await call(e, "post", "system/backups")
        r = await c.get(url, headers={"Authorization": "Bearer " + tok})
        assert r.status == 200 and backup.inspect(await r.read()).manifest["app"] == "ttywall"
        assert (await c.get(url, headers={"Authorization": "Bearer " + ro})).status == 403
        assert (await c.get(url)).status == 401
    finally:
        await c.close()


async def test_viewer_cannot_touch_backups(denv):
    e = denv
    e.add_user("vera", "viewer", "viewer-password-1")
    from aiohttp.test_utils import TestClient, TestServer

    c = TestClient(TestServer(e.app))
    await c.start_server()
    try:
        d = await e.login("vera", "viewer-password-1", client=c)
        h = {"X-CSRF-Token": d["csrf_token"]}
        assert (await c.get("/api/v1/system/backups")).status == 403
        assert (await c.post("/api/v1/system/backups", headers=h)).status == 403
        assert (await c.post("/api/v1/system/restore", headers=h, data=form(b"x", password="viewer-password-1"))).status == 403
    finally:
        await c.close()


async def test_restore_upload_checks_stages_and_asks_the_server_to_restart(denv):
    e = denv
    e.settings.put_object("plugins", "clk", {"id": "clk", "type": "clock"}, actor="t")
    e.settings.set_secret("plugins", "clk", "token", SECRET)
    archive = await (await call(e, "post", "system/backups/download", json={"password": PRESET, "passphrase": PASS})).read()
    e.settings.delete_object("plugins", "clk", actor="t")
    restarts = []
    e.ctx.restart = lambda: restarts.append(1)
    before = (e.dd / "ttywall.db").stat().st_mtime_ns

    # the password is needed, damaged and wrong-passphrase uploads are refused with nothing staged
    r = await call(e, "post", "system/restore", data=form(archive, passphrase=PASS))
    assert r.status == 403
    r = await call(e, "post", "system/restore", data=form(archive[:100], password=PRESET))
    assert r.status == 422 and (await r.json())["error"]["code"] == "bad_archive"
    r = await call(e, "post", "system/restore", data=form(archive, password=PRESET))
    assert r.status == 422 and (await r.json())["error"]["code"] == "needs_passphrase"
    r = await call(e, "post", "system/restore", data=form(archive, password=PRESET, passphrase="wrong wrong"))
    assert (await r.json())["error"]["code"] == "wrong_passphrase"
    assert not (e.dd / backup.STAGED).exists() and not restarts

    # dry run: verified and described, still nothing staged
    r = await call(e, "post", "system/restore", data=form(archive, password=PRESET, passphrase=PASS, dry_run="1"))
    d = await r.json()
    assert r.status == 200 and d["dry_run"] is True and "secret.key" in d["includes_keys"]
    assert not (e.dd / backup.STAGED).exists()

    # the real thing: safety backup, staged, restart requested after the answer
    r = await call(e, "post", "system/restore", data=form(archive, password=PRESET, passphrase=PASS))
    d = await r.json()
    assert r.status == 202 and d["restart"] is True and d["safety_backup"].endswith("-prerestore.zip")
    assert (e.dd / backup.STAGED / backup.READY).exists()
    assert (e.dd / "backups" / d["safety_backup"]).exists()
    assert (e.dd / "ttywall.db").stat().st_mtime_ns >= before  # untouched by staging: the swap waits for the stop
    await asyncio.sleep(1.2)
    assert restarts == [1]
    assert (await call(e, "post", "system/restore", data=form(archive, password=PRESET, passphrase=PASS))).status == 409
    # the swap (what the server does after its last write, or at the next start) brings the state back
    e.settings.close()
    assert backup.apply_staged(e.dd) == {"database": True, "keys": ["secret.key"]}
    st = SettingsStore.open(ProcessSettings(data_dir=str(e.dd)))
    try:
        assert st.get_object("plugins", "clk") is not None and st.get_secret("plugins", "clk", "token") == SECRET
    finally:
        st.close()
    e.settings = SettingsStore.open(ProcessSettings(data_dir=str(e.dd)))  # so the fixture can close it


async def test_restore_refused_when_read_only_and_without_data_dir(denv):
    e = denv
    archive = await (await call(e, "post", "system/backups/download", json={"password": PRESET})).read()
    e.ctx.readonly = True
    r = await call(e, "post", "system/restore", data=form(archive, password=PRESET))
    assert r.status == 409 and (await r.json())["error"]["code"] == "managed_by_file"
    assert (await call(e, "put", "system/backups/schedule", json={"keep": 2})).status == 409
    e.ctx.readonly = False
    e2 = await build_env()  # in-memory store: no data directory
    try:
        await e2.login()
        assert (await call(e2, "post", "system/backups")).status == 409
        r = await call(e2, "post", "system/restore", data=form(archive, password=PRESET))
        assert r.status == 409 and (await r.json())["error"]["code"] == "no_data_dir"
        r = await call(e2, "post", "system/backups/download", json={"password": PRESET})
        assert r.status == 200  # a download still works without a data directory
    finally:
        await e2.client.close()
        e2.settings.close()


async def test_settings_page_has_the_backup_panel_and_status_warns(denv):
    e = denv
    html = await (await e.client.get("/settings")).text()
    assert 'id="backup-list"' in html and "Backup now" in html and 'id="restore-file"' in html
    st = e.settings
    created = float(st.meta("created"))
    st.db.execute("UPDATE meta SET value=? WHERE key='created'", (str(created - 5 * 86400),))
    html = await (await e.client.get("/")).text()
    assert "No backup exists yet" in html
    await call(e, "post", "system/backups")
    assert "No backup exists yet" not in await (await e.client.get("/")).text()


# ---- CLI ------------------------------------------------------------------------------------------


def test_cli_create_list_check_restore(tmp_path, monkeypatch, capsys):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(), b.mkdir()
    st = SettingsStore.open(ProcessSettings(data_dir=str(a)))
    st.put_object("plugins", "clk", {"id": "clk", "type": "clock"}, actor="t")
    st.close()
    monkeypatch.setenv("BK_PASS", PASS)
    assert backup_cli.main(["--data-dir", str(a), "create"]) == 0
    assert backup_cli.main(["--data-dir", str(a), "create", "--passphrase-env", "BK_PASS"]) == 0
    capsys.readouterr()
    assert backup_cli.main(["--data-dir", str(a), "list"]) == 0
    listing = capsys.readouterr().out
    assert listing.count("ttywall-backup-") == 2 and "keys" in listing
    files = sorted((a / "backups").glob("*.zip"))
    for f in files:
        wrapped = json.loads(zipfile.ZipFile(f).read("manifest.json"))["keys"]
        if wrapped:
            wrapped_file = f
        else:
            plain = f
    # restore into b: needs the passphrase for the wrapped one
    assert backup_cli.main(["--data-dir", str(b), "restore", str(wrapped_file)]) == 1
    assert "passphrase" in capsys.readouterr().err
    assert backup_cli.main(["--data-dir", str(b), "restore", "--check", "--passphrase-env", "BK_PASS", str(wrapped_file)]) == 0
    assert not (b / "ttywall.db").exists()
    assert backup_cli.main(["--data-dir", str(b), "restore", "--passphrase-env", "BK_PASS", str(wrapped_file)]) == 0
    st = SettingsStore.open(ProcessSettings(data_dir=str(b)))
    assert st.get_object("plugins", "clk") is not None
    st.close()
    # a damaged file is refused (exit 1) and b is untouched
    bad = tmp_path / "bad.zip"
    bad.write_bytes(plain.read_bytes()[:200])
    h = (b / "ttywall.db").read_bytes()
    assert backup_cli.main(["--data-dir", str(b), "restore", str(bad)]) == 1
    assert (b / "ttywall.db").read_bytes() == h
    assert backup_cli.main(["--data-dir", str(b), "restore", str(tmp_path / "missing.zip")]) == 2
    out = tmp_path / "out.zip"
    assert backup_cli.main(["--data-dir", str(a), "create", "-o", str(out)]) == 0
    assert oct(out.stat().st_mode & 0o777) == "0o600" and backup.inspect(out.read_bytes())


# ---- the real server --------------------------------------------------------------------------------


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def test_server_restore_stops_with_75_and_the_swap_happens_before_the_next_start(tmp_path):
    """Spawn the real server, restore through the API, see the exit status and the restored state."""
    import sys

    dd = tmp_path / "data"
    dd.mkdir()
    port = _free_port()
    env = {**os.environ, "TTYWALL_DATA_DIR": str(dd), "TTYWALL_ADMIN_PASSWORD": "e2e-admin-password",
           "TTYWALL_HTTP_LISTEN": f"127.0.0.1:{port}", "TTYWALL_HTTPS_LISTEN": "", "PYTHONPATH": os.path.abspath("src")}
    for k in ("TTYWALL_CONFIG", "TTYWALL_SECRET_KEY", "TTYWALL_SECRET_KEY_FILE"):
        env.pop(k, None)

    async def start():
        return await asyncio.create_subprocess_exec(sys.executable, "-c", "import sys; from ttywall import app; sys.exit(app.main(['--log-level', 'WARNING']))", env=env,
                                                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)

    async def signed_in():
        http = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
        for _ in range(150):
            try:
                async with http.post(f"http://127.0.0.1:{port}/api/v1/auth/login",
                                     json={"username": "admin", "password": "e2e-admin-password"}) as r:
                    if r.status == 200:
                        return http, (await r.json())["csrf_token"]
            except aiohttp.ClientConnectionError:
                await asyncio.sleep(0.1)
        raise AssertionError("no server")

    proc = await start()
    try:
        http, csrf = await signed_in()
        h = {"X-CSRF-Token": csrf}
        base = f"http://127.0.0.1:{port}/api/v1/"
        async with http.post(base + "plugins", json={"id": "one", "type": "clock"}, headers=h) as r:
            assert r.status == 201
        async with http.post(base + "system/backups/download", json={"password": "e2e-admin-password"}, headers=h) as r:
            archive = await r.read()
        async with http.post(base + "plugins", json={"id": "two", "type": "clock"}, headers=h) as r:
            assert r.status == 201
        fd = aiohttp.FormData()
        fd.add_field("password", "e2e-admin-password")
        fd.add_field("file", archive, filename="b.zip", content_type="application/zip")
        async with http.post(base + "system/restore", data=fd, headers=h) as r:
            assert r.status == 202, await r.text()
        await http.close()
        assert await asyncio.wait_for(proc.wait(), 20) == 75
        assert not (dd / backup.STAGED).exists()  # swapped in at shutdown
        st = SettingsStore.open(ProcessSettings(data_dir=str(dd)))
        assert st.get_object("plugins", "one") is not None and st.get_object("plugins", "two") is None
        st.close()
        # the platform starts it again: it serves the restored configuration
        proc = await start()
        http, csrf = await signed_in()
        async with http.get(base + "plugins") as r:
            ids = [p["id"] for p in (await r.json())["plugins"]]
        assert "one" in ids and "two" not in ids
        await http.close()
    finally:
        if proc.returncode is None:
            proc.terminate()
            await proc.wait()


# ---- review additions --------------------------------------------------------------------------------


async def test_home_assistant_ingress_user_downloads_and_restores_without_a_password(tmp_path):
    """An ingress user has no local password: Home Assistant signed it in, so nothing is asked again (audited);
    a local user signed in on the direct port is still asked."""
    from ttywall.hamode import HaMode

    hdr = {"X-Remote-User-Id": "u-1", "X-Remote-User-Name": "alice"}
    e = await build_env(data_dir=str(tmp_path), ha=HaMode(True, {}, ("127.0.0.1",)))
    try:
        me = await (await e.client.get("/api/v1/auth/me", headers=hdr)).json()
        h = {**hdr, "X-CSRF-Token": me["csrf_token"]}
        r = await e.client.post("/api/v1/system/backups/download", json={}, headers=h)
        assert r.status == 200 and backup.inspect(await r.read()).manifest["app"] == "ttywall"
        assert e.settings.db.one("SELECT 1 FROM audit WHERE action='reauth_ingress' AND actor='alice'")
        page = await (await e.client.get("/settings", headers=hdr)).text()
        assert 'data-ask-password="0"' in page and 'id="restore-password"' not in page
        archive = await (await e.client.post("/api/v1/system/backups/download", json={}, headers=h)).read()
        r = await e.client.post("/api/v1/system/restore", data=form(archive, dry_run="1"), headers=h)
        assert r.status == 200 and (await r.json())["dry_run"] is True
        # a session principal of a local user (password set) is still asked
        e.ctx.auth.bootstrap(admin_password=PRESET)
        await e.login()
        r = await call(e, "post", "system/backups/download", json={})
        assert r.status == 403 and (await r.json())["error"]["code"] == "password_required"
        assert 'data-ask-password="1"' in await (await e.client.get("/settings")).text()
    finally:
        await e.client.close()
        e.settings.close()


async def test_two_restores_at_once_stage_only_one(denv):
    e = denv
    archive = await (await call(e, "post", "system/backups/download", json={"password": PRESET})).read()
    e.ctx.restart = lambda: None
    r1, r2 = await asyncio.gather(call(e, "post", "system/restore", data=form(archive, password=PRESET)),
                                  call(e, "post", "system/restore", data=form(archive, password=PRESET)))
    assert sorted([r1.status, r2.status]) == [202, 409]
    assert len(list((e.dd / "backups").glob("*-prerestore*.zip"))) == 1
    assert (e.dd / backup.STAGED / backup.READY).exists()


async def test_a_failed_staging_releases_the_claim_and_leaves_nothing(denv, monkeypatch):
    e = denv
    archive = await (await call(e, "post", "system/backups/download", json={"password": PRESET})).read()

    def boom(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(backup, "stage_restore", boom)
    r = await call(e, "post", "system/restore", data=form(archive, password=PRESET))
    assert r.status == 500 and (await r.json())["error"]["code"] == "restore_failed"
    assert e.ctx.restore_staged is False and not (e.dd / backup.STAGED).exists()


def test_cli_restore_refuses_while_the_server_has_the_database_open(tmp_path, capsys):
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    st.put_object("plugins", "clk", {"id": "clk", "type": "clock"}, actor="t")
    out = tmp_path / "b.zip"
    assert backup_cli.main(["--data-dir", str(tmp_path), "create", "-o", str(out)]) == 0
    st.put_object("plugins", "later", {"id": "later", "type": "clock"}, actor="t")
    try:  # "the server" still has the database open
        before = sorted(p.name for p in tmp_path.iterdir())
        assert backup_cli.main(["--data-dir", str(tmp_path), "restore", str(out)]) == 1
        assert "stop the ttywall server" in capsys.readouterr().err
        assert sorted(p.name for p in tmp_path.iterdir()) == before
        assert st.get_object("plugins", "later") is not None
        assert not list((tmp_path / "backups").glob("*prerestore*"))
    finally:
        st.close()
    assert backup_cli.main(["--data-dir", str(tmp_path), "restore", str(out)]) == 0
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    assert st.get_object("plugins", "later") is None and st.get_object("plugins", "clk") is not None
    st.close()


def test_cli_restore_into_an_empty_directory_warns_about_the_master_key(tmp_path, capsys, monkeypatch):
    for v in ("TTYWALL_SECRET_KEY", "TTYWALL_SECRET_KEY_FILE"):
        monkeypatch.delenv(v, raising=False)
    a, b = tmp_path / "a", tmp_path / "b"
    st = SettingsStore.open(ProcessSettings(data_dir=str(a)))
    st.close()
    out = tmp_path / "x.zip"
    assert backup_cli.main(["--data-dir", str(a), "create", "-o", str(out)]) == 0
    b.mkdir()
    capsys.readouterr()
    assert backup_cli.main(["--data-dir", str(b), "restore", str(out)]) == 0
    assert "needs re-entry" in capsys.readouterr().out
    assert not (b / "secret.key").exists()  # the restore never generates a key


def test_home_assistant_app_restarts_in_place_after_a_restore(monkeypatch):
    """The Supervisor restarts an exited app only with its watchdog on: in app mode the process replaces itself."""
    from ttywall import app, hamode

    calls = []
    monkeypatch.setattr(app, "open_settings", lambda *a, **k: (None, None))

    async def fake_run(*a, **k):
        return app.RESTORE_EXIT

    monkeypatch.setattr(app, "run", fake_run)
    monkeypatch.setattr(app.os, "execv", lambda path, argv: calls.append((path, argv)))
    monkeypatch.setattr(hamode, "load", lambda: hamode.HaMode(True, {}, ()))
    assert app.main(["--log-level", "WARNING"]) == app.RESTORE_EXIT
    assert len(calls) == 1 and calls[0][0] == app.sys.executable
    calls.clear()
    monkeypatch.setattr(hamode, "load", lambda: hamode.HaMode(False, {}, ()))
    assert app.main(["--log-level", "WARNING"]) == app.RESTORE_EXIT  # Docker / Kubernetes: exit, the platform restarts
    assert calls == []
