"""The receiving side of the ``syslog`` source (docs/plugins/syslog.md): parser, sanitiser, redaction, the in-memory
line buffer, rate limits and the UDP, TCP and TLS listeners.

Rules this module keeps:

- A received line lives only in :class:`Buffer`. Nothing here writes a file, and no line, host name or other part of a
  message is ever logged (a log record names the sender address and a reason, nothing else).
- Every line is untrusted: escape sequences and non-printable characters are removed on arrival, redaction runs before
  the line is stored, so unredacted text is never kept.
- Everything is bounded: datagram and frame size, stored length, lines and bytes in the buffer, message rates, tracked
  senders, TCP connections, and the time a regular expression may take.
- Receive only: nothing is ever sent back (TLS answers the handshake, nothing more).
"""

from __future__ import annotations

import asyncio
import fnmatch
import ipaddress
import logging
import os
import socket
import ssl
import tempfile
import time
from collections import Counter, OrderedDict, deque
from typing import Any, Callable, Iterable, Mapping, Sequence

import regex

log = logging.getLogger(__name__)

MAX_MESSAGE = 8192          # bytes accepted per datagram or TCP frame
MAX_LINE = 2048             # characters kept of one message
MAX_HOST = 64
MAX_APP = 48
LINE_OVERHEAD = 96          # bytes counted per stored line on top of its text
PATTERN_MAX = 256           # characters of one user pattern
REPEATS_MAX = 100_000       # product of the fixed repeats of a pattern: compiling expands them in memory
PATTERNS_MAX = 32           # patterns per list group of an instance
MATCH_TIMEOUT = 0.01        # seconds one user pattern may take on one line
REDACT_TIMEOUT = 0.05
STRIKES = 3                 # timeouts before a pattern is switched off
BUDGET = 0.25               # seconds of each second one pattern may use before it is switched off
SENDERS_MAX = 256           # allowed senders tracked (rate bucket, counters)
REJECTED_MAX = 32           # refused addresses remembered
MAX_CONNECTIONS = 64
MAX_PER_SENDER = 4
IDLE_TIMEOUT = 600.0
HANDSHAKE_TIMEOUT = 10.0
SHUTDOWN_TIMEOUT = 5.0      # a closed TLS connection whose peer does not say goodbye
TEST_LINES = 200            # newest lines the regex tester looks at
TEST_MATCHES = 10           # and how many matching ones it returns
YIELD_EVERY = 100           # TCP frames handled before the event loop gets a turn
VIEW_KEEP = 300             # matching lines kept per widget filter
VIEWS_MAX = 32
RATE_SECONDS = 600          # history of the message rates
REDACTED = "[redacted]"

SEVERITIES = ("emerg", "alert", "crit", "err", "warning", "notice", "info", "debug")
FACILITIES = ("kern", "user", "mail", "daemon", "auth", "syslog", "lpr", "news", "uucp", "cron", "authpriv", "ftp",
              "ntp", "audit", "alert", "clock", "local0", "local1", "local2", "local3", "local4", "local5", "local6",
              "local7")


# ---- text ------------------------------------------------------------------------------------------------------------

_ANSI = regex.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])|\x9b[0-?]*[ -/]*[@-~]")


def sanitise(text: str) -> str:
    """Printable characters only. Escape sequences go as a whole; format characters (bidi overrides, zero width)
    disappear, so they cannot split a word to slip past redaction; other controls become a space."""
    if text.isprintable():
        return text
    text = _ANSI.sub("", text)
    out: list[str] = []
    for c in text:
        if c.isprintable():
            out.append(c)
        elif c in "\t\r\n" or "\x00" <= c < "\x20" or "\x7f" <= c <= "\x9f":
            out.append(" ")
    return "".join(out)


# ---- redaction -------------------------------------------------------------------------------------------------------

