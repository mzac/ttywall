"""M7 acceptance: CSRF / cross-site, throttling, roles, scrypt, sessions, headers, tokens, prefix."""

from __future__ import annotations

import hashlib

from tests.web.conftest import NEW_PW, PRESET, build_env
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot
from ttywall.web import passwords


def _crit(env, title="disk on fire"):
    env.store.publish("a", Snapshot(items=[Item("x", title, Severity.CRIT, "boom")]))


async def test_csrf_and_origin(env):
    c = env.client
    _crit(env)
    body = {"all": True}
    # no CSRF token
    r = await c.post("/api/v1/problems/ack", json=body)
    assert r.status == 403 and (await r.json())["error"]["code"] == "csrf"
    r = await c.post("/api/v1/problems/ack", json=body, headers={"X-CSRF-Token": "x" * 64})
    assert r.status == 403
    # foreign Origin, even with a valid token
    r = await c.post("/api/v1/problems/ack", json=body, headers=env.hdr(Origin="https://evil.example.com"))
    assert r.status == 403 and (await r.json())["error"]["code"] == "cross_site"
    r = await c.post("/api/v1/problems/ack", json=body, headers=env.hdr(Origin="null"))
    assert r.status == 403
    # Sec-Fetch-Site decides when the browser sends it
    for v in ("cross-site", "same-site"):
        r = await c.post("/api/v1/problems/ack", json=body, headers=env.hdr(**{"Sec-Fetch-Site": v}))
        assert r.status == 403
    assert env.store.counts()["unacked"] == 1  # nothing happened
    # same origin, valid token
    r = await c.post("/api/v1/problems/ack", json=body, headers=env.hdr(Origin=env.origin, **{"Sec-Fetch-Site": "same-origin"}))
    assert r.status == 200
    assert env.store.counts()["unacked"] == 0
    # the login form is protected the same way (login CSRF)
    r = await c.post("/api/v1/auth/login", json={"username": "admin", "password": PRESET},
                     headers={"Origin": "https://evil.example.com"})
    assert r.status == 403
    # CSRF token of another session is no good
    other = await build_env()
    try:
        await other.login()
        r = await c.post("/api/v1/mute", json={}, headers={"X-CSRF-Token": other.csrf})
        assert r.status == 403
    finally:
        await other.client.close()


async def test_json_only_and_size_limit(env):
    c = env.client
    r = await c.post("/api/v1/mute", data="minutes=5", headers=env.hdr())
    assert r.status == 415
    r = await c.post("/api/v1/mute", data="{not json", headers=env.hdr(**{"Content-Type": "application/json"}))
    assert r.status == 400
    r = await c.post("/api/v1/problems/ack", data="[1]", headers=env.hdr(**{"Content-Type": "application/json"}))
    assert r.status == 400
    big = '{"all": false, "pad": "' + "x" * (1024 * 1024 + 10) + '"}'
    r = await c.post("/api/v1/problems/ack", data=big, headers=env.hdr(**{"Content-Type": "application/json"}))
    assert r.status == 413 and (await r.json())["error"]["code"] == "too_large"


async def test_throttling_slows_the_eleventh_attempt(env):
    c = env.client
    c.session.cookie_jar.clear()
    codes = []
    for i in range(10):
        if i:
            env.clock.advance(31)  # let the delay pass: the 10 attempts are all really tried
        r = await c.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong-password"})
        codes.append(r.status)
    assert codes == [401] * 10
    # the eleventh, straight away: refused with a delay, even with the right password
    r = await c.post("/api/v1/auth/login", json={"username": "admin", "password": PRESET})
    assert r.status == 429 and (await r.json())["error"]["code"] == "throttled"
    assert 1 <= int(r.headers["Retry-After"]) <= 30
    env.clock.advance(31)
    assert (await c.post("/api/v1/auth/login", json={"username": "admin", "password": PRESET})).status == 200


