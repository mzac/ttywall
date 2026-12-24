"""Parts of the adsb plugin that talk to a Flightradar24 receiver box (docs/plugins/adsb.md).

HTTP Digest (from ``_digest``), the tolerant parser of the box's
``flights.js`` (JSONP with empty array slots, so not JSON) and of its status page. Standard library only.
Privacy: the status page also carries the radar code, IP addresses and the MAC address; the parsers read only the
fields they list and nothing else leaves them.
"""

from __future__ import annotations

import html
import json
import re
from typing import Any

from ttywall.plugins._digest import Digest, parse_challenges  # noqa: F401 - used by adsb

MAX_FLIGHTS = 4000  # aircraft read from one flights.js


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
