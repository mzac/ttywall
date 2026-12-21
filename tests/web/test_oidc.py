"""M13 / 14.4: OpenID Connect sign-in against a fake provider (discovery, JWKS, token endpoint)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from urllib.parse import urljoin, parse_qs, urlsplit

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature

from tests.web.conftest import build_env

CLIENT_ID = "ttywall-test"
CLIENT_SECRET = "s3cret-value-for-tests"


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def jb(d: dict) -> str:
    return b64(json.dumps(d).encode())


def rsa_jwk(key, kid):
    n = key.public_key().public_numbers()
    return {"kty": "RSA", "kid": kid, "use": "sig", "alg": "RS256",
            "n": b64(n.n.to_bytes((n.n.bit_length() + 7) // 8, "big")), "e": b64(n.e.to_bytes(3, "big"))}


def sign_rs256(key, signing_input: bytes) -> bytes:
    return key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())


class Provider:
    def __init__(self, clock=None):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.ec = ec.generate_private_key(ec.SECP256R1())
        self.kid = "k1"
        self.jwks_extra: list = []
        self.codes: dict = {}
        self.issuer = ""
        self.seen_secret: list = []
        self.hits = {"jwks": 0, "token": 0, "discovery": 0}
        self.down = False
        self.override_token: str | None = None

    def app(self):
        app = web.Application()
        app.router.add_get("/.well-known/openid-configuration", self.discovery)
        app.router.add_get("/jwks", self.jwks)
        app.router.add_post("/token", self.token)
        return app

    async def discovery(self, request):
        self.hits["discovery"] += 1
        if self.down:
            return web.json_response({}, status=503)
        return web.json_response({"issuer": self.issuer, "authorization_endpoint": self.issuer + "/authorize",
                                  "token_endpoint": self.issuer + "/token", "jwks_uri": self.issuer + "/jwks"})

    async def jwks(self, request):
        self.hits["jwks"] += 1
        ecn = self.ec.public_key().public_numbers()
        eckey = {"kty": "EC", "crv": "P-256", "kid": "ec1", "use": "sig", "x": b64(ecn.x.to_bytes(32, "big")),
                 "y": b64(ecn.y.to_bytes(32, "big"))}
        return web.json_response({"keys": [rsa_jwk(self.key, self.kid), eckey, *self.jwks_extra]})

    async def token(self, request):
        self.hits["token"] += 1
        f = await request.post()
        self.seen_secret.append(f.get("client_secret"))
        ent = self.codes.pop(f.get("code"), None)
        if ent is None:
            return web.json_response({"error": "invalid_grant"}, status=400)
        chal = b64(hashlib.sha256(f["code_verifier"].encode()).digest())
        if chal != ent["challenge"] or f["redirect_uri"] != ent["redirect"]:
            return web.json_response({"error": "invalid_grant"}, status=400)
        return web.json_response({"access_token": "x", "token_type": "Bearer",
                                  "id_token": self.override_token or ent["token"]})

    def claims(self, nonce, **kw):
        c = {"iss": self.issuer, "aud": CLIENT_ID, "sub": "user-1", "exp": 1_700_000_000 + 600, "iat": 1_700_000_000,
             "nonce": nonce, "preferred_username": "dana", "groups": ["ttywall-admins"]}
        c.update(kw)
        return {k: v for k, v in c.items() if v is not None}

    def token_for(self, claims, *, alg="RS256", kid=None, key=None):
        header = {"alg": alg, "typ": "JWT", "kid": kid or self.kid}
        if kid == "":  # no kid in the header
            del header["kid"]
        if alg == "none":
            return f"{jb(header)}.{jb(claims)}."
        si = f"{jb(header)}.{jb(claims)}".encode()
        if alg == "RS256":
            sig = sign_rs256(key or self.key, si)
        elif alg == "ES256":
            r, s = decode_dss_signature((key or self.ec).sign(si, ec.ECDSA(hashes.SHA256())))
            sig = r.to_bytes(32, "big") + s.to_bytes(32, "big")
        elif alg == "HS256":  # algorithm confusion: the public key used as the HMAC secret
            pem = self.key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
            sig = hmac.new(pem, si, hashlib.sha256).digest()
        else:
            raise AssertionError(alg)
        return f"{si.decode()}.{b64(sig)}"


class Rig:
    pass


async def rig(conf_extra=None, secret=CLIENT_SECRET):
    prov = Provider()
    psrv = TestServer(prov.app())
    await psrv.start_server()
    prov.issuer = str(psrv.make_url("")).rstrip("/")
    e = await build_env()
    conf = {"enabled": True, "issuer": prov.issuer, "client_id": CLIENT_ID, "admin_groups": ["ttywall-admins"],
            "viewer_groups": ["ttywall-viewers"], **(conf_extra or {})}
    e.auth.oidc.conf_getter = lambda: conf
    # the clock is fixed (FakeClock): put the tokens' times around it
    prov.now = e.clock()
    if secret:
        e.settings.set_section("general", {"timezone": "UTC"})
        e.settings.set_secret("settings", "general", "oidc_client_secret", secret)
    r = Rig()
    r.prov, r.psrv, r.e, r.conf = prov, psrv, e, conf
    return r


async def close(r):
    await r.e.client.close()
    await r.psrv.close()
    r.e.settings.close()


async def begin(r, client=None):
    """Start the flow; returns (state, nonce, challenge, redirect_uri) read from the authorisation redirect."""
    c = client or r.e.client
    resp = await c.get("/api/v1/auth/oidc/start", allow_redirects=False)
    assert resp.status == 302, await resp.text()
    loc = urlsplit(resp.headers["Location"])
    assert loc.path == "/authorize"
    q = {k: v[0] for k, v in parse_qs(loc.query).items()}
    assert q["code_challenge_method"] == "S256" and q["response_type"] == "code" and q["client_id"] == CLIENT_ID
    assert "openid" in q["scope"].split()
    return q


def grant(r, q, **kw):
    """What the provider does after the user signed in: remember a code for this request."""
    claims = r.prov.claims(q["nonce"], exp=r.prov.now + 600, iat=r.prov.now, **kw.pop("claims", {}))
    tok = kw.pop("token", None) or r.prov.token_for(claims, **kw)
    code = "code-" + q["state"][:8]
    r.prov.codes[code] = {"challenge": q["code_challenge"], "redirect": q["redirect_uri"], "token": tok}
    return code


async def callback(r, q, code, client=None, state=None, **extra):
    c = client or r.e.client
    params = {"code": code, "state": state or q["state"], **extra}
    return await c.get("/api/v1/auth/oidc/callback", params=params, allow_redirects=False)


async def signed_in(r, client=None):
    resp = await (client or r.e.client).get("/api/v1/auth/me")
    return await resp.json() if resp.status == 200 else None


async def full(r, *, claims=None, **kw):
    q = await begin(r)
    code = grant(r, q, claims=claims or {}, **kw)
    resp = await callback(r, q, code)
    return q, resp


def failed_with(resp, code):
    assert resp.status == 302 and resp.headers["Location"] == f"../../../../login?oidc={code}", resp.headers["Location"]


async def test_sign_in_admin_then_role_follows_groups():
    r = await rig()
    try:
        q, resp = await full(r)
        assert resp.status == 302 and resp.headers["Location"] == "../../../../"
        # relative to the callback, that is the web root (also under a proxy sub-path)
        assert urljoin("/api/v1/auth/oidc/callback", resp.headers["Location"]) == "/"
        assert urljoin("/tw/api/v1/auth/oidc/callback", "../../../../login?oidc=x") == "/tw/login?oidc=x"
        d = await signed_in(r)
        assert d["user"]["name"] == "dana" and d["user"]["role"] == "admin" and d["csrf_token"]
        row = r.e.settings.db.one("SELECT provider, subject FROM identities WHERE provider LIKE 'oidc:%'")
        assert row["provider"] == "oidc:" + r.prov.issuer and row["subject"] == "user-1"
        assert r.prov.seen_secret == [CLIENT_SECRET]
        # the next sign-in: groups now say viewer (another admin exists, so the demotion is allowed)
        r.e.add_user("boss", "admin", "pw-long-enough-1")
        await r.e.client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": d["csrf_token"]})
        q, resp = await full(r, claims={"groups": ["ttywall-viewers"]})
        assert (await signed_in(r))["user"]["role"] == "viewer"
        assert r.e.settings.db.one("SELECT count(*) c FROM users WHERE name LIKE 'dana%'")["c"] == 1
        assert r.e.settings.db.one("SELECT 1 FROM audit WHERE action='user_created' AND target LIKE '%OIDC%'")
    finally:
        await close(r)


async def test_last_admin_not_demoted_and_name_change_keeps_identity():
    r = await rig()
    try:
        r.e.settings.db.execute("UPDATE users SET disabled=1 WHERE name='admin'")  # dana is the only active admin
        await full(r)
        r.e.client.session.cookie_jar.clear()
        await full(r, claims={"groups": ["ttywall-viewers"], "preferred_username": "someone-else"})
        d = await signed_in(r)
        assert d["user"]["name"] == "dana" and d["user"]["role"] == "admin"
    finally:
        await close(r)


async def test_identity_is_issuer_plus_subject_not_name_or_email():
    r = await rig()
    try:
        r.e.add_user("dana", "admin", "pw-long-enough-1")  # a local user of that name
        await full(r, claims={"email": "dana@example.com"})
        assert (await signed_in(r))["user"]["name"] == "dana@oidc"
        r.e.client.session.cookie_jar.clear()
        await full(r, claims={"sub": "user-2", "email": "dana@example.com"})
        assert (await signed_in(r))["user"]["name"] == "dana@oidc2"
    finally:
        await close(r)


async def test_es256_token_and_oidc_user_has_no_password():
    r = await rig()
    try:
        q = await begin(r)
        claims = r.prov.claims(q["nonce"], exp=r.prov.now + 600, iat=r.prov.now)
        resp = await callback(r, q, grant(r, q, token=r.prov.token_for(claims, alg="ES256", kid="ec1")))
        assert resp.status == 302 and resp.headers["Location"] == "../../../../"
        r2 = await r.e.client.post("/api/v1/auth/login", json={"username": "dana", "password": "anything-at-all"})
        assert r2.status == 401
    finally:
        await close(r)


@pytest.mark.parametrize("name,kw", [
    ("wrong key, same kid", {"key": "other"}),
    ("alg none", {"alg": "none"}),
    ("alg HS256 with the public key", {"alg": "HS256"}),
    ("unknown kid", {"kid": "nope"}),
    ("expired", {"claims": {"exp": -10_000}}),
    ("wrong audience", {"claims": {"aud": "someone-else"}}),
    ("several audiences without azp", {"claims": {"aud": [CLIENT_ID, "other"]}}),
    ("wrong issuer", {"claims": {"iss": "https://evil.example.com"}}),
    ("wrong nonce", {"claims": {"nonce": "x" * 43}}),
    ("no nonce", {"claims": {"nonce": None}}),
    ("no subject", {"claims": {"sub": None}}),
    ("not yet valid", {"claims": {"nbf": 10**10}}),
])
async def test_bad_id_tokens_do_not_sign_in(name, kw):
    r = await rig()
    try:
        kw = dict(kw)
        if kw.pop("key", None) == "other":
            kw["key"] = r.prov.other
        over = kw.pop("claims", {})
        q = await begin(r)
        base = {"iss": r.prov.issuer, "aud": CLIENT_ID, "sub": "user-1", "exp": r.prov.now + 600, "iat": r.prov.now,
                "nonce": q["nonce"], "preferred_username": "dana", "groups": ["ttywall-admins"]}
        for k, v in over.items():
            if v is None:
                base.pop(k, None)
            else:
                base[k] = r.prov.now + v if k == "exp" else v
        resp = await callback(r, q, grant(r, q, token=r.prov.token_for(base, **kw)))
        assert resp.status == 302 and resp.headers["Location"].endswith("login?oidc=failed"), (name, resp.headers["Location"])
        assert await signed_in(r) is None
        assert r.e.settings.db.one("SELECT count(*) c FROM users WHERE name='dana'")["c"] == 0
        assert r.e.settings.db.one("SELECT 1 FROM audit WHERE action='oidc_login_failed'")
    finally:
        await close(r)


async def test_replayed_state_is_refused():
    r = await rig()
    try:
        q = await begin(r)
        code = grant(r, q)
        resp = await callback(r, q, code)
        assert resp.headers["Location"] == "../../../../"
        d = await signed_in(r)
        await r.e.client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": d["csrf_token"]})
        # the same callback again, even with a fresh code for it
        code2 = grant(r, q)
        resp = await callback(r, q, code2)
        assert resp.headers["Location"].endswith("login?oidc=expired")
        assert await signed_in(r) is None
    finally:
        await close(r)


async def test_unknown_or_missing_state_and_other_browser():
    r = await rig()
    try:
        q = await begin(r)
        code = grant(r, q)
        resp = await callback(r, q, code, state="not-a-state")
        assert resp.headers["Location"].endswith("login?oidc=expired")
        resp = await r.e.client.get("/api/v1/auth/oidc/callback", params={"code": code}, allow_redirects=False)
        assert resp.headers["Location"].endswith("login?oidc=expired")
        # a victim's browser is sent the attacker's callback URL: no binder cookie, state not started there
        q = await begin(r)
        code = grant(r, q)
        victim = TestClient(TestServer(r.e.app))
        await victim.start_server()
        try:
            resp = await callback(r, q, code, client=victim)
            assert resp.headers["Location"].endswith("login?oidc=expired")
            assert await signed_in(r, victim) is None
        finally:
            await victim.close()
        # and the state is consumed: the legitimate browser cannot finish it any more either
        resp = await callback(r, q, code)
        assert resp.headers["Location"].endswith("login?oidc=expired")
    finally:
        await close(r)


async def test_provider_error_and_expired_state():
    r = await rig()
    try:
        q = await begin(r)
        resp = await r.e.client.get("/api/v1/auth/oidc/callback", params={"error": "access_denied", "state": q["state"]},
                                    allow_redirects=False)
        assert resp.headers["Location"].endswith("login?oidc=denied")
        q = await begin(r)
        r.e.clock.advance(601)
        resp = await callback(r, q, "whatever")
        assert resp.headers["Location"].endswith("login?oidc=expired")
    finally:
        await close(r)


async def test_no_mapped_group_unknown_user_and_disabled():
    r = await rig()
    try:
        _, resp = await full(r, claims={"groups": ["staff"]})
        assert resp.headers["Location"].endswith("login?oidc=no_group")
        _, resp = await full(r, claims={"groups": None})
        assert resp.headers["Location"].endswith("login?oidc=no_group")
        assert await signed_in(r) is None
        assert r.e.settings.db.one("SELECT 1 FROM audit WHERE action='oidc_login_refused'")
        # a groups claim that is one string, and a nested claim
        r.conf["groups_claim"] = "realm.roles"
        _, resp = await full(r, claims={"realm": {"roles": ["ttywall-viewers"]}})
        assert resp.headers["Location"] == "../../../../" and (await signed_in(r))["user"]["role"] == "viewer"
        r.e.settings.db.execute("UPDATE users SET disabled=1 WHERE name='dana'")
        r.e.client.session.cookie_jar.clear()
        _, resp = await full(r, claims={"realm": {"roles": ["ttywall-viewers"]}})
        assert resp.headers["Location"].endswith("login?oidc=disabled")
        r.conf["create_users"] = False
        _, resp = await full(r, claims={"sub": "new-one", "realm": {"roles": ["ttywall-viewers"]}})
        assert resp.headers["Location"].endswith("login?oidc=no_user")
    finally:
        await close(r)


async def test_off_by_default_methods_and_login_page():
    e = await build_env()
    try:
        assert "oidc" not in await (await e.client.get("/api/v1/auth/methods")).json()
        resp = await e.client.get("/api/v1/auth/oidc/start", allow_redirects=False)
        assert resp.status == 302 and resp.headers["Location"].endswith("login?oidc=unavailable")
        assert "oidc-signin" not in await (await e.client.get("/login")).text()
        e.auth.oidc.conf_getter = lambda: {"enabled": False, "issuer": "https://id.example.com", "client_id": "x"}
        assert "oidc" not in await (await e.client.get("/api/v1/auth/methods")).json()
        e.auth.oidc.conf_getter = lambda: {"enabled": True, "issuer": "https://id.example.com", "client_id": "x",
                                           "button_label": "Example ID"}
        m = await (await e.client.get("/api/v1/auth/methods")).json()
        assert m["oidc"]["label"] == "Example ID" and m["local"] is True
        html = await (await e.client.get("/login")).text()
        assert "oidc-signin" in html and "Sign in with Example ID" in html
        assert "id=\"login-form\"" in html  # the local form stays (break-glass)
        html = await (await e.client.get("/login?oidc=no_group")).text()
        assert "not in a group" in html
        assert "<script" not in (await (await e.client.get("/login?oidc=%3Cscript%3E")).text()).split("</head>")[1].split("<script src")[0]
    finally:
        await e.client.close()
        e.settings.close()


async def test_unreachable_provider_or_bad_discovery():
    r = await rig()
    try:
        r.conf["issuer"] = r.prov.issuer + "/wrong"  # discovery answers 404 there
        resp = await r.e.client.get("/api/v1/auth/oidc/start", allow_redirects=False)
        assert resp.headers["Location"].endswith("login?oidc=unavailable")
        r.conf["issuer"] = "http://example.com"  # plain http to a non-loopback host is never contacted
        resp = await r.e.client.get("/api/v1/auth/oidc/start", allow_redirects=False)
        assert resp.headers["Location"].endswith("login?oidc=unavailable")
    finally:
        await close(r)


async def test_key_rotation_refetches_jwks_once_and_rate_limited():
    r = await rig()
    try:
        await full(r)
        assert r.prov.hits["jwks"] == 1
        newkey = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        r.prov.jwks_extra.append(rsa_jwk(newkey, "k2"))
        r.e.client.session.cookie_jar.clear()
        q = await begin(r)
        claims = r.prov.claims(q["nonce"], exp=r.prov.now + 600, iat=r.prov.now)
        r.e.clock.advance(31)  # keep inside the token lifetime
        resp = await callback(r, q, grant(r, q, token=r.prov.token_for(claims, kid="k2", key=newkey)))
        assert resp.headers["Location"] == "../../../../", resp.headers["Location"]
        assert r.prov.hits["jwks"] == 2
    finally:
        await close(r)


async def test_secret_is_write_only_and_settings_schema():
    from ttywall.config import ConfigError, build_config
    r = await rig()
    try:
        await r.e.login()
        r.e.settings.set_section("general", {"oidc": {"enabled": True, "issuer": r.prov.issuer, "client_id": CLIENT_ID}})
        r.e.settings.set_secret("settings", "general", "oidc_client_secret", CLIENT_SECRET)
        txt = await (await r.e.client.get("/api/v1/settings/general")).text()
        assert CLIENT_SECRET not in txt
        page = await (await r.e.client.get("/settings")).text()
        assert CLIENT_SECRET not in page and "oidc_client_secret" in page  # listed by name only
        exp = await (await r.e.client.get("/api/v1/config/export")).text()
        assert CLIENT_SECRET not in exp
    finally:
        await close(r)
    ok = build_config({"general": {"oidc": {"enabled": True, "issuer": "https://id.example.com", "client_id": "a"}}})
    assert ok.raw["general"]["oidc"]["client_id"] == "a"
    for bad in ({"enabled": True, "client_id": "a"}, {"issuer": "ftp://x"}, {"enabled": True, "issuer": "https://x.example.com"},
                {"bogus": 1}):
        with pytest.raises(ConfigError):
            build_config({"general": {"oidc": bad}})


async def test_token_without_kid_after_a_token_with_one():
    r = await rig()
    try:
        await full(r)  # JWKS cached from a token naming kid k1
        r.e.client.session.cookie_jar.clear()
        q, resp = await full(r, kid="")
        assert resp.headers["Location"] == "../../../../", resp.headers["Location"]
        assert (await signed_in(r))["user"]["name"] == "dana"
        assert r.prov.hits["jwks"] == 1  # every signing key of the cached set was a candidate
        r.e.client.session.cookie_jar.clear()
        q, resp = await full(r)  # and a kid is found in a set first fetched for a token without one
        assert resp.headers["Location"] == "../../../../", resp.headers["Location"]
        assert r.prov.hits["jwks"] == 1
    finally:
        await close(r)


async def test_provider_down_is_asked_at_most_every_few_seconds():
    r = await rig()
    try:
        r.prov.down = True
        for _ in range(5):
            resp = await r.e.client.get("/api/v1/auth/oidc/start", allow_redirects=False)
            assert resp.headers["Location"].endswith("login?oidc=unavailable")
        assert r.prov.hits["discovery"] == 1
        r.prov.down = False
        r.e.clock.advance(16)
        await begin(r)  # the provider is back: the flow starts again
        assert r.prov.hits["discovery"] == 2
    finally:
        await close(r)
