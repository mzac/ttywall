"""OpenID Connect sign-in (docs/architecture.md 14.4): authorisation code flow with PKCE against a discovery URL.

Off by default (``general.oidc.enabled``). The ID token is checked completely before anyone is signed in:
signature against the provider's JWKS (RS/PS/ES algorithms only, never ``none`` or HMAC), ``iss``, ``aud`` (and
``azp`` for several audiences), ``exp``/``nbf``/``iat`` with a small leeway, ``nonce``. ``state`` is single use,
bound to the browser that started the flow by a cookie, and expires after 10 minutes. Users are linked by issuer
plus subject (table ``identities``, provider ``oidc:<issuer>``), never by e-mail or name; the role follows the groups
claim at every sign-in. The provider is only ever read (discovery, JWKS, token endpoint); nothing is written to it.
The client secret is a write-only secret of the settings store (``settings/general/oidc_client_secret``).
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import secrets
import time
from typing import Any, Awaitable, Callable
from urllib.parse import urlencode, urlsplit

import aiohttp
from aiohttp import web
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from ttywall.web.auth import COOKIE, PRINCIPAL, ApiError, public_open, require
from ttywall.web.context import CTX

log = logging.getLogger("ttywall.oidc")

BINDER_COOKIE = "ttywall_oidc"
STATE_TTL = 600.0
MAX_PENDING = 500
LEEWAY = 60.0
REAUTH_WINDOW = 300.0  # a provider confirmation for a sensitive action is good this long, once (#654)
REAUTH_ACTIONS = ("backup_download", "restore")
MAX_BODY = 1_048_576
HTTP_TIMEOUT = 10.0
DISCOVERY_TTL = 3600.0
DISCOVERY_RETRY = 15.0
JWKS_TTL = 3600.0
JWKS_REFRESH_MIN = 30.0
MAX_TOKEN_LEN = 16_384

#: codes the login page can show (the callback redirects with ``?oidc=<code>``; only these texts are ever shown)
MESSAGES = {
    "failed": "Sign-in with the identity provider failed.",
    "denied": "The identity provider refused the sign-in.",
    "expired": "The sign-in took too long or was already used. Try again.",
    "unavailable": "The identity provider could not be reached or is set up wrongly.",
    "no_group": "Your account is not in a group that may use ttywall.",
    "no_user": "Your account is not known here and new users are not created automatically.",
    "disabled": "This user is disabled.",
}


class OidcError(Exception):
    """A refused sign-in: ``code`` is a key of MESSAGES, ``detail`` goes to the audit log only."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code, self.detail = code, detail


def _b64d(s: str) -> bytes:
    if not isinstance(s, str) or not s.isascii():
        raise OidcError("failed", "bad base64")
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


_HASHES = {"256": hashes.SHA256, "384": hashes.SHA384, "512": hashes.SHA512}
_CURVES = {"P-256": (ec.SECP256R1, 32, "ES256"), "P-384": (ec.SECP384R1, 48, "ES384"), "P-521": (ec.SECP521R1, 66, "ES512")}
ALGS = frozenset({"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512"})


def _key_from_jwk(jwk: dict) -> Any:
    kty = jwk.get("kty")
    if kty == "RSA":
        n, e = int.from_bytes(_b64d(jwk["n"]), "big"), int.from_bytes(_b64d(jwk["e"]), "big")
        return rsa.RSAPublicNumbers(e, n).public_key()
    if kty == "EC":
        curve = _CURVES.get(jwk.get("crv"))
        if curve is None:
            raise OidcError("failed", "unsupported curve")
        x, y = int.from_bytes(_b64d(jwk["x"]), "big"), int.from_bytes(_b64d(jwk["y"]), "big")
        return ec.EllipticCurvePublicNumbers(x, y, curve[0]()).public_key()
    raise OidcError("failed", "unsupported key type")


