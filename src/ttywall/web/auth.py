"""Authentication and authorisation for the web interface and the management API.

What other parts (M8 display API, later milestones) reuse:

* ``@require(level)``: a handler needs a signed-in principal with ``read`` | ``control`` | ``admin``.
  A handler with no marker at all is treated as ``admin`` (default deny), pages included; only the probes
  (``/livez``, ``/readyz``, ``/metrics``), ``/static/`` and the router's 404/405 go unchecked.
* ``@public`` / ``@public_open``: no principal needed. ``@public`` (gated) answers 403 ``setup_required``
  while the first-run default password is unchanged (pairing and the display stream use it);
  ``@public_open`` is for sign-in itself.
* ``request[PRINCIPAL]``: the ``Principal`` (or None on public routes).
* ``ApiError``: raise it for a JSON error ``{"error": {"code", "message"}}``.
* ``read_json(request)``: size-limited JSON object body.
* ``client_ip(request)``, ``AuthService`` (users, sessions, throttle, first run).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import logging
import math
import secrets
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from aiohttp import web

from ttywall import hamode
from ttywall.config import ConfigError
from ttywall.web import passwords

log = logging.getLogger("ttywall.web.auth")

COOKIE = "ttywall_session"
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
LEVELS = ("read", "control", "admin")
ROLE_SCOPES = {"viewer": frozenset({"read", "control"}), "admin": frozenset(LEVELS)}
TOKEN_SCOPES = {"read": frozenset({"read"}), "control": frozenset({"read", "control"}), "admin": frozenset(LEVELS)}
IDLE_TIMEOUT = 7 * 86400.0
ABSOLUTE_TIMEOUT = 30 * 86400.0
MAX_BODY = 1024 * 1024
HASH_CONCURRENCY = 2  # scrypt calls at once (each needs 32 MiB): a burst of logins cannot exhaust memory
DEFAULT_ADMIN = "admin"
DEFAULT_PASSWORD = "admin"  # the owner's first-run decision (14.2): shown on the login page until changed
PENDING_KEY = "default_admin_pending"  # meta row: user id of the admin still on the default password

PUBLIC = "public"


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, *, headers: dict[str, str] | None = None,
                 field: str | None = None) -> None:
        super().__init__(message)
        self.field = field  # the refused setting's name (a dotted path such as keyboard.idle), when one is known
        self.status, self.code, self.message, self.headers = status, code, message, headers or {}
        self.refs: list[Any] | None = None  # in_use: where a source is used

    def response(self) -> web.Response:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.refs is not None:
            err["references"] = self.refs
        if self.field:
            err["field"] = self.field
        return web.json_response({"error": err}, status=self.status, headers=self.headers)


def require(level: str = "read", *, allow_must_change: bool = False):
    """Mark a handler: needs a principal with this scope (``read`` < ``control`` < ``admin``)."""
    assert level in LEVELS

    def deco(fn):
        fn.auth_level = level
        fn.allow_must_change = allow_must_change
        return fn

    return deco


def public(fn):
    """No sign-in needed, but off while the first-run default password is unchanged (M8 pairing, display stream)."""
    fn.auth_level, fn.gated, fn.allow_must_change = PUBLIC, True, True
    return fn


def public_open(fn):
    """No sign-in needed, never gated (sign-in itself, login page)."""
    fn.auth_level, fn.gated, fn.allow_must_change = PUBLIC, False, True
    return fn


@dataclass(frozen=True)
class Principal:
    kind: str  # "session" | "token" | "mcp" (an API token used over /mcp, #274)
    name: str
    role: str  # "admin" | "viewer" ("admin"/"viewer" derived from the scope for tokens)
    scopes: frozenset[str]
    user_id: int | None = None
    must_change: bool = False
    session_hash: str | None = None
    csrf: str | None = None
    token_id: int | None = None  # of an API token (names are not unique)

    def allows(self, level: str) -> bool:
        return level in self.scopes

    @property
    def is_admin(self) -> bool:
        return "admin" in self.scopes

    @property
    def actor(self) -> str:
        if self.kind == "session":
            return self.name
        return f"{'mcp' if self.kind == 'mcp' else 'token'}:{self.name}"

    @property
    def via(self) -> str:
        """What a command is stamped with: "mcp" or "web"."""
        return "mcp" if self.kind == "mcp" else "web"


PRINCIPAL = web.RequestKey("principal", Principal)


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def csrf_for(session_id: str) -> str:
    """The session's CSRF token: derived from the (secret) session id, so it is never stored."""
    key = hashlib.sha256(session_id.encode()).digest()
    return hmac.new(key, b"ttywall-csrf-v1", hashlib.sha256).hexdigest()


