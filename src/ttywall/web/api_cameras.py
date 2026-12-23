"""``GET /api/v1/cameras``: the cameras the sources list, for the camera page editor (docs/plugins/camera.md).

Names and a status only. Privacy decisions (docs/design/cameras.md): NO picture, no URL (a camera's address may carry
templated credentials) and no credential ever leaves through here; ``state.error`` is the hub's already redacted text."""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any

from aiohttp import web

from ttywall.core.pictures import (MAX_PICTURES, MAX_UPLOAD, PICTURE_SOURCE, PictureError, PictureStore, check_name,
                                   process)
from ttywall.web.api_write import guard_readonly
from ttywall.web.auth import PRINCIPAL, ApiError, require
from ttywall.web.context import CTX

_NAME = re.compile(r"^camera/(.+)/name$")
CAMERA_TYPES = ("camera", "protect", "homeassistant")
_KIND = {"camera": None, "protect": "protect", "homeassistant": "ha"}


def camera_list(ctx) -> list[dict[str, Any]]:
    cfg, store = ctx.config_getter(), ctx.store
    types = {p.id: p.type for p in cfg.plugins}
    hub = getattr(getattr(ctx, "registry", None), "cameras", None)
    known = set(store.source_ids())
    out: list[dict[str, Any]] = []
    for sid in sorted(types):
        if types[sid] not in CAMERA_TYPES or sid not in known:
            continue
        facts = store.view(sid).facts
        for key, name in facts.items():
            m = _NAME.match(str(key))
            if not m or not isinstance(name, str) or not name:
                continue
            cid = m.group(1)
            kind = _KIND[types[sid]]
            if kind is None:   # a camera source: snapshot (http) or stream (rtsp)
                kind = "stream" if facts.get(f"camera/{cid}/input") == "rtsp" else "snapshot"
            state: dict[str, Any] = {"ok": None, "last_picture_at": None, "width": None, "height": None, "error": ""}
            st = hub.peek(sid, cid) if hub is not None else None
            if st is not None:
                fr = st.frame
                state.update(ok=fr is not None and not st.error, error=str(st.error or "")[:120])
                if fr is not None:
                    state.update(last_picture_at=fr.t, width=fr.size[0], height=fr.size[1])
            out.append({"source": sid, "camera": cid, "label": name, "kind": kind, "state": state})
    pictures = getattr(store, "pictures", None)
    for p in pictures.list() if pictures is not None else []:     # uploaded still pictures (#283)
        out.append({"source": PICTURE_SOURCE, "camera": p.name, "label": p.name, "kind": "picture",
                    "state": {"ok": True, "last_picture_at": p.updated, "width": p.width, "height": p.height, "error": ""}})
    out.sort(key=lambda c: (c["source"] == PICTURE_SOURCE, c["source"].lower(), c["label"].lower(), c["camera"]))
    return out


@require("read")
async def cameras(request: web.Request) -> web.Response:
    return web.json_response({"cameras": camera_list(request.app[CTX]), "now": time.time()})


# ---- uploaded still pictures (#283, core/pictures.py): names and sizes only; no endpoint ever returns a picture ------

def _pictures(ctx) -> PictureStore:
    store = getattr(ctx.store, "pictures", None)
    if store is None:
        raise ApiError(409, "no_database", "pictures need the settings database")
    return store


def _entry(p: Any) -> dict[str, Any]:
    return {"name": p.name, "width": p.width, "height": p.height, "size": p.nbytes, "updated": p.updated,
            "camera": f"{PICTURE_SOURCE}/{p.name}"}


def _changed(ctx, request: web.Request, action: str, name: str) -> None:
    hub = getattr(ctx.registry, "cameras", None)
    if hub is not None:
        hub.forget(PICTURE_SOURCE, name)         # the next render reads the new picture (or finds none)
        ctx.registry.poke()
    ctx.settings.audit(request[PRINCIPAL].actor, action, name, ctx.auth.client_ip(request))


@require("read")
async def picture_list(request: web.Request) -> web.Response:
    store = getattr(request.app[CTX].store, "pictures", None)
    return web.json_response({"pictures": [_entry(p) for p in store.list()] if store is not None else [],
                              "max": MAX_PICTURES})


@require("admin")
async def picture_upload(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    store = _pictures(ctx)
    if not request.content_type.startswith("multipart/"):
        raise ApiError(415, "unsupported_media_type", "send multipart/form-data with a 'file' and a 'name' part")
    name, data = "", bytearray()
    async for part in await request.multipart():
        if part.name not in ("file", "name"):
            continue
        buf = bytearray()
        limit = MAX_UPLOAD if part.name == "file" else 200
        while chunk := await part.read_chunk(1 << 16):
            buf += chunk
            if len(buf) > limit:
                raise ApiError(413, "too_large", "the picture is larger than 8 MiB" if part.name == "file"
                               else "the name is too long")
        if part.name == "file":
            data = buf
        else:
            name = buf.decode("utf-8", "replace")
    if not data:
        raise ApiError(400, "bad_request", "no picture was sent")
    try:
        check_name(name)
        processed = await asyncio.to_thread(process, bytes(data))     # decoding a large picture takes a while
        replaced = store.put(name, processed)
    except PictureError as e:
        raise ApiError(e.status, e.code, e.message) from None
    _changed(ctx, request, "picture_replace" if replaced else "picture_upload", name)
    entry = next(p for p in store.list() if p.name == name)
    return web.json_response(_entry(entry), status=200 if replaced else 201)


@require("admin")
async def picture_delete(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    name = request.match_info["name"]
    if not _pictures(ctx).delete(name):
        raise ApiError(404, "not_found", "no such picture")
    _changed(ctx, request, "picture_delete", name)
    return web.json_response({"deleted": name})


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/cameras", cameras)
    app.router.add_get(prefix + "/pictures", picture_list)
    app.router.add_post(prefix + "/pictures", picture_upload)
    app.router.add_delete(prefix + "/pictures/{name}", picture_delete)