_SECRET_WORDS = r"(?:password|passwd|passphrase|pwd|secret|token|api[-_]?key|access[-_]?key|authorization)"
REDACTIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "tokens": (
        (r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}+", r"\1 " + REDACTED),
        (r"\beyJ[A-Za-z0-9_-]{5,}+\.[A-Za-z0-9_-]{2,}+(?:\.[A-Za-z0-9_-]*+)?", REDACTED),
        (r"\b(?:gh[pousr]_|github_pat_|glpat-|xox[abeoprs]-|sk-|AKIA|ASIA)[A-Za-z0-9_-]{10,}+", REDACTED),
        (r"(://)[^/\s:@]{0,128}+:[^/\s@]{0,256}+@", r"\1" + REDACTED + "@"),
    ),
    "secrets": (
        # a cookie header holds several values, an authorization header several words: up to the closing quote or the end
        (r"(?i)((?:cookie|authorization)[\"']?\s{0,4}+[=:]\s{0,4}+[\"']?)[^\"']++", r"\1" + REDACTED),
        (r"(?i)(--" + _SECRET_WORDS + r"[A-Za-z0-9_-]{0,24}+\s{1,4}+)(\"[^\"]*+\"?|'[^']*+'?|[^\s-]\S*+)", r"\1" + REDACTED),
        (r"(?i)(" + _SECRET_WORDS + r"[A-Za-z0-9_-]{0,24}+[\"']?\s{0,4}+[=:]\s{0,4}+(?:(?:bearer|basic|token)\s+)?)"
         r"(\"[^\"]*+\"?|'[^']*+'?|[^\s&;,\"']++)", r"\1" + REDACTED),
    ),
    "email": ((r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}+@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}", REDACTED),),
    "ip": (
        (r"(?<![0-9.])(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9])(?!\.[0-9])", REDACTED),
        (r"(?i)(?<![0-9a-z:])(?:(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}"
         r"|(?:[0-9a-f]{1,4}:){1,7}:(?:[0-9a-f]{1,4}(?::[0-9a-f]{1,4}){0,6})?"
         r"|::(?:[0-9a-f]{1,4}:){0,6}[0-9a-f]{1,4})(?![0-9a-z:])", REDACTED),
    ),
    "mac": ((r"(?i)(?<![0-9a-f:-])(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}(?![0-9a-f:-])", REDACTED),
            (r"(?i)\b[0-9a-f]{4}\.[0-9a-f]{4}\.[0-9a-f]{4}\b", REDACTED)),
}
REDACTION_SETS = ("tokens", "secrets", "email", "ip", "mac")
DEFAULT_REDACT = ("tokens", "secrets")
_ORDER = ("tokens", "secrets", "email", "mac", "ip")
_COMPILED = {k: tuple((regex.compile(p), r) for p, r in v) for k, v in REDACTIONS.items()}


class Pattern:
    """A user's regular expression with a time limit. It is switched off after ``STRIKES`` timeouts, or when it uses
    more than ``BUDGET`` of a second (slow but just under the limit on every line)."""

    def __init__(self, source: str, name: str) -> None:
        self.rx = regex.compile(source)
        self.name = name
        self.disabled = False
        self._strikes = 0
        self._window = 0.0
        self._spent = 0.0

    def _strike(self) -> None:
        self._strikes += 1
        if self._strikes >= STRIKES:
            self.disabled = True

    def _apply(self, call: Callable[[], Any]) -> Any:
        """``call`` with the limits; raises TimeoutError. The time limit is wall-clock time, so on a busy machine a
        quick match runs into it when the process is not scheduled for a moment: one more try before a line counts as
        too slow (a rule would miss it). The budget counts processor time."""
        c0 = time.thread_time()
        try:
            try:
                return call()
            except TimeoutError:
                return call()
        except TimeoutError:
            self._strike()
            raise
        finally:
            now = time.perf_counter()
            if now - self._window >= 1.0:
                self._window, self._spent = now, 0.0
            self._spent += time.thread_time() - c0
            if self._spent > BUDGET:
                self.disabled = True

    def match(self, text: str) -> Any:
        """The match object (for named groups); None for no match, switched off or too slow."""
        if self.disabled:
            return None
        try:
            return self._apply(lambda: self.rx.search(text, timeout=MATCH_TIMEOUT))
        except TimeoutError:
            return None

    def search(self, text: str) -> bool | None:
        """True or False; None when it could not be decided (switched off, or too slow on this line)."""
        if self.disabled:
            return None
        try:
            return self._apply(lambda: self.rx.search(text, timeout=MATCH_TIMEOUT)) is not None
        except TimeoutError:
            return None

    def redact(self, text: str) -> str:
        """Fails closed: when the pattern cannot be applied, the whole text is redacted."""
        if self.disabled:
            return REDACTED
        try:
            return self._apply(lambda: self.rx.sub(REDACTED, text, timeout=MATCH_TIMEOUT))
        except TimeoutError:
            return REDACTED


class Redactor:
    def __init__(self, sets: Iterable[str] = DEFAULT_REDACT, patterns: Sequence[Pattern] = ()) -> None:
        chosen = set(sets)
        self.rules = tuple(r for k in _ORDER if k in chosen for r in _COMPILED[k])
        self.patterns = tuple(patterns)

    def __call__(self, text: str) -> str:
        try:
            for rx, repl in self.rules:
                text = rx.sub(repl, text, timeout=REDACT_TIMEOUT)
        except TimeoutError:
            return REDACTED
        for p in self.patterns:
            text = p.redact(text)
        return text


# ---- parsing ---------------------------------------------------------------------------------------------------------

_PRI = regex.compile(r"^<([0-9]{1,3})>")
_BSD_TS = regex.compile(r"^(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) [ 0-9]?[0-9] "
                        r"(?:[0-9]{4} )?[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]+)?:? ")
_ISO_TS = regex.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]{8,15}(?:Z|[+-][0-9]{2}:?[0-9]{2})? ")
_TAG = regex.compile(r"^([A-Za-z0-9_./-]{1,48}+)(?:\[([^\]\s]{0,16})\])?: ?")
_HOSTNAME = regex.compile(r"^[A-Za-z0-9_.:-]{1,64}+$")


class Parsed:
    __slots__ = ("severity", "facility", "host", "app", "message")

    def __init__(self, severity: int, facility: int, host: str, app: str, message: str) -> None:
        self.severity, self.facility, self.host, self.app, self.message = severity, facility, host, app, message


