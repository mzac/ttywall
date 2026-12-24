"""Incident history (issue #133): when each source had a problem, kept in the runtime state.

For every source a short list of *segments* ``[start, end, level]`` (``end`` is ``None`` while open) of the time the
source was not ok. Written on transitions only (a segment opens when the level changes from ok or to another
non-ok level, and closes when it changes again), so the size follows the number of incidents, not the time.

Levels (what the source was, worst first by ``RANK``): ``CRIT`` (an item is critical), ``STALE`` (the source is stale,
failed, or an item is unknown: we cannot tell) and ``WARN``. Acknowledged and muted problems still count: an ack is
about attention, not about the state of the source.

Bounded: at most ``MAX_SOURCES`` sources, ``MAX_SEGMENTS`` segments each (the oldest go first, and the history then
starts after them: a flapping source shows a shorter history rather than time wrongly counted as up), nothing older
than ``RETENTION`` (31 days). Times are saved as whole seconds. Only source ids, times and levels are kept: no item titles, details or secrets.

Uptime is the share of the time since the source was first seen (at most the window) it was not down. Down is crit or
stale; ``strict`` also counts warn. Time in which ttywall itself was not running is counted as up. ``uptime_24h``,
``uptime_7d`` and ``uptime_30d`` are offered as facts of every source with history (``Store.view``).
"""

from __future__ import annotations

from typing import Any, Iterable

WARN, CRIT, STALE = 1, 2, 3
RANK = {0: 0, WARN: 1, STALE: 2, CRIT: 3}
MAX_SOURCES = 100
MAX_SEGMENTS = 100
RETENTION = 31 * 86400.0
RESTART_GAP = 300.0  # an incident open when ttywall stopped is closed at that time when the gap is longer
WINDOWS = {"uptime_24h": 86400.0, "uptime_7d": 7 * 86400.0, "uptime_30d": 30 * 86400.0}


class _Src:
    __slots__ = ("first", "segs")

    def __init__(self, first: float) -> None:
        self.first = first
        self.segs: list[list[Any]] = []  # [start, end | None, level]


