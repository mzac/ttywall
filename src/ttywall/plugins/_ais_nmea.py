"""The raw NMEA inputs of the ``ais`` plugin: ``NmeaTable`` merges decoded messages per MMSI into rows of the shape
the AIS-catcher API gives (so ``_ais.normalise`` serves both), and the TCP reader and UDP receiver feed it.

Listen or connect only: the TCP connection is never written to and the UDP endpoint has no ``sendto`` call.

No coordinate is kept: a position is turned into km east and north of the observer as it arrives (without an observer
it is dropped). Memory only, and bounded: ``MAX_VESSELS`` (the one heard longest ago goes first), ``MAX_SAFETY``.
"""

from __future__ import annotations

import asyncio
import ipaddress
import math
import socket
from collections import OrderedDict, deque
from typing import Any, Callable, Hashable, Mapping

from ttywall.plugins._adsb import NM_KM, offset_km
from ttywall.plugins._ais import NAV_STATUSES, STALE_S, is_distress
from ttywall.plugins._aivdm import Decoder, Lines, Message

MAX_VESSELS = 5000
MAX_SAFETY = 20
MAX_DATAGRAM = 8192
MAX_KN = 100.0  # a position further away than this speed allows is a wrong report
JUMP_SLACK_KM = 0.5  # the coarse long range position, and jitter
JUMP_GIVE_UP = 3  # this many in a row: the earlier position was the wrong one
RATE_S = 60.0
CONNECT_S = 5.0
RECONNECT_MIN, RECONNECT_MAX = 1.0, 30.0

_CLASS_A, _CLASS_B = (1, 2, 3, 5), (18, 19, 24)
_STATIC = ("name", "callsign", "imo", "destination", "eta", "ship_type", "draught_m", "to_bow_m", "to_stern_m",
           "to_port_m", "to_starboard_m")
_MOTION = ("speed_kn", "course_deg", "heading_deg")