def _sd_end(text: str) -> int:
    """The length of the structured data at the start of ``text`` (``[id k="v"][...]``), 0 when it is not closed."""
    i, n = 0, len(text)
    while i < n and text[i] == "[":
        quoted = False
        j = i + 1
        while j < n:
            c = text[j]
            if quoted and c == "\\":
                j += 2
                continue
            if c == '"':
                quoted = not quoted
            elif c == "]" and not quoted:
                break
            j += 1
        if j >= n:
            return 0
        i = j + 1
    return i


def parse(data: bytes, sender: str, redact: Callable[[str], str]) -> Parsed | None:
    """One datagram or frame -> fields, redacted. RFC 5424, RFC 3164 and anything else; every field is optional.
    None for an empty message. Never raises on input."""
    text = sanitise(data[:MAX_MESSAGE].decode("utf-8", "replace")).strip()
    if not text:
        return None
    severity, facility = 5, 1
    m = _PRI.match(text)
    if m and int(m.group(1)) <= 191:
        facility, severity = divmod(int(m.group(1)), 8)
        text = text[m.end():]
    host, app = "", ""
    fields = text[2:].split(" ", 5) if text.startswith("1 ") else []
    if len(fields) == 6 and (fields[0] == "-" or fields[0][:4].isdigit()):
        host = "" if fields[1] == "-" else fields[1]
        app = "" if fields[2] == "-" else fields[2]
        rest = fields[5]
        sd = ""
        if rest.startswith("["):
            end = _sd_end(rest)
            sd, rest = rest[:end], rest[end:]
        elif rest == "-" or rest.startswith("- "):
            rest = rest[1:]
        rest = rest.strip().lstrip("\ufeff")
        body = redact(f"{rest} {sd}".strip())
    else:
        m = _BSD_TS.match(text) or _ISO_TS.match(text)
        if m:
            text = text[m.end():]
            first, sep, tail = text.partition(" ")
            # "host tag: msg"; a device that leaves the host out starts with its tag
            if sep and _HOSTNAME.match(first) and not first.endswith(":"):
                host, text = first, tail
        body = redact(text)
        m = _TAG.match(body)
        if m:
            app, body = m.group(1), body[m.end():]
    host = redact(host[:MAX_HOST]) if host else sender
    app = redact(app[:MAX_APP]) if app else ""
    return Parsed(severity, facility, host[:MAX_HOST], app[:MAX_APP], body[:MAX_LINE])


# ---- filters ---------------------------------------------------------------------------------------------------------


class Filter:
    """Severity threshold, host/app/facility globs and include/exclude expressions (matched against the message)."""

    def __init__(self, severity: str = "debug", facilities: Sequence[str] = (), hosts: Sequence[str] = (),
                 apps: Sequence[str] = (), include: Sequence[Pattern] = (), exclude: Sequence[Pattern] = ()) -> None:
        self.severity = SEVERITIES.index(severity) if severity in SEVERITIES else 7
        self.facilities = tuple(str(x).lower() for x in facilities)
        self.hosts = tuple(str(x).lower() for x in hosts)
        self.apps = tuple(str(x).lower() for x in apps)
        self.include = tuple(include)
        self.exclude = tuple(exclude)

    @property
    def patterns(self) -> tuple[Pattern, ...]:
        return self.include + self.exclude

    def __call__(self, severity: int, facility: int, host: str, app: str, message: str) -> bool:
        if severity > self.severity:
            return False
        if self.facilities:
            name = FACILITIES[facility] if 0 <= facility < len(FACILITIES) else str(facility)
            if not any(fnmatch.fnmatchcase(name, g) for g in self.facilities):
                return False
        if self.hosts and not any(fnmatch.fnmatchcase(host.lower(), g) for g in self.hosts):
            return False
        if self.apps and not any(fnmatch.fnmatchcase(app.lower(), g) for g in self.apps):
            return False
        if self.include and not any(p.search(message) for p in self.include):
            return False
        return not any(p.search(message) for p in self.exclude)


# ---- the buffer ------------------------------------------------------------------------------------------------------


class Line:
    __slots__ = ("seq", "time", "severity", "facility", "host", "app", "message", "colour", "size")

    def __init__(self, seq: int, when: float, p: Parsed, colour: str) -> None:
        self.seq, self.time, self.colour = seq, when, colour
        self.severity, self.facility = p.severity, p.facility
        self.host, self.app, self.message = p.host, p.app, p.message
        self.size = LINE_OVERHEAD + len(p.host.encode()) + len(p.app.encode()) + len(p.message.encode())


class _View:
    def __init__(self, filt: Filter) -> None:
        self.filter = filt
        self.lines: deque[Line] = deque(maxlen=VIEW_KEEP)
        self.scanned = 0
        self.batch = -1
        self.new = 0
        self.hits: dict[int, bool] = {}     # seq -> matched, for scrolling back 


def fitting(lines: Iterable[Line], rows: int, height: Callable[[Line], int]) -> int:
    """How many of ``lines``, from the first on, fit whole into ``rows`` rows; at least one."""
    n = used = 0
    for line in lines:
        used += height(line)
        if used > rows:
            break
        n += 1
    return max(1, n)


