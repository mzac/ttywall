"""protect plugin: cameras of a UniFi Protect console through its Integration API (docs/plugins/protect.md).

Read-only by construction: every request goes through ``_get``, which can only issue GET and only for four paths
(meta/info, cameras, one snapshot, one rtsps-stream lookup). The same API has PATCH, PTZ and a POST that creates
streams; none of them is reachable from here. Checked against Ubiquiti's published OpenAPI document (UniFi Protect
API 7.2.105); parts that are not in it are marked VERIFY."""
from __future__ import annotations

import asyncio
import re
import time
from typing import Any, Callable
from urllib.parse import quote

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
import ttywall.plugins._ffmpeg as _ffmpeg
from ttywall.plugins._camera import CameraWidget, describe, read_limited, snapshot_loop

BASE = "/proxy/protect/integration"
_ID = r"[A-Za-z0-9_-]{1,64}"
ALLOWED = (re.compile(r"/v1/meta/info"), re.compile(r"/v1/cameras"), re.compile(rf"/v1/cameras/{_ID}/snapshot"),
           re.compile(rf"/v1/cameras/{_ID}/rtsps-stream"))
OFFLINE = {"DISCONNECTED"}
# A console answers some snapshot requests that arrive together with 500 "Unexpected error" (seen when a camera page
# starts all its cameras at once); one request at a time per console, and one retry of a 5xx after a short pause.
RETRY_STATUS = {500, 502, 504}
RETRY_WAIT = 0.5
BUSY = {"CONNECTING"}


