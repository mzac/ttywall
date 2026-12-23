"""M7 acceptance: fresh start, default admin, forced password change, pairing/API off until then."""

from __future__ import annotations

import re

from tests.web.conftest import NEW_PW, build_env
from ttywall.config import ConfigError
import pytest


PUBLIC_OPEN = {"/api/v1/auth/methods", "/api/v1/auth/login", "/api/v1/auth/oidc/start", "/api/v1/auth/oidc/callback", "/login", "/client/x"}
GATED_PUBLIC = {"/api/v1/pair/start", "/api/v1/pair/poll", "/api/v1/display/ws",
                "/api/v1/hooks/x/x"}  # + inbound webhooks (#151): off until the default password is changed  # the display API (M8)


def _concrete_routes(app):
    for r in app.router.routes():
        info = r.resource.get_info() if r.resource else {}
        path = info.get("path") or info.get("formatter")
        if not path or r.method == "HEAD" or path.startswith("/static"):
            continue
        yield r.method, re.sub(r"\{[^}]+\}", "x", path), r.handler


async def test_every_route_but_probes_answers_401(fresh):
    c = fresh.client
    n = 0
    for method, path, handler in _concrete_routes(fresh.app):
        if path in ("/livez", "/readyz", "/metrics", "/mcp") or path in PUBLIC_OPEN:  # /mcp: 404 while off (#274)
            continue
        r = await c.request(method, path, allow_redirects=False, json={} if method != "GET" else None)
        if path in GATED_PUBLIC:  # @public: closed until the default password is changed
            assert r.status == 403 and (await r.json())["error"]["code"] == "setup_required"
        elif path.startswith("/api/"):
            assert r.status == 401, (method, path, r.status)
            assert (await r.json())["error"]["code"] == "unauthenticated"
        else:  # pages send an unauthenticated browser to the login page
            assert r.status == 302 and r.headers["Location"] == "login", (method, path, r.status)
        n += 1
    assert n >= 25
    assert (await c.post("/mcp", json={})).status == 404
    for p in ("/livez", "/readyz", "/metrics"):
        assert (await c.get(p)).status == 200
    assert (await c.get("/api/v1/nonexistent")).status == 401  # default deny, not even a 404 before sign-in
    assert (await c.get("/api/state")).status == 401


async def test_login_page_shows_default_until_changed(fresh):
    c = fresh.client
    html = await (await c.get("/login")).text()
    assert "Fill in for me" in html and "<code>admin</code>" in html
    m = await (await c.get("/api/v1/auth/methods")).json()
    assert m["setup_pending"] and m["default_admin"] == {"username": "admin", "password": "admin"}

    d = await fresh.login("admin", "admin")
    assert d["must_change"] is True
    # forced change: nothing else works, the pages send the browser to the password page
    r = await c.get("/api/v1/state")
    assert r.status == 403 and (await r.json())["error"]["code"] == "password_change_required"
    r = await c.get("/", allow_redirects=False)
    assert r.status == 302 and r.headers["Location"] == "password"
    assert (await c.get("/password")).status == 200
    me = await (await c.get("/api/v1/auth/me")).json()
    assert me["must_change"] and me["setup_pending"]

    # pairing / display API (a @public route) and tokens are off while the default password stands
    r = await c.post("/api/v1/pair/start", json={}, headers=fresh.hdr())
    assert r.status == 403 and (await r.json())["error"]["code"] == "setup_required"
    tok = fresh.add_token("admin")
    r = await fresh.client.get("/api/v1/state", headers={"Authorization": "Bearer " + tok})
    assert r.status in (401, 403)

    # weak / same / default passwords are refused; the old one must be right
    for cur, new, code in (("wrong", NEW_PW, "wrong_password"), ("admin", "short", "weak_password"),
                           ("admin", "admin", "weak_password")):
        r = await c.post("/api/v1/auth/password", json={"current_password": cur, "new_password": new},
                         headers=fresh.hdr())
        assert (await r.json())["error"]["code"] == code
    r = await c.post("/api/v1/auth/password", json={"current_password": "admin", "new_password": NEW_PW},
                     headers=fresh.hdr())
    assert r.status == 200
    fresh.csrf = (await r.json())["csrf_token"]

    # after the change everything opens up, the hint is gone, the old password is dead
    assert (await c.get("/api/v1/state")).status == 200
    m = await (await c.get("/api/v1/auth/methods")).json()
    assert not m["setup_pending"] and "default_admin" not in m
    c.session.cookie_jar.clear()
    assert "Fill in for me" not in await (await c.get("/login")).text()
    r = await c.post("/api/v1/auth/login", json={"username": "admin", "password": "admin"})
    assert r.status == 401
    await fresh.login("admin", NEW_PW)
    r = await c.post("/api/v1/pair/start", json={}, headers=fresh.hdr())
    assert (await r.json())["error"]["code"] == "plaintext_refused"  # past the gate: the handler itself answers
    assert not fresh.auth.setup_pending