def class_of(transponder: str, ship_type: int | None) -> str:
    """The ``class`` of the API from what the messages say."""
    fixed = {"base_station": "base_station", "aton": "aton", "sar_aircraft": "plane", "sart_epirb": "sart_epirb"}
    if transponder in fixed:
        return fixed[transponder]
    if ship_type is not None:
        band = {4: "high_speed", 5: "special", 6: "passenger", 7: "cargo", 8: "tanker"}.get(ship_type // 10)
        if ship_type == 30:
            return "fishing"
        if 31 <= ship_type <= 35:
            return "special"
        if band:
            return band
    if transponder == "class_b":
        return "class_b"
    return "unknown" if ship_type is None else "other"


class NmeaTable:
    def __init__(self, home: tuple[float, float] | None, own_ship: bool = False, safety: bool = False) -> None:
        self.home, self.own_ship, self.safety_on = home, own_ship, safety
        self.decoder = Decoder()
        self.vessels: OrderedDict[int, dict[str, Any]] = OrderedDict()  # heard longest ago first
        self.jumps = 0
        self.last_valid: float | None = None  # monotonic time of the last good sentence
        self._safety: deque[tuple[float, int, str, int]] = deque(maxlen=MAX_SAFETY)
        self._safety_id = 0
        self._counts: deque[list[int]] = deque()  # [second, messages] of the last minute

    # ---- input ------------------------------------------------------------------------------------------------

    def lines(self, clock: Callable[[], float], wall: Callable[[], float], sender: Hashable = None) -> Lines:
        """A line splitter that feeds this table (one per connection or sender)."""
        def bad() -> None:
            self.decoder.bad += 1

        return Lines(lambda text: self.line(text, clock(), wall(), sender), bad)

    def line(self, text: str, mono: float, now: float, sender: Hashable = None) -> None:
        before = self.decoder.sentences
        msg = self.decoder.line(text, mono, sender)
        if self.decoder.sentences == before:
            return
        self.last_valid = mono
        if msg is not None:
            second = int(mono)
            if self._counts and self._counts[-1][0] == second:
                self._counts[-1][1] += 1
            else:
                self._counts.append([second, 1])
                while self._counts[0][0] <= second - RATE_S:
                    self._counts.popleft()
            if self.own_ship or not msg.own:
                self.take(msg, now)

    def rate(self, mono: float) -> int:
        """Messages in the last minute."""
        return sum(n for t, n in self._counts if t > mono - RATE_S)

    # ---- the model --------------------------------------------------------------------------------------------

    def _vessel(self, mmsi: int) -> dict[str, Any]:
        rec = self.vessels.get(mmsi)
        if rec is None:
            while len(self.vessels) >= MAX_VESSELS:
                self.vessels.popitem(last=False)
            rec = self.vessels[mmsi] = {"mmsi": mmsi, "transponder": "other"}
        else:
            self.vessels.move_to_end(mmsi)
        return rec

    def take(self, msg: Message, now: float) -> None:
        d, kind = msg.data, msg.type
        if kind == 14:
            if self.safety_on and d.get("text"):
                old = next((e for e in self._safety if e[1] == msg.mmsi and e[2] == d["text"]), None)
                if old is not None:  # broadcast again: the same message, heard now
                    self._safety.remove(old)
                else:
                    self._safety_id += 1
                self._safety.append((now, msg.mmsi, d["text"], self._safety_id if old is None else old[3]))
            return
        if kind == 24 and not d:
            return
        rec = self._vessel(msg.mmsi)
        rec["seen"] = now
        # what kind of station: once class B stays class B (it decides what may be shown)
        if kind == 4:
            rec["transponder"] = "base_station"
        elif kind == 9:
            rec["transponder"] = "sar_aircraft"
        elif kind == 21:
            rec["transponder"] = "aton"
        elif f"{msg.mmsi:09d}".startswith(("970", "972", "974")):
            rec["transponder"] = "sart_epirb"
        elif kind in _CLASS_B:
            rec["transponder"] = "class_b"
        elif kind in _CLASS_A and rec["transponder"] == "other":
            rec["transponder"] = "class_a"
        for key in _STATIC:
            if key in d:
                rec[key] = d[key]
        if "lat" not in d and not any(k in d for k in _MOTION) and "status" not in d:
            return
        pos = None
        if self.home is not None and "lat" in d:
            pos = offset_km(self.home[0], self.home[1], d["lat"], d["lon"])
        if pos is not None:
            if kind == 27 and rec.get("pos") and not rec["approx"] and now - rec["pos_t"] <= STALE_S:
                return  # the long range copy of an older, coarser report
            if rec.get("pos") and rec["transponder"] != "sar_aircraft":
                reach = JUMP_SLACK_KM + MAX_KN * NM_KM * max(0.0, now - rec["pos_t"]) / 3600
                if math.dist(pos, rec["pos"]) > reach:
                    rec["rejected"] = rec.get("rejected", 0) + 1
                    if rec["rejected"] < JUMP_GIVE_UP:
                        self.jumps += 1
                        return
            rec.update(pos=pos, pos_t=now, approx=kind == 27, rejected=0)
        if "status" in d:
            rec["status"] = d["status"]
        if kind in (1, 2, 3, 9, 18, 19, 27):
            for key in _MOTION:  # a value that is no longer available must not stay
                rec[key] = d.get(key)

    # ---- output -----------------------------------------------------------------------------------------------

    def expire(self, now: float, after: float) -> None:
        for mmsi in [m for m, r in self.vessels.items() if now - r["seen"] > after]:
            del self.vessels[mmsi]
        for r in self.vessels.values():
            if r.get("pos") and now - r["pos_t"] > after:
                r["pos"] = None

    def rows(self, now: float, max_km: float = 0.0, distress: bool = False) -> list[dict[str, Any]]:
        """The vessels as the API's ``/vessels`` rows. With ``max_km`` and an observer, those further away (or without
        a position yet) are left out before they reach the plugin's table; distress devices stay with ``distress``."""
        out = []
        for r in self.vessels.values():
            pos, tr = r.get("pos"), r["transponder"]
            status = r.get("status", -1)
            row = {k: r[k] for k in _STATIC + _MOTION if r.get(k) is not None}
            row.update(mmsi=r["mmsi"], transponder_type=tr, age_s=max(0.0, now - r["seen"]),
                       **{"class": class_of(tr, r.get("ship_type"))})
            if 0 <= status < len(NAV_STATUSES):
                row["nav_status"] = NAV_STATUSES[status]
            if max_km and self.home is not None and (pos is None or math.hypot(*pos) > max_km):
                keep = distress and is_distress({"mmsi": r["mmsi"], "status": status, "cls": row["class"], "tr": tr})
                if not keep:
                    continue
            if pos:
                row.update(distance_nm=math.hypot(*pos) / NM_KM,
                           bearing_deg=math.degrees(math.atan2(pos[0], pos[1])) % 360)
            out.append(row)
        return out

    def safety_events(self, iso: Callable[[float], str]) -> list[Mapping[str, Any]]:
        """Safety broadcasts in the shape of the API's journal; the id names no one."""
        return [{"id": f"nmea_{n}", "time": iso(t), "kind": "safety", "mmsi": mmsi, "text": text}
                for t, mmsi, text, n in self._safety]


# ---- the network ------------------------------------------------------------------------------------------------


async def tcp_read(host: str, port: int, table: NmeaTable, silence: float, state: dict[str, str | None],
                   wall: Callable[[], float], delays: tuple[float, float] = (RECONNECT_MIN, RECONNECT_MAX)) -> None:
    """Connect, read, reconnect with back-off. Nothing is ever written to the socket. A connection with no good
    sentence for ``silence`` seconds is dropped. ``state["error"]`` says why; it names the port, never the host."""
    loop = asyncio.get_running_loop()
    delay = delays[0]
    while True:
        writer = None
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), CONNECT_S)
            lines = table.lines(loop.time, wall)
            since = loop.time()
            while True:
                left = silence - (loop.time() - max(since, table.last_valid or since))
                if left <= 0:
                    state["error"] = f"no AIS sentences for {silence:g} s"
                    break
                try:
                    data = await asyncio.wait_for(reader.read(65536), left)
                except asyncio.TimeoutError:
                    continue
                if not data:
                    state["error"] = f"the other end closed the NMEA connection (port {port})"
                    break
                before = table.decoder.sentences
                lines.feed(data)
                if table.decoder.sentences != before:
                    state["error"], delay = None, delays[0]
                await asyncio.sleep(0)  # a busy feed must not hold the loop
        except (OSError, asyncio.TimeoutError, UnicodeError):  # UnicodeError: a name that cannot be looked up
            state["error"] = f"cannot connect to the NMEA source (port {port})"
        finally:
            if writer is not None:
                writer.close()
        await asyncio.sleep(delay)
        delay = min(delay * 2, delays[1])


