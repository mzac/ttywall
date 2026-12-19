"""Users, sessions, API tokens and SSH viewer keys (issues #70, #64). All admin-only; every change is audited.

``PATCH/DELETE /users/{id}``, ``PUT /users/{id}/password``, ``DELETE /users/{id}/sessions``, ``DELETE /sessions/{id}``,
``GET/POST/DELETE /tokens``, ``GET/POST/DELETE /viewer-keys``. Token scopes are hierarchical: read < control < admin
(enforced for every route by the middleware, ``auth.require``).
"""

from __future__ import annotations

import re
import secrets
import sqlite3
from typing import Any

from aiohttp import web

from ttywall.web.auth import PRINCIPAL, TOKEN_SCOPES, ApiError, _sha, read_json, require
from ttywall.web.context import CTX

ROLES = ("admin", "viewer")
KEY_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
MAX_EXPIRY_DAYS = 3650


def _audit(ctx, request: web.Request, action: str, target: str | None = None) -> None:
    ctx.settings.audit(request[PRINCIPAL].actor, action, target, ctx.auth.client_ip(request))


def _int(request: web.Request, key: str = "id") -> int:
    try:
        return int(request.match_info[key])
    except ValueError:
        raise ApiError(404, "not_found", "no such object") from None


def _user(ctx, uid: int) -> Any:
    row = ctx.settings.db.one("SELECT id, name, role, disabled FROM users WHERE id=?", (uid,))
    if row is None:
        raise ApiError(404, "not_found", "no such user")
    return row


def _other_active_admins(ctx, uid: int) -> int:
    return ctx.settings.db.one("SELECT COUNT(*) AS n FROM users WHERE role='admin' AND disabled=0 AND id<>?",
                               (uid,))["n"]


@require("admin")
async def user_patch(request: web.Request) -> web.Response:
    ctx, me = request.app[CTX], request[PRINCIPAL]
    uid = _int(request)
    row = _user(ctx, uid)
    body = await read_json(request)
    if not body or set(body) - {"role", "disabled"}:
        raise ApiError(422, "invalid", "send role and/or disabled")
    role = body.get("role", row["role"])
    disabled = body.get("disabled", bool(row["disabled"]))
    if not isinstance(disabled, bool):
        raise ApiError(422, "invalid", "disabled: true or false")
    if role not in ROLES:
        raise ApiError(422, "invalid", "role: admin or viewer")
    if uid == me.user_id and (role != row["role"] or disabled):
        raise ApiError(409, "self", "you cannot change your own role or disable yourself")
    loses_admin = row["role"] == "admin" and not row["disabled"] and (role != "admin" or disabled)
    if loses_admin and _other_active_admins(ctx, uid) == 0:
        raise ApiError(409, "last_admin", "this is the last active administrator")
    with ctx.settings.db.transaction():
        ctx.settings.db.execute("UPDATE users SET role=?, disabled=? WHERE id=?", (role, int(disabled), uid))
        if disabled or role != row["role"]:
            ctx.auth.delete_user_sessions(uid)  # a changed role or a disabled account ends its sessions
    if role != row["role"]:
        _audit(ctx, request, "user_role_changed", f"{row['name']}={role}")
    if disabled != bool(row["disabled"]):
        _audit(ctx, request, "user_disabled" if disabled else "user_enabled", row["name"])
    return web.json_response({"ok": True, "id": uid, "name": row["name"], "role": role, "disabled": disabled})


@require("admin")
async def user_delete(request: web.Request) -> web.Response:
    ctx, me = request.app[CTX], request[PRINCIPAL]
    uid = _int(request)
    row = _user(ctx, uid)
    if uid == me.user_id:
        raise ApiError(409, "self", "you cannot delete yourself")
    if row["role"] == "admin" and not row["disabled"] and _other_active_admins(ctx, uid) == 0:
        raise ApiError(409, "last_admin", "this is the last active administrator")
    with ctx.settings.db.transaction():
        ctx.settings.db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        ctx.settings.db.execute("DELETE FROM api_tokens WHERE user_id=?", (uid,))
        ctx.settings.db.execute("DELETE FROM users WHERE id=?", (uid,))
    _audit(ctx, request, "user_deleted", row["name"])
    return web.json_response({"ok": True})


@require("admin")
async def user_password(request: web.Request) -> web.Response:
    """Reset a password: the user must choose another one at the next sign-in, and all its sessions end."""
    from ttywall.web import passwords

    ctx, me = request.app[CTX], request[PRINCIPAL]
    uid = _int(request)
    row = _user(ctx, uid)
    body = await read_json(request)
    pw = body.get("password")
    if not isinstance(pw, str) or not (passwords.MIN_LENGTH <= len(pw) <= passwords.MAX_LENGTH):
        raise ApiError(422, "weak_password", f"the password needs at least {passwords.MIN_LENGTH} characters")
    if pw == "admin":
        raise ApiError(422, "weak_password", "choose a different password")
    h = await ctx.auth._hash(pw)
    other = uid != me.user_id
    with ctx.settings.db.transaction():
        ctx.settings.db.execute("UPDATE users SET password_hash=?, must_change=? WHERE id=?",
                                (h, 1 if other else 0, uid))
        if other:
            ctx.auth.delete_user_sessions(uid)
    _audit(ctx, request, "password_reset", row["name"])
    return web.json_response({"ok": True, "must_change": other})


