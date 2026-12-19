"""Issues #70 and #64: users admin, sessions, API tokens with scopes, SSH viewer keys, ``ttywall tokens``."""

from __future__ import annotations

import io

import pytest
from aiohttp.test_utils import TestClient, TestServer

from tests.web.conftest import PRESET
from ttywall import admin_cli

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICOW2zMa0yadUop1p9Zo1KpG8KaQfBxTpk5eCy8pu7iC ops@example.com"


async def call(e, method, path, **kw):
    kw.setdefault("headers", e.hdr())
    return await getattr(e.client, method)("/api/v1/" + path, **kw)


def uid(e, name):
    return e.settings.db.one("SELECT id FROM users WHERE name=?", (name,))["id"]


async def test_user_edit_rules(env):
    await env.login()
    env.add_user("v1", "viewer", "viewer-password-1")
    v, me = uid(env, "v1"), uid(env, "admin")
    r = await call(env, "patch", f"users/{v}", json={"role": "admin"})
    assert r.status == 200 and (await r.json())["role"] == "admin"
    assert (await call(env, "patch", f"users/{v}", json={"role": "root"})).status == 422
    assert (await call(env, "patch", f"users/{v}", json={})).status == 422
    # not yourself
    assert (await call(env, "patch", f"users/{me}", json={"role": "viewer"})).status == 409
    assert (await call(env, "patch", f"users/{me}", json={"disabled": True})).status == 409
    assert (await call(env, "delete", f"users/{me}")).status == 409
    # disable ends sessions and blocks sign-in
    c = TestClient(TestServer(env.app))
    await c.start_server()
    try:
        await env.login("v1", "viewer-password-1", client=c)
        assert env.settings.db.one("SELECT 1 FROM sessions WHERE user_id=?", (v,))
        assert (await call(env, "patch", f"users/{v}", json={"disabled": True, "role": "viewer"})).status == 200
        assert not env.settings.db.one("SELECT 1 FROM sessions WHERE user_id=?", (v,))
        r = await c.post("/api/v1/auth/login", json={"username": "v1", "password": "viewer-password-1"})
        assert r.status in (401, 403)
    finally:
        await c.close()
    assert (await call(env, "patch", f"users/{v}", json={"disabled": False})).status == 200
    assert (await call(env, "delete", f"users/{v}")).status == 200
    assert (await call(env, "delete", f"users/{v}")).status == 404
    acts = [r["action"] for r in env.settings.db.query("SELECT action FROM audit")]
    assert {"user_role_changed", "user_disabled", "user_enabled", "user_deleted"} <= set(acts)


async def test_last_admin_protected(env):
    await env.login()
    env.add_user("a2", "admin", "admin2-password-1")
    a2 = uid(env, "a2")
    me = uid(env, "admin")
    # a2 may go: admin remains. Then admin is the last active one; a second admin is disabled so it does not count
    assert (await call(env, "patch", f"users/{a2}", json={"disabled": True})).status == 200
    env.add_user("a3", "admin", "admin3-password-1")
    a3 = uid(env, "a3")
    assert (await call(env, "delete", f"users/{a2}")).status == 200  # disabled admin: fine
    assert (await call(env, "patch", f"users/{a3}", json={"role": "viewer"})).status == 200
    assert (await call(env, "patch", f"users/{a3}", json={"role": "admin"})).status == 200
    assert me != a3


async def test_last_admin_via_token(env):
    """A token has no user: it cannot delete the last active admin either."""
    env.add_user("only", "viewer", "only-password-123")
    tok = env.add_token("admin")
    c = TestClient(TestServer(env.app))
    await c.start_server()
    try:
        r = await c.delete(f"/api/v1/users/{uid(env, 'admin')}", headers={"Authorization": "Bearer " + tok})
        assert r.status == 409 and (await r.json())["error"]["code"] == "last_admin"
    finally:
        await c.close()


async def test_password_reset_forces_change(env):
    await env.login()
    env.add_user("v1", "viewer", "viewer-password-1")
    v = uid(env, "v1")
    assert (await call(env, "put", f"users/{v}/password", json={"password": "short"})).status == 422
    assert (await call(env, "put", f"users/{v}/password", json={"password": "admin"})).status == 422
    c = TestClient(TestServer(env.app))
    await c.start_server()
    try:
        await env.login("v1", "viewer-password-1", client=c)
        r = await call(env, "put", f"users/{v}/password", json={"password": "a-fresh-password-9"})
        assert r.status == 200 and (await r.json())["must_change"] is True
        assert not env.settings.db.one("SELECT 1 FROM sessions WHERE user_id=?", (v,))
        d = await env.login("v1", "a-fresh-password-9", client=c)
        assert d["must_change"] is True
    finally:
        await c.close()
    assert env.settings.db.one("SELECT 1 FROM audit WHERE action='password_reset'")


