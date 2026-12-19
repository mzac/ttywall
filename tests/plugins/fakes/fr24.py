"""A fake Flightradar24 receiver box: ``/flights.js`` (JSONP with empty slots), ``/stats.json``, ``/`` (status page),
all behind HTTP Digest (SHA-256 with userhash, or MD5). Everything is made up: aircraft around 0/0, a GPS position
near 0/0 and private fields (radar code, IPs, MAC) with recognisable fake values that tests assert never leak.
Only GET is allowed; ``systemctl.php`` and ``settings.php`` (they change the box) are violations too."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase

USER, PASSWORD, REALM = "fakeuser", "fake-password-123", "r7Qx2LmZ"
GPS_LAT, GPS_LON = 0.2468, -0.1357
PRIVATE = ("T-ZZ9999", "192.0.2.77", "198.51.100.88", "02:00:5e:10:20:30")  # radar code, internal, external IP, MAC


def flights_js(n_pos: int = 3, n_nopos: int = 2) -> str:
    """Synthetic flights.js: aircraft with a position (lat/lon from 0/0 outwards), some without, sparse slots."""
    parts = []
    for i in range(n_pos):
        hx = f"ABC{i:03X}"
        lat, lon = round(0.10 + 0.05 * i, 4), round(-0.20 + 0.04 * i, 4)
        sq = "" if i % 2 else "1200"  # an empty squawk is a bare comma
        parts.append(f'"{hx}":["{hx}",{lat},{lon},{224 - i},{35325 - 1000 * i},503,{sq},0,"","",0,"","","",false,0,"ZZZ{100 + i}"]')
    for i in range(n_nopos):
        hx = f"DEF{i:03X}"
        parts.append(f'"{hx}":["{hx}",0,0,69,400,55,,0,"","",0,"","","",{"true" if i == 0 else "false"},0,]')
    return "fr24_callback({" + ",".join(parts) + "});"


def status_page(feeding: bool = True, gps_ok: bool = True, antenna_ok: bool = True) -> str:
    return f"""<html><head><title>FR24 Receiver</title><script>var radar = "{PRIVATE[0]}";</script></head><body>