class Buffer:
    """The only place a line is kept: a ring in memory, bounded by lines, bytes and (optionally) age. Widgets see the
    lines up to ``visible``, which the plugin moves forward at its update rate (:meth:`commit`)."""

    def __init__(self, max_lines: int = 2000, max_bytes: int = 4 * 1024 * 1024, max_age: float = 0.0,
                 clock: Callable[[], float] = time.time) -> None:
        self.max_lines, self.max_bytes, self.max_age = max_lines, max_bytes, max_age
        self.clock = clock
        self.lines: deque[Line] = deque()
        self.bytes = 0
        self.seq = 0
        self.visible = 0
        self.previous = 0
        self._views: OrderedDict[Any, _View] = OrderedDict()
        self._highlights: dict[tuple, list[tuple[str, Pattern]]] = {}
        self._counts: dict[str, tuple[tuple[int, int], Counter]] = {}

    def view_highlights(self, entries: tuple[str, ...]) -> list[tuple[str, Pattern]]:
        """A widget's own highlights (``colour pattern``), compiled once; entries that cannot be used are left out."""
        got = self._highlights.get(entries)
        if got is None:
            got = []
            for entry in entries[:PATTERNS_MAX]:
                colour, _, source = entry.partition(" ")
                if pattern_error(source.strip()) is None:
                    got.append((colour, Pattern(source.strip(), "widget highlight")))
            if len(self._highlights) >= VIEWS_MAX:
                self._highlights.clear()
            self._highlights[entries] = got
        return got

    def counts(self, field: str) -> Counter:
        """Visible lines per ``host`` or ``app``, counted once per change of the buffer."""
        stamp = (self.visible, self.lines[0].seq if self.lines else 0)
        hit = self._counts.get(field)
        if hit is None or hit[0] != stamp:
            hit = self._counts[field] = (stamp, Counter(getattr(line, field) for line in self.recent()))
        return hit[1]

    def add(self, p: Parsed, colour: str = "") -> None:
        self.seq += 1
        line = Line(self.seq, self.clock(), p, colour)
        self.lines.append(line)
        self.bytes += line.size
        while len(self.lines) > self.max_lines or (self.bytes > self.max_bytes and len(self.lines) > 1):
            self.bytes -= self.lines.popleft().size

    def expire(self) -> bool:
        """Drop lines older than ``max_age``; True when some went."""
        if not self.max_age:
            return False
        cut = self.clock() - self.max_age
        gone = False
        while self.lines and self.lines[0].time < cut:
            self.bytes -= self.lines.popleft().size
            gone = True
        self._trim_views()
        return gone

    def _trim_views(self) -> None:
        """Forget what left the ring in the widgets' lists too, also for a page nobody looks at any more."""
        first = self.lines[0].seq if self.lines else self.seq + 1
        for v in self._views.values():
            while v.lines and v.lines[0].seq < first:
                v.lines.popleft()
            if len(v.hits) > self.max_lines + 100:
                v.hits = {seq: hit for seq, hit in v.hits.items() if seq >= first}

    def commit(self) -> bool:
        """Show what arrived since the last call; True when there was something."""
        if self.seq == self.visible:
            return False
        self.previous, self.visible = self.visible, self.seq
        self._trim_views()
        return True

    def recent(self) -> Iterable[Line]:
        """Visible lines, newest first."""
        for line in reversed(self.lines):
            if line.seq <= self.visible:
                yield line

    def _view(self, key: Any, make: Callable[[], Filter]) -> _View:
        v = self._views.get(key)
        if v is None:
            v = _View(make())
            self._views[key] = v
            while len(self._views) > VIEWS_MAX:
                self._views.popitem(last=False)
        self._views.move_to_end(key)
        return v

    def window(self, key: Any, make: Callable[[], Filter], anchor: int, rows: int,
               height: Callable[[Line], int] = lambda _line: 1) -> tuple[list[Line], dict[str, int], int]:
        """Scrolling back: the ``rows`` matching lines up to the line ``anchor`` (oldest first), where the keys of the
        keyboard go from there (``up``, ``down``, ``pgup``, ``pgdn``, ``home``, ``end``: a line's number, 0 = the live
        tail) and how many matching lines are newer. An anchor older than the oldest full window shows that window.
        ``height`` is the number of rows a line takes (wrapped lines), so that a page never jumps over a line."""
        v = self._view(key, make)
        rows = max(1, rows)

        def hit(line: Line) -> bool:
            got = v.hits.get(line.seq)
            if got is None:
                got = v.hits[line.seq] = v.filter(line.severity, line.facility, line.host, line.app, line.message)
            return got

        first: list[Line] = []              # the oldest full window: nothing scrolls past it
        used = 0
        for line in self.lines:
            if line.seq > self.visible or used >= rows:
                break
            if hit(line):
                used += height(line)
                if first and used > rows:
                    break
                first.append(line)
        if not first:
            return [], {"end": 0}, 0
        home = first[-1].seq
        anchor = max(anchor, home)
        older: list[Line] = []              # newest first, from the anchor back
        newer: deque[Line] = deque(maxlen=rows)     # the ones right after the anchor, newest first
        count = 0
        for line in self.recent():
            if not hit(line):
                continue
            if line.seq > anchor:
                newer.append(line)
                count += 1
            else:
                older.append(line)
                if len(older) >= 2 * rows:
                    break
        after = list(newer)[::-1]           # oldest first
        back = max(1, fitting(older, rows, height) - 1)          # one line stays on the screen as the overlap
        ahead = max(1, fitting([older[0], *after], rows, height) - 1) if older else 1
        moves = {"home": home, "end": 0,
                 "up": max(home, older[1].seq) if len(older) > 1 else anchor,
                 "pgup": max(home, older[min(back, len(older) - 1)].seq) if older else anchor,
                 "down": after[0].seq if count > 1 else 0,
                 "pgdn": after[ahead - 1].seq if count > ahead else 0}
        return older[:rows][::-1], moves, count

    def view(self, key: Any, make: Callable[[], Filter]) -> tuple[list[Line], int]:
        """``(matching lines, oldest first; how many of them arrived with the last commit)`` for one widget's filter.
        ``key`` names the filter; ``make`` builds it the first time (its errors propagate). Each line is matched
        once per filter, however often the widget is drawn."""
        v = self._view(key, make)
        if v.batch != self.visible:
            v.new, v.batch = 0, self.visible
        if v.scanned < self.visible:
            found: list[Line] = []
            new = 0
            for line in self.recent():
                if line.seq <= v.scanned:
                    break
                if len(found) >= VIEW_KEEP and line.seq <= self.previous:
                    break
                hit = v.hits.get(line.seq)      # known when the box was scrolled back before
                if hit is None:
                    hit = v.hits[line.seq] = v.filter(line.severity, line.facility, line.host, line.app, line.message)
                if hit:
                    new += line.seq > self.previous
                    if len(found) < VIEW_KEEP:
                        found.append(line)
            v.lines.extend(reversed(found))
            v.new += new
            v.scanned = self.visible
        self._trim_views()
        return list(v.lines), v.new