def verify_signature(alg: str, key: Any, signing_input: bytes, sig: bytes) -> None:
    """Raises OidcError unless ``sig`` is a valid signature of ``alg`` by ``key`` (whose type must fit ``alg``)."""
    if alg not in ALGS:
        raise OidcError("failed", f"algorithm {alg!r} not accepted")
    h = _HASHES[alg[2:]]()
    try:
        if alg[:2] in ("RS", "PS"):
            if not isinstance(key, rsa.RSAPublicKey):
                raise OidcError("failed", "key type does not fit the algorithm")
            pad = padding.PKCS1v15() if alg[0] == "R" else padding.PSS(mgf=padding.MGF1(h), salt_length=h.digest_size)
            key.verify(sig, signing_input, pad, h)
        else:
            if not isinstance(key, ec.EllipticCurvePublicKey):
                raise OidcError("failed", "key type does not fit the algorithm")
            spec = next((c for c in _CURVES.values() if isinstance(key.curve, c[0])), None)
            if spec is None or spec[2] != alg or len(sig) != 2 * spec[1]:
                raise OidcError("failed", "curve does not fit the algorithm")
            k = spec[1]
            key.verify(encode_dss_signature(int.from_bytes(sig[:k], "big"), int.from_bytes(sig[k:], "big")),
                       signing_input, ec.ECDSA(h))
    except InvalidSignature:
        raise OidcError("failed", "bad signature") from None
    except (ValueError, TypeError):
        raise OidcError("failed", "bad signature input") from None


def _claim_path(claims: dict, path: str) -> Any:
    if path in claims:
        return claims[path]
    cur: Any = claims
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def groups_of(claims: dict, claim: str) -> set[str]:
    v = _claim_path(claims, claim)
    if isinstance(v, str):
        v = [x for x in v.replace(",", " ").split()]
    if not isinstance(v, list):
        return set()
    return {g.strip().lower() for g in v if isinstance(g, str) and g.strip()}


def role_for(conf: dict, groups: set[str]) -> str | None:
    if groups & {str(g).lower() for g in conf.get("admin_groups") or ()}:
        return "admin"
    if groups & {str(g).lower() for g in conf.get("viewer_groups") or ()}:
        return "viewer"
    return None


def _http_ok(url: str) -> bool:
    """https always; plain http only to a loopback host (development and tests)."""
    u = urlsplit(url)
    if u.scheme == "https" and u.hostname:
        return True
    return u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1")