async def test_throttle_grows_without_waiting_and_is_per_address(env):
    c = env.client
    c.session.cookie_jar.clear()
    seen = []
    for _ in range(6):
        r = await c.post("/api/v1/auth/login", json={"username": "nobody", "password": "x"})
        seen.append(r.status)
    assert seen[:4] == [401] * 4 and seen[4:] == [429, 429]  # from the fifth try on the delay applies at once
    # a different user name from the same address is not blocked by that (address limit is higher)
    r = await c.post("/api/v1/auth/login", json={"username": "admin", "password": PRESET})
    assert r.status == 200
    assert env.auth.throttle.retry_after("nobody", "203.0.113.9") > 0  # still delayed for that name


async def test_forged_forwarded_for_is_ignored_from_untrusted_peer(env):
    r = await env.client.post("/api/v1/auth/login", json={"username": "admin", "password": "bad"},
                              headers={"X-Forwarded-For": "203.0.113.9"})
    assert r.status == 401
    rows = env.settings.db.query("SELECT address FROM audit WHERE action='login_failed'")
    assert rows[-1]["address"] == "127.0.0.1"


async def test_forwarded_for_honoured_from_trusted_proxy():
    e = await build_env(trusted=("127.0.0.0/8",))
    try:
        r = await e.client.post("/api/v1/auth/login", json={"username": "admin", "password": "bad"},
                                headers={"X-Forwarded-For": "203.0.113.9"})
        assert r.status == 401
        assert e.settings.db.query("SELECT address FROM audit WHERE action='login_failed'")[-1]["address"] == "203.0.113.9"
    finally:
        await e.client.close()


async def test_viewer_cannot_read_or_change_settings(env):
    env.add_user("vera", "viewer", "viewer password 1")
    import aiohttp

    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as s:
        base = str(env.client.make_url("/")).rstrip("/")
        r = await s.post(base + "/api/v1/auth/login", json={"username": "vera", "password": "viewer password 1"})
        assert r.status == 200
        csrf = (await r.json())["csrf_token"]
        for path in ("/api/v1/settings/general", "/api/v1/settings/mqtt", "/api/v1/plugins", "/api/v1/plugin-types",
                     "/api/v1/pages", "/api/v1/users", "/api/v1/sessions", "/api/v1/config/history", "/api/v1/audit",
                     "/api/v1/system/info", "/api/v1/displays", "/api/v1/plugins/x"):
            r = await s.get(base + path)
            assert r.status == 403, path
            assert (await r.json())["error"]["code"] == "forbidden"
        for page in ("/sources", "/displays", "/pages", "/alerts", "/settings", "/users", "/history", "/about"):
            r = await s.get(base + page, allow_redirects=False)
            assert r.status == 403, page
        # what a viewer may do: status, problems, acknowledge, mute
        assert (await s.get(base + "/api/v1/state")).status == 200
        assert (await s.get(base + "/problems")).status == 200
        assert (await s.get(base + "/")).status == 200
        _crit(env)
        r = await s.post(base + "/api/v1/problems/ack", json={"all": True}, headers={"X-CSRF-Token": csrf})
        assert r.status == 200
        assert (await s.post(base + "/api/v1/mute", json={"minutes": 5}, headers={"X-CSRF-Token": csrf})).status == 200
        assert (await s.delete(base + "/api/v1/mute", headers={"X-CSRF-Token": csrf})).status == 200
        # the nav of a viewer lists only what they may open
        html = await (await s.get(base + "/")).text()
        assert 'href="sources"' not in html and 'href="problems"' in html