# ---- senders, rates, limits ------------------------------------------------------------------------------------------


class Bucket:
    __slots__ = ("rate", "burst", "tokens", "last")

    def __init__(self, rate: float, burst: float, now: float) -> None:
        self.rate, self.burst, self.tokens, self.last = rate, burst, burst, now

    def take(self, now: float) -> bool:
        self.tokens = min(self.burst, self.tokens + max(0.0, now - self.last) * self.rate)
        self.last = now
        if self.tokens < 1.0:
            return False
        self.tokens -= 1.0
        return True


class Sender:
    __slots__ = ("bucket", "accepted", "dropped", "last")

    def __init__(self, bucket: Bucket) -> None:
        self.bucket = bucket
        self.accepted = self.dropped = 0
        self.last = 0.0


def plain_address(address: str) -> str:
    """``fe80::1%eth0`` -> ``fe80::1``; an IPv4-mapped IPv6 address becomes the IPv4 one."""
    address = str(address).split("%", 1)[0]
    if address.startswith("::ffff:") and "." in address:
        return address[7:]
    return address


def parse_networks(entries: Iterable[Any]) -> list[Any]:
    """``["192.0.2.0/24", "2001:db8::1"]`` -> networks. Raises ValueError."""
    return [ipaddress.ip_network(str(e).strip(), strict=False) for e in entries if str(e).strip()]


