"""Backup and restore over the API (M12, design 16.2 to 16.4, 15). Everything here needs an administrator.

* ``GET  /system/backups``                list, schedule, staleness warning
* ``POST /system/backups``                make a manual backup in the data directory (``passphrase`` wraps the keys)
* ``PUT  /system/backups/schedule``       enabled / time / keep
* ``POST /system/backups/download``       a stored file (``name``) or a fresh one; asks for the password again
* ``GET  /system/backups/latest``         the newest stored file, for a job with an administrator API token
* ``DELETE /system/backups/{name}``
* ``POST /system/restore``                multipart: ``file``, ``password``, ``passphrase``, ``dry_run``

A restore is verified completely first, a safety backup of the current state is taken, then the verified
content is staged and the server stops itself (the platform starts it again); the swap itself happens after
its last write (``backup.apply_staged``). Messages never contain a secret.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
from typing import Any

from aiohttp import web

from ttywall.settings import backup
from ttywall.settings.backup import BackupError
from ttywall.web.api_write import guard_readonly
from ttywall.web.auth import PRINCIPAL, ApiError, read_json, require
from ttywall.web.context import CTX

_STATUS = {"not_found": 404, "too_new": 422, "bad_archive": 422, "corrupt": 422, "needs_passphrase": 422,
           "wrong_passphrase": 422, "weak_passphrase": 422, "invalid": 422}


def _fail(e: BackupError) -> ApiError:
    return ApiError(_STATUS.get(e.code, 400), e.code, e.message)


def _need_dir(ctx) -> str:
    if not ctx.data_dir:
        raise ApiError(409, "no_data_dir", "there is no data directory (TTYWALL_DATA_DIR): nothing is stored, so "
                                           "there is nothing to back up to or restore")
    return ctx.data_dir


def _audit(ctx, request: web.Request, action: str, target: str | None = None) -> None:
    ctx.settings.audit(request[PRINCIPAL].actor, action, target, ctx.auth.client_ip(request))


def _entry(b: dict[str, Any]) -> dict[str, Any]:
    return {k: b[k] for k in ("name", "kind", "size", "created", "schema", "keys", "readable", "version") if k in b} | {
        "mtime": b["mtime"]}


def _opt_str(v: Any, what: str) -> str | None:
    if v is None or v == "":
        return None
    if not isinstance(v, str):
        raise ApiError(400, "bad_request", f"{what} must be text")
    return v


def _source(ctx):
    return backup.from_db(ctx.settings.db)


@require("admin")
async def backups_list(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    dd = ctx.data_dir
    items = await asyncio.to_thread(backup.list_backups, dd) if dd else []
    warn = backup.staleness(ctx.settings.db, dd) if dd else None
    return web.json_response({"backups": [_entry(b) for b in items], "schedule": backup.get_schedule(ctx.settings.db),
                              "warning": warn, "directory": backup.BACKUP_DIR if dd else None,
                              "min_passphrase": backup.MIN_PASSPHRASE})


@require("admin")
async def backup_create(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    dd = _need_dir(ctx)
    body = await read_json(request) if request.can_read_body else {}
    pw = _opt_str(body.get("passphrase"), "passphrase")
    try:
        path = await asyncio.to_thread(lambda: backup.create_backup(
            _source(ctx), dd, kind="manual", passphrase=pw, box=ctx.settings.box))
    except BackupError as e:
        raise _fail(e) from None
    _audit(ctx, request, "backup_create", path.name + (" (keys wrapped)" if pw else ""))
    info = next((b for b in backup.list_backups(dd) if b["name"] == path.name), {"name": path.name})
    return web.json_response(_entry(info) if "mtime" in info else info, status=201)


@require("admin")
async def schedule_put(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    body = await read_json(request)
    try:
        sched = backup.set_schedule(ctx.settings.db, body)
    except BackupError as e:
        raise _fail(e) from None
    _audit(ctx, request, "backup_schedule", f"enabled={sched['enabled']} time={sched['time']} keep={sched['keep']}")
    return web.json_response(sched)


def _attachment(name: str, data: bytes) -> web.Response:
    return web.Response(body=data, content_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@require("admin")
async def backup_download(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    body = await read_json(request)
    await ctx.auth.reauthenticate(request[PRINCIPAL], body.get("password"), ctx.auth.client_ip(request),
                                "backup_download")
    name = _opt_str(body.get("name"), "name")
    pw = _opt_str(body.get("passphrase"), "passphrase")
    try:
        if name:
            data = await asyncio.to_thread(backup.read_backup, _need_dir(ctx), name)
        else:  # a fresh archive that is not kept on the server; the only way to get a key-carrying one
            data = await asyncio.to_thread(lambda: backup.build_archive(
                _source(ctx), kind="manual", data_dir=ctx.data_dir, passphrase=pw, box=ctx.settings.box))
            name = backup.PREFIX + backup._stamp() + ".zip"
    except BackupError as e:
        raise _fail(e) from None
    _audit(ctx, request, "backup_download", name)
    return _attachment(name, data)


@require("admin")
async def backup_latest(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    if request[PRINCIPAL].kind != "token":
        raise ApiError(403, "forbidden", "this endpoint is for API tokens (jobs); in the browser use Settings > Backup")
    dd = _need_dir(ctx)
    items = await asyncio.to_thread(backup.list_backups, dd)
    items = [b for b in items if b["readable"] and b["kind"] in ("manual", "scheduled")]
    if not items:
        raise ApiError(404, "not_found", "there is no backup yet")
    data = await asyncio.to_thread(backup.read_backup, dd, items[0]["name"])
    _audit(ctx, request, "backup_download", items[0]["name"])
    return _attachment(items[0]["name"], data)


@require("admin")
async def backup_delete(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    name = request.match_info["name"]
    try:
        await asyncio.to_thread(backup.delete_backup, _need_dir(ctx), name)
    except BackupError as e:
        raise _fail(e) from None
    _audit(ctx, request, "backup_delete", name)
    return web.json_response({"deleted": name})


async def _read_upload(request: web.Request) -> tuple[bytes, dict[str, str]]:
    if not request.content_type.startswith("multipart/"):
        raise ApiError(415, "unsupported_media_type", "send multipart/form-data with a 'file' part")
    fields: dict[str, str] = {}
    data = b""
    reader = await request.multipart()
    async for part in reader:
        if part.name == "file":
            buf = bytearray()
            while True:
                chunk = await part.read_chunk(1 << 20)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > backup.MAX_UPLOAD:
                    raise ApiError(413, "too_large", "the file is larger than 256 MiB")
            data = bytes(buf)
        elif part.name:
            fields[part.name] = (await part.text())[:2000]
    if not data:
        raise ApiError(400, "bad_request", "no backup file was sent")
    return data, fields


@require("admin")
async def restore(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    dd = _need_dir(ctx)
    data, f = await _read_upload(request)
    dry = f.get("dry_run", "").lower() in ("1", "true", "yes", "on")
    # a check of the file changes nothing: it needs the confirmation but does not use it up
    await ctx.auth.reauthenticate(request[PRINCIPAL], f.get("password"), ctx.auth.client_ip(request), "restore", consume=not dry)
    pw = f.get("passphrase") or None
    try:
        ins = await asyncio.to_thread(backup.inspect, data, pw)
    except BackupError as e:
        _audit(ctx, request, "restore_refused", e.code)
        raise _fail(e) from None
    env_key = bool(os.environ.get("TTYWALL_SECRET_KEY") or os.environ.get("TTYWALL_SECRET_KEY_FILE"))
    out = ins.summary()
    out["key_note"] = backup.key_note(ins, ctx.settings.box.key_id, env_key)
    if dry:
        out["dry_run"] = True
        return web.json_response(out)
    if ctx.restore_staged:
        raise ApiError(409, "restore_pending", "a restore is already waiting for the server to restart")
    ctx.restore_staged = True  # claimed before the first await: a second upload in parallel gets the 409

    def stage() -> str:
        safety = backup.create_backup(_source(ctx), dd, kind="prerestore", box=ctx.settings.box)
        backup.stage_restore(dd, ins)
        return safety.name

    try:
        out["safety_backup"] = await asyncio.to_thread(stage)
    except BaseException as e:
        ctx.restore_staged = False
        await asyncio.to_thread(backup.discard_staged, dd)
        if isinstance(e, (OSError, BackupError, sqlite3.Error)):
            raise ApiError(500, "restore_failed", "the restore could not be prepared; nothing was changed"
                           + (f" ({e.message})" if isinstance(e, BackupError) else "")) from None
        raise
    out["restart"] = ctx.restart is not None
    _audit(ctx, request, "restore", out["safety_backup"])
    if ctx.restart is not None:
        asyncio.get_running_loop().call_later(1.0, ctx.restart)
    return web.json_response(out, status=202)


def add_routes(app: web.Application, prefix: str) -> None:
    r = app.router
    r.add_get(prefix + "/system/backups", backups_list)
    r.add_post(prefix + "/system/backups", backup_create)
    r.add_put(prefix + "/system/backups/schedule", schedule_put)
    r.add_post(prefix + "/system/backups/download", backup_download)
    r.add_get(prefix + "/system/backups/latest", backup_latest)
    r.add_delete(prefix + "/system/backups/{name}", backup_delete)
    r.add_post(prefix + "/system/restore", restore)
