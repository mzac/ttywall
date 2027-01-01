"""AIVDM decoder of the ``ais`` plugin (inputs ``nmea_tcp``, ``nmea_udp``): NMEA 0183 ``!xxVDM`` sentences with AIS
payloads, after https://gpsd.gitlab.io/gpsd/AIVDM.html. Standard library only; it never touches the network.

Everything comes from the network and is untrusted. A line is at most ``MAX_LINE`` bytes and needs a correct checksum;
a message has at most ``MAX_PARTS`` parts and ``MAX_PAYLOAD`` characters; at most ``MAX_OPEN`` messages are assembled
at once, for ``PART_TIMEOUT`` seconds. What does not fit is counted and dropped; nothing here raises.

Only the message types the source shows are decoded (1-3, 4, 5, 9, 14, 18, 19, 21, 24, 27); the rest is counted by
type. ``Message.data`` holds decoded values with "not available" already removed; positions are degrees (the caller
turns them into distances and drops them). Text is the 6-bit set as sent: the caller cleans it.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Hashable

MAX_LINE = 512
MAX_PARTS = 9
MAX_OPEN = 32
PART_TIMEOUT = 5.0
MAX_PAYLOAD = 200  # characters of 6 bits; the longest AIS message (5 slots) is 168


@dataclass(frozen=True)
class Message:
    type: int
    mmsi: int
    own: bool  # from a VDO sentence: the receiver's own ship
    data: dict[str, Any]


class Lines:
    """Bytes -> lines. At most ``MAX_LINE`` bytes of an unfinished line are carried."""

    def __init__(self, on_line: Callable[[str], None], on_bad: Callable[[], None]) -> None:
        self.on_line, self.on_bad = on_line, on_bad
        self._buf = b""
        self._skip = False  # inside a line that was too long: drop up to its newline

    def feed(self, data: bytes) -> None:
        parts = (self._buf + data).split(b"\n")
        rest = parts.pop()
        for line in parts:
            if self._skip:
                self._skip = False
            elif len(line) > MAX_LINE:
                self.on_bad()
            else:
                self.on_line(line.decode("ascii", "replace").strip())
        if len(rest) > MAX_LINE:
            if not self._skip:
                self.on_bad()
            self._skip, rest = True, b""
        self._buf = rest

    def finish(self) -> None:
        """The last line of a datagram, which may come without a newline."""
        if self._buf or self._skip:
            self.feed(b"\n")


def checksum(body: str) -> int:
    out = 0
    for c in body:
        out ^= ord(c)
    return out & 0xFF


def split_sentence(line: str) -> tuple[bool, int, int, str, str, str, int] | None:
    """``(own, parts, part, sequence id, channel, payload, fill bits)`` of one VDM/VDO line with a right checksum,
    else None. A leading NMEA 4 tag block (``\\...\\``) is skipped."""
    for _ in range(2):  # a tag block, possibly one per hop
        if line.startswith("\\"):
            end = line.find("\\", 1)
            if end < 0:
                return None
            line = line[end + 1:]
    if len(line) < 16 or line[0] != "!" or line[3:6] not in ("VDM", "VDO") or line[-3] != "*":
        return None
    body, given = line[1:-3], line[-2:]
    if any(c not in "0123456789abcdefABCDEF" for c in given) or not body.isascii() or int(given, 16) != checksum(body):
        return None
    f = body.split(",")
    if len(f) != 7:
        return None
    _, total, part, seq, channel, payload, fill = f
    if not (_digit(total, 1, MAX_PARTS) and _digit(part, 1, MAX_PARTS) and _digit(fill, 0, 5)) or int(part) > int(total):
        return None
    if len(seq) > 1 or len(channel) > 1 or len(payload) > MAX_PAYLOAD:
        return None
    if any(not ("0" <= c <= "W" or "`" <= c <= "w") for c in payload):
        return None
    return line[3:6] == "VDO", int(total), int(part), seq, channel, payload, int(fill)


def _digit(s: str, lo: int, hi: int) -> bool:
    return len(s) == 1 and s in "0123456789" and lo <= int(s) <= hi


class Bits:
    """The payload of one message as a bit field; reading past the end gives zero bits."""

    def __init__(self, payload: str, fill: int = 0) -> None:
        value = 0
        for c in payload:
            v = ord(c) - 48
            if v > 40:
                v -= 8
            value = value << 6 | (v & 63)
        self.n = max(0, 6 * len(payload) - fill)
        self.value = value >> min(fill, 6 * len(payload))

    def u(self, start: int, width: int) -> int:
        shift = self.n - start - width
        value = self.value >> shift if shift >= 0 else self.value << -shift
        return value & ((1 << width) - 1)

    def i(self, start: int, width: int) -> int:
        v = self.u(start, width)
        return v - (1 << width) if v >> (width - 1) else v

    def text(self, start: int, chars: int) -> str:
        out = []
        for k in range(chars):
            v = self.u(start + 6 * k, 6)
            if v == 0:  # '@' ends the text
                break
            out.append(chr(v + 64 if v < 32 else v))
        return "".join(out).rstrip()


# ---- one message ----------------------------------------------------------------------------------------------


def _position(b: Bits, lon_at: int, lat_at: int) -> dict[str, Any]:
    lon, lat = b.i(lon_at, 28) / 600000, b.i(lat_at, 27) / 600000
    return {"lat": lat, "lon": lon} if -180 <= lon <= 180 and -90 <= lat <= 90 else {}


def _motion(b: Bits, sog_at: int, cog_at: int, hdg_at: int) -> dict[str, Any]:
    out: dict[str, Any] = {}
    sog, cog, hdg = b.u(sog_at, 10), b.u(cog_at, 12), b.u(hdg_at, 9)
    if sog != 1023:
        out["speed_kn"] = sog / 10
    if cog < 3600:
        out["course_deg"] = cog / 10
    if hdg < 360:
        out["heading_deg"] = hdg
    return out


def _dimensions(b: Bits, at: int) -> dict[str, Any]:
    """Bow, stern, port and starboard of the antenna; all zero = not given."""
    bow, stern, port, starboard = b.u(at, 9), b.u(at + 9, 9), b.u(at + 18, 6), b.u(at + 24, 6)
    out: dict[str, Any] = {}
    if bow or stern:
        out.update(to_bow_m=bow, to_stern_m=stern)
    if port or starboard:
        out.update(to_port_m=port, to_starboard_m=starboard)
    return out


def _named(**values: Any) -> dict[str, Any]:
    """Without the values that say "not available" (an empty text, a zero number)."""
    return {k: v for k, v in values.items() if v not in ("", 0)}


def _class_a(b: Bits) -> dict[str, Any]:
    return {"status": b.u(38, 4), **_position(b, 61, 89), **_motion(b, 50, 116, 128)}


def _base_station(b: Bits) -> dict[str, Any]:
    return _position(b, 79, 107)


def _static(b: Bits) -> dict[str, Any]:
    out = _named(imo=b.u(40, 30), callsign=b.text(70, 7), name=b.text(112, 20), ship_type=b.u(232, 8),
                 destination=b.text(302, 20))
    out.update(_dimensions(b, 240))
    month, day, hour, minute, draught = b.u(274, 4), b.u(278, 5), b.u(283, 5), b.u(288, 6), b.u(294, 8)
    if 1 <= month <= 12 and day:
        out["eta"] = {"month": month, "day": day, "hour": hour, "minute": minute}
    if draught:
        out["draught_m"] = draught / 10
    return out


def _sar_aircraft(b: Bits) -> dict[str, Any]:
    out = _position(b, 61, 89)
    sog, cog = b.u(50, 10), b.u(116, 12)
    if sog != 1023:
        out["speed_kn"] = float(sog)  # whole knots for aircraft
    if cog < 3600:
        out["course_deg"] = cog / 10
    return out


def _safety(b: Bits) -> dict[str, Any]:
    return {"text": b.text(40, min(161, max(0, b.n - 40) // 6))}


def _class_b(b: Bits) -> dict[str, Any]:
    return {**_position(b, 57, 85), **_motion(b, 46, 112, 124)}


def _class_b_extended(b: Bits) -> dict[str, Any]:
    return {**_class_b(b), **_named(name=b.text(143, 20), ship_type=b.u(263, 8)), **_dimensions(b, 271)}


def _aton(b: Bits) -> dict[str, Any]:
    more = min(14, max(0, b.n - 272) // 6)  # the name extension
    name = b.text(43, 20)
    if len(name) == 20 and more:
        name += b.text(272, more)
    return {**_named(name=name), **_position(b, 164, 192), **_dimensions(b, 219), "virtual": bool(b.u(269, 1))}


def _class_b_static(b: Bits) -> dict[str, Any]:
    part = b.u(38, 2)
    if part == 0:
        return {"part": "A", **_named(name=b.text(40, 20))}
    if part != 1 or b.n < 162:
        return {}
    out = {"part": "B", **_named(ship_type=b.u(40, 8), callsign=b.text(90, 7))}
    if not f"{b.u(8, 30):09d}".startswith("98"):  # an auxiliary craft: its mothership's MMSI stands there
        out.update(_dimensions(b, 132))
    return out


def _long_range(b: Bits) -> dict[str, Any]:
    out: dict[str, Any] = {"status": b.u(40, 4)}
    lon, lat = b.i(44, 18) / 600, b.i(62, 17) / 600
    if -180 <= lon <= 180 and -90 <= lat <= 90:
        out.update(lat=lat, lon=lon)
    sog, cog = b.u(79, 6), b.u(85, 9)
    if sog != 63:
        out["speed_kn"] = float(sog)
    if cog < 360:
        out["course_deg"] = float(cog)
    return out


# type -> (bits at least, decoder)
TYPES: dict[int, tuple[int, Callable[[Bits], dict[str, Any]]]] = {
    1: (137, _class_a), 2: (137, _class_a), 3: (137, _class_a), 4: (134, _base_station), 5: (420, _static),
    9: (128, _sar_aircraft), 14: (46, _safety), 18: (133, _class_b), 19: (301, _class_b_extended),
    21: (270, _aton), 24: (160, _class_b_static), 27: (95, _long_range)}


class Decoder:
    """Sentences -> messages, with the assembly of multi-part messages and the counters."""

    def __init__(self) -> None:
        self.sentences = 0  # VDM/VDO lines with a right checksum
        self.messages = 0  # messages decoded
        self.bad = 0  # lines dropped: noise, checksum, length, layout
        self.incomplete = 0  # parts without their message
        self.ignored: dict[int, int] = {}  # message type -> count, for the types not decoded (or too short)
        # (sender, sequence id, channel) -> (time of part 1, parts, payloads)
        self._open: OrderedDict[Hashable, tuple[float, int, list[str]]] = OrderedDict()

    def line(self, text: str, now: float, sender: Hashable = None) -> Message | None:
        """One line; the message it completes, if any. ``now`` is a monotonic time."""
        if not text:
            return None
        got = split_sentence(text)
        if got is None:
            self.bad += 1
            return None
        self.sentences += 1
        own, total, part, seq, channel, payload, fill = got
        if total > 1:
            whole = self._assemble((sender, own, seq, channel), total, part, payload, now)
            if whole is None:
                return None
            payload = whole
        return self._decode(payload, fill, own)

    def _assemble(self, key: Hashable, total: int, part: int, payload: str, now: float) -> str | None:
        while self._open:
            oldest = next(iter(self._open))
            if now - self._open[oldest][0] <= PART_TIMEOUT:
                break
            del self._open[oldest]
            self.incomplete += 1
        have = self._open.get(key)
        if part == 1:
            if have is not None:
                del self._open[key]
                self.incomplete += 1
            while len(self._open) >= MAX_OPEN:
                self._open.popitem(last=False)
                self.incomplete += 1
            self._open[key] = (now, total, [payload])
            return None
        if have is None or have[1] != total or len(have[2]) != part - 1:  # a part lost, or out of order
            if have is not None:
                del self._open[key]
            self.incomplete += 1
            return None
        have[2].append(payload)
        if part < total:
            return None
        del self._open[key]
        whole = "".join(have[2])
        if len(whole) > MAX_PAYLOAD:
            self.bad += 1
            return None
        return whole

    def _decode(self, payload: str, fill: int, own: bool) -> Message | None:
        if not payload:
            self.bad += 1
            return None
        bits = Bits(payload, fill)
        kind, mmsi = bits.u(0, 6), bits.u(8, 30)
        known = TYPES.get(kind)
        if known is None or bits.n < known[0]:
            self.ignored[kind] = self.ignored.get(kind, 0) + 1
            return None
        if not 1 <= mmsi <= 999_999_999:
            self.bad += 1
            return None
        data = known[1](bits)
        self.messages += 1
        return Message(kind, mmsi, own, data)