class OidcService:
    def __init__(self, auth: Any) -> None:
        self.auth = auth
        self.conf_getter: Callable[[], Any] | None = None
        self.clock: Callable[[], float] = auth.clock
        self._pending: dict[str, dict] = {}
        self._disc: tuple[float, str, dict] | None = None  # fetched, issuer, document
        self._jwks: tuple[float, list[dict]] | None = None  # fetched, JWKs
        self._jwks_tried = -1e9
        self._disc_failed: tuple[float, str, OidcError] | None = None  # negative cache: when, issuer, error
        self.http: Callable[..., Awaitable[Any]] = self._http  # tests may replace it

    # ---- configuration ----------------------------------------------------------------
    def conf(self) -> dict | None:
        try:
            c = self.conf_getter() if self.conf_getter else None
        except Exception:  # noqa: BLE001 - a broken getter must not break sign-in
            return None
        if not isinstance(c, dict) or c.get("enabled") is not True or not c.get("issuer") or not c.get("client_id"):
            return None
        return c

    def client_secret(self) -> str | None:
        try:
            return self.auth.settings.get_secret("settings", "general", "oidc_client_secret")
        except Exception:  # noqa: BLE001 - NeedsReentry, MasterKeyError: treated as not set
            return None

    def label(self) -> str:
        c = self.conf() or {}
        return str(c.get("button_label") or "single sign-on")[:60]

    # ---- HTTP to the provider (read only, no redirects, bounded) ------------------------
    async def _http(self, method: str, url: str, *, data: dict | None = None, headers: dict | None = None,
                    auth: tuple[str, str] | None = None) -> Any:
        if not _http_ok(url):
            raise OidcError("unavailable", "the provider URL must be https")
        timeout = aiohttp.ClientTimeout(total=HTTP_TIMEOUT)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as s:
                kw: dict[str, Any] = {"allow_redirects": False, "headers": {"Accept": "application/json", **(headers or {})}}
                if data is not None:
                    kw["data"] = data
                if auth is not None:
                    kw["auth"] = aiohttp.BasicAuth(*auth)
                async with s.request(method, url, **kw) as r:
                    body = await r.content.read(MAX_BODY + 1)
                    if len(body) > MAX_BODY:
                        raise OidcError("unavailable", "answer too large")
                    try:
                        doc = json.loads(body)
                    except ValueError:
                        doc = None
                    return r.status, doc
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
            raise OidcError("unavailable", f"{type(e).__name__} fetching {urlsplit(url).netloc}") from None

    async def discovery(self, conf: dict) -> dict:
        now = self.clock()
        issuer = str(conf["issuer"])
        if self._disc and self._disc[1] == issuer and now - self._disc[0] < DISCOVERY_TTL:
            return self._disc[2]
        f = self._disc_failed
        if f and f[1] == issuer and now - f[0] < DISCOVERY_RETRY:
            # a provider that is down or set up wrongly is asked at most every DISCOVERY_RETRY seconds, however
            # often the (public) start route is opened
            raise OidcError(f[2].code, "")
        try:
            doc = await self._fetch_discovery(issuer)
        except OidcError as e:
            self._disc_failed = (now, issuer, e)
            raise
        self._disc, self._disc_failed = (now, issuer, doc), None
        return doc

    async def _fetch_discovery(self, issuer: str) -> dict:
        url = issuer.rstrip("/") + "/.well-known/openid-configuration"
        status, doc = await self.http("GET", url)
        if status != 200 or not isinstance(doc, dict):
            raise OidcError("unavailable", f"discovery answered {status}")
        if doc.get("issuer") != issuer:  # RFC 8414 / OIDC Discovery 4.3: must be identical
            raise OidcError("unavailable", "discovery issuer differs from the configured issuer")
        for k in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not isinstance(doc.get(k), str) or not _http_ok(doc[k]):
                raise OidcError("unavailable", f"discovery has no usable {k}")
        return doc

    async def _keys(self, disc: dict, kid: str | None) -> list[Any]:
        """Public keys that may have signed a token with this ``kid`` (every signing key when the token names none);
        fetches the JWKS again (at most every JWKS_REFRESH_MIN seconds) when the kid is unknown, so a key rotation
        is followed."""
        now = self.clock()
        stale = self._jwks is None or now - self._jwks[0] > JWKS_TTL

        def pick() -> list[dict]:
            assert self._jwks is not None
            return [j for j in self._jwks[1] if j.get("kid") == kid] if kid else list(self._jwks[1])

        if stale or (not pick() and now - self._jwks_tried > JWKS_REFRESH_MIN):
            self._jwks_tried = now
            status, doc = await self.http("GET", disc["jwks_uri"])
            if status != 200 or not isinstance(doc, dict) or not isinstance(doc.get("keys"), list):
                raise OidcError("unavailable", f"JWKS answered {status}")
            self._jwks = (now, [k for k in doc["keys"] if isinstance(k, dict)][:100])
        out = []
        for j in pick():
            if j.get("use") not in (None, "sig"):
                continue
            try:
                out.append(_key_from_jwk(j))
            except (OidcError, KeyError, ValueError, TypeError):
                continue
        return out

    # ---- ID token ---------------------------------------------------------------------
    async def verify_id_token(self, token: str, conf: dict, disc: dict, nonce: str) -> dict:
        if not isinstance(token, str) or len(token) > MAX_TOKEN_LEN or token.count(".") != 2:
            raise OidcError("failed", "malformed ID token")
        h64, p64, s64 = token.split(".")
        try:
            header, claims = json.loads(_b64d(h64)), json.loads(_b64d(p64))
            sig = _b64d(s64)
        except (ValueError, OidcError) as e:
            raise OidcError("failed", "malformed ID token") from e
        if not isinstance(header, dict) or not isinstance(claims, dict):
            raise OidcError("failed", "malformed ID token")
        alg = header.get("alg")
        if alg not in ALGS:
            raise OidcError("failed", f"algorithm {str(alg)[:20]!r} not accepted")
        kid = header.get("kid")
        if kid is not None and not isinstance(kid, str):
            raise OidcError("failed", "bad kid")
        keys = await self._keys(disc, kid)
        if not keys:
            raise OidcError("failed", "no key for the token")
        last: OidcError | None = None
        for k in keys:
            try:
                verify_signature(alg, k, f"{h64}.{p64}".encode(), sig)
                last = None
                break
            except OidcError as e:
                last = e
        if last is not None:
            raise last
        self.check_claims(claims, conf, nonce)
        return claims

    def check_claims(self, claims: dict, conf: dict, nonce: str) -> None:
        now = self.clock()
        if claims.get("iss") != conf["issuer"]:
            raise OidcError("failed", "wrong issuer")
        aud = claims.get("aud")
        auds = [aud] if isinstance(aud, str) else aud if isinstance(aud, list) and all(isinstance(a, str) for a in aud) else []
        if conf["client_id"] not in auds:
            raise OidcError("failed", "wrong audience")
        if len(auds) > 1 and claims.get("azp") != conf["client_id"]:
            raise OidcError("failed", "several audiences without a matching azp")
        if "azp" in claims and claims["azp"] != conf["client_id"]:
            raise OidcError("failed", "wrong authorised party")
        exp = claims.get("exp")
        if isinstance(exp, bool) or not isinstance(exp, (int, float)) or exp + LEEWAY < now:
            raise OidcError("failed", "ID token expired")
        for k in ("nbf", "iat"):
            v = claims.get(k)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or v - LEEWAY > now):
                raise OidcError("failed", f"ID token {k} in the future")
        n = claims.get("nonce")
        if not isinstance(n, str) or not secrets.compare_digest(n.encode(), nonce.encode()):
            raise OidcError("failed", "nonce mismatch")
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub or len(sub) > 255:
            raise OidcError("failed", "no usable subject")

    # ---- the flow ---------------------------------------------------------------------
    def redirect_uri(self, request: web.Request, conf: dict) -> str:
        if conf.get("redirect_url"):
            return str(conf["redirect_url"])
        auth = self.auth
        host = request.host
        if auth.peer_trusted(request) and request.headers.get("X-Forwarded-Host"):
            host = request.headers["X-Forwarded-Host"].split(",")[0].strip()
        scheme = "https" if auth.is_https(request) else "http"
        return f"{scheme}://{host}{auth.prefix(request)}/api/v1/auth/oidc/callback"

    def _prune(self) -> None:
        now = self.clock()
        for k in [k for k, v in self._pending.items() if now - v["created"] > STATE_TTL]:
            del self._pending[k]
        while len(self._pending) >= MAX_PENDING:  # a flood of starts must not grow the memory: oldest goes
            del self._pending[next(iter(self._pending))]

    async def start(self, request: web.Request, reauth: dict | None = None) -> tuple[str, str]:
        """Returns (authorisation URL, browser binder). ``reauth`` ``{session, user_id, action}``: not a sign-in but a
        confirmation for a sensitive action (the provider must ask for the credentials again: ``prompt=login``,
        ``max_age=0``)."""
        conf = self.conf()
        if conf is None:
            raise OidcError("unavailable", "OIDC sign-in is off")
        disc = await self.discovery(conf)
        self._prune()
        state, nonce, verifier, binder = (secrets.token_urlsafe(32) for _ in range(4))
        redirect = self.redirect_uri(request, conf)
        self._pending[state] = {"nonce": nonce, "verifier": verifier, "created": self.clock(), "redirect": redirect,
                                "binder": hashlib.sha256(binder.encode()).hexdigest(), "reauth": reauth}
        q = {"response_type": "code", "client_id": conf["client_id"], "redirect_uri": redirect,
             "scope": str(conf.get("scopes") or "openid profile email"), "state": state, "nonce": nonce,
             "code_challenge": _b64e(hashlib.sha256(verifier.encode()).digest()), "code_challenge_method": "S256"}
        if reauth:
            q["prompt"], q["max_age"] = "login", "0"
        if "openid" not in q["scope"].split():
            q["scope"] = "openid " + q["scope"]
        sep = "&" if "?" in disc["authorization_endpoint"] else "?"
        return disc["authorization_endpoint"] + sep + urlencode(q), binder

    async def finish(self, request: web.Request) -> tuple[Any, str]:
        """Checks a callback completely; returns (user row, new raw session id). Raises OidcError."""
        q = request.query
        state = q.get("state", "")
        pend = self._pending.pop(state, None) if state else None  # single use, whatever happens next
        if pend is None or self.clock() - pend["created"] > STATE_TTL:
            raise OidcError("expired", "unknown, expired or replayed state")
        binder = request.cookies.get(BINDER_COOKIE, "")
        if not binder or not secrets.compare_digest(hashlib.sha256(binder.encode()).hexdigest(), pend["binder"]):
            raise OidcError("expired", "state was not started by this browser")
        if q.get("error"):
            raise OidcError("denied", f"provider error {q.get('error', '')[:40]}")
        code = q.get("code", "")
        conf = self.conf()
        if conf is None:
            raise OidcError("unavailable", "OIDC sign-in is off")
        if not code or len(code) > 4096:
            raise OidcError("failed", "no code")
        disc = await self.discovery(conf)
        secret = self.client_secret()
        form = {"grant_type": "authorization_code", "code": code, "redirect_uri": pend["redirect"],
                "code_verifier": pend["verifier"], "client_id": conf["client_id"]}
        basic = None
        if secret:
            methods = disc.get("token_endpoint_auth_methods_supported")
            if isinstance(methods, list) and "client_secret_post" not in methods and "client_secret_basic" in methods:
                basic = (conf["client_id"], secret)
                form.pop("client_id")
            else:
                form["client_secret"] = secret
        status, doc = await self.http("POST", disc["token_endpoint"], data=form, auth=basic)
        if status != 200 or not isinstance(doc, dict) or not isinstance(doc.get("id_token"), str):
            raise OidcError("failed", f"token endpoint answered {status}")
        claims = await self.verify_id_token(doc["id_token"], conf, disc, pend["nonce"])
        if pend.get("reauth"):
            self.confirm(request, conf, claims, pend)
            return None, ""
        return self.sign_in(request, conf, claims)

    def confirm(self, request: web.Request, conf: dict, claims: dict, pend: dict) -> None:
        """A sign-in made for a sensitive action (#654): same browser session, same account, and an ``auth_time``
        that proves the user authenticated after this request was started. Grants one use of the action."""
        auth = self.auth
        re = pend["reauth"]
        raw = request.cookies.get(COOKIE)
        p = auth.session_principal(raw) if raw else None
        if p is None or p.session_hash != re["session"] or p.user_id != re["user_id"]:
            raise OidcError("expired", "the session changed during the confirmation")
        row = auth.db.one("SELECT 1 FROM identities WHERE user_id=? AND provider=? AND subject=?",
                          (p.user_id, "oidc:" + str(conf["issuer"]), claims["sub"]))
        if row is None:
            auth.settings.audit(p.name, "reauth_failed", "oidc: another account", auth.client_ip(request))
            raise OidcError("failed", "the provider signed in another account")
        at = claims.get("auth_time")
        now = self.clock()
        if isinstance(at, bool) or not isinstance(at, (int, float)) or at < pend["created"] - LEEWAY or at > now + LEEWAY:
            auth.settings.audit(p.name, "reauth_failed", "oidc: no fresh auth_time", auth.client_ip(request))
            raise OidcError("failed", "the ID token does not prove a fresh sign-in")
        auth.grant_reauth(re["session"], re["action"], REAUTH_WINDOW)

    def sign_in(self, request: web.Request, conf: dict, claims: dict) -> tuple[Any, str]:
        auth, db = self.auth, self.auth.db
        address = auth.client_ip(request)
        sub = claims["sub"]
        provider = "oidc:" + str(conf["issuer"])
        label = str(claims.get("preferred_username") or claims.get("email") or sub)[:128]
        want = role_for(conf, groups_of(claims, str(conf.get("groups_claim") or "groups")))
        if want is None:
            auth.settings.audit("system", "oidc_login_refused", f"{label}: no mapped group", address)
            raise OidcError("no_group", f"{label}: no mapped group")
        row = db.one("SELECT u.* FROM identities i JOIN users u ON u.id=i.user_id WHERE i.provider=? AND i.subject=?",
                     (provider, sub))
        if row is None:
            if conf.get("create_users", True) is False:
                auth.settings.audit("system", "oidc_login_refused", f"{label}: unknown user", address)
                raise OidcError("no_user", f"{label}: unknown user")
            row = self._create_user(provider, sub, label, want, address)
        elif row["role"] != want:
            if want == "viewer" and row["role"] == "admin" and db.one(
                    "SELECT 1 FROM users WHERE role='admin' AND disabled=0 AND id<>? LIMIT 1", (row["id"],)) is None:
                want = "admin"  # the last active administrator is never demoted
            if want != row["role"]:
                db.execute("UPDATE users SET role=? WHERE id=?", (want, row["id"]))
                auth.settings.audit("system", "role_changed", f"{row['name']}: {want} (oidc)")
                row = db.one("SELECT * FROM users WHERE id=?", (row["id"],))
        if row["disabled"]:
            auth.settings.audit(row["name"], "oidc_login_refused", "user disabled", address)
            raise OidcError("disabled", "user disabled")
        db.execute("UPDATE users SET last_login=? WHERE id=?", (auth.clock(), row["id"]))
        auth.settings.audit(row["name"], "login", "oidc", address)
        return row, auth.create_session(row["id"], address)

    def _create_user(self, provider: str, sub: str, label: str, role: str, address: str) -> Any:
        """A user with no usable password, linked to issuer + subject. A local user of the same name is never taken
        over: the new one gets a suffixed name."""
        auth = self.auth
        base = "".join(c for c in label if c.isprintable()).strip() or "oidc-user"
        uname, n = base, 1
        while auth.user_by_name(uname) is not None:
            n += 1
            uname = f"{base}@oidc" if n == 2 else f"{base}@oidc{n - 1}"
        with auth.db.transaction():
            uid = auth.db.execute("INSERT INTO users (name, password_hash, role, must_change, created) "
                                  "VALUES (?,NULL,?,0,?)", (uname, role, auth.clock())).lastrowid
            auth.db.execute("INSERT INTO identities (provider, subject, user_id) VALUES (?,?,?)", (provider, sub, uid))
        auth.settings.audit("system", "user_created", f"{uname} (OIDC)", address)
        return auth.db.one("SELECT * FROM users WHERE id=?", (uid,))