class Throttle:
    """Failed logins counted per user name and per address; the delay grows to 30 s; never a lock-out."""

    MAX_ENTRIES = 10_000

    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock = clock
        self._users: dict[str, tuple[int, float]] = {}
        self._addrs: dict[str, tuple[int, float]] = {}

    @staticmethod
    def delay(count: int) -> float:
        return 0.0 if count <= 3 else float(min(30, 2 ** (count - 3)))

    def _wait(self, table: dict[str, tuple[int, float]], key: str, offset: int) -> float:
        n, last = table.get(key, (0, 0.0))
        return max(0.0, last + self.delay(n - offset) - self.clock())

    def retry_after(self, user: str, addr: str) -> float:
        return max(self._wait(self._users, user, 0), self._wait(self._addrs, addr, 6))

    def fail(self, user: str, addr: str) -> None:
        now = self.clock()
        for table, key in ((self._users, user), (self._addrs, addr)):
            if len(table) >= self.MAX_ENTRIES and key not in table:
                for k in [k for k, (_, t) in table.items() if now - t > 3600] or [next(iter(table))]:
                    table.pop(k, None)
            n, _ = table.get(key, (0, 0.0))
            table[key] = (n + 1, now)

    def ok(self, user: str, addr: str) -> None:
        self._users.pop(user, None)
        self._addrs.pop(addr, None)