@require("admin")
async def user_sessions_delete(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    uid = _int(request)
    row = _user(ctx, uid)
    n = ctx.settings.db.execute("DELETE FROM sessions WHERE user_id=?", (uid,)).rowcount
    _audit(ctx, request, "sessions_revoked", f"{row['name']} ({n})")
    return web.json_response({"ok": True, "revoked": n})


@require("admin")
async def session_delete(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    sid = request.match_info["id"]
    if not re.fullmatch(r"[0-9a-f]{12}", sid):
        raise ApiError(404, "not_found", "no such session")
    rows = ctx.settings.db.query("SELECT s.id_hash, u.name FROM sessions s JOIN users u ON u.id=s.user_id "
                                 "WHERE s.id_hash LIKE ?", (sid + "%",))
    if len(rows) != 1:
        raise ApiError(404, "not_found", "no such session")
    ctx.settings.db.execute("DELETE FROM sessions WHERE id_hash=?", (rows[0]["id_hash"],))
    _audit(ctx, request, "session_revoked", rows[0]["name"])
    return web.json_response({"ok": True})


# ---- API tokens ---------------------------------------------------------------------------------------------------

def token_label(tid: int) -> str:
    return f"ttwa_{tid}_"


def list_tokens(ctx) -> list[dict[str, Any]]:
    now = ctx.auth.clock()
    rows = ctx.settings.db.query("SELECT t.id, t.name, t.scope, t.created, t.last_used, t.expires, u.name AS owner "
                                 "FROM api_tokens t LEFT JOIN users u ON u.id=t.user_id ORDER BY t.id")
    order = ("read", "control", "admin")
    return [{"id": r["id"], "name": r["name"], "prefix": token_label(r["id"]), "scope": r["scope"],
             "scopes": sorted(TOKEN_SCOPES.get(r["scope"], ()), key=order.index),
             "created": r["created"], "last_used": r["last_used"], "expires": r["expires"], "owner": r["owner"],
             "expired": r["expires"] is not None and r["expires"] < now} for r in rows]


def make_token(ctx, name: str, scope: str, expires_days: float | None, user_id: int | None) -> tuple[int, str]:
    """Insert a token and return ``(id, secret)``; the secret exists only in the return value (SHA-256 is stored)."""
    now = ctx.auth.clock()
    expires = now + expires_days * 86400 if expires_days else None
    rnd = secrets.token_urlsafe(32)
    with ctx.settings.db.transaction():
        cur = ctx.settings.db.execute(
            "INSERT INTO api_tokens (name, token_hash, scope, user_id, created, expires) VALUES (?,?,?,?,?,?)",
            (name, _sha("pending-" + rnd), scope, user_id, now, expires))
        tid = cur.lastrowid
        token = f"ttwa_{tid}_{rnd}"
        ctx.settings.db.execute("UPDATE api_tokens SET token_hash=? WHERE id=?", (_sha(token), tid))
    return tid, token


@require("admin")
async def tokens_list(request: web.Request) -> web.Response:
    return web.json_response({"tokens": list_tokens(request.app[CTX])})


@require("admin")
async def token_create(request: web.Request) -> web.Response:
    ctx, me = request.app[CTX], request[PRINCIPAL]
    body = await read_json(request)
    name, scope, days = body.get("name"), body.get("scope", "read"), body.get("expires_days")
    if not isinstance(name, str) or not (1 <= len(name.strip()) <= 64):
        raise ApiError(422, "invalid", "name: 1-64 characters")
    if scope not in TOKEN_SCOPES:
        raise ApiError(422, "invalid", "scope: read, control or admin")
    if days is not None and (isinstance(days, bool) or not isinstance(days, (int, float))
                             or not (0 < days <= MAX_EXPIRY_DAYS)):
        raise ApiError(422, "invalid", f"expires_days: a number up to {MAX_EXPIRY_DAYS}, or omit for no expiry")
    tid, token = make_token(ctx, name.strip(), scope, days, me.user_id)
    _audit(ctx, request, "token_created", f"{token_label(tid)} {name.strip()} ({scope})")
    return web.json_response({"id": tid, "name": name.strip(), "scope": scope, "token": token,
                              "prefix": token_label(tid)}, status=201, headers={"Cache-Control": "no-store"})


@require("admin")
async def token_delete(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    tid = _int(request)
    row = ctx.settings.db.one("SELECT name FROM api_tokens WHERE id=?", (tid,))
    if row is None:
        raise ApiError(404, "not_found", "no such token")
    ctx.settings.db.execute("DELETE FROM api_tokens WHERE id=?", (tid,))
    _audit(ctx, request, "token_revoked", f"{token_label(tid)} {row['name']}")
    return web.json_response({"ok": True})


# ---- SSH viewer keys ----------------------------------------------------------------------------------------------

def _fingerprint(text: str) -> str | None:
    try:
        from ttywall.transport.sshd import key_fingerprint

        return key_fingerprint(text)
    except Exception:  # noqa: BLE001
        return None


_VIEWER_MODES = ("off", "navigate", "operate")  # core/keyboard.py MODES; off = view only


@require("admin")
async def viewer_keys_list(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    out = []
    for r in ctx.settings.db.query("SELECT id, name, public_key, created, keyboard FROM viewer_keys ORDER BY id"):
        parts = r["public_key"].split()
        out.append({"id": r["id"], "name": r["name"], "type": parts[0] if parts else "", "created": r["created"],
                    "keyboard": r["keyboard"], "fingerprint": _fingerprint(r["public_key"])})
    return web.json_response({"viewer_keys": out,
                              "ssh_enabled": bool(getattr(ctx.config_getter(), "ssh_enabled", False))})


@require("admin")
async def viewer_key_create(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    body = await read_json(request)
    name, text = body.get("name"), body.get("public_key")
    if not isinstance(name, str) or not KEY_NAME_RE.match(name):
        raise ApiError(422, "invalid", "name: 1-40 letters, digits, '.', '_' or '-'")
    if not isinstance(text, str) or len(text) > 8192 or "\n" in text.strip():
        raise ApiError(422, "invalid", "public_key: one line, 'ssh-ed25519 AAAA... comment'")
    mode = body.get("keyboard", "off")
    if mode not in _VIEWER_MODES:
        raise ApiError(422, "invalid", "keyboard: off (view only), navigate or operate")
    text = text.strip()
    fp = _fingerprint(text)
    if fp is None:
        raise ApiError(422, "invalid", "that is not an SSH public key (one line: 'ssh-ed25519 AAAA... comment')")
    try:
        cur = ctx.settings.db.execute("INSERT INTO viewer_keys (name, public_key, created, keyboard) VALUES (?,?,?,?)",
                                      (name, text, ctx.auth.clock(), mode))
    except sqlite3.IntegrityError:
        raise ApiError(409, "exists", "a viewer key with this name exists") from None
    _audit(ctx, request, "viewer_key_added", f"{name}={mode}")
    return web.json_response({"id": cur.lastrowid, "name": name, "fingerprint": fp, "keyboard": mode}, status=201)


@require("admin")
async def viewer_key_patch(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    kid = _int(request)
    row = ctx.settings.db.one("SELECT name FROM viewer_keys WHERE id=?", (kid,))
    if row is None:
        raise ApiError(404, "not_found", "no such viewer key")
    body = await read_json(request)
    mode = body.get("keyboard") if isinstance(body, dict) and set(body) == {"keyboard"} else None
    if mode not in _VIEWER_MODES:
        raise ApiError(422, "invalid", "send keyboard: off (view only), navigate or operate")
    ctx.settings.db.execute("UPDATE viewer_keys SET keyboard=? WHERE id=?", (mode, kid))
    _audit(ctx, request, "viewer_key_keyboard", f"{row['name']}={mode}")
    return web.json_response({"ok": True, "keyboard": mode})


@require("admin")
async def viewer_key_delete(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    kid = _int(request)
    row = ctx.settings.db.one("SELECT name FROM viewer_keys WHERE id=?", (kid,))
    if row is None:
        raise ApiError(404, "not_found", "no such viewer key")
    ctx.settings.db.execute("DELETE FROM viewer_keys WHERE id=?", (kid,))
    if hasattr(ctx.registry, "forget_metrics"):
        v = ctx.registry.get("viewer:" + row["name"]) if hasattr(ctx.registry, "get") else None
        ctx.registry.forget_metrics("viewer:" + row["name"])
        if v is not None and getattr(v, "close", None):
            v.close()  # the registry no longer feeds it: end the SSH session instead of leaving a frozen screen
    _audit(ctx, request, "viewer_key_removed", row["name"])
    return web.json_response({"ok": True})


def add_routes(app: web.Application, prefix: str) -> None:
    r = app.router
    r.add_patch(prefix + "/users/{id}", user_patch)
    r.add_delete(prefix + "/users/{id}", user_delete)
    r.add_put(prefix + "/users/{id}/password", user_password)
    r.add_delete(prefix + "/users/{id}/sessions", user_sessions_delete)
    r.add_delete(prefix + "/sessions/{id}", session_delete)
    r.add_get(prefix + "/tokens", tokens_list)
    r.add_post(prefix + "/tokens", token_create)
    r.add_delete(prefix + "/tokens/{id}", token_delete)
    r.add_get(prefix + "/viewer-keys", viewer_keys_list)
    r.add_patch(prefix + "/viewer-keys/{id}", viewer_key_patch)
    r.add_post(prefix + "/viewer-keys", viewer_key_create)
    r.add_delete(prefix + "/viewer-keys/{id}", viewer_key_delete)