class Receiver:
    """Allow-list, rate limits, parser, instance filter and buffer: :meth:`receive` is the path of every message.
    Synchronous and bounded; it never raises."""

    def __init__(self, buffer: Buffer, *, allow: Sequence[Any], redactor: Redactor, keep: Filter,
                 highlights: Sequence[tuple[str, Pattern]] = (), rules: Any = None, rate: float = 200.0, burst: float = 1000.0,
                 max_rate: float = 2000.0, monotonic: Callable[[], float] = time.monotonic) -> None:
        self.buffer, self.redactor, self.keep = buffer, redactor, keep
        self.allow = list(allow)
        self.highlights = tuple(highlights)
        self.rules = rules          # _syslog_rules.Rules, or None
        self.connections = 0
        self.rate, self.burst = rate, burst
        self.monotonic = monotonic
        self.total = Bucket(max_rate, max_rate, monotonic())
        self.senders: OrderedDict[str, Sender] = OrderedDict()
        self.rejected: OrderedDict[str, list[float]] = OrderedDict()   # address -> [count, last seen]
        self._allowed: dict[str, bool] = {}
        self.accepted = {"udp": 0, "tcp": 0, "tls": 0}
        self.dropped = {"not_allowed": 0, "rate_sender": 0, "rate_total": 0, "filtered": 0, "too_big": 0,
                        "invalid": 0, "connections": 0, "tls": 0}
        self.rates: deque[list[int]] = deque()   # [second, messages per severity 0..7]
        self.last_heard = 0.0     # any message of an allowed sender, also one that was filtered out or over a limit

    def allowed(self, address: str) -> bool:
        ok = self._allowed.get(address)
        if ok is None:
            try:
                ip = ipaddress.ip_address(address)
                ok = any(ip.version == n.version and ip in n for n in self.allow)
            except ValueError:
                ok = False
            if len(self._allowed) >= 4096:
                self._allowed.clear()
            self._allowed[address] = ok
        return ok

    def refuse(self, address: str) -> None:
        self.dropped["not_allowed"] += 1
        entry = self.rejected.pop(address, None) or [0, 0.0]
        entry[0] += 1
        entry[1] = self.buffer.clock()
        self.rejected[address] = entry
        while len(self.rejected) > REJECTED_MAX:
            self.rejected.popitem(last=False)

    def sender(self, address: str) -> Sender:
        s = self.senders.get(address)
        if s is None:
            s = self.senders[address] = Sender(Bucket(self.rate, self.burst, self.monotonic()))
            while len(self.senders) > SENDERS_MAX:
                self.senders.popitem(last=False)
        else:
            self.senders.move_to_end(address)
        return s

    def receive(self, data: bytes, address: str, transport: str) -> None:
        try:
            self._receive(data, address, transport)
        except Exception as e:  # noqa: BLE001 never the payload: only the type of the error
            self.dropped["invalid"] += 1
            log.debug("syslog message from %s dropped: %s", address, type(e).__name__)

    def _receive(self, data: bytes, address: str, transport: str) -> None:
        if not self.allowed(address):
            self.refuse(address)
            return
        s = self.sender(address)
        s.last = self.last_heard = self.buffer.clock()
        if len(data) > MAX_MESSAGE:
            self.dropped["too_big"] += 1
            s.dropped += 1
            return
        now = self.monotonic()
        if not s.bucket.take(now):
            self.dropped["rate_sender"] += 1
            s.dropped += 1
            return
        if not self.total.take(now):
            self.dropped["rate_total"] += 1
            s.dropped += 1
            return
        p = parse(data, address, self.redactor)
        if p is None:
            self.dropped["invalid"] += 1
            s.dropped += 1
            return
        if not self.keep(p.severity, p.facility, p.host, p.app, p.message):
            self.dropped["filtered"] += 1
            return
        colour = ""
        for name, pattern in self.highlights:
            if pattern.search(p.message):
                colour = name
                break
        self.buffer.add(p, colour)
        if self.rules is not None:
            self.rules.see(p)
        self.accepted[transport] += 1
        s.accepted += 1
        second = int(self.buffer.clock())
        if not self.rates or self.rates[-1][0] != second:
            self.rates.append([second, *([0] * 8)])
            while self.rates[0][0] <= second - RATE_SECONDS:
                self.rates.popleft()
        self.rates[-1][1 + p.severity] += 1

    def per_second(self, seconds: int = 10) -> list[float]:
        """Messages per second by severity over the last ``seconds`` complete seconds."""
        now = int(self.buffer.clock())
        out = [0.0] * 8
        for row in reversed(self.rates):
            if row[0] < now - seconds:
                break
            if row[0] < now:
                for i in range(8):
                    out[i] += row[1 + i]
        return [v / seconds for v in out]


# ---- listeners -------------------------------------------------------------------------------------------------------


class FrameError(ValueError):
    pass