async def test_passwords_are_scrypt_hashes(env):
    row = env.settings.db.one("SELECT password_hash FROM users WHERE name='admin'")
    h = row["password_hash"]
    assert h.startswith("scrypt$32768$8$1$") and PRESET not in h
    assert passwords.verify_password(PRESET, h) and not passwords.verify_password("nope", h)
    assert not passwords.verify_password("x", None) and not passwords.verify_password("x", "garbage")
    # a hash made with older (cheaper) parameters still verifies, is re-hashed by a successful login
    old = passwords.hash_password("viewer password 1", n=2 ** 14)
    assert passwords.verify_password("viewer password 1", old) and passwords.needs_rehash(old)
    env.settings.db.execute("INSERT INTO users (name, password_hash, role, created) VALUES ('old','%s','viewer',1)" % old)
    env.client.session.cookie_jar.clear()
    await env.login("old", "viewer password 1")
    new = env.settings.db.one("SELECT password_hash FROM users WHERE name='old'")["password_hash"]
    assert new != old and not passwords.needs_rehash(new) and passwords.verify_password("viewer password 1", new)
    assert not passwords.needs_rehash(h)


async def test_password_hash_never_in_api_or_files(tmp_path):
    e = await build_env(data_dir=str(tmp_path / "d"))
    try:
        await e.login()
        for p in ("/api/v1/users", "/api/v1/sessions", "/api/v1/audit", "/api/v1/auth/me", "/users", "/history"):
            t = await (await e.client.get(p)).text()
            assert "scrypt$" not in t and PRESET not in t, p
    finally:
        await e.client.close()
        e.settings.close()
    for f in (tmp_path / "d").iterdir():
        if f.name != "secret.key":
            assert PRESET.encode() not in f.read_bytes()


async def test_sessions_logout_password_change_expiry(env):
    c = env.client
    first = next(x for x in c.session.cookie_jar if x.key == "ttywall_session").value
    r = await c.post("/api/v1/auth/logout", json={}, headers=env.hdr())
    assert r.status == 200
    assert (await c.get("/api/v1/state", headers={"Cookie": f"ttywall_session={first}"})).status == 401
    # the session row stores a hash, not the id
    assert not env.settings.db.query("SELECT 1 FROM sessions WHERE id_hash=?", (first,))
    await env.login()
    first = next(x for x in c.session.cookie_jar if x.key == "ttywall_session").value
    assert env.settings.db.one("SELECT 1 FROM sessions WHERE id_hash=?", (hashlib.sha256(first.encode()).hexdigest(),))
    # changing the password ends every session of the user, and issues a fresh one
    r = await c.post("/api/v1/auth/password", json={"current_password": PRESET, "new_password": NEW_PW}, headers=env.hdr())
    assert r.status == 200
    after = next(x for x in c.session.cookie_jar if x.key == "ttywall_session").value
    assert after != first
    assert env.settings.db.one("SELECT COUNT(*) n FROM sessions")["n"] == 1
    c.session.cookie_jar.clear()
    assert (await c.get("/api/v1/state", headers={"Cookie": f"ttywall_session={first}"})).status == 401
    assert (await c.get("/api/v1/state", headers={"Cookie": f"ttywall_session={after}"})).status == 200
    c.session.cookie_jar.update_cookies({"ttywall_session": after})
    # idle time-out (7 days) and absolute time-out (30 days)
    assert (await c.get("/api/v1/state")).status == 200
    env.clock.advance(6 * 86400)
    assert (await c.get("/api/v1/state")).status == 200  # use extends the idle window
    env.clock.advance(6 * 86400)
    assert (await c.get("/api/v1/state")).status == 200
    for _ in range(4):
        env.clock.advance(6 * 86400)
        r = await c.get("/api/v1/state")
    assert r.status == 401  # > 30 days since sign-in, however active
    await env.login("admin", NEW_PW)
    env.clock.advance(8 * 86400)
    assert (await c.get("/api/v1/state")).status == 401  # idle


