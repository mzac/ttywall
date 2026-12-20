"""Displays, their API keys, and pairing (3.7, docs/wire.md section 1).

``DisplayService`` owns the ``displays`` table: one row per display, the SHA-256 of its API key (a fast hash
is right for a random 256-bit key), rotation and revocation. ``Pairing`` owns the pairing window and the
pending requests; both are memory only (a restart closes the window and forgets requests, which is safe:
nothing can be paired that an administrator did not see).

No secret is ever returned except a freshly issued key, once.
"""

from __future__ import annotations

import base64
import collections
import hashlib
import hmac
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ttywall.web.auth import ApiError

KEY_RE = re.compile(r"^ttw_([0-9a-f]{8})_([A-Za-z0-9_-]{43})$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0, O, 1, I
WINDOW_SECONDS = 600.0
REQUEST_LIFETIME = 600.0
MAX_PENDING = 10
POLL_INTERVAL = 3
PREV_KEY_GRACE = 24 * 3600.0
START_LIMIT = (6, 60.0)  # at most 6 start requests per minute and address
POLL_LIMIT = (60, 60.0)  # a poll every 3 s is 20 a minute; a few devices behind one address fit


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def new_key() -> tuple[str, str]:
    """-> (key id, key). 32 random bytes, base64url without padding (43 characters)."""
    kid = secrets.token_hex(4)
    body = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    return kid, f"ttw_{kid}_{body}"


def display_id_for(name: str) -> str:
    return name.lower()


@dataclass
class DisplayRow:
    id: str
    name: str
    key_id: str | None
    enabled: bool
    created: float
    last_seen: float | None
    last_address: str | None
    hello: dict[str, Any]
    status: dict[str, Any]
    pending_rekey: bool

    @property
    def has_key(self) -> bool:
        return self.key_id is not None

    def public(self) -> dict[str, Any]:
        """The API view: never a key or hash, only the public key id."""
        return {"id": self.id, "name": self.name, "key_id": self.key_id, "enabled": self.enabled,
                "created": self.created, "last_seen": self.last_seen, "last_address": self.last_address,
                "client": self.hello.get("client"), "hostname": self.hello.get("hostname"),
                "size": [self.hello["cols"], self.hello["rows"]] if "cols" in self.hello else None,
                "clock_skew": self.status.get("clock_skew") if isinstance(self.status.get("clock_skew"), (int, float)) else None,
                "net": self.status.get("net") if isinstance(self.status.get("net"), dict) else None,
                "temp_c": self.status.get("temp_c"), "throttled": self.status.get("throttled"),
                "health": {k: self.status[k] for k in ("cpu_pct", "mem_pct", "disk_pct", "load1", "cores", "host_uptime")
                           if k in self.status},
                "health_extra": self.status.get("health") if isinstance(self.status.get("health"), dict) else {},
                "rekey_pending": self.pending_rekey}


def _row(r: Any) -> DisplayRow:
    def js(v: str | None) -> dict[str, Any]:
        try:
            d = json.loads(v) if v else {}
        except ValueError:
            d = {}
        return d if isinstance(d, dict) else {}

    return DisplayRow(id=r["id"], name=r["name"], key_id=r["key_id"] if r["key_hash"] else None,
                      enabled=bool(r["enabled"]), created=r["created"], last_seen=r["last_seen"],
                      last_address=r["last_address"], hello=js(r["last_hello"]), status=js(r["last_status"]),
                      pending_rekey=bool(r["prev_key_hash"]))


class DisplayService:
    def __init__(self, settings: Any, clock: Callable[[], float] = time.time) -> None:
        self.settings = settings
        self.db = settings.db
        self.clock = clock
        self._listeners: list[Callable[[str], None]] = []

    # ---- change notification ----------------------------------------------------------------

    def on_change(self, cb: Callable[[str], None]) -> None:
        """``cb(display id)`` after every change made through this service (the app re-applies the
        configuration snapshot, which lists the displays)."""
        self._listeners.append(cb)

    def _changed(self, display_id: str) -> None:
        rev = int(self.settings.meta("displays_revision") or 0) + 1
        self.settings._set_meta("displays_revision", str(rev))
        for cb in list(self._listeners):
            try:
                cb(display_id)
            except Exception:  # noqa: BLE001
                pass

    # ---- reading ------------------------------------------------------------------------------

    def list(self) -> list[DisplayRow]:
        return [_row(r) for r in self.db.query("SELECT * FROM displays ORDER BY created, id")]

    def get(self, display_id: str) -> DisplayRow | None:
        r = self.db.one("SELECT * FROM displays WHERE id=?", (display_id,))
        return _row(r) if r else None

    # ---- creating -----------------------------------------------------------------------------

    @staticmethod
    def check_name(name: Any) -> str:
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise ApiError(400, "bad_name", "the name is 1-40 letters, digits, '.', '_' or '-', starting with "
                                            "a letter or digit")
        return name

    def create(self, name: str, *, actor: str = "system") -> tuple[DisplayRow, str]:
        """A new display with a new key (shown once by the caller). 409 when the name is in use."""
        name = self.check_name(name)
        kid, key = new_key()
        did = display_id_for(name)
        with self.db.transaction():
            if self.db.one("SELECT 1 FROM displays WHERE id=? OR lower(name)=lower(?)", (did, name)):
                raise ApiError(409, "name_taken", f"a display called {name!r} exists")
            self.db.execute(
                "INSERT INTO displays (id, name, key_hash, key_id, enabled, created) VALUES (?,?,?,?,1,?)",
                (did, name, hash_key(key), kid, self.clock()))
            self.settings.audit(actor, "display_created", did)
            self._changed(did)
        row = self.get(did)
        assert row is not None
        return row, key

    def issue_key(self, display_id: str, *, actor: str = "system") -> tuple[DisplayRow, str]:
        """A new key for an existing display (pairing it again after a revoke). Any old key stops working."""
        kid, key = new_key()
        with self.db.transaction():
            cur = self.db.execute(
                "UPDATE displays SET key_hash=?, key_id=?, prev_key_hash=NULL, prev_key_expires=NULL WHERE id=?",
                (hash_key(key), kid, display_id))
            if cur.rowcount == 0:
                raise ApiError(404, "not_found", "no such display")
            self.settings.audit(actor, "display_key_issued", display_id)
            self._changed(display_id)
        row = self.get(display_id)
        assert row is not None
        return row, key

    # ---- keys -----------------------------------------------------------------------------------

    def authenticate(self, key: str) -> tuple[DisplayRow, bool] | None:
        """(display, used_previous_key) for a valid key, else None. The lookup is by the hash of what was
        presented, so nothing secret is compared in a way that leaks."""
        if not isinstance(key, str) or not KEY_RE.match(key):
            return None
        h = hash_key(key)
        r = self.db.one("SELECT * FROM displays WHERE key_hash=?", (h,))
        if r is not None:
            return _row(r), False
        r = self.db.one("SELECT * FROM displays WHERE prev_key_hash=? AND prev_key_expires>?", (h, self.clock()))
        return (_row(r), True) if r is not None else None

    def key_valid(self, display_id: str, key_hash: str) -> str | None:
        """Re-check of a live session: None while it may go on, else why not ('revoked' | 'disabled')."""
        r = self.db.one("SELECT key_hash, prev_key_hash, prev_key_expires, enabled FROM displays WHERE id=?",
                        (display_id,))
        if r is None or not r["key_hash"]:
            return "revoked"
        ok = hmac.compare_digest(r["key_hash"], key_hash) or (
            r["prev_key_hash"] is not None and hmac.compare_digest(r["prev_key_hash"], key_hash)
            and (r["prev_key_expires"] or 0) > self.clock())
        if not ok:
            return "revoked"
        return None if r["enabled"] else "disabled"

    def begin_rotation(self, display_id: str, *, actor: str = "system") -> tuple[DisplayRow, str]:
        """New key becomes current; the old one keeps working until the client confirms or 24 h pass."""
        kid, key = new_key()
        with self.db.transaction():
            cur = self.db.execute(
                "UPDATE displays SET prev_key_hash=key_hash, prev_key_expires=?, key_hash=?, key_id=? "
                "WHERE id=? AND key_hash IS NOT NULL", (self.clock() + PREV_KEY_GRACE, hash_key(key), kid, display_id))
            if cur.rowcount == 0:
                raise ApiError(409, "no_key", "this display has no key to rotate")
            self.settings.audit(actor, "display_key_rotated", display_id)
            self._changed(display_id)
        row = self.get(display_id)
        assert row is not None
        return row, key

    def confirm_rotation(self, display_id: str, key_id: str) -> bool:
        """The client reports (in a status frame) the key id it now holds: the old key ends."""
        r = self.db.one("SELECT key_id, prev_key_hash FROM displays WHERE id=?", (display_id,))
        if r is None or r["key_id"] != key_id or not r["prev_key_hash"]:
            return False
        self.db.execute("UPDATE displays SET prev_key_hash=NULL, prev_key_expires=NULL WHERE id=?", (display_id,))
        self.settings.audit("display:" + display_id, "display_key_confirmed", display_id)
        self._changed(display_id)
        return True

    def revoke(self, display_id: str, *, actor: str = "system") -> None:
        with self.db.transaction():
            cur = self.db.execute("UPDATE displays SET key_hash=NULL, key_id=NULL, prev_key_hash=NULL, "
                                  "prev_key_expires=NULL WHERE id=?", (display_id,))
            if cur.rowcount == 0:
                raise ApiError(404, "not_found", "no such display")
            self.settings.audit(actor, "display_key_revoked", display_id)
            self._changed(display_id)

    def set_enabled(self, display_id: str, enabled: bool, *, actor: str = "system") -> None:
        with self.db.transaction():
            cur = self.db.execute("UPDATE displays SET enabled=? WHERE id=?", (1 if enabled else 0, display_id))
            if cur.rowcount == 0:
                raise ApiError(404, "not_found", "no such display")
            self.settings.audit(actor, "display_enabled" if enabled else "display_disabled", display_id)
            self._changed(display_id)

    def rename(self, display_id: str, name: str, *, actor: str = "system") -> None:
        name = self.check_name(name)
        with self.db.transaction():
            if self.db.one("SELECT 1 FROM displays WHERE lower(name)=lower(?) AND id<>?", (name, display_id)):
                raise ApiError(409, "name_taken", f"a display called {name!r} exists")
            cur = self.db.execute("UPDATE displays SET name=? WHERE id=?", (name, display_id))
            if cur.rowcount == 0:
                raise ApiError(404, "not_found", "no such display")
            self.settings.audit(actor, "display_renamed", display_id)
            self._changed(display_id)

    def delete(self, display_id: str, *, actor: str = "system") -> None:
        with self.db.transaction():
            cur = self.db.execute("DELETE FROM displays WHERE id=?", (display_id,))
            if cur.rowcount == 0:
                raise ApiError(404, "not_found", "no such display")
            self.settings.audit(actor, "display_deleted", display_id)
            self._changed(display_id)

    # ---- what the stream records ---------------------------------------------------------------------

    def record_seen(self, display_id: str, address: str | None, *, hello: dict | None = None,
                    status: dict | None = None) -> None:
        sets, params = ["last_seen=?"], [self.clock()]
        if address:
            sets.append("last_address=?")
            params.append(address[:100])
        if hello is not None:
            sets.append("last_hello=?")
            params.append(json.dumps(hello, separators=(",", ":"))[:4000])
        if status is not None:
            sets.append("last_status=?")
            params.append(json.dumps(status, separators=(",", ":"))[:4000])
        self.db.execute(f"UPDATE displays SET {', '.join(sets)} WHERE id=?", (*params, display_id))


# ---- pairing ---------------------------------------------------------------------------------------


@dataclass
class PairRequest:
    id: str
    code: str
    poll_hash: str
    address: str
    info: dict[str, Any]
    created: float
    expires: float
    state: str = "pending"  # pending | approved | denied
    display: dict[str, Any] | None = None
    key: str | None = field(default=None, repr=False)  # held only until the device collected it

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "code": self.code, "address": self.address, "created": self.created,
                "expires": self.expires, **{k: self.info.get(k) for k in
                                            ("hostname", "client", "cols", "rows", "term", "caps")}}