async def test_gated_route_and_state_survive_restart(tmp_path):
    e = await build_env(data_dir=str(tmp_path / "d"), preset=None)
    try:
        await e.login("admin", "admin")
        r = await e.client.post("/api/v1/auth/password", json={"current_password": "admin", "new_password": NEW_PW},
                                headers=e.hdr())
        assert r.status == 200
        cookie = next(c for c in e.client.session.cookie_jar if c.key == "ttywall_session").value
    finally:
        await e.client.close()
        e.settings.close()
    # restart: new process state, same database
    e2 = await build_env(data_dir=str(tmp_path / "d"), preset=None)
    try:
        assert not e2.auth.setup_pending
        r = await e2.client.get("/api/v1/auth/me", headers={"Cookie": f"ttywall_session={cookie}"})
        assert r.status == 200 and (await r.json())["user"]["name"] == "admin"
        await e2.login("admin", NEW_PW)  # the new password works
        r = await e2.client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin"})
        assert r.status == 401
    finally:
        await e2.client.close()
        e2.settings.close()


async def test_restart_before_change_keeps_default_and_warns(tmp_path, caplog):
    e = await build_env(data_dir=str(tmp_path / "d"), preset=None)
    await e.client.close()
    e.settings.close()
    caplog.clear()
    e2 = await build_env(data_dir=str(tmp_path / "d"), preset=None)
    try:
        assert e2.auth.setup_pending
        assert "DEFAULT password" in caplog.text  # a warning at every start
    finally:
        await e2.client.close()
        e2.settings.close()


async def test_admin_password_preset(tmp_path):
    e = await build_env(preset="my-preset-password")
    try:
        assert not e.auth.setup_pending
        m = await (await e.client.get("/api/v1/auth/methods")).json()
        assert "default_admin" not in m
        r = await e.client.post("/api/v1/auth/login", json={"username": "admin", "password": "admin"})
        assert r.status == 401
        d = await e.login("admin", "my-preset-password")
        assert d["must_change"] is False
        assert (await e.client.get("/api/v1/state")).status == 200
    finally:
        await e.client.close()
        e.settings.close()


async def test_admin_password_file(tmp_path):
    from ttywall.settings import SettingsStore
    from ttywall.settings.process import ProcessSettings
    from ttywall.web.auth import AuthService

    f = tmp_path / "pw"
    f.write_text("from-a-file-password\n")
    st = SettingsStore.open(ProcessSettings(data_dir=None))
    a = AuthService(st)
    a.bootstrap(admin_password_file=str(f))
    assert not a.setup_pending
    row, _raw = await a.login("admin", "from-a-file-password", "192.0.2.1")
    assert row["must_change"] == 0
    st2 = SettingsStore.open(ProcessSettings(data_dir=None))
    with pytest.raises(ConfigError):
        AuthService(st2).bootstrap(admin_password_file=str(tmp_path / "missing"))
