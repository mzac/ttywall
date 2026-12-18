"""``GET /api/v1/cameras``: the cameras the sources list, for the camera page editor (docs/plugins/camera.md).

Names and a status only. Privacy decisions (docs/design/cameras.md): NO picture, no URL (a camera's address may carry
templated credentials) and no credential ever leaves through here; ``state.error`` is the hub's already redacted text."""
from __future__ import annotations

import re
import time
from typing import Any

from aiohttp import web

from ttywall.web.auth import require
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
    out.sort(key=lambda c: (c["source"].lower(), c["label"].lower(), c["camera"]))
    return out


@require("read")
async def cameras(request: web.Request) -> web.Response:
    return web.json_response({"cameras": camera_list(request.app[CTX]), "now": time.time()})


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/cameras", cameras)
