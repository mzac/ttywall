"""camera plugin: pictures from any camera that gives a snapshot URL (JPEG or PNG over HTTP(S)) or an RTSP stream
(through ffmpeg). The pictures are shown on graphics pages (docs/plugins/camera.md). Read-only: only GET requests
and RTSP reads. Credentials are secrets: never in a camera URL (use the ``{username}``, ``{password}`` and
``{token}`` placeholders)."""
from __future__ import annotations

import asyncio
import re
import time
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, Callable, Mapping
from urllib.parse import quote, urlsplit, urlunsplit

import aiohttp

from ttywall.plugin_api import AuthError, Context, Item, Plugin, Severity, Snapshot
from ttywall.plugins._common import private_url
import ttywall.plugins._ffmpeg as _ffmpeg
from ttywall.plugins._camera import (CameraWidget, camera_label, check_url, describe, fill, read_limited, snapshot_loop)

NAME = re.compile(r"[^\s=][^=\x00-\x1f]{0,39}")
MAX_CAMERAS = 32
OPTIONS = {"transport": ("tcp", "udp"), "mode": ("stream", "grab")}
NO_PICTURE_AFTER = 180.0


@dataclass(frozen=True)
class Cam:
    name: str
    url: str
    kind: str            # snapshot | rtsp
    transport: str = "tcp"
    mode: str = "stream"


def parse_line(line: str) -> Cam:
    """``Name = url [transport=tcp|udp] [mode=stream|grab]``. Raises ``ValueError`` with a short rule name only."""
    name, eq, rest = line.partition("=")
    name, rest = name.strip(), rest.strip()
    if not eq or not NAME.fullmatch(name) or not name.isprintable():
        raise ValueError("camera-name")
    parts = rest.split()
    if not parts:
        raise ValueError("bad-url")
    url, opts = parts[0], {}
    for o in parts[1:]:
        k, e, v = o.partition("=")
        if not e or k not in OPTIONS or v not in OPTIONS[k]:
            raise ValueError("camera-option")
        opts[k] = v
    bad = check_url(url)
    if bad:
        raise ValueError(bad)
    kind = "rtsp" if urlsplit(url).scheme.lower() in ("rtsp", "rtsps") else "snapshot"
    return Cam(name, url, kind, opts.get("transport", "tcp"), opts.get("mode", "stream"))


def parse_cameras(lines: Any) -> list[Cam]:
    out: list[Cam] = []
    for line in lines or []:
        out.append(parse_line(str(line)))
    names = [c.name for c in out]
    if len(set(names)) != len(names):
        raise ValueError("duplicate-name")
    return out