class AuthService:
    def __init__(self, settings: Any, *, clock: Callable[[], float] = time.time,
                 trusted_proxies: tuple[str, ...] = (), allowed_hosts: tuple[str, ...] = (), idle_timeout: float = IDLE_TIMEOUT,
                 absolute_timeout: float = ABSOLUTE_TIMEOUT, ha: hamode.HaMode = hamode.OFF) -> None:
        self.settings = settings
        self.db = settings.db
        self.clock = clock
        self._timeouts = (idle_timeout, absolute_timeout)
        # set by the app to follow general.session_idle_days / session_absolute_days (#70); else the fixed values
        self.timeouts_getter: Callable[[], tuple[float, float]] | None = None
        self.throttle = Throttle(clock)
        #: (session hash, action) -> expiry: a fresh provider sign-in done for a sensitive action (OIDC users), memory only
        self.reauth_grants: dict[tuple[str, str], float] = {}
        from ttywall.web.oidc import OidcService

        self.oidc = OidcService(self)  # 14.4: off until general.oidc.enabled; conf_getter set by the app
        self.failures: dict[str, int] = {}  # kind -> failed attempts since start (ttywall_auth_failures_total)
        self.allowed_hosts = frozenset(h.lower().rstrip(".") for h in allowed_hosts)
        self._hash_sem: asyncio.Semaphore | None = None
        self.ha = ha
        self._ingress_key = secrets.token_bytes(32)  # CSRF tokens of ingress requests (no cookie, no session row)
        # settings.general.proxy_signin (14.4), set by the app; None = off
        self.proxy_signin_getter: Callable[[], Any] | None = None
        self._proxy_denied: dict[str, float] = {}  # user -> last audit time of a refusal
        try:
            self.trusted = [ipaddress.ip_network(p, strict=False) for p in trusted_proxies]
            # only the configured proxies may vouch for a sign-in header (never the ingress peer: it sends X-Remote-User-*)
            self.proxy_nets = list(self.trusted)
            # Home Assistant: the Supervisor's ingress proxy is a trusted proxy (X-Ingress-Path, X-Forwarded-*)
            self.ingress_nets = [ipaddress.ip_network(p, strict=False) for p in ha.ingress_peers] if ha.enabled else []
            self.trusted += self.ingress_nets
        except ValueError as e:
            raise ConfigError(f"trusted_proxies: {e}") from None
        self._pending: tuple[float, bool] = (0.0, False)  # (checked at monotonic time, value)
        self.setup_pending = self._read_pending() is not None

    @property
    def setup_pending(self) -> bool:
        """The default administrator password is unchanged. Re-read from the database every 2 s, so that
        ``ttywall users reset-password`` (another process) takes effect on a running server."""
        now = time.monotonic()
        if now - self._pending[0] > 2.0:
            self._pending = (now, self._read_pending() is not None)
        return self._pending[1]

    @setup_pending.setter
    def setup_pending(self, value: bool) -> None:
        self._pending = (time.monotonic(), bool(value))

    # ---- first run ---------------------------------------------------------------

    def _read_pending(self) -> int | None:
        v = self.settings.meta(PENDING_KEY)
        return int(v) if v else None

    @property
    def idle_timeout(self) -> float:
        return (self.timeouts_getter or (lambda: self._timeouts))()[0]

    @property
    def absolute_timeout(self) -> float:
        return (self.timeouts_getter or (lambda: self._timeouts))()[1]

    def bootstrap(self, *, admin_password: str | None = None, admin_password_file: str | None = None) -> None:
        """Create the administrator when the store has no user (14.2). Logs a warning at every start while
        the default password is unchanged."""
        if self.ha.enabled and not (admin_password or admin_password_file):
            # app mode (5.4): no first-run admin/admin, or whoever finds the direct port first would claim it.
            # Home Assistant administrators sign in through the panel; they create local users for the direct port.
            log.info("Home Assistant app mode: no default administrator is created (sign in through the panel)")
            self.setup_pending = False
            return
        if self.db.one("SELECT 1 FROM users LIMIT 1") is None:
            preset = admin_password
            if admin_password_file:
                try:
                    with open(admin_password_file, encoding="utf-8") as f:
                        preset = f.read().rstrip("\r\n")
                except OSError as e:
                    raise ConfigError(f"cannot read TTYWALL_ADMIN_PASSWORD_FILE: {e.strerror}") from None
            if preset is not None and preset == "":
                raise ConfigError("the preset administrator password is empty")
            if preset and len(preset) < passwords.MIN_LENGTH:
                log.warning("the preset administrator password is shorter than %d characters", passwords.MIN_LENGTH)
            pw = preset or DEFAULT_PASSWORD
            default = preset is None
            uid = self.db.execute(
                "INSERT INTO users (name, password_hash, role, must_change, created) VALUES (?,?,?,?,?)",
                (DEFAULT_ADMIN, passwords.hash_password(pw), "admin", 1 if default else 0, self.clock())).lastrowid
            if default:
                self.settings._set_meta(PENDING_KEY, str(uid))
            self.settings.audit("system", "user_created", DEFAULT_ADMIN)
            log.info("created the administrator %r (%s)", DEFAULT_ADMIN,
                     "default password" if default else "password preset by the environment")
        pending = self._read_pending()
        self.setup_pending = pending is not None
        if self.setup_pending:
            log.warning("the administrator %r still has the DEFAULT password: sign in and change it. Display pairing "
                        "and the API stay disabled until then (set TTYWALL_ADMIN_PASSWORD[_FILE] to avoid this)",
                        DEFAULT_ADMIN)

    def _clear_pending(self, user_id: int) -> None:
        if self._read_pending() == user_id:
            self.db.execute("DELETE FROM meta WHERE key=?", (PENDING_KEY,))
            self.setup_pending = False
            log.info("the default administrator password was changed: pairing and the API are enabled")

    # ---- client address ----------------------------------------------------------

    def peer_trusted(self, request: web.Request) -> bool:
        try:
            ip = ipaddress.ip_address(request.remote or "")
        except ValueError:
            return False
        return any(ip in n for n in self.trusted)

    def request_host(self, request: web.Request) -> str:
        """The host name the request was addressed to (no port, lower case); a trusted proxy's
        ``X-Forwarded-Host`` is believed."""
        h = request.headers.get("Host", "")
        if self.peer_trusted(request) and request.headers.get("X-Forwarded-Host"):
            h = request.headers["X-Forwarded-Host"].split(",")[0]
        h = h.strip().lower()
        if h.startswith("["):
            return h[1:].split("]", 1)[0]
        return h.rsplit(":", 1)[0] if h.count(":") == 1 else h

    def host_allowed_for_default_login(self, request: web.Request) -> bool:
        """While the default password is unchanged (first run) a name that an attacker's DNS can point at the
        server (DNS rebinding) must not be able to sign in: only an IP literal, ``localhost`` or a host name
        listed in ``TTYWALL_ALLOWED_HOSTS``. Always true once the password was changed."""
        if not self.setup_pending:
            return True
        h = self.request_host(request).rstrip(".")
        if h == "localhost" or h in self.allowed_hosts:
            return True
        try:
            ipaddress.ip_address(h.split("%", 1)[0])
            return True
        except ValueError:
            return False

    def client_ip(self, request: web.Request) -> str:
        peer = request.remote or "-"
        if not self.peer_trusted(request):
            return peer
        for part in reversed([p.strip() for p in request.headers.get("X-Forwarded-For", "").split(",") if p.strip()]):
            try:
                ip = ipaddress.ip_address(part)
            except ValueError:
                break
            if not any(ip in n for n in self.trusted):
                return str(ip)
        return peer

    def is_ingress(self, request: web.Request) -> bool:
        """The TCP peer is the Home Assistant Supervisor's ingress proxy (app mode only)."""
        if not self.ha.enabled:
            return False
        try:
            ip = ipaddress.ip_address(request.remote or "")
        except ValueError:
            return False
        return any(ip in n for n in self.ingress_nets)

    def ingress_principal(self, request: web.Request) -> Principal | None:
        """14.3: sign in from ``X-Remote-User-*``, believed only from the ingress peer. The user is linked by
        the Home Assistant user id (``identities``); the role is re-evaluated at every visit."""
        if not self.is_ingress(request):
            return None
        subject = request.headers.get("X-Remote-User-Id", "").strip()
        name = request.headers.get("X-Remote-User-Name", "").strip()
        if not subject or not name or len(subject) > 128 or len(name) > 128:
            return None
        want = "admin" if (not self.ha.admins or name.lower() in self.ha.admins) else "viewer"
        row = self.db.one("SELECT u.* FROM identities i JOIN users u ON u.id=i.user_id "
                          "WHERE i.provider='home-assistant' AND i.subject=?", (subject,))
        if row is None:
            row = self._create_ha_user(subject, name, want, self.client_ip(request))
        elif row["role"] != want:
            if want == "viewer" and row["role"] == "admin" and self.db.one(
                    "SELECT 1 FROM users WHERE role='admin' AND disabled=0 AND id<>? LIMIT 1", (row["id"],)) is None:
                want = "admin"  # the last active administrator is never demoted
            if want != row["role"]:
                self.db.execute("UPDATE users SET role=? WHERE id=?", (want, row["id"]))
                self.settings.audit("system", "role_changed", f"{row['name']}: {want}")
                row = self.db.one("SELECT * FROM users WHERE id=?", (row["id"],))
        if row["disabled"]:
            return None
        now = self.clock()
        if row["last_login"] is None or now - row["last_login"] > 300:
            self.db.execute("UPDATE users SET last_login=? WHERE id=?", (now, row["id"]))
        csrf = hmac.new(self._ingress_key, f"ha:{row['id']}".encode(), hashlib.sha256).hexdigest()
        return Principal("session", row["name"], row["role"], ROLE_SCOPES.get(row["role"], frozenset({"read"})),
                         row["id"], False, None, csrf)

    def _proxy_conf(self) -> dict | None:
        try:
            c = self.proxy_signin_getter() if self.proxy_signin_getter else None
        except Exception:  # noqa: BLE001 - a broken getter must not open or break sign-in
            return None
        if not isinstance(c, dict) or c.get("enabled") is not True or not c.get("user_header"):
            return None
        return c

    def proxy_peer(self, request: web.Request) -> bool:
        """The TCP peer is inside TTYWALL_TRUSTED_PROXIES (the Home Assistant ingress peer does not count)."""
        try:
            ip = ipaddress.ip_address(request.remote or "")
        except ValueError:
            return False
        return any(ip in n for n in self.proxy_nets)

    def proxy_principal(self, request: web.Request) -> Principal | None:
        """14.4: sign in from the authenticating proxy's user and groups headers, believed only from a trusted
        proxy peer. Users are linked by the header value (``identities``, provider ``proxy``); the role comes from
        the groups at every request. No matching group: no sign-in (the request is then judged as if unauthenticated)."""
        conf = self._proxy_conf()
        if conf is None or not self.proxy_peer(request):
            return None
        if len(request.headers.getall(conf["user_header"], [])) != 1:
            return None  # absent, or repeated (ambiguous)
        name = request.headers[conf["user_header"]].strip()
        if not name or len(name) > 128 or not name.isprintable():
            return None
        groups_header = conf.get("groups_header") or ""
        sep = conf.get("groups_separator") or ","
        got = request.headers.getall(groups_header, []) if groups_header else []
        groups = {g.strip().lower() for v in got for g in v.split(sep) if g.strip()}
        want = None
        if groups & {str(g).lower() for g in conf.get("admin_groups") or ()}:
            want = "admin"
        elif groups & {str(g).lower() for g in conf.get("viewer_groups") or ()}:
            want = "viewer"
        if want is None:
            now = self.clock()
            if len(self._proxy_denied) >= 1000:  # forget old refusals so new names are audited again
                self._proxy_denied = {k: t for k, t in self._proxy_denied.items() if now - t <= 600}
            if now - self._proxy_denied.get(name, -1e9) > 600 and len(self._proxy_denied) < 1000:
                self._proxy_denied[name] = now
                self.settings.audit("system", "proxy_login_refused", f"{name[:128]}: no mapped group",
                                    self.client_ip(request))
            self.count_failure("proxy")
            return None
        row = self.db.one("SELECT u.* FROM identities i JOIN users u ON u.id=i.user_id "
                          "WHERE i.provider='proxy' AND i.subject=?", (name,))
        if row is None:
            row = self._create_proxy_user(name, want, self.client_ip(request))
        elif row["role"] != want:
            if want == "viewer" and row["role"] == "admin" and self.db.one(
                    "SELECT 1 FROM users WHERE role='admin' AND disabled=0 AND id<>? LIMIT 1", (row["id"],)) is None:
                want = "admin"  # the last active administrator is never demoted
            if want != row["role"]:
                self.db.execute("UPDATE users SET role=? WHERE id=?", (want, row["id"]))
                self.settings.audit("system", "role_changed", f"{row['name']}: {want} (proxy)")
                row = self.db.one("SELECT * FROM users WHERE id=?", (row["id"],))
        if row["disabled"]:
            return None
        now = self.clock()
        if row["last_login"] is None or now - row["last_login"] > 300:
            self.db.execute("UPDATE users SET last_login=? WHERE id=?", (now, row["id"]))
        csrf = hmac.new(self._ingress_key, f"proxy:{row['id']}".encode(), hashlib.sha256).hexdigest()
        return Principal("session", row["name"], row["role"], ROLE_SCOPES.get(row["role"], frozenset({"read"})),
                         row["id"], False, None, csrf)

    def _create_proxy_user(self, subject: str, role: str, address: str) -> Any:
        """A user with no usable password, linked to the header value. A local user of the same name is never
        taken over: the new one gets a suffixed name."""
        uname, n = subject, 1
        while self.user_by_name(uname) is not None:
            n += 1
            uname = f"{subject}@proxy" if n == 2 else f"{subject}@proxy{n - 1}"
        with self.db.transaction():
            uid = self.db.execute("INSERT INTO users (name, password_hash, role, must_change, created) "
                                  "VALUES (?,NULL,?,0,?)", (uname, role, self.clock())).lastrowid
            self.db.execute("INSERT INTO identities (provider, subject, user_id) VALUES ('proxy',?,?)", (subject, uid))
        self.settings.audit("system", "user_created", f"{uname} (proxy header)", address)
        return self.db.one("SELECT * FROM users WHERE id=?", (uid,))

    def _create_ha_user(self, subject: str, name: str, role: str, address: str) -> Any:
        """A user with no usable password, linked to the Home Assistant user id. A local user of the same name is
        never taken over: the new one gets a suffixed name."""
        uname, n = name, 1
        while self.user_by_name(uname) is not None:
            n += 1
            uname = f"{name}@ha" if n == 2 else f"{name}@ha{n - 1}"
        with self.db.transaction():
            uid = self.db.execute("INSERT INTO users (name, password_hash, role, must_change, created) "
                                  "VALUES (?,NULL,?,0,?)", (uname, role, self.clock())).lastrowid
            self.db.execute("INSERT INTO identities (provider, subject, user_id) VALUES ('home-assistant',?,?)",
                            (subject, uid))
        self.settings.audit("system", "user_created", f"{uname} (Home Assistant)", address)
        return self.db.one("SELECT * FROM users WHERE id=?", (uid,))

    def is_https(self, request: web.Request) -> bool:
        if request.scheme == "https":
            return True
        return self.peer_trusted(request) and request.headers.get("X-Forwarded-Proto", "").lower() == "https"

    def prefix(self, request: web.Request) -> str:
        """Path prefix the application is served under (reverse proxy sub-path, ingress); "" at the root.
        Only believed from a trusted proxy."""
        if not self.peer_trusted(request):
            return ""
        p = request.headers.get("X-Forwarded-Prefix") or request.headers.get("X-Ingress-Path") or ""
        p = "/" + p.strip("/") if p.strip("/") else ""
        return p if all(c.isalnum() or c in "/-_.~" for c in p) else ""

    # ---- password hashing (scrypt needs 32 MiB and ~0.1 s per call: bounded, off the event loop) ----------

    def _sem(self) -> asyncio.Semaphore:
        if self._hash_sem is None:
            self._hash_sem = asyncio.Semaphore(HASH_CONCURRENCY)
        return self._hash_sem

    async def _verify(self, password: str, stored: str | None) -> bool:
        async with self._sem():
            return await asyncio.to_thread(passwords.verify_password, password, stored)

    async def _hash(self, password: str) -> str:
        async with self._sem():
            return await asyncio.to_thread(passwords.hash_password, password)

    # ---- users and sessions --------------------------------------------------------

    def user_by_name(self, name: str):
        return self.db.one("SELECT * FROM users WHERE name=?", (name,))

    def count_failure(self, kind: str) -> None:
        self.failures[kind] = self.failures.get(kind, 0) + 1

    async def login(self, name: str, password: str, address: str) -> tuple[Any, str]:
        """Check the credentials (throttled); returns (user row, new raw session id)."""
        key = name[:128]
        wait = self.throttle.retry_after(key, address)
        if wait > 0:
            raise ApiError(429, "throttled", "too many failed sign-ins; try again later",
                           headers={"Retry-After": str(math.ceil(wait))})
        row = self.user_by_name(name)
        usable = row is not None and not row["disabled"]
        # charged BEFORE the (slow, off-loop) check, so concurrent guesses see each other; a success clears it
        self.throttle.fail(key, address)
        ok = await self._verify(password, row["password_hash"] if usable else None)
        if not (usable and ok):
            self.count_failure("login")
            self.settings.audit(key, "login_failed", None, address)
            raise ApiError(401, "invalid_credentials", "wrong user name or password")
        self.throttle.ok(key, address)
        if passwords.needs_rehash(row["password_hash"]):
            new = await self._hash(password)
            self.db.execute("UPDATE users SET password_hash=? WHERE id=?", (new, row["id"]))
        self.db.execute("UPDATE users SET last_login=? WHERE id=?", (self.clock(), row["id"]))
        self.settings.audit(name, "login", None, address)
        return row, self.create_session(row["id"], address)

    def create_session(self, user_id: int, address: str) -> str:
        raw = secrets.token_urlsafe(32)  # 256 bits
        now = self.clock()
        self.db.execute("DELETE FROM sessions WHERE expires < ?", (now,))
        self.db.execute("INSERT INTO sessions (id_hash, user_id, csrf_hash, created, expires, address) "
                        "VALUES (?,?,NULL,?,?,?)", (_sha(raw), user_id, now, now + self.idle_timeout, address))
        return raw

    def delete_session(self, raw: str) -> None:
        self.db.execute("DELETE FROM sessions WHERE id_hash=?", (_sha(raw),))

    def delete_user_sessions(self, user_id: int) -> None:
        self.db.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    def session_principal(self, raw: str) -> Principal | None:
        h = _sha(raw)
        r = self.db.one("SELECT s.created, s.expires, u.id, u.name, u.role, u.must_change, u.disabled FROM sessions s "
                        "JOIN users u ON u.id = s.user_id WHERE s.id_hash=?", (h,))
        if r is None:
            return None
        now = self.clock()
        if r["expires"] < now or now > r["created"] + self.absolute_timeout or r["disabled"]:
            self.db.execute("DELETE FROM sessions WHERE id_hash=?", (h,))
            return None
        new_exp = min(now + self.idle_timeout, r["created"] + self.absolute_timeout)
        if abs(new_exp - r["expires"]) > 60:  # extends on use; also shortens it after a lower time-out setting
            self.db.execute("UPDATE sessions SET expires=? WHERE id_hash=?", (new_exp, h))
        scopes = ROLE_SCOPES.get(r["role"], frozenset({"read"}))
        return Principal("session", r["name"], r["role"], scopes, r["id"], bool(r["must_change"]), h, csrf_for(raw))

    def token_principal(self, token: str) -> Principal | None:
        r = self.db.one("SELECT t.id, t.name, t.scope, t.expires, t.last_used, t.user_id, u.role, u.disabled "
                        "FROM api_tokens t LEFT JOIN users u ON u.id = t.user_id WHERE t.token_hash=?", (_sha(token),))
        if r is None:
            return None
        now = self.clock()
        if r["expires"] is not None and r["expires"] < now:
            return None
        if r["user_id"] is not None and (r["role"] is None or r["disabled"]):
            return None  # the owner was disabled (or is gone): its tokens stop working with it
        if r["last_used"] is None or now - r["last_used"] > 60:
            self.db.execute("UPDATE api_tokens SET last_used=? WHERE id=?", (now, r["id"]))
        scopes = TOKEN_SCOPES.get(r["scope"], frozenset())
        if r["user_id"] is not None:  # never more than the owner's role allows now (a demoted admin's tokens)
            scopes = scopes & ROLE_SCOPES.get(r["role"], frozenset({"read"}))
        if not scopes:
            return None
        return Principal("token", r["name"], "admin" if "admin" in scopes else "viewer", scopes, token_id=r["id"])

    def principal(self, request: web.Request) -> Principal | None:
        """Session cookie first, then ``Authorization: Bearer <api token>``. Tokens are refused while the
        default password is unchanged (the API is off)."""
        ing = self.ingress_principal(request)
        if ing is not None:
            return ing
        prx = self.proxy_principal(request)
        if prx is not None:
            return prx
        raw = request.cookies.get(COOKIE)
        if raw:
            p = self.session_principal(raw)
            if p is not None:
                return p
        auth = request.headers.get("Authorization", "")
        if auth[:7].lower() == "bearer " and not self.setup_pending:
            p = self.token_principal(auth[7:].strip())
            if p is None:
                self.count_failure("token")
            return p
        return None

    def reauth_mode(self, p: Principal) -> str:
        """How this principal confirms a sensitive action: ``password`` (local user), ``ingress`` (Home Assistant
        signs it in on every request: nothing to ask), ``oidc`` (a fresh sign-in at the provider, #654), ``proxy``
        (no way: a local administrator does it) or ``refused`` (tokens and the like)."""
        if p.kind != "session" or p.user_id is None:
            return "refused"
        rows = self.db.query("SELECT u.password_hash, i.provider FROM users u LEFT JOIN identities i ON i.user_id=u.id "
                           "WHERE u.id=?", (p.user_id,))
        if any(r["password_hash"] is not None for r in rows):
            return "password"
        providers = {r["provider"] for r in rows if r["provider"]}
        if p.session_hash is None:  # signed in per request: by the proxy header or by Home Assistant ingress
            # which of the two made this principal (a user could carry both identities): its CSRF derivation says
            def made_by(kind: str) -> bool:
                want = hmac.new(self._ingress_key, f"{kind}:{p.user_id}".encode(), hashlib.sha256).hexdigest()
                return isinstance(p.csrf, str) and hmac.compare_digest(p.csrf, want)
            if made_by("proxy"):
                return "proxy"
            if made_by("ha") and "home-assistant" in providers:
                return "ingress"
            return "refused"
        if any(x.startswith("oidc:") for x in providers):
            return "oidc"
        return "password"

    def needs_no_reauth(self, p: Principal) -> bool:
        """True for a Home Assistant ingress principal whose user has no local password (14.3)."""
        return self.reauth_mode(p) == "ingress"

    def reauth_left(self, p: Principal, action: str) -> int:
        """Seconds a provider confirmation for this session and action is still good (0: none)."""
        exp = self.reauth_grants.get((p.session_hash or "", action), 0.0)
        return max(0, int(exp - self.clock()))

    def grant_reauth(self, session_hash: str, action: str, window: float) -> None:
        now = self.clock()
        for k in [k for k, v in self.reauth_grants.items() if v < now]:
            del self.reauth_grants[k]
        self.reauth_grants[(session_hash, action)] = now + window

    async def reauthenticate(self, p: Principal, password: Any, address: str, action: str | None = None, *,
                             consume: bool = True) -> None:
        """Ask a signed-in user to confirm a sensitive action (backup download, restore). A local user gives the
        password again (throttled like sign-in); an API token is refused. A Home Assistant ingress user has no
        password of its own (Home Assistant signed it in, for every request): nothing to ask, the action is audited.
        An OIDC user must have signed in at the provider again for this ``action`` (single use unless ``consume`` is
        false, bounded window, tied to the session); a trusted-proxy user cannot confirm."""
        if p.user_id is None:
            raise ApiError(403, "forbidden", "this needs a signed-in user: it asks for the password")
        mode = self.reauth_mode(p)
        if mode == "ingress":
            self.settings.audit(p.name, "reauth_ingress", None, address)
            return
        if mode == "proxy":
            self.settings.audit(p.name, "reauth_refused", "proxy", address)
            raise ApiError(403, "local_admin_required", "your sign-in comes from the proxy and has no password: "
                           "a local administrator has to do this")
        if mode == "oidc":
            key = (p.session_hash or "", action or "")
            exp = self.reauth_grants.get(key, 0.0)
            if not action or exp < self.clock():
                self.reauth_grants.pop(key, None)
                raise ApiError(403, "reauth_required", "confirm by signing in again at the identity provider")
            if consume:
                del self.reauth_grants[key]
            self.settings.audit(p.name, "reauth_oidc", action, address)
            return
        if not isinstance(password, str) or not password:
            raise ApiError(403, "password_required", "enter your password to confirm")
        key = p.name[:128]
        wait = self.throttle.retry_after(key, address)
        if wait > 0:
            raise ApiError(429, "throttled", "too many failed attempts; try again later",
                           headers={"Retry-After": str(math.ceil(wait))})
        row = self.db.one("SELECT password_hash FROM users WHERE id=?", (p.user_id,))
        self.throttle.fail(key, address)
        if row is None or not await self._verify(password, row["password_hash"]):
            self.count_failure("password")
            self.settings.audit(p.name, "reauth_failed", None, address)
            raise ApiError(403, "wrong_password", "the password is wrong")
        self.throttle.ok(key, address)

    async def change_password(self, p: Principal, current: str, new: str, address: str) -> str:
        """Returns the raw id of a fresh session (all earlier sessions of the user are gone)."""
        if p.user_id is None:
            raise ApiError(403, "forbidden", "not a user session")
        key = p.name[:128]
        wait = self.throttle.retry_after(key, address)
        if wait > 0:
            raise ApiError(429, "throttled", "too many failed attempts; try again later",
                           headers={"Retry-After": str(math.ceil(wait))})
        row = self.db.one("SELECT password_hash FROM users WHERE id=?", (p.user_id,))
        self.throttle.fail(key, address)  # charged before the check (concurrent guesses), cleared on success
        if row is None or not await self._verify(current, row["password_hash"]):
            self.count_failure("password")
            raise ApiError(403, "wrong_password", "the current password is wrong")
        self.throttle.ok(key, address)
        if not (passwords.MIN_LENGTH <= len(new) <= passwords.MAX_LENGTH):
            raise ApiError(422, "weak_password", f"the new password needs at least {passwords.MIN_LENGTH} characters")
        if new == current or new == DEFAULT_PASSWORD:
            raise ApiError(422, "weak_password", "choose a different password")
        h = await self._hash(new)
        with self.db.transaction():
            self.db.execute("UPDATE users SET password_hash=?, must_change=0 WHERE id=?", (h, p.user_id))
            self.delete_user_sessions(p.user_id)
        self._clear_pending(p.user_id)
        self.settings.audit(p.name, "password_change", None, address)
        return self.create_session(p.user_id, address)


