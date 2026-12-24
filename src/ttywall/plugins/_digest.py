"""HTTP Digest (RFC 7616: SHA-256 and MD5, ``qop=auth``, ``userhash``) for plugins that log in to a local device
(``adsb``'s FR24 receiver box, ``shelly_em``). Standard library only; nothing here logs or quotes a header."""

from __future__ import annotations

import hashlib
import os
import re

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