class CameraPlugin(Plugin):
    api = 1
    name = "camera"
    title = "Camera (snapshot URL or RTSP)"
    category = "cameras"
    page_scenes = ("cameras",)
    summary = "Camera pictures from a snapshot URL or an RTSP stream."
    requires = ("ffmpeg",)  # RTSP streams only; snapshot URLs work without
    requires_when = {"ffmpeg": {"field": "cameras", "pattern": "rtsps?://"}}
    keywords = ('cctv', 'rtsp', 'snapshot', 'video')
    default_interval = 60.0
    secrets = {"password": "Camera password (used for {password} and for basic/digest authentication)",
               "token": "Bearer token (auth: bearer; also {token} in a URL)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["cameras"],
        "properties": {
            "cameras": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": MAX_CAMERAS,
                        "title": "Cameras",
                        "description": "One per line: Name = url [transport=tcp|udp] [mode=stream|grab]. http(s) URLs "
                                       "are snapshots (JPEG/PNG), rtsp(s) URLs are streams read by ffmpeg. No password "
                                       "in the URL: write {password}",
                        "x-ttywall": {"order": 1, "group": "Cameras"}},
            "username": {"type": "string", "title": "Username",
                         "description": "Used for basic/digest authentication and for {username} in URLs",
                         "x-ttywall": {"order": 2, "group": "Login"}},
            "auth": {"enum": ["none", "basic", "digest", "bearer"], "default": "none", "title": "Snapshot authentication",
                     "description": "How snapshot cameras are asked for the picture (RTSP puts the login into the stream address)",
                     "x-ttywall": {"order": 3, "group": "Login"}},
            "monitor": {"type": "boolean", "default": False, "title": "Report cameras without a picture",
                        "description": "Fetch one picture of every camera each interval, even when no display shows it "
                                       "(uses bandwidth; off by default)",
                        "x-ttywall": {"order": 4, "group": "Problems"}},
            "severity": {"type": "object", "additionalProperties": False, "title": "Severity overrides",
                         "properties": {"no_picture": {"enum": ["ok", "info", "warn", "crit"], "default": "warn",
                                                       "title": "No picture for 3 minutes"}},
                         "x-ttywall": {"order": 5, "group": "Problems", "advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._fails: dict[str, float] = {}

    @classmethod
    def check_config(cls, options: Mapping[str, Any]) -> tuple[list[str | int], str] | None:
        for i, line in enumerate(options.get("cameras") or []):
            try:
                parse_line(str(line))
            except ValueError as e:
                return ["cameras", i], str(e)
        try:
            parse_cameras(options.get("cameras"))
        except ValueError as e:
            return ["cameras"], str(e)
        return None

    # -- pictures --

    def _cams(self, ctx: Context) -> dict[str, Cam]:
        return {c.name: c for c in parse_cameras(ctx.config.get("cameras"))}

    def _values(self, ctx: Context) -> dict[str, str]:
        v = {}
        for k in ("password", "token"):
            s = ctx.secret(k)
            if s:
                v[k] = s
        u = ctx.config.get("username")
        if u:
            v["username"] = str(u)
        return v

    def _secret_list(self, ctx: Context) -> list[str]:
        try:
            return [ctx.secret(k) or "" for k in ("password", "token")]
        except Exception:  # noqa: BLE001
            return []

    def _snapshot_fetcher(self, ctx: Context, cam: Cam) -> Callable[[], Any]:
        values = self._values(ctx)
        auth = str(ctx.config.get("auth") or "none")
        url = fill(cam.url, values)
        user, pw = values.get("username", ""), values.get("password", "")
        if auth in ("basic", "digest") and not (user and pw):
            raise AuthError(f"auth: {auth} needs a username and the password secret")
        if auth == "bearer" and not values.get("token"):
            raise AuthError("auth: bearer needs the token secret")
        mw = (aiohttp.DigestAuthMiddleware(user, pw),) if auth == "digest" else ()
        session = ctx.http()

        async def fetch() -> bytes:
            kw: dict[str, Any] = {"allow_redirects": False}
            if auth == "basic":
                kw["auth"] = aiohttp.BasicAuth(user, pw)
            elif auth == "bearer":
                kw["headers"] = {"Authorization": f"Bearer {values['token']}"}
            elif mw:
                kw["middlewares"] = mw
            with private_url("the camera"):  # a placeholder may put the password in the URL
                async with session.get(url, **kw) as r:
                    if r.status in (401, 403):
                        raise AuthError("the camera rejected the login")
                    if 300 <= r.status < 400:
                        raise ConnectionError("the camera redirected the request (redirects are not followed)")
                    if r.status != 200:
                        raise ConnectionError(f"the camera answered HTTP {r.status}")
                    return await read_limited(r)

        return fetch

    def _rtsp_url(self, ctx: Context, cam: Cam) -> str:
        values = self._values(ctx)
        url = fill(cam.url, values)
        if "{" in cam.url:      # the placeholders carry the login
            return url
        user, pw = values.get("username"), values.get("password")
        if not user:
            return url
        u = urlsplit(url)
        cred = quote(user, safe="") + (":" + quote(pw, safe="") if pw else "")
        return urlunsplit(u._replace(netloc=f"{cred}@{u.netloc}"))

    async def frames(self, ctx: Context, camera: str, *, interval: float):  # type: ignore[override]
        cam = self._cams(ctx).get(camera)
        if cam is None:
            raise ValueError("no such camera in this source")
        if cam.kind == "snapshot":
            async for data in snapshot_loop(self._snapshot_fetcher(ctx, cam), interval):
                yield data
            return
        mode = cam.mode if interval < 30 else "grab"
        async with aclosing(_ffmpeg.pictures(self._rtsp_url(ctx, cam), interval=interval, transport=cam.transport,
                                             mode=mode, secrets=lambda: self._secret_list(ctx))) as it:
            async for pic in it:      # closed with this generator: ffmpeg does not wait for the garbage collector
                yield pic

    async def _one(self, ctx: Context, cam: Cam) -> bytes:
        if cam.kind == "snapshot":
            return await asyncio.wait_for(self._snapshot_fetcher(ctx, cam)(), 15)
        return await _ffmpeg.probe_one(self._rtsp_url(ctx, cam), transport=cam.transport,
                                       secrets=lambda: self._secret_list(ctx))

    # -- the source itself --

    def _facts(self, cams: dict[str, Cam]) -> dict[str, Any]:
        facts: dict[str, Any] = {}
        for c in cams.values():
            facts[f"camera/{c.name}/name"] = c.name
            facts[f"camera/{c.name}/input"] = c.kind
        return facts

    async def run(self, ctx: Context) -> None:
        cams = self._cams(ctx)
        monitor = ctx.config.get("monitor") is True
        sev = Severity.parse((ctx.config.get("severity") or {}).get("no_picture", "warn"))
        while True:
            items: list[Item] = []
            if monitor:
                for c in cams.values():
                    now = self._now()
                    try:
                        await self._one(ctx, c)
                        self._fails.pop(c.name, None)
                        items.append(Item(f"camera/{c.name}", c.name, Severity.OK, "picture ok"))
                    except AuthError:
                        raise
                    except Exception as e:  # noqa: BLE001
                        since = self._fails.setdefault(c.name, now)
                        down = now - since >= NO_PICTURE_AFTER
                        ctx.logger.debug("camera check failed: %s", type(e).__name__)
                        items.append(Item(f"camera/{c.name}", c.name, sev if down else Severity.OK,
                                          "no picture" if down else "picture failed", since if down else None))
            ctx.publish(Snapshot(items=tuple(items), facts=self._facts(cams)))
            await asyncio.sleep(ctx.interval)

    async def test(self, ctx: Context) -> str:
        cams = list(self._cams(ctx).values())[:4]
        out = []
        for c in cams:
            t0 = time.perf_counter()
            try:
                out.append(f"{c.name}: {describe(await self._one(ctx, c))} in {time.perf_counter() - t0:.1f} s")
            except AuthError:
                raise
            except Exception as e:  # noqa: BLE001
                # cleaned before cutting (a cut secret would not be found): URLs and secret values go
                why = _ffmpeg._clean(str(e), self._secret_list(ctx))[:80]
                out.append(f"{c.name}: failed ({type(e).__name__}: {why})")
        return "; ".join(out) or "no cameras"


CameraPlugin.widgets = {"camera": CameraWidget}
