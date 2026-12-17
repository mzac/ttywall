"""Parts of the adsb plugin that talk to a Flightradar24 receiver box (docs/plugins/adsb.md).

HTTP Digest (RFC 7616: SHA-256 and MD5, ``qop=auth``, ``userhash``), the tolerant parser of the box's
``flights.js`` (JSONP with empty array slots, so not JSON) and of its status page. Standard library only.
Privacy: the status page also carries the radar code, IP addresses and the MAC address; the parsers read only the
fields they list and nothing else leaves them.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
from typing import Any

MAX_FLIGHTS = 4000  # aircraft read from one flights.js
_PARAM = re.compile(r'([A-Za-z][A-Za-z0-9_-]*)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,"]*))')
_HASHES = {"SHA-256": hashlib.sha256, "SHA-256-SESS": hashlib.sha256, "MD5": hashlib.md5, "MD5-SESS": hashlib.md5}


def parse_challenges(headers: list[str]) -> list[dict[str, str]]:
    """Digest challenges of the ``WWW-Authenticate`` headers, the strongest hash first (SHA-256 before MD5)."""
    out = []
    for h in headers:
        for part in re.split(r"(?i)(?:^|,\s*)(?=digest\s)", h):
            if not part.strip().lower().startswith("digest"):
                continue
            body = part.strip()[6:]
            ch = {k.lower(): re.sub(r"\\(.)", r"\1", q) if q else v for k, q, v in _PARAM.findall(body)}
            if ch.get("nonce") and ch.get("algorithm", "MD5").upper() in _HASHES:
                out.append(ch)
    out.sort(key=lambda c: 0 if c.get("algorithm", "MD5").upper().startswith("SHA-256") else 1)
    return out


class Digest:
    """Answers one server's Digest challenge; keeps the nonce and a counter for the next requests."""

    def __init__(self, username: str, password: str) -> None:
        self.user, self.pw = username, password
        self.ch: dict[str, str] | None = None
        self.nc = 0

    def accept(self, headers: list[str]) -> bool:
        """Take a new challenge (first request, or ``stale``/401 again); False when the server offers none we can answer."""
        chs = parse_challenges(headers)
        if not chs:
            return False
        same = self.ch is not None and self.ch.get("nonce") == chs[0]["nonce"]
        self.ch = chs[0]
        if not same:
            self.nc = 0  # a new nonce starts counting at 1; the same nonce keeps counting (no replayed nc)
        return True

    @property
    def ready(self) -> bool:
        return self.ch is not None

    def header(self, method: str, uri: str, cnonce: str | None = None) -> str:
        ch = self.ch
        assert ch is not None
        alg = ch.get("algorithm", "MD5")
        H = _HASHES[alg.upper()]

        def h(s: str) -> str:
            return H(s.encode()).hexdigest()

        realm, nonce = ch.get("realm", ""), ch["nonce"]
        qops = [q.strip() for q in ch.get("qop", "").split(",") if q.strip()]
        qop = "auth" if "auth" in qops else ""
        self.nc += 1
        nc = f"{self.nc:08x}"
        cn = cnonce or os.urandom(8).hex()
        userhash = ch.get("userhash", "").lower() == "true"
        user = h(f"{self.user}:{realm}") if userhash else self.user
        ha1 = h(f"{self.user}:{realm}:{self.pw}")
        if alg.upper().endswith("-SESS"):
            ha1 = h(f"{ha1}:{nonce}:{cn}")
        ha2 = h(f"{method}:{uri}")
        resp = h(f"{ha1}:{nonce}:{nc}:{cn}:{qop}:{ha2}") if qop else h(f"{ha1}:{nonce}:{ha2}")

        def q(v: str) -> str:
            return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'

        parts = [f"username={q(user)}", f"realm={q(realm)}", f"nonce={q(nonce)}", f"uri={q(uri)}",
                 f"algorithm={alg}", f"response={q(resp)}"]
        if qop:
            parts += [f"qop={qop}", f"nc={nc}", f"cnonce={q(cn)}"]
        if userhash:
            parts.append("userhash=true")
        if ch.get("opaque"):
            parts.append(f"opaque={q(ch['opaque'])}")
        return "Digest " + ", ".join(parts)

    def is_stale(self, headers: list[str]) -> bool:
        return any(c.get("stale", "").lower() == "true" for c in parse_challenges(headers))


# ---- flights.js -----------------------------------------------------------------------------------------------


_SLOTS = re.compile(r'(?P<s>"(?:[^"\\]|\\.)*")|(?P<e>,(?=\s*[,\]]))|(?P<b>\[(?=\s*,))|(?P<t>,(?=\s*\}))')
_SLOT_SUB = {"e": ",null", "b": "[null", "t": ""}