class Timeline:
    def __init__(self, max_sources: int = MAX_SOURCES, max_segments: int = MAX_SEGMENTS, key_len: int = 100) -> None:
        self._max_src, self._max_seg, self._key_len = max_sources, max_segments, key_len
        self._src: dict[str, _Src] = {}
        self._cache: dict[tuple[str, float, bool], tuple[int, float]] = {}

    def observe(self, sid: str, level: int, now: float, first: float | None = None) -> bool:
        """Record the level of ``sid`` at ``now``; True when it changed history (worth saving). ``first`` is when the
        key counts as first seen (default now), for keys only tracked from their first problem on (objects)."""
        s = self._src.get(sid)
        if s is None:
            if len(self._src) >= self._max_src:
                return False
            s = self._src[sid] = _Src(min(now, first) if first is not None else now)
            changed = True
        else:
            changed = False
        cur = s.segs[-1] if s.segs and s.segs[-1][1] is None else None
        if cur is not None and cur[2] == level:
            return changed
        if cur is None and not level:  # ok and still ok: only history that aged out goes (saved on transitions only)
            if _age_out(s, now):
                self._cache.clear()
                return True
            return changed
        if cur is not None:
            cur[1] = max(cur[0], now)
        if level:
            s.segs.append([now, None, level])
        if len(s.segs) > self._max_seg:
            _trim(s, len(s.segs) - self._max_seg)
        _age_out(s, now)
        self._cache.clear()
        return True

    def has_open(self) -> bool:
        """True while some source has an incident open (its end is only known from the next save, see ``load``)."""
        return any(s.segs and s.segs[-1][1] is None for s in self._src.values())

    def forget(self, sid: str) -> None:
        self._src.pop(sid, None)
        self._cache.clear()

    def rename(self, old: str, new: str) -> None:
        s = self._src.pop(old, None)
        if s is not None:
            self._src[new] = s
        self._cache.clear()

    def has(self, sid: str) -> bool:
        return sid in self._src

    def has_history(self, sid: str) -> bool:
        """True while ``sid`` has a segment (open or closed) within the retention."""
        s = self._src.get(sid)
        return bool(s and s.segs)

    def sources(self) -> list[str]:
        return list(self._src)

    def first_seen(self, sid: str) -> float | None:
        s = self._src.get(sid)
        return s.first if s else None

    def segments(self, sid: str, start: float, end: float) -> list[tuple[float, float, int]]:
        """Segments overlapping [start, end], an open one ending at ``end``, clipped to the window."""
        s = self._src.get(sid)
        if s is None:
            return []
        out = []
        for a, b, lv in s.segs:
            b = end if b is None else b
            if b > start and a < end:
                out.append((max(a, start), min(b, end), lv))
        return out

    def spans(self, sid: str, start: float, end: float) -> list[tuple[float, float | None, int]]:
        """``segments`` for a listing: not clipped, an open incident has ``None`` as its end."""
        s = self._src.get(sid)
        if s is None:
            return []
        return [(a, b, lv) for a, b, lv in s.segs if a < end and (b is None or b > start)]

    def uptime(self, sid: str, window: float, now: float, strict: bool = False) -> float | None:
        """Percent of the window (or of the time since first seen) the source was up; ``None`` without history."""
        s = self._src.get(sid)
        if s is None:
            return None
        key = (sid, window, strict)
        hit = self._cache.get(key)
        if hit is not None and hit[0] == int(now // 30):
            return hit[1]
        start = max(now - window, s.first)
        span = now - start
        if span <= 0:
            return None
        down = 0.0
        for a, b, lv in self.segments(sid, start, now):
            if strict or lv != WARN:
                down += b - a
        v = round(max(0.0, 100.0 * (1.0 - down / span)), 3)
        self._cache[key] = (int(now // 30), v)
        return v

    def facts(self, sid: str, now: float) -> dict[str, float]:
        out = {}
        for k, w in WINDOWS.items():
            v = self.uptime(sid, w, now)
            if v is not None:
                out[k] = v
        return out

    # ---- persistence -----------------------------------------------------------------

    def to_doc(self, now: float) -> dict[str, Any]:
        return {"seen": round(now), "sources": {sid: {"first": round(s.first),
                                                         "segs": [[round(a), None if b is None else round(b), lv]
                                                                  for a, b, lv in s.segs]}
                                                   for sid, s in self._src.items()}}

    def load(self, doc: Any, now: float) -> None:
        """Read the saved history; a bad entry is dropped, never an error. An incident open at the last save is closed
        there when ttywall was away for longer than ``RESTART_GAP``."""
        if not isinstance(doc, dict) or not isinstance(doc.get("sources"), dict):
            return
        seen = doc.get("seen")
        seen = float(seen) if _num(seen) else now
        gone = now - seen > RESTART_GAP
        for sid, d in list(doc["sources"].items())[:self._max_src]:
            if not isinstance(d, dict) or not _num(d.get("first")) or not isinstance(d.get("segs"), list):
                continue
            s = _Src(float(d["first"]))
            for seg in d["segs"]:
                if not (isinstance(seg, (list, tuple)) and len(seg) == 3 and _num(seg[0]) and seg[2] in (WARN, CRIT, STALE)
                        and (seg[1] is None or _num(seg[1]))):
                    continue
                end = None if seg[1] is None else float(seg[1])
                if end is None and gone:
                    end = max(float(seg[0]), seen)
                s.segs.append([float(seg[0]), end, int(seg[2])])
            s.segs.sort(key=lambda x: x[0])
            if len(s.segs) > self._max_seg:
                _trim(s, len(s.segs) - self._max_seg)
            self._src[str(sid)[:self._key_len]] = s


OBJ_SEP = "\x1f"
MAX_OBJECTS = 300
MAX_OBJECT_SEGMENTS = 30
MAX_OBJECT_KEY = 300


def object_timeline() -> "Timeline":
    """History per object (an item key of a source), kept under the key ``source`` + ``OBJ_SEP`` + ``key``. Only objects
    that had a problem are tracked (from their first one on, with the source's first-seen time as their start), and
    their closed history is dropped once they have been ok for ``RETENTION``; bounded to ``MAX_OBJECTS``."""
    return Timeline(MAX_OBJECTS, MAX_OBJECT_SEGMENTS, MAX_OBJECT_KEY)


def object_key(sid: str, key: str) -> str:
    return sid + OBJ_SEP + key


def objects_of(tl: "Timeline", sid: str) -> list[str]:
    """The object keys of ``sid`` that have history."""
    pre = sid + OBJ_SEP
    return [k[len(pre):] for k in tl.sources() if k.startswith(pre)]


def _age_out(s: _Src, now: float) -> bool:
    """Drop closed segments older than ``RETENTION``; True when one went."""
    horizon = now - RETENTION
    n = 0
    while n < len(s.segs) and s.segs[n][1] is not None and s.segs[n][1] < horizon:
        n += 1
    if n:
        del s.segs[:n]
    return bool(n)


def _trim(s: _Src, n: int) -> None:
    """Drop the ``n`` oldest segments. The history then starts where the last dropped one ended: the time before is
    unknown (blank on the bar, outside the uptime), never counted as up."""
    ends = [seg[1] if seg[1] is not None else seg[0] for seg in s.segs[:n]]
    s.first = max(s.first, *ends)
    del s.segs[:n]


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e12


def bucket_levels(segs: Iterable[tuple[float, float, int]], start: float, step: float, n: int) -> list[int]:
    """The worst level in each of ``n`` buckets of ``step`` seconds from ``start`` (0 = ok)."""
    out = [0] * n
    for a, b, lv in segs:
        i0 = max(0, int((a - start) // step))
        i1 = min(n - 1, int((b - start - 1e-9) // step))
        for i in range(i0, i1 + 1):
            if RANK[lv] > RANK[out[i]]:
                out[i] = lv
    return out


# ---- annotations (acks, mutes, schedule boundaries) ---------------------------------------------

ACK, MUTE, UNMUTE, SCHED = "ack", "mute", "unmute", "sched"
KINDS = (ACK, MUTE, UNMUTE, SCHED)
MAX_NOTES = 200


class Annotations:
    """Marks on the timeline: when ttywall's own acknowledgements, a mute (start and end) and schedule boundaries
    happened. Entries are ``[ts, kind, source]`` (``source`` only for acks; no problem text, no names of people or
    displays), oldest first, at most ``MAX_NOTES`` and ``RETENTION`` old, saved in the runtime state. A mute's end is
    recorded when it is set (a future time) and moved to now when it is lifted early."""

    def __init__(self, limit: int = MAX_NOTES) -> None:
        self._limit = limit
        self._n: list[list[Any]] = []

    def add(self, ts: float, kind: str, source: str = "", now: float | None = None) -> bool:
        if kind not in KINDS or not _num(ts):
            return False
        e = [round(ts), kind, source[:100]]
        if e in self._n:  # one mark per boundary, however many displays or properties it set
            return False
        self._n.append(e)
        self._n.sort(key=lambda x: x[0])
        del self._n[:max(0, len(self._n) - self._limit)]
        if now is not None:
            self._n = [x for x in self._n if x[0] >= now - RETENTION]
        return True

    def end_mute(self, now: float) -> None:
        """A mute lifted early (or replaced): its recorded end, still in the future, moves to ``now``."""
        fut = [x for x in self._n if x[1] == UNMUTE and x[0] > now]
        for x in fut:
            self._n.remove(x)
        if fut:
            self.add(now, UNMUTE)

    def rename_source(self, old: str, new: str) -> None:
        for e in self._n:
            if e[2] == old:
                e[2] = new[:100]

    def between(self, start: float, end: float) -> list[tuple[float, str, str]]:
        return [(float(t), k, s) for t, k, s in self._n if start <= t <= end]

    def to_doc(self) -> list[list[Any]]:
        return [list(x) for x in self._n]

    def load(self, doc: Any, now: float | None = None) -> None:
        """Read the saved marks; a bad entry is dropped, marks older than ``RETENTION`` are forgotten."""
        if not isinstance(doc, list):
            return
        for e in doc[-self._limit:]:
            if isinstance(e, (list, tuple)) and len(e) == 3 and _num(e[0]) and e[1] in KINDS and isinstance(e[2], str):
                if now is None or e[0] >= now - RETENTION:
                    self._n.append([round(e[0]), e[1], e[2][:100]])
        self._n.sort(key=lambda x: x[0])
