"""A fake snapshot camera: none/basic/digest/bearer authentication, a wrong-password answer, slow answers, a 404,
an oversized body and a redirect. Pictures are generated in code (tests/camfakes.py)."""
from __future__ import annotations

import base64
import hashlib

from aiohttp import web

from tests.camfakes import card, jpeg
from tests.plugins.fakes.base import FakeBase

USER, PASSWORD, TOKEN = "viewer", "synthetic-cam-pass-0001", "synthetic-cam-token-0001"
REALM, NONCE = "fakecam", "0123456789abcdef"


def _parse_digest(h: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in h[len("Digest "):].split(","):
        k, _, v = part.strip().partition("=")
        out[k] = v.strip('"')
    return out


class FakeCamera(FakeBase):
    def __init__(self, mode: str = "none") -> None:
        super().__init__()
        self.mode = mode
        self.body = jpeg(card(160, 90, "A"))
        self.auth_seen: list[str] = []
        self.seen_pw: str | None = None

    def _digest_ok(self, request: web.Request) -> bool:
        h = request.headers.get("Authorization", "")
        if not h.startswith("Digest "):
            return False
        d = _parse_digest(h)
        if d.get("username") != USER or d.get("nonce") != NONCE:
            return False
        ha1 = hashlib.md5(f"{USER}:{REALM}:{PASSWORD}".encode()).hexdigest()
        ha2 = hashlib.md5(f"{request.method}:{d.get('uri')}".encode()).hexdigest()
        if d.get("qop"):
            want = hashlib.md5(f"{ha1}:{NONCE}:{d.get('nc')}:{d.get('cnonce')}:{d.get('qop')}:{ha2}".encode()).hexdigest()
        else:
            want = hashlib.md5(f"{ha1}:{NONCE}:{ha2}".encode()).hexdigest()
        return d.get("response") == want

    async def handle(self, request: web.Request) -> web.StreamResponse:
        path = request.path
        if path == "/redirect":
            raise web.HTTPFound("http://other.example.net/snap.jpg")
        if path == "/missing":
            return web.Response(status=404)
        if path == "/big":
            return web.Response(body=b"\xff\xd8" + b"0" * (20 * 1024 * 1024), content_type="image/jpeg")
        if path == "/text":
            return web.Response(text="<html>hi</html>")
        self.auth_seen.append(request.headers.get("Authorization", "")[:6])
        if self.mode == "basic":
            want = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
            if request.headers.get("Authorization") != want:
                return web.Response(status=401, headers={"WWW-Authenticate": f'Basic realm="{REALM}"'})
        elif self.mode == "digest":
            if not self._digest_ok(request):
                return web.Response(status=401, headers={
                    "WWW-Authenticate": f'Digest realm="{REALM}", nonce="{NONCE}", qop="auth", algorithm=MD5'})
        elif self.mode == "bearer":
            if request.headers.get("Authorization") != f"Bearer {TOKEN}":
                return web.Response(status=401)
        elif path.startswith("/q"):
            self.seen_pw = request.query.get("pw")
            if request.query.get("pw") != PASSWORD:
                return web.Response(status=401)
        return web.Response(body=self.body, content_type="image/jpeg")