async def test_sessions_revoke(env):
    await env.login()
    env.add_user("v1", "viewer", "viewer-password-1")
    c = TestClient(TestServer(env.app))
    await c.start_server()
    try:
        await env.login("v1", "viewer-password-1", client=c)
        d = await (await call(env, "get", "sessions")).json()
        other = [s for s in d["sessions"] if s["user"] == "v1"][0]
        assert other["user_id"] == uid(env, "v1") and not other["current"]
        assert (await call(env, "delete", "sessions/zzzzzzzzzzzz")).status == 404
        assert (await call(env, "delete", f"sessions/{other['id']}")).status == 200
        assert (await c.get("/api/v1/auth/me")).status == 401
        await env.login("v1", "viewer-password-1", client=c)
        r = await call(env, "delete", f"users/{uid(env, 'v1')}/sessions")
        assert (await r.json())["revoked"] == 1
        assert (await c.get("/api/v1/auth/me")).status == 401
    finally:
        await c.close()


async def test_tokens_lifecycle_and_scopes(env):
    await env.login()
    assert (await call(env, "post", "tokens", json={"name": "", "scope": "read"})).status == 422
    assert (await call(env, "post", "tokens", json={"name": "x", "scope": "root"})).status == 422
    assert (await call(env, "post", "tokens", json={"name": "x", "expires_days": -1})).status == 422
    made = {}
    for scope in ("read", "control", "admin"):
        r = await call(env, "post", "tokens", json={"name": "t-" + scope, "scope": scope, "expires_days": 30})
        assert r.status == 201 and r.headers["Cache-Control"] == "no-store"
        d = await r.json()
        assert d["token"].startswith(f"ttwa_{d['id']}_")
        made[scope] = d
    listing = await (await call(env, "get", "tokens")).json()
    assert [t["scope"] for t in listing["tokens"]] == ["read", "control", "admin"]
    assert "token" not in listing["tokens"][0] and "hash" not in str(listing)
    assert listing["tokens"][1]["scopes"] == ["read", "control"]
    # the secret is not stored
    assert not env.settings.db.query("SELECT 1 FROM api_tokens WHERE token_hash=?", (made["read"]["token"],))

    c = TestClient(TestServer(env.app))
    await c.start_server()
    try:
        def h(s):
            return {"Authorization": "Bearer " + made[s]["token"]}
        assert (await c.get("/api/v1/state", headers=h("read"))).status == 200
        # read sees what an agent needs to design pages (docs/ai-agents.md), not the export
        r = await c.get("/api/v1/widgets", headers=h("read"))
        assert r.status == 200 and any(w["widget"] == "problems" for w in (await r.json())["widgets"])
        assert (await c.get("/api/v1/config/export", headers=h("read"))).status == 403
        # read: cannot change anything
        for method, path, body in (("post", "problems/ack", {"all": True}), ("post", "mute", {"minutes": 5}),
                                   ("post", "tokens", {"name": "n"}), ("delete", "tokens/1", None)):
            r = await getattr(c, method)("/api/v1/" + path, headers=h("read"), **({"json": body} if body is not None else {}))
            assert r.status == 403, path
        assert (await c.get("/api/v1/tokens", headers=h("read"))).status == 403
        # control: ack/mute yes, admin things no
        assert (await c.post("/api/v1/mute", json={"minutes": 5}, headers=h("control"))).status == 200
        assert (await c.get("/api/v1/tokens", headers=h("control"))).status == 403
        # admin: all, and audited under token:<name>
        r = await c.post("/api/v1/tokens", json={"name": "child", "scope": "read"}, headers=h("admin"))
        assert r.status == 201
        assert env.settings.db.one("SELECT 1 FROM audit WHERE actor='token:t-admin' AND action='token_created'")
        # revoke ends use at once
        assert (await call(env, "delete", f"tokens/{made['read']['id']}")).status == 200
        assert (await c.get("/api/v1/state", headers=h("read"))).status == 401
        assert (await call(env, "delete", f"tokens/{made['read']['id']}")).status == 404
        # csrf: a session without the header cannot create one
        assert (await env.client.post("/api/v1/tokens", json={"name": "z"})).status == 403
        # expiry
        env.clock.advance(31 * 86400)
        assert (await c.get("/api/v1/state", headers=h("control"))).status == 401
    finally:
        await c.close()
    row = env.settings.db.one("SELECT last_used FROM api_tokens WHERE name='t-admin'")
    assert row["last_used"] is not None