# ---- request checks ----------------------------------------------------------------


def cross_site_reason(auth: AuthService, request: web.Request) -> str | None:
    """Why a state-changing request looks cross-site, or None. ``Sec-Fetch-Site`` decides when the browser
    sends it, else ``Origin`` is compared with the host."""
    sfs = request.headers.get("Sec-Fetch-Site")
    if sfs is not None:
        return None if sfs.lower() in ("same-origin", "none") else f"Sec-Fetch-Site is {sfs[:20]!r}"
    origin = request.headers.get("Origin")
    if origin is None or auth.is_ingress(request):  # ingress: the proxy's host is not the page's
        return None
    try:
        host = urlsplit(origin).netloc.lower()
    except ValueError:
        return "malformed Origin"
    want = request.headers.get("Host", "").lower()
    if auth.peer_trusted(request) and request.headers.get("X-Forwarded-Host"):
        want = request.headers["X-Forwarded-Host"].split(",")[0].strip().lower()
    return None if host and host == want else "Origin does not match the host"


async def read_json(request: web.Request) -> dict[str, Any]:
    """The JSON object body (size-limited by the application); anything else is a 400/415."""
    if "json" not in request.content_type:
        raise ApiError(415, "unsupported_media_type", "the body must be JSON (Content-Type: application/json)")
    try:
        data = await request.json()
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "bad_json", "the body is not valid JSON") from None
    if not isinstance(data, dict):
        raise ApiError(400, "bad_json", "the body must be a JSON object")
    return data


