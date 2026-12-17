"""SBS-1 / BaseStation reader of the adsb plugin (docs/plugins/adsb.md): the CSV feed on TCP port 30003.

``SbsTable`` turns raw bytes into an in-memory aircraft table; it never touches the network and takes the receive
time from its caller (the time in a line is the receiver's local time and is ignored). Standard library only.
Positions stay in the table as received (the table is memory only); the plugin converts them to km on publish.

Limits: a line is at most ``MAX_LINE`` bytes (longer ones are dropped, counted as malformed), the table holds
``MAX_TABLE`` aircraft, an aircraft expires ``EXPIRE_S`` after its last message and its position after ``POS_EXPIRE_S``.
"""

from __future__ import annotations

import math
import re
from typing import Any

MAX_LINE = 512
MAX_TABLE = 4000
EXPIRE_S = 60.0
POS_EXPIRE_S = 30.0
_HEX6 = re.compile(r"^[0-9A-Fa-f]{6}$")


def _num(s: str, lo: float, hi: float) -> float | None:
    if not s:
        return None
    try:
        v = float(s)
    except ValueError:
        raise ValueError("number") from None
    return v if math.isfinite(v) and lo <= v <= hi else None


def _text(s: str, n: int) -> str:
    return "".join(c for c in s if "!" <= c <= "~")[:n]


class SbsTable:
    def __init__(self) -> None:
        self.ac: dict[str, dict[str, Any]] = {}
        self.msgs = 0  # valid MSG lines
        self.malformed = 0
        self._buf = b""
        self._skip = False  # inside a line that was too long: drop up to its newline

    # ---- bytes -> lines ---------------------------------------------------------------------------------------

    def feed(self, data: bytes, now: float) -> int:
        """Add received bytes (any split, LF or CRLF); returns the number of complete lines seen. Linear in the
        size of ``data``; the carried partial line never exceeds ``MAX_LINE`` bytes."""
        parts = (self._buf + data).split(b"\n")
        rest = parts.pop()  # the unfinished line (b"" when data ended with a newline)
        for line in parts:
            if self._skip:  # the tail of a line that was already too long
                self._skip = False
                continue
            if len(line) > MAX_LINE:
                self.malformed += 1
                continue
            self.line(line.decode("ascii", "replace").strip(), now)
        if len(rest) > MAX_LINE:
            if not self._skip:
                self.malformed += 1
            self._skip, rest = True, b""
        self._buf = rest
        return len(parts)

    # ---- one line ---------------------------------------------------------------------------------------------

    def line(self, text: str, now: float) -> None:
        if not text.startswith("MSG,"):
            return  # SEL, ID, AIR, STA, CLK and noise are not aircraft messages
        f = text.split(",")
        if len(f) < 11 or not f[1].isdigit() or not _HEX6.match(f[4]):
            self.malformed += 1
            return
        t = int(f[1])
        if not 1 <= t <= 8:
            self.malformed += 1
            return
        hx = f[4].lower()
        f += [""] * (22 - len(f))
        rec = self.ac.get(hx)
        if rec is None:
            if len(self.ac) >= MAX_TABLE:
                self.expire(now)
                if len(self.ac) >= MAX_TABLE:
                    return
            rec = {"hex": hx, "flight": "", "alt": None, "gs": None, "trk": None, "vs": None, "sq": -1,
                   "ground": False, "emerg": False, "lat": None, "lon": None, "pos_t": 0.0, "seen": now}
        try:
            upd = self._fields(t, f)
        except ValueError:
            self.malformed += 1
            return
        self.ac[hx] = rec
        self.msgs += 1
        rec["seen"] = now
        pos = upd.pop("pos", None)
        if pos is not None:
            rec["lat"], rec["lon"], rec["pos_t"] = pos[0], pos[1], now
        rec.update(upd)

    @staticmethod
    def _fields(t: int, f: list[str]) -> dict[str, Any]:
        """The values one MSG type carries: 1 callsign; 2 surface position (speed, track, position); 3 airborne
        position; 4 speed, track, vertical rate; 5 altitude, callsign; 6 altitude, squawk, alert/emergency;
        7 altitude; 8 on-ground flag only."""
        out: dict[str, Any] = {}
        if t in (1, 5) and f[10]:
            out["flight"] = _text(f[10], 8)
        if t in (3, 5, 6, 7):
            alt = _num(f[11], -2000, 100000)
            if alt is not None:
                out["alt"] = int(round(alt))
        if t in (2, 4):
            gs, trk = _num(f[12], 0, 2000), _num(f[13], 0, 360)
            if gs is not None:
                out["gs"] = gs
            if trk is not None:
                out["trk"] = trk
        if t == 4:
            vs = _num(f[16], -30000, 30000)
            if vs is not None:
                out["vs"] = vs
        if t in (2, 3):
            lat, lon = _num(f[14], -90, 90), _num(f[15], -180, 180)
            if lat is not None and lon is not None and (lat != 0 or lon != 0):
                out["pos"] = (lat, lon)
        if t == 6:
            sq = _text(f[17], 4)
            if sq.isdigit() and len(sq) == 4:
                out["sq"] = int(sq)
            if f[19]:
                out["emerg"] = f[19] == "-1"
        if t in (2, 6, 7, 8) and f[21]:
            out["ground"] = f[21] == "-1"
        return out

    # ---- time -------------------------------------------------------------------------------------------------

    def expire(self, now: float) -> None:
        for h in [h for h, r in self.ac.items() if now - r["seen"] > EXPIRE_S]:
            del self.ac[h]
        for r in self.ac.values():
            if r["lat"] is not None and now - r["pos_t"] > POS_EXPIRE_S:
                r["lat"] = r["lon"] = None

    def records(self, now: float) -> list[dict[str, Any]]:
        """Copies of the live aircraft in the shape the plugin's other inputs read (``pos`` is filled by the plugin)."""
        self.expire(now)
        return [dict(r) for r in self.ac.values()]