# ---- routes ------------------------------------------------------------------------------

#: both routes live at <root>/api/v1/auth/oidc/<name>: relative redirects reach the web root under any sub-path
#: (reverse proxy, ingress) without trusting a header for it
_ROOT = "../../../../"


def _to_login(code: str, request: web.Request) -> web.Response:
    auth = request.app[CTX].auth
    resp = web.HTTPFound(f"{_ROOT}login?oidc={code}")
    resp.del_cookie(BINDER_COOKIE, path=auth.prefix(request) or "/")
    return resp  # type: ignore[return-value]


def _to_settings(code: str, request: web.Request) -> web.Response:
    auth = request.app[CTX].auth
    resp = web.HTTPFound(f"{_ROOT}settings?reauth={code}#backup")
    resp.del_cookie(BINDER_COOKIE, path=auth.prefix(request) or "/")
    resp.headers["Cache-Control"] = "no-store"
    return resp  # type: ignore[return-value]


@require("admin")
async def oidc_reauth(request: web.Request) -> web.Response:
    """Send a signed-in OIDC user through the provider again to confirm a sensitive action (#654)."""
    ctx = request.app[CTX]
    auth = ctx.auth
    p = request[PRINCIPAL]
    action = request.query.get("action", "")
    if action not in REAUTH_ACTIONS:
        raise ApiError(422, "invalid", "unknown action")
    if auth.reauth_mode(p) != "oidc":
        raise ApiError(403, "forbidden", "this sign-in is not an OpenID Connect one")
    try:
        url, binder = await auth.oidc.start(request, {"session": p.session_hash, "user_id": p.user_id, "action": action})
    except OidcError as e:
        raise _to_settings(e.code, request) from None
    resp = web.HTTPFound(url)
    resp.set_cookie(BINDER_COOKIE, binder, max_age=int(STATE_TTL), httponly=True, samesite="Lax",
                    secure=auth.is_https(request), path=auth.prefix(request) or "/")
    resp.headers["Cache-Control"] = "no-store"
    raise resp