def _is_page(request: web.Request) -> bool:
    return not request.path.startswith("/api/")


def _route_text(request: web.Request) -> str:
    """The route pattern (``/api/v1/hooks/{id}/{secret}``) rather than the path, so a secret in a URL never reaches
    the audit log; the path when no route matched."""
    resource = getattr(getattr(request.match_info, "route", None), "resource", None)
    canonical = getattr(resource, "canonical", None)
    return canonical if isinstance(canonical, str) and canonical else request.path


Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

UNGUARDED_PATHS = frozenset({"/livez", "/readyz", "/metrics"})  # 15.3: always open (the optional metrics token is checked by the /metrics handler)


def _unguarded(request: web.Request) -> bool:
    """Non-API routes served without any check: the probes, static files, and the router's own 404/405."""
    mi = request.match_info
    if getattr(mi, "http_exception", None) is not None:
        return True
    route = getattr(mi, "route", None)
    resource = getattr(route, "resource", None)
    if isinstance(resource, web.StaticResource):
        return True
    return isinstance(resource, web.PlainResource) and resource.canonical in UNGUARDED_PATHS


@web.middleware
async def error_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    try:
        return await handler(request)
    except ApiError as e:
        if _is_page(request):
            return web.Response(text=f"{e.status} {e.message}\n", status=e.status, headers=e.headers)
        return e.response()
    except web.HTTPRequestEntityTooLarge:
        e2 = ApiError(413, "too_large", "request body too large")
        return e2.response() if not _is_page(request) else web.Response(text="413\n", status=413)
    except web.HTTPException as e:
        if _is_page(request) or e.status < 400:
            raise
        return ApiError(e.status, {404: "not_found", 405: "method_not_allowed"}.get(e.status, "error"),
                        e.reason or "error", headers={k: v for k, v in e.headers.items()
                                                      if k.lower() == "allow"}).response()


