"""A minimal, read-only GTFS-realtime reader (protobuf wire format, standard library only).

Only the fields the ``transit`` source reads are decoded: ``FeedMessage`` with ``TripUpdate`` (trip, stop time
updates) and ``Alert`` (active periods, informed entities, effect, severity, header/description). Everything else is
skipped. The input is untrusted: every length is checked against the buffer, nesting is bounded by the schema we walk
(never recursive on the data), and any malformed byte raises ``ValueError``.

Field numbers are those of gtfs-realtime.proto (https://gtfs.org/realtime/proto/).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator

MAX_ENTITIES = 100_000
SCHEDULED, ADDED, UNSCHEDULED, CANCELED = 0, 1, 2, 3  # TripDescriptor.ScheduleRelationship
SKIPPED, NO_DATA = 1, 2  # StopTimeUpdate.ScheduleRelationship
SEV_INFO, SEV_WARNING, SEV_SEVERE = 2, 3, 4  # Alert.SeverityLevel
# Alert.Effect names, by number
EFFECTS = {1: "no service", 2: "reduced service", 3: "significant delays", 4: "detour", 5: "additional service",
           6: "modified service", 7: "other effect", 8: "unknown effect", 9: "stop moved", 10: "no effect",
           11: "accessibility issue"}


def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        if pos >= len(buf) or shift > 63:
            raise ValueError("truncated or oversized varint")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


def _fields(buf: bytes) -> Iterator[tuple[int, int, int | bytes]]:
    """(field number, wire type, value): varints as int, length-delimited as bytes, fixed as int."""
    pos, n = 0, len(buf)
    while pos < n:
        key, pos = _varint(buf, pos)
        num, wire = key >> 3, key & 7
        if num == 0:
            raise ValueError("bad field number")
        if wire == 0:
            val, pos = _varint(buf, pos)
        elif wire == 2:
            ln, pos = _varint(buf, pos)
            if pos + ln > n:
                raise ValueError("length runs past the end")
            val, pos = buf[pos:pos + ln], pos + ln
        elif wire == 1:
            if pos + 8 > n:
                raise ValueError("truncated fixed64")
            val, pos = int.from_bytes(buf[pos:pos + 8], "little"), pos + 8
        elif wire == 5:
            if pos + 4 > n:
                raise ValueError("truncated fixed32")
            val, pos = int.from_bytes(buf[pos:pos + 4], "little"), pos + 4
        else:
            raise ValueError(f"unsupported wire type {wire}")
        yield num, wire, val


def _signed(v: int) -> int:
    """int32/int64 sent as a (possibly 10-byte) varint."""
    v &= (1 << 64) - 1
    return v - (1 << 64) if v >= 1 << 63 else v


def _text(v: int | bytes) -> str:
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else ""


@dataclass
class StopTime:
    stop_id: str = ""
    stop_sequence: int | None = None
    arrival_time: int | None = None
    arrival_delay: int | None = None
    departure_time: int | None = None
    departure_delay: int | None = None
    relationship: int = SCHEDULED

    @property
    def time(self) -> int | None:
        """The predicted departure, else arrival (epoch seconds), when the feed gives an absolute time."""
        t = self.departure_time or self.arrival_time
        return t or None

    @property
    def delay(self) -> int | None:
        d = self.departure_delay if self.departure_delay is not None else self.arrival_delay
        return d


@dataclass
class TripUpdate:
    trip_id: str = ""
    route_id: str = ""
    direction_id: int | None = None
    relationship: int = SCHEDULED
    stops: list[StopTime] = field(default_factory=list)


@dataclass
class Alert:
    entity_id: str = ""  # FeedEntity.id: stable while the alert lasts
    periods: list[tuple[int, int]] = field(default_factory=list)  # (start, end); 0 = open
    routes: list[str] = field(default_factory=list)
    stops: list[str] = field(default_factory=list)
    agency_wide: bool = False  # an informed entity with neither route nor stop nor trip
    effect: int = 0
    severity: int = 0
    header: str = ""
    description: str = ""


@dataclass
class Feed:
    timestamp: int = 0
    trips: list[TripUpdate] = field(default_factory=list)
    alerts: list[Alert] = field(default_factory=list)


def _event(buf: bytes) -> tuple[int | None, int | None]:
    delay = time = None
    for num, wire, v in _fields(buf):
        if wire == 0 and num == 1:
            delay = _signed(int(v))
        elif wire == 0 and num == 2:
            time = _signed(int(v))
    return delay, time


def _stop_time(buf: bytes) -> StopTime:
    st = StopTime()
    for num, wire, v in _fields(buf):
        if num == 1 and wire == 0:
            st.stop_sequence = int(v)
        elif num == 2 and wire == 2:
            st.arrival_delay, st.arrival_time = _event(bytes(v))
        elif num == 3 and wire == 2:
            st.departure_delay, st.departure_time = _event(bytes(v))
        elif num == 4 and wire == 2:
            st.stop_id = _text(v)
        elif num == 5 and wire == 0:
            st.relationship = int(v)
    return st


def _trip_update(buf: bytes) -> TripUpdate:
    tu = TripUpdate()
    for num, wire, v in _fields(buf):
        if num == 1 and wire == 2:
            for n2, w2, v2 in _fields(bytes(v)):
                if n2 == 1 and w2 == 2:
                    tu.trip_id = _text(v2)
                elif n2 == 4 and w2 == 0:
                    tu.relationship = int(v2)
                elif n2 == 5 and w2 == 2:
                    tu.route_id = _text(v2)
                elif n2 == 6 and w2 == 0:
                    tu.direction_id = int(v2)
        elif num == 2 and wire == 2:
            tu.stops.append(_stop_time(bytes(v)))
    return tu


def _translated(buf: bytes) -> str:
    """The first translation of a TranslatedString (the feed's own language order)."""
    for num, wire, v in _fields(buf):
        if num == 1 and wire == 2:
            for n2, w2, v2 in _fields(bytes(v)):
                if n2 == 1 and w2 == 2:
                    return _text(v2)
    return ""


def _alert(buf: bytes) -> Alert:
    a = Alert()
    for num, wire, v in _fields(buf):
        if num == 1 and wire == 2:
            start = end = 0
            for n2, w2, v2 in _fields(bytes(v)):
                if w2 == 0 and n2 == 1:
                    start = int(v2)
                elif w2 == 0 and n2 == 2:
                    end = int(v2)
            a.periods.append((start, end))
        elif num == 5 and wire == 2:
            route = stop = trip = False
            for n2, w2, v2 in _fields(bytes(v)):
                if n2 == 2 and w2 == 2:
                    a.routes.append(_text(v2))
                    route = True
                elif n2 == 5 and w2 == 2:
                    a.stops.append(_text(v2))
                    stop = True
                elif n2 == 4 and w2 == 2:
                    trip = True
            if not (route or stop or trip):
                a.agency_wide = True
        elif num == 7 and wire == 0:
            a.effect = int(v)
        elif num == 10 and wire == 2:
            a.header = _translated(bytes(v))
        elif num == 11 and wire == 2:
            a.description = _translated(bytes(v))
        elif num == 14 and wire == 0:
            a.severity = int(v)
    return a


def parse_feed(data: bytes) -> Feed:
    """Decode a FeedMessage; ``ValueError`` when it is not one."""
    feed = Feed()
    seen = 0
    try:
        for num, wire, v in _fields(data):
            if num == 1 and wire == 2:
                for n2, w2, v2 in _fields(bytes(v)):
                    if n2 == 3 and w2 == 0:
                        feed.timestamp = int(v2)
            elif num == 2 and wire == 2:
                seen += 1
                if seen > MAX_ENTITIES:
                    raise ValueError("too many entities")
                deleted = False
                tu = al = None
                eid = ""
                for n2, w2, v2 in _fields(bytes(v)):
                    if n2 == 1 and w2 == 2:
                        eid = _text(v2)
                    elif n2 == 2 and w2 == 0:
                        deleted = bool(v2)
                    elif n2 == 3 and w2 == 2:
                        tu = bytes(v2)
                    elif n2 == 5 and w2 == 2:
                        al = bytes(v2)
                if deleted:
                    continue
                if tu is not None:
                    feed.trips.append(_trip_update(tu))
                if al is not None:
                    alert = _alert(al)
                    alert.entity_id = eid
                    feed.alerts.append(alert)
    except (ValueError, IndexError) as e:
        raise ValueError(f"not a GTFS-realtime feed ({e})") from None
    return feed