class Framer:
    """TCP framing of RFC 6587, chosen by the first byte of the connection: a digit = octet counting
    (``123 <34>1 ...``), anything else = one message per line."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.counted: bool | None = None

    def feed(self, data: bytes) -> Iterable[bytes]:
        """The complete messages in what has arrived. Raises :class:`FrameError` (close the connection)."""
        self.buf += data
        buf = self.buf
        if self.counted is None:
            if not buf:
                return
            self.counted = buf[0:1].isdigit()
        pos = 0
        try:
            while pos < len(buf):
                if self.counted:
                    space = buf.find(b" ", pos, pos + 6)
                    head = bytes(buf[pos:space if space >= 0 else pos + 6])
                    if not head.isdigit() or (space < 0 and len(head) >= 6):
                        raise FrameError("bad octet count")
                    if space < 0:
                        return
                    size = int(head)
                    if size > MAX_MESSAGE:
                        raise FrameError("message too long")
                    if len(buf) - space - 1 < size:
                        return
                    pos = space + 1 + size
                    yield bytes(buf[space + 1:pos])
                else:
                    end = buf.find(b"\n", pos)
                    if (end if end >= 0 else len(buf)) - pos > MAX_MESSAGE:
                        raise FrameError("message too long")
                    if end < 0:
                        return
                    frame = bytes(buf[pos:end]).rstrip(b"\r\x00")
                    pos = end + 1
                    if frame:
                        yield frame
        finally:
            del buf[:pos]

    def rest(self) -> bytes:
        """A last line without its newline, when the connection ends."""
        return b"" if self.counted else bytes(self.buf).rstrip(b"\r\x00")


class _Udp(asyncio.DatagramProtocol):
    def __init__(self, receiver: Receiver) -> None:
        self.receiver = receiver

    def datagram_received(self, data: bytes, addr: Any) -> None:
        self.receiver.receive(data, plain_address(addr[0]), "udp")

    def error_received(self, exc: Exception) -> None:
        pass


def _socket(host: str, port: int, kind: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    sock = socket.socket(family, kind)
    try:
        if family == socket.AF_INET6:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        if kind == socket.SOCK_STREAM:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        sock.setblocking(False)
        sock.bind((host, port))
    except OSError as e:
        sock.close()
        name = "udp" if kind == socket.SOCK_DGRAM else "tcp"
        raise OSError(f"cannot listen on {name} {host} port {port}: {e.strerror}") from None
    return sock


def tls_context(cert_pem: str | None = None, key_pem: str | None = None, *, cert_file: str | None = None,
                key_file: str | None = None, client_ca: str | None = None) -> ssl.SSLContext:
    """A server context from PEM text (entered in the web interface) or from files (ttywall's own certificate).
    ``client_ca`` makes a client certificate signed by it mandatory. Raises ValueError without quoting anything."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        if cert_pem is not None or key_pem is not None:
            _load_pem(ctx, _ascii(f"{(key_pem or '').strip()}\n{(cert_pem or '').strip()}\n"))
        elif cert_file and key_file:
            ctx.load_cert_chain(cert_file, key_file)
        else:
            raise ValueError("TLS needs a certificate: this server has none, enter tls_cert and tls_key")
        if client_ca is not None:
            ctx.load_verify_locations(cadata=_ascii(client_ca))
            ctx.verify_mode = ssl.CERT_REQUIRED
    except (ssl.SSLError, OSError):
        raise ValueError("the TLS certificate, key or client CA cannot be used (PEM, key without a password, "
                         "key and certificate of one pair)") from None
    return ctx


def _ascii(pem: str) -> str:
    """PEM files may carry comments (a subject with an accent) between the blocks; ssl takes ASCII only."""
    return pem.encode("ascii", "ignore").decode("ascii")


def _no_password() -> str:
    return ""       # never ask on the terminal for the password of an encrypted key


def _load_pem(ctx: ssl.SSLContext, pem: str) -> None:
    """``load_cert_chain`` reads files only: an anonymous memory file, so the key never reaches a disk."""
    if hasattr(os, "memfd_create"):
        fd = os.memfd_create("syslog-tls")
        try:
            with os.fdopen(os.dup(fd), "w", encoding="ascii") as f:
                f.write(pem)
            ctx.load_cert_chain(f"/proc/self/fd/{fd}", password=_no_password)
        finally:
            os.close(fd)
        return
    with tempfile.NamedTemporaryFile("w", encoding="ascii") as f:     # not Linux: development only
        f.write(pem)
        f.flush()
        ctx.load_cert_chain(f.name, password=_no_password)


class Listeners:
    """The UDP, TCP and TLS sockets of one instance. ``ports`` holds the ports actually bound."""

    def __init__(self, receiver: Receiver) -> None:
        self.receiver = receiver
        self.ports: dict[str, int] = {}
        self._udp: asyncio.BaseTransport | None = None
        self._server: asyncio.AbstractServer | None = None
        self._tls_sock: socket.socket | None = None
        self._accept: asyncio.Task | None = None
        self.tls_context: ssl.SSLContext | None = None     # replaced when the certificate changes
        self._conns: dict[asyncio.Task, tuple[str, asyncio.StreamWriter | None]] = {}

    async def open(self, host: str, udp_port: int | None, tcp_port: int | None, tls_port: int | None = None,
                   context: ssl.SSLContext | None = None) -> None:
        loop = asyncio.get_running_loop()
        try:
            if udp_port is not None:
                sock = _socket(host, udp_port, socket.SOCK_DGRAM)
                self.ports["udp"] = sock.getsockname()[1]
                self._udp, _ = await loop.create_datagram_endpoint(lambda: _Udp(self.receiver), sock=sock)
            if tcp_port is not None:
                sock = _socket(host, tcp_port, socket.SOCK_STREAM)
                self.ports["tcp"] = sock.getsockname()[1]
                self._server = await asyncio.start_server(self._connection, sock=sock)
            if tls_port is not None:
                assert context is not None
                self.tls_context = context
                self._tls_sock = _socket(host, tls_port, socket.SOCK_STREAM)
                self._tls_sock.listen(100)
                self.ports["tls"] = self._tls_sock.getsockname()[1]
                self._accept = loop.create_task(self._accept_tls(self._tls_sock))
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        if self._udp is not None:
            self._udp.close()
            self._udp = None
        if self._server is not None:
            self._server.close()
            self._server = None
        if self._accept is not None:
            self._accept.cancel()
            await asyncio.wait([self._accept], timeout=2.0)
            self._accept = None
        if self._tls_sock is not None:
            self._tls_sock.close()
            self._tls_sock = None
        tasks = list(self._conns)
        for task, (_, writer) in list(self._conns.items()):
            if writer is not None:
                writer.transport.abort()
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=2.0)
        self._conns.clear()
        self.receiver.connections = 0
        await asyncio.sleep(0)   # the sockets are closed on the next turn of the loop

    def _admit(self, address: str) -> bool:
        """Before anything is read (for TLS: before the handshake): the sender list and the connection caps."""
        r = self.receiver
        if not r.allowed(address):
            r.refuse(address)
            return False
        if (len(self._conns) >= MAX_CONNECTIONS
                or sum(1 for a, _ in self._conns.values() if a == address) >= MAX_PER_SENDER):
            r.dropped["connections"] += 1
            return False
        return True

    def _done(self, task: asyncio.Task | None) -> None:
        if task is not None:
            self._conns.pop(task, None)
        self.receiver.connections = len(self._conns)

    async def _connection(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        address = plain_address(peer[0]) if peer else ""
        task = asyncio.current_task()
        try:
            if not self._admit(address):
                return
            assert task is not None
            self._conns[task] = (address, writer)
            self.receiver.connections = len(self._conns)
            await self._read(reader, address, "tcp")
        except asyncio.CancelledError:
            pass   # the instance stops
        finally:
            self._done(task)
            writer.close()

    async def _accept_tls(self, sock: socket.socket) -> None:
        loop = asyncio.get_running_loop()
        while True:
            try:
                conn, peer = await loop.sock_accept(sock)
            except OSError as e:       # out of file descriptors and the like: do not spin
                log.debug("syslog TLS accept failed: %s", e.strerror)
                await asyncio.sleep(0.5)
                continue
            address = plain_address(peer[0])
            if not self._admit(address):
                conn.close()
                await asyncio.sleep(0)
                continue
            task = loop.create_task(self._tls_connection(conn, address))
            self._conns[task] = (address, None)
            self.receiver.connections = len(self._conns)
            task.add_done_callback(self._done)

    async def _tls_connection(self, conn: socket.socket, address: str) -> None:
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader)
        writer: asyncio.StreamWriter | None = None
        try:
            try:
                transport, _ = await loop.connect_accepted_socket(
                    lambda: protocol, conn, ssl=self.tls_context, ssl_handshake_timeout=HANDSHAKE_TIMEOUT,
                    ssl_shutdown_timeout=SHUTDOWN_TIMEOUT)
            except (OSError, asyncio.TimeoutError) as e:
                self.receiver.dropped["tls"] += 1
                log.debug("syslog TLS handshake with %s failed: %s", address, type(e).__name__)
                return
            writer = asyncio.StreamWriter(transport, protocol, reader, loop)
            task = asyncio.current_task()
            if task is not None:
                self._conns[task] = (address, writer)
            await self._read(reader, address, "tls")
        except asyncio.CancelledError:
            pass
        finally:
            if writer is not None:
                writer.close()
            else:
                conn.close()

    async def _read(self, reader: asyncio.StreamReader, address: str, transport: str) -> None:
        r = self.receiver
        framer = Framer()
        handled = 0
        try:
            while True:
                data = await asyncio.wait_for(reader.read(16384), IDLE_TIMEOUT)
                if not data:
                    break
                for frame in framer.feed(data):
                    r.receive(frame, address, transport)
                    handled += 1
                    if handled % YIELD_EVERY == 0:
                        await asyncio.sleep(0)
                await asyncio.sleep(0)
            rest = framer.rest()
            if rest:
                r.receive(rest, address, transport)
        except FrameError as e:
            r.dropped["too_big" if "long" in str(e) else "invalid"] += 1
            log.debug("syslog connection from %s closed: %s", address, e)
        except (OSError, asyncio.TimeoutError):
            pass