def _clean(v: Any, limit: int) -> str:
    s = v if isinstance(v, str) else ""
    return "".join(c for c in s[:limit] if c.isprintable())


class Pairing:
    def __init__(self, displays: DisplayService, clock: Callable[[], float] = time.time) -> None:
        self.displays = displays
        self.clock = clock
        self.window_until = 0.0
        self._requests: dict[str, PairRequest] = {}
        self._hits: dict[tuple[str, str], collections.deque[float]] = collections.defaultdict(collections.deque)

    # ---- the window --------------------------------------------------------------------------------

    @property
    def window_open(self) -> bool:
        return self.window_until > self.clock()

    def open_window(self, seconds: float = WINDOW_SECONDS) -> float:
        self.window_until = self.clock() + seconds
        return self.window_until

    def close_window(self) -> None:
        self.window_until = 0.0
        for r in list(self._requests.values()):
            if r.state == "pending":
                del self._requests[r.id]

    # ---- the device side ------------------------------------------------------------------------------

    def _limit(self, what: str, address: str, limit: tuple[int, float]) -> None:
        n, per = limit
        q = self._hits[(what, address)]
        now = self.clock()
        while q and q[0] <= now - per:
            q.popleft()
        if len(q) >= n:
            raise ApiError(429, "rate_limited", "too many requests", headers={"Retry-After": str(int(per))})
        q.append(now)
        if len(self._hits) > 2000:  # addresses that went quiet
            for k in [k for k, v in self._hits.items() if not v or v[-1] <= now - 3600]:
                del self._hits[k]

    def _expire(self) -> None:
        now = self.clock()
        for r in list(self._requests.values()):
            if r.expires <= now and r.state == "pending" or r.expires + 60 <= now:
                del self._requests[r.id]

    def start(self, body: dict[str, Any], address: str) -> dict[str, Any]:
        self._limit("start", address, START_LIMIT)
        self._expire()
        if not self.window_open:
            raise ApiError(403, "pairing_closed", "no pairing window is open: an administrator opens one under "
                                                  "Displays > Add display")
        if sum(1 for r in self._requests.values() if r.state == "pending") >= MAX_PENDING:
            raise ApiError(429, "rate_limited", "too many pairing requests are waiting",
                           headers={"Retry-After": "30"})
        cols, rows = body.get("cols"), body.get("rows")
        info = {"hostname": _clean(body.get("hostname"), 64), "client": _clean(body.get("client"), 64),
                "term": _clean(body.get("term"), 32),
                "cols": cols if isinstance(cols, int) and 0 < cols < 1000 else None,
                "rows": rows if isinstance(rows, int) and 0 < rows < 1000 else None,
                "caps": [c for c in (body.get("caps") if isinstance(body.get("caps"), list) else [])
                         if isinstance(c, str) and re.fullmatch(r"[a-z]{1,16}", c)][:8]}
        code = None
        used = {r.code for r in self._requests.values()}
        while code is None or code in used:
            raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
            code = raw[:4] + "-" + raw[4:]
        token = secrets.token_urlsafe(32)
        now = self.clock()
        req = PairRequest(id="p_" + secrets.token_hex(8), code=code, poll_hash=hash_key(token), address=address,
                          info=info, created=now, expires=now + REQUEST_LIFETIME)
        self._requests[req.id] = req
        return {"pairing_id": req.id, "poll_token": token, "code": code, "expires_in": int(REQUEST_LIFETIME),
                "interval": POLL_INTERVAL}

    def poll(self, pairing_id: Any, token: Any, address: str) -> dict[str, Any]:
        self._limit("poll", address, POLL_LIMIT)
        self._expire()
        req = self._requests.get(pairing_id) if isinstance(pairing_id, str) else None
        if req is None or not isinstance(token, str) or not hmac.compare_digest(req.poll_hash, hash_key(token)):
            return {"status": "expired"}  # an unknown id and a wrong token look the same
        if req.state == "pending":
            return {"status": "pending"} if req.expires > self.clock() else {"status": "expired"}
        del self._requests[req.id]
        if req.state == "denied":
            return {"status": "denied"}
        out = {"status": "approved", "display": req.display, "api_key": req.key}
        req.key = None
        return out

    # ---- the administrator side --------------------------------------------------------------------------

    def pending(self) -> list[PairRequest]:
        self._expire()
        return [r for r in self._requests.values() if r.state == "pending"]

    def approve(self, pairing_id: str, *, name: str | None = None, display_id: str | None = None,
                actor: str = "system") -> DisplayRow:
        self._expire()
        req = self._requests.get(pairing_id)
        if req is None or req.state != "pending":
            raise ApiError(404, "not_found", "no such pairing request (it may have expired)")
        if display_id:
            row, key = self.displays.issue_key(display_id, actor=actor)
        else:
            row, key = self.displays.create(name or req.info.get("hostname") or "display", actor=actor)
        req.state, req.key = "approved", key
        req.display = {"id": row.id, "name": row.name}
        req.expires = self.clock() + 120  # the device collects it within a few polls
        return row

    def deny(self, pairing_id: str) -> None:
        req = self._requests.get(pairing_id)
        if req is None or req.state != "pending":
            raise ApiError(404, "not_found", "no such pairing request")
        req.state = "denied"
        req.expires = self.clock() + 120