async def test_token_follows_its_owner(env):
    """A token never outlives its owner's rights: a demoted owner caps it at read+control, a disabled one ends it."""
    await env.login()
    env.add_user("a2", "admin", "admin2-password-1")
    a2 = uid(env, "a2")
    c = TestClient(TestServer(env.app))
    await c.start_server()
    try:
        d = await env.login("a2", "admin2-password-1", client=c)
        r = await c.post("/api/v1/tokens", json={"name": "a2-job", "scope": "admin"},
                         headers={"X-CSRF-Token": d["csrf_token"]})
        assert r.status == 201
        h = {"Authorization": "Bearer " + (await r.json())["token"]}
        c.session.cookie_jar.clear()
        assert (await c.get("/api/v1/tokens", headers=h)).status == 200
        assert (await call(env, "patch", f"users/{a2}", json={"role": "viewer"})).status == 200
        assert (await c.get("/api/v1/tokens", headers=h)).status == 403
        assert (await c.post("/api/v1/mute", json={"minutes": 5}, headers=h)).status == 200
        assert (await call(env, "patch", f"users/{a2}", json={"disabled": True})).status == 200
        assert (await c.get("/api/v1/state", headers=h)).status == 401
        assert (await call(env, "patch", f"users/{a2}", json={"disabled": False, "role": "admin"})).status == 200
        assert (await c.get("/api/v1/tokens", headers=h)).status == 200
    finally:
        await c.close()


async def test_tokens_need_admin_session(env):
    env.add_user("v1", "viewer", "viewer-password-1")
    c = TestClient(TestServer(env.app))
    await c.start_server()
    try:
        d = await env.login("v1", "viewer-password-1", client=c)
        h = {"X-CSRF-Token": d["csrf_token"]}
        for method, path in (("get", "tokens"), ("post", "tokens"), ("get", "viewer-keys"), ("post", "viewer-keys")):
            assert (await getattr(c, method)("/api/v1/" + path, headers=h)).status == 403
        assert (await c.patch("/api/v1/users/1", json={"role": "viewer"}, headers=h)).status == 403
    finally:
        await c.close()


async def test_viewer_keys(env):
    await env.login()
    assert (await call(env, "post", "viewer-keys", json={"name": "bad name", "public_key": KEY})).status == 422
    assert (await call(env, "post", "viewer-keys", json={"name": "k1", "public_key": "ssh-ed25519 nonsense"})).status == 422
    r = await call(env, "post", "viewer-keys", json={"name": "k1", "public_key": KEY})
    assert r.status == 201 and (await r.json())["fingerprint"].startswith("SHA256:")
    assert (await call(env, "post", "viewer-keys", json={"name": "k1", "public_key": KEY})).status == 409
    d = await (await call(env, "get", "viewer-keys")).json()
    assert d["viewer_keys"][0]["type"] == "ssh-ed25519" and "public_key" not in d["viewer_keys"][0]
    kid = d["viewer_keys"][0]["id"]
    assert d["viewer_keys"][0]["keyboard"] == "off"  # view only unless set
    assert (await call(env, "patch", f"viewer-keys/{kid}", json={"keyboard": "root"})).status == 422
    assert (await call(env, "patch", f"viewer-keys/{kid}", json={"keyboard": "operate"})).status == 200
    assert (await call(env, "patch", "viewer-keys/99", json={"keyboard": "off"})).status == 404
    d = await (await call(env, "get", "viewer-keys")).json()
    assert d["viewer_keys"][0]["keyboard"] == "operate"
    assert (await call(env, "post", "viewer-keys", json={"name": "k2", "public_key": KEY, "keyboard": "x"})).status == 422
    assert (await call(env, "delete", f"viewer-keys/{d['viewer_keys'][0]['id']}")).status == 200
    assert (await call(env, "delete", "viewer-keys/99")).status == 404
    acts = [r["action"] for r in env.settings.db.query("SELECT action FROM audit")]
    assert "viewer_key_added" in acts and "viewer_key_removed" in acts