# ---- this host's subnets (the "choose from the list" of the sender list) ----------------------------------------------


def local_subnets(proc: str = "/proc/net") -> list[tuple[str, str]]:
    """``[(network, interface)]`` of the directly connected networks this process sees (in a container: the
    container's). Loopback is always offered; link-local addresses are left out."""
    out: list[tuple[str, str]] = [("127.0.0.0/8", "this host (loopback)")]
    try:
        with open(f"{proc}/route", encoding="ascii") as f:
            for row in f.readlines()[1:]:
                cols = row.split()
                if len(cols) < 8 or int(cols[2], 16) != 0 or int(cols[7], 16) == 0:
                    continue
                addr = socket.inet_ntoa(bytes.fromhex(cols[1])[::-1])
                mask = socket.inet_ntoa(bytes.fromhex(cols[7])[::-1])
                out.append((str(ipaddress.ip_network(f"{addr}/{mask}", strict=False)), cols[0]))
    except (OSError, ValueError):
        pass
    try:
        with open(f"{proc}/if_inet6", encoding="ascii") as f:
            for row in f:
                cols = row.split()
                if len(cols) < 6:
                    continue
                ip = ipaddress.ip_address(bytes.fromhex(cols[0]))
                if ip.is_loopback or ip.is_link_local:
                    continue
                out.append((str(ipaddress.ip_network(f"{ip}/{int(cols[2], 16)}", strict=False)), cols[5]))
    except (OSError, ValueError):
        pass
    seen: set[str] = set()
    return [(n, i) for n, i in out if not (n in seen or seen.add(n))]


_REPEAT = regex.compile(r"\{([0-9]+)")


def pattern_error(source: Any) -> str | None:
    """A rule name when ``source`` cannot be used as a pattern, else None."""
    if not isinstance(source, str) or not source or len(source) > PATTERN_MAX:
        return "pattern-length"
    repeats = 1
    for n in _REPEAT.findall(source):
        repeats *= max(1, int(n))
    if repeats > REPEATS_MAX:
        return "pattern-repeats-too-large"
    try:
        regex.compile(source)
    except (regex.error, ValueError, OverflowError, RecursionError, MemoryError):
        return "pattern-does-not-compile"
    return None


def options_of(o: Mapping[str, Any], key: str, name: str) -> list[Pattern]:
    return [Pattern(str(s), f"{name} {i}") for i, s in enumerate(o.get(key) or [], 1)]