def plain_ip(address: str) -> Any:
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    return getattr(ip, "ipv4_mapped", None) or ip


class UdpReceiver(asyncio.DatagramProtocol):
    """Receive only: there is no ``sendto`` here. Datagrams from outside ``allow`` are counted and dropped."""

    def __init__(self, table: NmeaTable, allow: list[Any], wall: Callable[[], float]) -> None:
        self.table, self.allow, self.wall = table, allow, wall
        self.refused = 0
        self.transport: asyncio.BaseTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr: Any) -> None:
        if self.allow:
            ip = plain_ip(addr[0])
            if not any(ip in net for net in self.allow):
                self.refused += 1
                return
        if len(data) > MAX_DATAGRAM:
            self.table.decoder.bad += 1
            return
        # the parts of one message may come in two datagrams of one sender
        lines = self.table.lines(asyncio.get_running_loop().time, self.wall, addr[:2])
        lines.feed(data)
        lines.finish()

    def error_received(self, exc: Exception) -> None:
        pass

    def close(self) -> None:
        if self.transport is not None:
            self.transport.close()


async def udp_listen(host: str, port: int, table: NmeaTable, allow: list[Any],
                     wall: Callable[[], float]) -> UdpReceiver:
    """Bind one address (``host`` is an IP literal; the caller has no all-interfaces default)."""
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        sock.setblocking(False)
        sock.bind((host, port))
    except OSError as e:
        sock.close()
        raise OSError(f"cannot listen on udp port {port}: {e.strerror}") from None
    proto = UdpReceiver(table, allow, wall)
    await loop.create_datagram_endpoint(lambda: proto, sock=sock)
    return proto