async def test_users_page_renders(env):
    await env.login()
    r = await env.client.get("/users")
    assert r.status == 200 and "tokens-table" in await r.text()


def run_cli(args, monkeypatch):
    import sys

    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    return admin_cli.main(args)


def test_cli_tokens(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TTYWALL_SECRET_KEY", "d" * 64)
    dd = ["--data-dir", str(tmp_path)]
    assert run_cli(["tokens", "create", "backup-job", "--scope", "admin", "--expires-days", "30", *dd], monkeypatch) == 0
    tok = capsys.readouterr().out.strip()
    assert tok.startswith("ttwa_1_")
    assert run_cli(["tokens", "create", "x", "--expires-days", "0", *dd], monkeypatch) == 2
    capsys.readouterr()
    assert run_cli(["tokens", "list", *dd], monkeypatch) == 0
    out = capsys.readouterr().out
    assert "backup-job" in out and "admin" in out and tok not in out and "ttwa_1_\t" in out

    from ttywall.settings import SettingsStore
    from ttywall.settings.process import ProcessSettings
    from ttywall.web.auth import AuthService

    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    p = AuthService(st).token_principal(tok)
    assert p is not None and p.is_admin
    st.close()
    assert run_cli(["tokens", "revoke", "nope", *dd], monkeypatch) == 1
    assert run_cli(["tokens", "revoke", "backup-job", *dd], monkeypatch) == 0
    st = SettingsStore.open(ProcessSettings(data_dir=str(tmp_path)))
    assert AuthService(st).token_principal(tok) is None
    assert st.db.one("SELECT 1 FROM audit WHERE actor='cli' AND action='token_revoked'")
    st.close()


async def test_session_timeouts_are_settings(env):
    """#70: general.session_idle_days / session_absolute_days replace the fixed 7 d / 30 d."""
    from ttywall.config import build_config

    cfg = build_config({"general": {"session_idle_days": 0.5, "session_absolute_days": 2}})
    assert (cfg.session_idle_timeout, cfg.session_absolute_timeout) == (43200.0, 172800.0)
    dflt = build_config({})
    assert (dflt.session_idle_timeout, dflt.session_absolute_timeout) == (7 * 86400.0, 30 * 86400.0)
    await env.login()
    r = await call(env, "put", "settings/general", json={"settings": {"session_idle_days": 0}})
    assert r.status == 422
    r = await call(env, "put", "settings/general", json={"settings": {"session_idle_days": 1, "session_absolute_days": 3}})
    assert r.status == 200
    env.auth.timeouts_getter = lambda: (cfg.session_idle_timeout, cfg.session_absolute_timeout)
    assert (await call(env, "get", "auth/me")).status == 200
    env.clock.advance(43200 + 60)  # idle longer than half a day
    assert (await call(env, "get", "auth/me")).status == 401
    await env.login()
    for _ in range(4):  # in use every 12 h, still ends after 2 days
        env.clock.advance(40000)
        assert (await call(env, "get", "auth/me")).status == 200
    env.clock.advance(40000)
    assert (await call(env, "get", "auth/me")).status == 401


async def test_viewer_key_delete_ends_attached_session_and_drops_series(env):
    from tests.transport.conftest import fake_diff, fake_render
    from ttywall.config import build_config
    from ttywall.core.state import Store
    from ttywall.render.term import XTERM
    from ttywall.transport.viewers import Viewer, ViewerRegistry
    from ttywall.web.context import CTX
    await env.login()
    r = await call(env, "post", "viewer-keys", json={"name": "k1", "public_key": KEY})
    kid = (await r.json())["id"]
    reg = ViewerRegistry(Store(), build_config({}), render=fake_render, differ=fake_diff, attach=lambda p: b"A")
    closed = []
    v = Viewer("viewer:k1", 40, 10, XTERM, "", lambda b: None)
    v.close = lambda: closed.append(1)
    reg.add(v)
    reg._m_conn.set(1, display="viewer:k1")
    assert 'display="viewer:k1"' in reg.metrics.exposition()
    env.app[CTX].registry = reg
    assert (await call(env, "delete", f"viewer-keys/{kid}")).status == 200
    assert closed == [1]
    assert 'display="viewer:k1"' not in reg.metrics.exposition()