<table><tr><td>Uptime</td><td>3 days, 04:05</td></tr>
<tr><td>FR24 feeding</td><td>{'YES' if feeding else 'NO'}</td></tr>
<tr><td>FR24 radar code</td><td>{PRIVATE[0]}</td></tr>
<tr><td>1090MHz aicraft</td><td>12</td></tr>
<tr><td>Temperature</td><td>33.7&#8451</td></tr></table>
<h3>GPS</h3><table><tr><td>Status</td><td>{'OK' if gps_ok else 'No fix'}</td></tr>
<tr><td>GPS position</td><td>{GPS_LAT},{GPS_LON} 12m [MSL]</td></tr>
<tr><td>Antenna status</td><td>{'OK' if antenna_ok else 'Open'}</td></tr>
<tr><td>Satellites used</td><td>9</td></tr></table>
<tr><td>External IP</td><td>{PRIVATE[2]}</td></tr><tr><td>Internal IP</td><td>{PRIVATE[1]}</td></tr>
<tr><td>MAC address</td><td>{PRIVATE[3]}</td></tr></body></html>"""


class FakeFr24(FakeBase):
    def __init__(self, algorithm: str = "SHA-256", userhash: bool = True, qop: bool = True) -> None:
        super().__init__()
        self.algorithm, self.userhash, self.qop = algorithm, userhash, qop
        self.nonce_n = 0
        self.nonces: set[str] = set()  # every challenge hands out a new nonce; all stay valid until forget_nonces()
        self.nonce = ""
        self.password = PASSWORD
        self.auth_required = True
        self.expire_next = False  # answer the next authorised request 401 stale=true with a new nonce
        self.flights = flights_js()
        self.stats_f1090 = [140.0, 150.0, 160.0]
        self.temp = 41.0
        self.page = status_page()
        self.unauthorised = 0
        self.authorised = 0
        self.stale_flag = True  # False: an unknown nonce gets a plain 401 without stale=true (some servers do that)
        self.last_nc: dict[str, int] = {}  # nonce -> highest nc seen: a repeated nc is a replay and refused
        self.auth_headers: list[str] = []

    def allowed(self, method: str, path: str) -> bool:
        return method == "GET" and not re.search(r"systemctl\.php|settings\.php", path)

    def _new_nonce(self) -> str:
        self.nonce_n += 1
        self.nonce = f"nonce{self.nonce_n:04d}abcdef"
        self.nonces.add(self.nonce)
        return self.nonce

    def forget_nonces(self) -> None:
        """Every nonce handed out so far expires (server restart, nonce lifetime over)."""
        self.nonces.clear()

    def _h(self, s: str) -> str:
        return (hashlib.sha256 if self.algorithm == "SHA-256" else hashlib.md5)(s.encode()).hexdigest()

    def challenge(self, stale: bool = False) -> web.Response:
        v = f'Digest realm="{REALM}", nonce="{self._new_nonce()}", algorithm={self.algorithm}'
        if self.qop:
            v += ', qop="auth"'
        if self.userhash:
            v += ", userhash=true"
        if stale:
            v += ", stale=true"
        return web.Response(status=401, headers={"WWW-Authenticate": v}, text="auth")

    def check(self, request: web.Request) -> str | None:
        """None when authorised, else why not."""
        h = request.headers.get("Authorization", "")
        if h:
            self.auth_headers.append(h)
        if not h.lower().startswith("digest "):
            return "none"
        p = _digest_params(h[7:])
        nonce = p.get("nonce", "")
        if nonce not in self.nonces:
            return "stale"
        user = self._h(f"{USER}:{REALM}") if self.userhash else USER
        if p.get("username") != user or p.get("realm") != REALM:
            return "bad"
        if p.get("uri") != request.path_qs:
            return "bad"
        if p.get("algorithm", "").upper() != self.algorithm:
            return "bad"
        ha1 = self._h(f"{USER}:{REALM}:{self.password}")
        ha2 = self._h(f"{request.method}:{p['uri']}")
        if self.qop:
            want = self._h(f"{ha1}:{nonce}:{p.get('nc')}:{p.get('cnonce')}:auth:{ha2}")
        else:
            want = self._h(f"{ha1}:{nonce}:{ha2}")
        if p.get("response") != want:
            return "bad"
        if self.qop:
            nc = int(p.get("nc") or "0", 16)
            if nc <= self.last_nc.get(nonce, 0):
                return "bad"  # replayed or not counting
            self.last_nc[nonce] = nc
        return None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.auth_required:
            why = self.check(request)
            if why is not None:
                self.unauthorised += 1
                return self.challenge(stale=why == "stale" and self.stale_flag)
            if self.expire_next:
                self.expire_next = False
                self.forget_nonces()
                return self.challenge(stale=True)
        self.authorised += 1
        path = request.path
        if path == "/flights.js":
            return web.Response(text=self.flights, content_type="application/javascript")
        if path == "/stats.json":
            doc: dict[str, Any] = {"resolution": 1, "end": 1_800_000_000, "more": False, "blocks": [
                {"time": 1_799_999_990, "sync": True, "data": {
                    "temp": [self.temp] * len(self.stats_f1090), "fr24": [0] * len(self.stats_f1090),
                    "eth": [1] * len(self.stats_f1090), "sats": [9] * len(self.stats_f1090),
                    "f1090": self.stats_f1090}}]}
            return web.Response(text=json.dumps(doc), content_type="application/json")
        if path == "/":
            return web.Response(text=self.page, content_type="text/html")
        return web.Response(status=404, text="not found")


def _digest_params(s: str) -> dict[str, str]:
    """``k=v, k="v"`` pairs of a Digest Authorization header, parsed left to right in one pass (no backtracking)."""
    out: dict[str, str] = {}
    i, n = 0, len(s)
    while i < n:
        while i < n and s[i] in " \t,":
            i += 1
        j = i
        while j < n and (s[j].isalnum() or s[j] == "_"):
            j += 1
        if j == i or j >= n or s[j] != "=":
            i = j + 1
            continue
        key, j = s[i:j].lower(), j + 1
        if j < n and s[j] == '"':
            end = s.find('"', j + 1)
            end = n if end < 0 else end
            out[key], i = s[j + 1:end], end + 1
        else:
            end = j
            while end < n and s[end] not in " \t\r\n,":
                end += 1
            out[key], i = s[j:end], end
    return out