def make_auth_middleware(auth: AuthService):
    @web.middleware
    async def auth_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
        level = getattr(handler, "auth_level", None)
        page = _is_page(request)
        if level is None and page and _unguarded(request):
            return await handler(request)  # probes, metrics, static files, 404/405: not ours to guard
        if level is None:
            level = "admin"  # default deny for any route nobody marked (API and pages alike)

        if request.method in UNSAFE_METHODS and not getattr(handler, "cross_site_ok", False):
            why = cross_site_reason(auth, request)
            if why:
                auth.settings.audit("-", "blocked_cross_site", _route_text(request)[:100], auth.client_ip(request))
                raise ApiError(403, "cross_site", f"cross-site request refused ({why})")

        p = auth.principal(request)
        request[PRINCIPAL] = p
        if level == PUBLIC:
            if getattr(handler, "gated", True) and auth.setup_pending:
                raise ApiError(403, "setup_required", "change the default administrator password first")
            return await handler(request)

        if p is None:
            if page:
                raise web.HTTPFound("login")  # pages sit one level below the application root
            raise ApiError(401, "unauthenticated", "sign in first")
        if p.must_change and not getattr(handler, "allow_must_change", False):
            if page:
                raise web.HTTPFound("password")
            raise ApiError(403, "password_change_required", "change the password first")
        if not p.allows(level):
            raise ApiError(403, "forbidden", "this needs the " + level + " role")
        if request.method in UNSAFE_METHODS and p.kind == "session":
            sent = request.headers.get("X-CSRF-Token", "")
            if not (p.csrf and hmac.compare_digest(sent.encode(), p.csrf.encode())):
                raise ApiError(403, "csrf", "missing or wrong X-CSRF-Token")
        return await handler(request)

    return auth_middleware