@public_open
async def oidc_start(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    svc = ctx.auth.oidc
    address = ctx.auth.client_ip(request)
    wait = ctx.auth.throttle.retry_after("oidc", address)
    if wait > 0:
        raise ApiError(429, "throttled", "too many failed sign-ins; try again later", headers={"Retry-After": str(int(wait) + 1)})
    try:
        url, binder = await svc.start(request)
    except OidcError as e:
        if e.detail:  # a failure served from the negative cache was audited when it happened
            ctx.settings.audit("system", "oidc_start_failed", e.detail[:200], address)
        raise _to_login(e.code, request) from None
    resp = web.HTTPFound(url)
    resp.set_cookie(BINDER_COOKIE, binder, max_age=int(STATE_TTL), httponly=True, samesite="Lax",
                    secure=ctx.auth.is_https(request), path=ctx.auth.prefix(request) or "/")
    resp.headers["Cache-Control"] = "no-store"
    raise resp


@public_open
async def oidc_callback(request: web.Request) -> web.Response:
    from ttywall.web.api_auth import set_session_cookie

    ctx = request.app[CTX]
    auth = ctx.auth
    address = auth.client_ip(request)
    wait = auth.throttle.retry_after("oidc", address)
    if wait > 0:
        raise ApiError(429, "throttled", "too many failed sign-ins; try again later", headers={"Retry-After": str(int(wait) + 1)})
    state = request.query.get("state", "")
    again = (auth.oidc._pending.get(state) or {}).get("reauth") if state else None
    try:
        row, raw = await auth.oidc.finish(request)
    except OidcError as e:
        auth.count_failure("oidc")
        auth.throttle.fail("oidc", address)
        ctx.settings.audit("system", "oidc_reauth_failed" if again else "oidc_login_failed", f"{e.code}: {e.detail[:200]}", address)
        raise (_to_settings(e.code, request) if again else _to_login(e.code, request)) from None
    auth.throttle.ok("oidc", address)
    if again:
        raise _to_settings("done", request)
    old = request.cookies.get(COOKIE)
    if old:  # no session fixation
        auth.delete_session(old)
    resp = web.HTTPFound(_ROOT)
    resp.del_cookie(BINDER_COOKIE, path=auth.prefix(request) or "/")
    resp.headers["Cache-Control"] = "no-store"
    set_session_cookie(resp, request, raw)
    raise resp


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/auth/oidc/start", oidc_start)
    app.router.add_get(prefix + "/auth/oidc/callback", oidc_callback)
    app.router.add_get(prefix + "/auth/oidc/reauth", oidc_reauth)