class ProtectPlugin(Plugin):
    api = 1
    name = "protect"
    title = "UniFi Protect cameras"
    category = "media"
    summary = "UniFi Protect cameras: pictures and status."
    keywords = ('ubiquiti', 'cctv', 'nvr', 'video')
    default_interval = 30.0
    requires = ("ffmpeg",)  # only for `stream` other than off; snapshots work without
    requires_when = {"ffmpeg": {"field": "stream", "pattern": "^(low|medium|high)$"}}
    secrets = {"api_key": "Protect API key (X-API-KEY). VERIFY: the key may not be limitable to read-only; ttywall only sends GETs"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "format": "uri", "title": "Console URL",
                    "description": "https://console.example.net (the self-signed certificate: pin it with `fingerprint`)",
                    "x-ttywall": {"order": 1, "group": "Connection"}},
            "high_quality": {"type": "boolean", "default": False, "title": "High quality snapshots",
                             "description": "Ask for the full resolution snapshot (larger, slower)",
                             "x-ttywall": {"order": 2, "group": "Pictures"}},
            "stream": {"enum": ["off", "low", "medium", "high"], "default": "off", "title": "Live stream",
                       "description": "off: snapshots. Otherwise ffmpeg reads this RTSPS stream (VERIFY on a console)",
                       "x-ttywall": {"order": 3, "group": "Pictures", "advanced": True}},
            "cameras": {"type": "array", "items": {"type": "string"}, "maxItems": 64, "title": "Only these cameras",
                        "description": "Camera names or ids, one per line (empty: all)",
                        "x-ttywall": {"order": 4, "group": "Selection"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity overrides",
                         "properties": {"camera_offline": {"enum": ["ok", "info", "warn", "crit"], "default": "warn",
                                                           "title": "Camera offline"}},
                         "x-ttywall": {"order": 5, "group": "Problems", "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._stream_urls: list[str] = []
        self._snap_lock = asyncio.Lock()     # one snapshot request at a time to this console

    # -- requests: GET only, four paths --

    async def _get(self, ctx: Context, path: str, params: dict[str, str] | None = None) -> Any:
        if not any(p.fullmatch(path) for p in ALLOWED):
            raise ValueError("path is not allowed")      # a programming error; nothing is sent
        key = ctx.secret("api_key", required=True)
        base = str(ctx.config["url"]).rstrip("/") + BASE
        return ctx.http().get(base + path, params=params, headers={"X-API-KEY": key or ""}, allow_redirects=False)

    async def _json(self, ctx: Context, path: str) -> Any:
        async with await self._get(ctx, path) as r:
            self._check(r.status)
            return await r.json(content_type=None)

    @staticmethod
    def _check(status: int) -> None:
        if status in (401, 403):
            raise AuthError("Protect rejected the API key")    # VERIFY: 401/403 for a bad key
        if status == 429:
            raise ConnectionError("Protect is rate limiting the requests")
        if status == 503:
            raise ConnectionError("the camera is offline")
        if status != 200:
            raise ConnectionError(f"Protect answered HTTP {status}")

    def _keep(self, ctx: Context, cam: dict[str, Any]) -> bool:
        want = [str(x).strip().lower() for x in (ctx.config.get("cameras") or [])]
        return not want or str(cam.get("id", "")).lower() in want or str(cam.get("name") or "").lower() in want

    async def _cameras(self, ctx: Context) -> list[dict[str, Any]]:
        data = await self._json(ctx, "/v1/cameras")
        if not isinstance(data, list):
            raise ConnectionError("Protect gave an unexpected camera list")
        return [c for c in data if isinstance(c, dict) and re.fullmatch(_ID, str(c.get("id", ""))) and self._keep(ctx, c)]

    # -- the source --

    async def run(self, ctx: Context) -> None:
        sev = Severity.parse((ctx.config.get("severity") or {}).get("camera_offline", "warn"))
        while True:
            cams = await self._cameras(ctx)
            facts: dict[str, Any] = {}
            items: list[Item] = []
            for c in cams:
                cid, name = str(c["id"]), str(c.get("name") or c["id"])[:60]
                state = str(c.get("state", ""))
                facts[f"camera/{cid}/name"] = name
                facts[f"camera/{cid}/state"] = state.lower()
                down = state in OFFLINE
                items.append(Item(f"camera/{cid}", name, sev if down else Severity.OK,
                                  "offline" if down else state.lower(), self._now() if down else None))
            ctx.publish(Snapshot(items=tuple(items), facts=facts))
            await asyncio.sleep(ctx.interval)

    async def test(self, ctx: Context) -> str:
        info = await self._json(ctx, "/v1/meta/info")
        ver = str((info or {}).get("applicationVersion", "?"))[:20]
        cams = await self._cameras(ctx)
        out = f"authenticated; Protect {ver}; {len(cams)} cameras"
        if cams:
            t0 = time.perf_counter()
            try:
                out += f"; snapshot {describe(await self._snapshot(ctx, str(cams[0]['id'])))} in {time.perf_counter() - t0:.1f} s"
            except AuthError:
                raise
            except Exception as e:  # noqa: BLE001
                out += f"; snapshot failed ({type(e).__name__})"
        return out

    # -- pictures --

    async def _snapshot(self, ctx: Context, cid: str) -> bytes:
        hq = "true" if ctx.config.get("high_quality") is True else "false"
        path = f"/v1/cameras/{quote(cid, safe='')}/snapshot"
        for attempt in range(2):
            async with self._snap_lock:
                async with await self._get(ctx, path, {"highQuality": hq}) as r:
                    if not (attempt == 0 and r.status in RETRY_STATUS):
                        self._check(r.status)
                        return await read_limited(r)
            await asyncio.sleep(RETRY_WAIT)     # outside the lock: the other cameras go on meanwhile
        raise AssertionError("unreachable")

    async def _resolve(self, ctx: Context, camera: str) -> str:
        """The camera id for an id or a name (the console's camera list is read once when a camera starts)."""
        cams = await self._cameras(ctx)
        for c in cams:
            if str(c["id"]) == camera:
                return camera
        for c in cams:
            if str(c.get("name") or "").lower() == camera.lower():
                return str(c["id"])
        if re.fullmatch(_ID, camera):
            return camera                       # not in the (filtered) list: let the console say 404
        raise ValueError("no such camera on this console")

    async def frames(self, ctx: Context, camera: str, *, interval: float):  # type: ignore[override]
        cid = await self._resolve(ctx, camera)
        level = str(ctx.config.get("stream") or "off")
        if level != "off":
            data = await self._json(ctx, f"/v1/cameras/{quote(cid, safe='')}/rtsps-stream")
            url = (data or {}).get(level) if isinstance(data, dict) else None
            if isinstance(url, str) and url.startswith(("rtsps://", "rtsp://")):
                self._stream_urls.append(url)    # carries a token: a secret, redacted from every error
                try:
                    async for pic in _ffmpeg.pictures(url, interval=interval, secrets=lambda: list(self._stream_urls)):
                        yield pic
                finally:
                    if url in self._stream_urls:
                        self._stream_urls.remove(url)
                return
        async for data in snapshot_loop(lambda: self._snapshot(ctx, cid), interval):
            yield data


ProtectPlugin.widgets = {"camera": CameraWidget}