async def test_disabled_user_session_ends(env):
    env.add_user("dora", "viewer", "viewer password 1")
    env.client.session.cookie_jar.clear()
    await env.login("dora", "viewer password 1")
    assert (await env.client.get("/api/v1/state")).status == 200
    env.settings.db.execute("UPDATE users SET disabled=1 WHERE name='dora'")
    assert (await env.client.get("/api/v1/state")).status == 401
    r = await env.client.post("/api/v1/auth/login", json={"username": "dora", "password": "viewer password 1"})
    assert r.status == 401


async def test_cookie_attributes_and_headers(env):
    r = await env.client.post("/api/v1/auth/login", json={"username": "admin", "password": PRESET})
    sc = r.headers["Set-Cookie"]
    assert "HttpOnly" in sc and "SameSite=Lax" in sc and "Path=/" in sc and "Secure" not in sc
    r = await env.client.get("/api/v1/state")
    h = r.headers
    assert h["Cache-Control"] == "no-store" and h["X-Content-Type-Options"] == "nosniff"
    assert h["Referrer-Policy"] == "same-origin" and h["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in h["Content-Security-Policy"] and "unsafe-inline" not in h["Content-Security-Policy"]
    r = await env.client.get("/")
    assert "script-src 'self'" in r.headers["Content-Security-Policy"]
    html = await r.text()
    assert "<script>" not in html and "onclick" not in html  # no inline script
    # Secure when the request came in over HTTPS (behind a trusted proxy)
    e = await build_env(trusted=("127.0.0.1",))
    try:
        r = await e.client.post("/api/v1/auth/login", json={"username": "admin", "password": PRESET},
                                headers={"X-Forwarded-Proto": "https", "X-Forwarded-Prefix": "/ttywall"})
        sc = r.headers["Set-Cookie"]
        assert "Secure" in sc and "Path=/ttywall" in sc
    finally:
        await e.client.close()
    # the same headers from an untrusted peer are ignored
    r = await env.client.post("/api/v1/auth/login", json={"username": "admin", "password": PRESET},
                              headers={"X-Forwarded-Proto": "https", "X-Forwarded-Prefix": "/evil"})
    sc = r.headers["Set-Cookie"]
    assert "Secure" not in sc and "Path=/;" in sc + ";"


async def test_api_tokens_scope(env):
    env.client.session.cookie_jar.clear()
    read, ctl, adm = env.add_token("read", "r"), env.add_token("control", "c"), env.add_token("admin", "a")
    _crit(env)

    def bearer(t):
        return {"Authorization": "Bearer " + t}

    c = env.client
    assert (await c.get("/api/v1/state", headers=bearer(read))).status == 200
    assert (await c.get("/api/v1/users", headers=bearer(read))).status == 403
    assert (await c.post("/api/v1/problems/ack", json={"all": True}, headers=bearer(read))).status == 403  # read cannot change
    assert (await c.post("/api/v1/mute", json={}, headers=bearer(read))).status == 403
    assert (await c.get("/api/v1/users", headers=bearer(ctl))).status == 403
    assert (await c.post("/api/v1/problems/ack", json={"all": True}, headers=bearer(ctl))).status == 200  # no CSRF for tokens
    assert (await c.get("/api/v1/users", headers=bearer(adm))).status == 200
    assert (await c.get("/api/v1/state", headers=bearer("ttwa_1_nope"))).status == 401
    env.settings.db.execute("UPDATE api_tokens SET expires=1 WHERE name='r'")
    assert (await c.get("/api/v1/state", headers=bearer(read))).status == 401
    assert (await c.get("/api/state", headers=bearer(adm))).status == 200  # the old URL, with a token


async def test_audit_log(env):
    await env.client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong"})
    _crit(env)
    await env.client.post("/api/v1/problems/ack", json={"all": True}, headers=env.hdr())
    await env.client.post("/api/v1/mute", json={"minutes": 3}, headers=env.hdr())
    await env.client.post("/api/v1/problems/ack", json={"all": True}, headers=env.hdr(Origin="https://evil.example.com"))
    await env.client.post("/api/v1/auth/logout", json={}, headers=env.hdr())
    actions = [r["action"] for r in env.settings.db.query("SELECT action FROM audit ORDER BY id")]
    for a in ("login", "login_failed", "ack_all", "mute", "blocked_cross_site", "logout"):
        assert a in actions, (a, actions)


async def test_concurrent_wrong_passwords_are_throttled_too(env):
    """Guesses sent in parallel must not all be tried before the first failure is counted."""
    import asyncio

    c = env.client
    c.session.cookie_jar.clear()
    rs = await asyncio.gather(*[c.post("/api/v1/auth/login", json={"username": "admin", "password": f"wrong-{i}"})
                                for i in range(30)])
    codes = [r.status for r in rs]
    assert codes.count(401) <= 5 and codes.count(429) >= 25, codes
    env.clock.advance(31)
    await env.login()  # a correct password after the delay still works and clears the count


async def test_unmarked_page_route_is_denied_by_default():
    """A page handler nobody marked is admin-only (default deny), not open; probes and static stay open."""
    from aiohttp import web

    async def forgot(request):
        return web.Response(text="internal")

    e = await build_env(extra_routes=lambda app: app.router.add_get("/forgotten", forgot))
    try:
        r = await e.client.get("/forgotten", allow_redirects=False)
        assert r.status == 302 and r.headers["Location"] == "login"
        assert (await e.client.get("/no-such-page")).status == 404
        assert (await e.client.get("/static/app.css")).status == 200
        e.add_user("vera", "viewer", "viewer-password-1")
        await e.login("vera", "viewer-password-1")
        assert (await e.client.get("/forgotten")).status == 403
        await e.login()
        assert await (await e.client.get("/forgotten")).text() == "internal"
    finally:
        await e.client.close()
        e.settings.close()


async def test_event_stream_ends_on_logout_and_on_shutdown():
    import asyncio
    import time

    import aiohttp
    from aiohttp import web

    from ttywall.web import api_status

    e = await build_env()
    runner = web.AppRunner(e.app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    old = api_status.SSE_KEEPALIVE
    api_status.SSE_KEEPALIVE = 0.2
    s = aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True))
    try:
        csrf = (await (await s.post(base + "/api/v1/auth/login",
                                    json={"username": "admin", "password": PRESET})).json())["csrf_token"]
        # logout from another request ends the stream
        r = await s.get(base + "/api/v1/events")
        assert (await asyncio.wait_for(r.content.readuntil(b"\n\n"), 5)).startswith(b"event: state")
        assert (await s.post(base + "/api/v1/auth/logout", json={}, headers={"X-CSRF-Token": csrf})).status == 200
        rest = await asyncio.wait_for(r.content.read(), 5)  # EOF: the server closed it
        assert b"event: state" not in rest
        r.release()
        # an open stream does not hold up a server stop (aiohttp would wait shutdown_timeout for it)
        await s.post(base + "/api/v1/auth/login", json={"username": "admin", "password": PRESET})
        r = await s.get(base + "/api/v1/events")
        await asyncio.wait_for(r.content.readuntil(b"\n\n"), 5)
        t = time.monotonic()
        await runner.cleanup()
        assert time.monotonic() - t < 3
    finally:
        api_status.SSE_KEEPALIVE = old
        await s.close()
        await runner.cleanup()
        await e.client.close()
        e.settings.close()


async def test_problem_key_with_control_character_can_be_acked_from_the_page(env):
    import re

    env.store.publish("a", Snapshot(items=[Item("od\x1bd", "odd", Severity.CRIT)]))
    html = await (await env.client.get("/problems")).text()
    key = re.search(r'data-key="([^"]*)"', html).group(1)
    assert key == "a|od\x1bd"  # sent back unchanged (HTML-escaped, not made "visible")
    r = await env.client.post("/api/v1/problems/ack", json={"keys": [key]}, headers=env.hdr())
    assert (await r.json())["acked"] == 1