def _fill_empty_slots(s: str) -> str:
    """``[1,,2]`` -> ``[1,null,2]``, ``[,1]`` and ``[1,]`` likewise, ``{"a":1,}`` -> ``{"a":1}`` (never inside
    strings). One linear regex pass, fast up to the 2 MiB cap."""
    return _SLOTS.sub(lambda m: m.group() if m.lastgroup == "s" else _SLOT_SUB[m.lastgroup or "s"], s)


def parse_flights_js(raw: bytes | str) -> dict[str, list[Any]]:
    """The object of ``fr24_callback({...});`` -> ``{id: [slots]}``. ValueError when it cannot be read."""
    text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
    a, b = text.find("{"), text.rfind("}")
    if a < 0 or b < a:
        raise ValueError("flights.js has an unexpected layout")
    try:
        doc = json.loads(_fill_empty_slots(text[a:b + 1]), parse_constant=lambda c: None)
    except (ValueError, RecursionError):
        raise ValueError("flights.js is not readable") from None
    if not isinstance(doc, dict):
        raise ValueError("flights.js has an unexpected layout")
    out: dict[str, list[Any]] = {}
    for k, v in doc.items():
        if isinstance(v, list):
            out[str(k)] = v
            if len(out) >= MAX_FLIGHTS:
                break
    return out


# ---- status page -----------------------------------------------------------------------------------------------

_NUM = r"-?\d+(?:\.\d+)?"


_OPEN = re.compile(r"<(script|style)\b", re.I)
_CLOSE = {"script": re.compile(r"</script[^<>]*>", re.I), "style": re.compile(r"</style[^<>]*>", re.I)}


def _lines(page: str) -> list[str]:
    parts, i = [], 0
    while m := _OPEN.search(page, i):  # drop <script>/<style> blocks (an unclosed one ends the page); linear
        parts.append(page[i:m.start()])
        c = _CLOSE[m.group(1).lower()].search(page, m.end())
        if c is None:
            i = len(page)
            break
        i = c.end()
    parts.append(page[i:])
    text = html.unescape(re.sub(r"<[^<>]*>", "\n", "\n".join(parts)))
    return [ln for ln in (re.sub(r"\s+", " ", x).strip() for x in text.split("\n")) if ln]


def _value(lines: list[str], label: str, start: int = 0) -> tuple[str | None, int]:
    """The text after ``label`` on its line, or the next line when nothing follows; and the line index."""
    low = label.lower()
    for i in range(start, len(lines)):
        ln = lines[i]
        if ln.lower().startswith(low):
            rest = ln[len(label):].lstrip(" :\t")
            if rest:
                return rest, i
            if i + 1 < len(lines):
                return lines[i + 1], i
    return None, -1


def parse_status(page: str) -> dict[str, Any]:
    """Only these fields: feeding (bool), uptime (text), temp_c, gps_ok, antenna_ok, sats, gps (lat, lon), version.
    The radar code, the IP addresses and the MAC address are never looked at."""
    lines = _lines(page[:512 * 1024])
    out: dict[str, Any] = {}
    v, _ = _value(lines, "FR24 feeding")
    if v:
        w = v.split()[0].upper().strip(".,;")
        if w in ("YES", "NO"):
            out["feeding"] = w == "YES"
    v, _ = _value(lines, "Uptime")
    if v:
        out["uptime"] = "".join(c for c in v if " " <= c <= "~")[:24].strip()
    v, _ = _value(lines, "Temperature")
    if v and (m := re.match(_NUM, v)):
        out["temp_c"] = float(m.group())
    gi = next((i for i, ln in enumerate(lines) if "gps" in ln.lower()), None)
    if gi is not None:
        v, _ = _value(lines, "Status", gi)
        if v:
            out["gps_ok"] = v.split()[0].upper().strip(".,;") == "OK"
        v, _ = _value(lines, "GPS position", gi - 1 if gi else 0)
        if v and (m := re.match(rf"({_NUM})\s*,\s*({_NUM})", v)):
            lat, lon = float(m.group(1)), float(m.group(2))
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                out["gps"] = (lat, lon)
    v, _ = _value(lines, "Antenna status")
    if v:
        out["antenna_ok"] = v.split()[0].upper().strip(".,;") == "OK"
    v, _ = _value(lines, "Satellites used")
    if v and (m := re.match(r"\d+", v)):
        out["sats"] = int(m.group())
    full = " ".join(lines[:80])
    if m := re.search(r"(?i)\b(?:firmware|version)\s*:?\s*v?(\d+\.\d+(?:\.\d+)?)", full):
        out["version"] = m.group(1)
    return out
