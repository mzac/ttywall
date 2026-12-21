"""M13 / 14.4: sign-in from a trusted reverse proxy's headers."""

from __future__ import annotations

from tests.web.conftest import build_env

CONF = {"enabled": True, "user_header": "X-Auth-User", "groups_header": "X-Auth-Groups",
        "admin_groups": ["ttywall-admins"], "viewer_groups": ["ttywall-viewers"]}


def hdr(user="carol", groups="ttywall-viewers", **kw):
    h = {"X-Auth-User": user, "X-Auth-Groups": groups}
    h.update(kw)
    return h


async def make(conf=CONF, trusted=("127.0.0.1",)):
    e = await build_env(trusted=trusted)
    e.auth.proxy_signin_getter = lambda: conf
    return e


async def close(e):
    await e.client.close()
    e.settings.close()


async def test_signs_in_with_mapped_role_and_csrf():
    e = await make()
    try:
        d = await (await e.client.get("/api/v1/auth/me", headers=hdr(groups="x, TTYWALL-Admins"))).json()
        assert d["user"]["name"] == "carol" and d["user"]["role"] == "admin" and d["csrf_token"]
        # role follows the groups at every request; the last admin is not demoted, others are
        e.add_user("boss", "admin", "pw-long-enough-1")
        d = await (await e.client.get("/api/v1/auth/me", headers=hdr())).json()
        assert d["user"]["role"] == "viewer"
        assert e.settings.db.one("SELECT count(*) c FROM identities WHERE provider='proxy'")["c"] == 1
        # unsafe request needs the CSRF token; the user has no password to re-enter
        r = await e.client.post("/api/v1/auth/logout", headers=hdr())
        assert r.status == 403
        r = await e.client.post("/api/v1/auth/login", json={"username": "carol", "password": "anything-at-all"})
        assert r.status == 401
        assert e.settings.db.one("SELECT 1 FROM audit WHERE action='user_created' AND target LIKE '%proxy%'")
    finally:
        await close(e)


async def test_untrusted_peer_header_is_ignored():
    e = await make(trusted=("192.0.2.0/24",))  # the test client is 127.0.0.1
    try:
        assert (await e.client.get("/api/v1/auth/me", headers=hdr(groups="ttywall-admins"))).status == 401
        assert e.settings.db.one("SELECT count(*) c FROM users WHERE name='carol'")["c"] == 0
    finally:
        await close(e)


async def test_no_trusted_proxies_means_never():
    e = await make(trusted=())
    try:
        assert (await e.client.get("/api/v1/auth/me", headers=hdr(groups="ttywall-admins"))).status == 401
    finally:
        await close(e)


async def test_off_by_default_and_when_disabled():
    e = await build_env(trusted=("127.0.0.1",))
    try:
        assert (await e.client.get("/api/v1/auth/me", headers=hdr(groups="ttywall-admins"))).status == 401
        e.auth.proxy_signin_getter = lambda: {**CONF, "enabled": False}
        assert (await e.client.get("/api/v1/auth/me", headers=hdr(groups="ttywall-admins"))).status == 401
    finally:
        await close(e)


async def test_missing_empty_repeated_headers_and_unknown_groups():
    e = await make()
    try:
        assert (await e.client.get("/api/v1/auth/me")).status == 401
        assert (await e.client.get("/api/v1/auth/me", headers={"X-Auth-Groups": "ttywall-admins"})).status == 401
        assert (await e.client.get("/api/v1/auth/me", headers=hdr(user=" "))).status == 401
        assert (await e.client.get("/api/v1/auth/me", headers=[("X-Auth-User", "a"), ("X-Auth-User", "b"),
                                                                ("X-Auth-Groups", "ttywall-admins")])).status == 401
        assert (await e.client.get("/api/v1/auth/me", headers=hdr(groups="staff,other"))).status == 401
        assert (await e.client.get("/api/v1/auth/me", headers={"X-Auth-User": "carol"})).status == 401
        assert (await e.client.get("/api/v1/auth/me", headers=hdr(groups="ttywall-admins-evil"))).status == 401
        assert e.settings.db.one("SELECT count(*) c FROM users WHERE name='carol'")["c"] == 0
        assert e.settings.db.one("SELECT 1 FROM audit WHERE action='proxy_login_refused'")
    finally:
        await close(e)


async def test_local_user_of_the_same_name_is_not_taken_over_and_local_login_still_works():
    e = await make()
    try:
        e.add_user("carol", "admin", "pw-long-enough-1")
        d = await (await e.client.get("/api/v1/auth/me", headers=hdr())).json()
        assert d["user"]["name"] == "carol@proxy" and d["user"]["role"] == "viewer"
        await e.login()  # break-glass admin without any header
    finally:
        await close(e)


async def test_disabled_user_refused_and_custom_separator():
    e = await make({**CONF, "groups_separator": ";"})
    try:
        assert (await e.client.get("/api/v1/auth/me", headers=hdr(groups="a;ttywall-viewers"))).status == 200
        e.settings.db.execute("UPDATE users SET disabled=1 WHERE name='carol'")
        assert (await e.client.get("/api/v1/auth/me", headers=hdr(groups="ttywall-viewers"))).status == 401
    finally:
        await close(e)


async def test_settings_schema_accepts_and_rejects():
    from ttywall.config import ConfigError, build_config
    ok = build_config({"general": {"proxy_signin": CONF}})
    assert ok.raw["general"]["proxy_signin"]["user_header"] == "X-Auth-User"
    try:
        build_config({"general": {"proxy_signin": {"user_header": "bad header\r\n"}}})
    except ConfigError:
        return
    raise AssertionError("header name not validated")


def test_enabled_needs_a_user_header():
    import pytest

    from ttywall.config import ConfigError, build_config
    with pytest.raises(ConfigError):
        build_config({"general": {"proxy_signin": {"enabled": True, "admin_groups": ["a"]}}})
    build_config({"general": {"proxy_signin": {"enabled": False}}})


async def test_page_header_has_no_sign_out_or_password_for_a_proxy_user():
    e = await make()
    try:
        r = await e.client.get("/", headers=hdr(groups="ttywall-admins"))
        body = await r.text()
        assert r.status == 200 and "signed in by the proxy" in body
        assert 'id="logout"' not in body and 'href="password"' not in body
    finally:
        await close(e)


async def test_refusal_audit_memory_is_bounded():
    e = await make()
    try:
        t = [0.0]
        e.auth.clock = lambda: t[0]
        e.auth._proxy_denied = {f"u{i}": 0.0 for i in range(1000)}
        t[0] = 1000.0
        assert (await e.client.get("/api/v1/auth/me", headers=hdr(user="newcomer", groups="none"))).status == 401
        assert "newcomer" in e.auth._proxy_denied and len(e.auth._proxy_denied) == 1
    finally:
        await close(e)


def test_settings_are_shown_not_hidden_as_a_secret():
    from ttywall.web.context import redact
    assert redact({"proxy_signin": CONF}) == {"proxy_signin": CONF}
