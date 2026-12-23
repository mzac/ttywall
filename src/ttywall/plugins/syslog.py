"""syslog plugin: a syslog receiver (UDP, TCP and TLS) with a scrolling tail (docs/plugins/syslog.md).

Log lines are the most sensitive data a source handles, so one rule is not an option: they live in memory only, in the
buffer of the running instance (``_syslog.Buffer``). The snapshot carries counters, never a line; the widgets read the
buffer when they are drawn. After a restart the tail is empty. Receive only: nothing is ever sent. Rules
(``_syslog_rules``) may turn lines into problems; their items carry the rule's name and the host.
"""

from __future__ import annotations

import asyncio
import functools
import ipaddress
import os
import re
import ssl
import time
from datetime import datetime
from typing import Any, Callable, Mapping

import ttywall.plugins._syslog as sl
import ttywall.plugins._syslog_rules as sr
from ttywall.plugin_api import Canvas, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_BLUE, C_CYAN, C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW,
                                     ProblemsWidget, notice, spark, zone)

COLOURS = {"red": C_RED, "green": C_GREEN, "yellow": C_YELLOW, "blue": C_BLUE, "magenta": 5, "cyan": C_CYAN,
           "grey": C_GREY, "white": C_WHITE}
SEVERITY_FG = (C_RED, C_RED, C_RED, C_RED, C_YELLOW, C_WHITE, C_GREY, C_DIM)
DURATION_RE = r"^([0-9]{1,5})([smhd])$"
_UNIT = {"s": 1, "m": 60, "h": 3600, "d": 86400}
HIGHLIGHT_RE = r"^(%s)\s+\S" % "|".join(COLOURS)
TLS_RELOAD = 10.0       # seconds between looks at the certificate files
_DURATION = r"^$|" + DURATION_RE
_RULE = {"type": "object", "additionalProperties": False, "required": ["name"], "properties": {
    "name": {"type": "string", "minLength": 1, "maxLength": 40, "pattern": "^[^/\\x00-\\x1f]+$", "title": "Name",
             "description": "shown in the problem, with the host"},
    "severity": {"enum": ["warn", "crit"], "title": "Severity"},
    "pattern": {"type": "string", "maxLength": sl.PATTERN_MAX, "title": "Message matches",
                "description": "regular expression"},
    "level": {"enum": list(sl.SEVERITIES), "title": "Level and worse"},
    "app": {"type": "string", "maxLength": 48, "title": "Program", "description": "name or pattern"},
    "host": {"type": "string", "maxLength": 64, "title": "Host", "description": "name or pattern"},
    "count": {"type": "integer", "minimum": 1, "maximum": 10000, "title": "At least this many"},
    "window": {"type": "string", "pattern": _DURATION, "title": "Within", "description": "5m"},
    "hold": {"type": "string", "pattern": _DURATION, "title": "Clear after quiet", "description": "10m"},
    "group": {"type": "string", "maxLength": 32, "title": "Per group",
              "description": "name of a (?P<name>...) group"},
    "include_line": {"type": "boolean", "title": "Put the line in the problem"}}}


def seconds(text: Any) -> float:
    """``"10m"`` -> 600.0; empty -> 0."""
    if not text:
        return 0.0
    m = re.match(DURATION_RE, str(text))
    if not m:
        raise ValueError("a duration looks like 30s, 10m, 2h or 1d")
    return float(int(m.group(1)) * _UNIT[m.group(2)])


def highlights(entries: Any) -> list[tuple[str, sl.Pattern]]:
    """``"red Failed password"`` per entry; the first entry that matches wins."""
    out: list[tuple[str, sl.Pattern]] = []
    for i, entry in enumerate(entries or [], 1):
        colour, _, pattern = str(entry).partition(" ")
        if colour in COLOURS and pattern.strip():
            out.append((colour, sl.Pattern(pattern.strip(), f"highlight {i}")))
    return out


def _strings(title: str, description: str, order: int, **extra: Any) -> dict[str, Any]:
    ui = {"order": order, **extra.pop("ui", {})}
    return {"type": "array", "items": {"type": "string", "maxLength": sl.PATTERN_MAX}, "title": title,
            "description": description, "x-ttywall": ui, **extra}


class SyslogPlugin(Plugin):
    api = 1
    name = "syslog"
    title = "Syslog receiver"
    category = "monitoring"
    summary = "Receives syslog (UDP, TCP, TLS) and shows it scrolling; kept in memory only."
    keywords = ("syslog", "rsyslog", "logs", "tail", "rfc5424", "rfc3164", "rfc5425", "tls", "firewall")
    default_interval = 30.0
    secrets = {"tls_cert": "TLS certificate chain (PEM); empty: the server's own certificate",
               "tls_key": "private key of that certificate (PEM, without a password)",
               "tls_client_ca": "CA that signs the senders' client certificates (PEM)"}
    secrets_multiline = ("tls_cert", "tls_key", "tls_client_ca")
    secrets_optional = True      # none is needed: the sources page does not ask for them
    uses_server_tls = True       # the runtime sets ``server_tls`` to the server's own (certificate, key) files
    server_tls: tuple[str, str] | None = None
    config_schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "listen": {"type": "string", "default": "127.0.0.1", "maxLength": 64, "title": "Listen address",
                       "description": "The address to receive on. The default, 127.0.0.1, accepts only this machine. "
                                      "In a container set 0.0.0.0 (or :: for IPv4 and IPv6) and publish the port",
                       "x-ttywall": {"order": 1}},
            "allow": _strings("Allowed senders",
                              "IP addresses or networks, one per line (192.0.2.0/24). Everything else is dropped. Empty "
                              "accepts nothing", 2, maxItems=100, ui={"choices": "subnets"}),
            "udp": {"type": "boolean", "default": True, "title": "UDP", "x-ttywall": {"order": 3}},
            "udp_port": {"type": "integer", "default": 5514, "minimum": 1, "maximum": 65535, "title": "UDP port",
                         "description": "Port 514 cannot be bound; map 514 to this one outside",
                         "x-ttywall": {"order": 4}},
            "tcp": {"type": "boolean", "default": True, "title": "TCP", "x-ttywall": {"order": 5}},
            "tcp_port": {"type": "integer", "default": 5514, "minimum": 1, "maximum": 65535, "title": "TCP port",
                         "x-ttywall": {"order": 6}},
            "tls": {"type": "boolean", "default": False, "title": "TLS",
                    "description": "Syslog over TLS (RFC 5425), with the server's own certificate (the pin shown under "
                                   "Settings > Display connection) or the one entered below", "x-ttywall": {"order": 6.1}},
            "tls_port": {"type": "integer", "default": 6514, "minimum": 1, "maximum": 65535, "title": "TLS port",
                         "x-ttywall": {"order": 6.2}},
            "tls_client_auth": {"type": "boolean", "default": False, "title": "Require a client certificate",
                                "description": "Only senders with a certificate signed by the CA entered below (TLS "
                                               "only; UDP and TCP stay as they are)", "x-ttywall": {"order": 6.3}},
            "rules": {"type": "array", "maxItems": sr.RULES_MAX, "items": _RULE, "title": "Problem rules",
                      "description": "Turn lines into problems: what matches, how often, for how long",
                      "x-ttywall": {"order": 16.5}},
            "severity": {"enum": list(sl.SEVERITIES), "default": "debug", "title": "Keep severity",
                         "description": "Keep messages of this severity and worse", "x-ttywall": {"order": 7}},
            "facilities": _strings("Keep facilities", "Names or patterns such as auth or local*; empty = all", 8,
                                   maxItems=24),
            "hosts": _strings("Keep hosts", "Host names or patterns such as sw-*; empty = all", 9, maxItems=50),
            "apps": _strings("Keep programs", "Program names or patterns such as sshd; empty = all", 10, maxItems=50),
            "include": _strings("Keep matching", "Regular expressions: keep only messages that match one; empty = all",
                                11, maxItems=sl.PATTERNS_MAX),
            "exclude": _strings("Drop matching", "Regular expressions: drop messages that match one", 12,
                                maxItems=sl.PATTERNS_MAX),
            "highlights": _strings("Highlights", "One per line: colour then a regular expression, e.g. red Failed "
                                   "password. Colours: " + " ".join(COLOURS), 13, maxItems=sl.PATTERNS_MAX),
            "redact": {"type": "array", "items": {"type": "string", "enum": list(sl.REDACTION_SETS)},
                       "default": list(sl.DEFAULT_REDACT), "title": "Redact",
                       "description": "Replaced with [redacted] on arrival (best effort), one per line: tokens, "
                                      "secrets (password=...), email, ip, mac",
                       "x-ttywall": {"order": 14}},
            "redact_patterns": _strings("Also redact", "Regular expressions; what matches is replaced on arrival", 15,
                                        maxItems=sl.PATTERNS_MAX),
            "expect_every": {"type": "string", "pattern": r"^$|" + DURATION_RE, "title": "Expect a message every",
                             "description": "e.g. 10m: a warning when no sender says anything for this long",
                             "x-ttywall": {"order": 16}},
            "lines": {"type": "integer", "default": 2000, "minimum": 10, "maximum": 20000, "title": "Lines kept",
                      "description": "In memory only", "x-ttywall": {"order": 17, "advanced": True}},
            "buffer_kib": {"type": "integer", "default": 4096, "minimum": 64, "maximum": 32768,
                           "title": "Memory for lines (KiB)", "x-ttywall": {"order": 18, "advanced": True}},
            "keep_for": {"type": "string", "pattern": r"^$|" + DURATION_RE, "title": "Forget lines after",
                         "description": "e.g. 30m; empty = only the limits above",
                         "x-ttywall": {"order": 19, "advanced": True}},
            "rate": {"type": "integer", "default": 200, "minimum": 1, "maximum": 10000,
                     "title": "Messages per second per sender", "x-ttywall": {"order": 20, "advanced": True}},
            "burst": {"type": "integer", "default": 1000, "minimum": 1, "maximum": 100000, "title": "Burst per sender",
                      "x-ttywall": {"order": 21, "advanced": True}},
            "max_rate": {"type": "integer", "default": 2000, "minimum": 1, "maximum": 20000,
                         "title": "Messages per second in total", "x-ttywall": {"order": 22, "advanced": True}},
            "updates": {"type": "number", "default": 2, "minimum": 0.2, "maximum": 5,
                        "title": "Screen updates per second", "x-ttywall": {"order": 23, "advanced": True}},
        },
    }

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self.buffer = sl.Buffer(clock=clock)
        self.receiver: sl.Receiver | None = None
        self.listeners: sl.Listeners | None = None
        self.no_senders = False
        self.rules = sr.Rules((), clock)
        # the widgets of this instance read its buffer (the store takes them from the instance)
        self.widgets = {name: functools.partial(cls, plugin=self) for name, cls in
                        (("tail", TailWidget), ("rate", RateWidget), ("top", TopWidget), ("senders", SendersWidget))}
        self.widgets["problems"] = ProblemsWidget

    @classmethod
    def check_config(cls, options: Mapping[str, Any], *, interval: float | None = None):
        host = str(options.get("listen", "127.0.0.1"))
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return ["listen"], "not-an-ip-address"
        for i, entry in enumerate(options.get("allow") or []):
            try:
                sl.parse_networks([entry])
            except ValueError:
                return ["allow", i], "not-an-address-or-network"
        if not options.get("udp", True) and not options.get("tcp", True) and not options.get("tls"):
            return ["udp"], "udp-or-tcp-needed"
        if options.get("tls") and options.get("tcp", True) \
                and options.get("tls_port", 6514) == options.get("tcp_port", 5514):
            return ["tls_port"], "tls-and-tcp-need-different-ports"
        names: set[str] = set()
        for i, entry in enumerate(options.get("rules") or []):
            wrong = sr.rule_error(entry, names)
            if wrong:
                return ["rules", i, wrong[0]], wrong[1]
        for key in ("include", "exclude", "redact_patterns"):
            for i, p in enumerate(options.get(key) or []):
                bad = sl.pattern_error(p)
                if bad:
                    return [key, i], bad
        for i, entry in enumerate(options.get("highlights") or []):
            if not re.match(HIGHLIGHT_RE, str(entry)):
                return ["highlights", i], "colour-then-pattern"
            bad = sl.pattern_error(str(entry).partition(" ")[2].strip())
            if bad:
                return ["highlights", i], bad
        return None

    def setup(self, config: Mapping[str, Any]) -> sl.Receiver:
        """The buffer and the receiver from the options (no socket is opened here)."""
        self.buffer = sl.Buffer(int(config.get("lines", 2000)), int(config.get("buffer_kib", 4096)) * 1024,
                                seconds(config.get("keep_for")), clock=self._clock)
        allow = sl.parse_networks(config.get("allow") or [])
        self.no_senders = not allow
        keep = sl.Filter(str(config.get("severity", "debug")), config.get("facilities") or (),
                         config.get("hosts") or (), config.get("apps") or (),
                         sl.options_of(config, "include", "include"), sl.options_of(config, "exclude", "exclude"))
        redactor = sl.Redactor(config.get("redact", sl.DEFAULT_REDACT),
                               sl.options_of(config, "redact_patterns", "redact pattern"))
        self.rules = sr.Rules(sr.rules_of(config.get("rules"), seconds), self._clock)
        self.receiver = sl.Receiver(self.buffer, allow=allow, redactor=redactor, keep=keep,
                                    highlights=highlights(config.get("highlights")), rules=self.rules,
                                    rate=float(config.get("rate", 200)), burst=float(config.get("burst", 1000)),
                                    max_rate=float(config.get("max_rate", 2000)))
        return self.receiver

    def _ports(self, config: Mapping[str, Any]) -> tuple[str, int | None, int | None, int | None]:
        return (str(config.get("listen", "127.0.0.1")),
                int(config.get("udp_port", 5514)) if config.get("udp", True) else None,
                int(config.get("tcp_port", 5514)) if config.get("tcp", True) else None,
                int(config.get("tls_port", 6514)) if config.get("tls") else None)

    @classmethod
    def listen_claims(cls, options: Mapping[str, Any]) -> list[tuple[str, str, int, str]]:
        """``(udp|tcp, address, port, option)`` of every socket, so that saving can refuse a port used twice."""
        host = str(options.get("listen", "127.0.0.1"))
        out = []
        for kind, proto, default, on in (("udp", "udp", 5514, True), ("tcp", "tcp", 5514, True),
                                         ("tls", "tcp", 6514, False)):
            if options.get(kind, on):
                out.append((proto, host, int(options.get(f"{kind}_port", default)), f"{kind}_port"))
        return out

    def _certificate_files(self) -> tuple[tuple[str, str] | None, tuple]:
        """The server's own certificate and a mark that changes when the files do."""
        files = self.server_tls
        try:
            return files, tuple(os.stat(f).st_mtime_ns for f in files or ())
        except OSError:
            return files, ()

    def context(self, ctx: Context) -> ssl.SSLContext | None:
        """The TLS context from the options and secrets; None when TLS is off."""
        if not ctx.config.get("tls"):
            return None
        client_ca = None
        if ctx.config.get("tls_client_auth"):
            client_ca = ctx.secret("tls_client_ca")
            if not client_ca:       # never fall back to accepting everybody
                raise ValueError("a client certificate is required but no CA is entered (tls_client_ca)")
        cert, key = ctx.secret("tls_cert"), ctx.secret("tls_key")
        if cert or key:
            if not (cert and key):
                raise ValueError("enter both tls_cert and tls_key, or neither")
            return sl.tls_context(cert, key, client_ca=client_ca)
        files = self.server_tls
        return sl.tls_context(cert_file=files[0] if files else None, key_file=files[1] if files else None,
                              client_ca=client_ca)

    @staticmethod
    def check_secret(name: str, text: str, config: Mapping[str, Any]) -> None:
        marker = "PRIVATE KEY" if name == "tls_key" else "BEGIN CERTIFICATE"
        if marker not in text:
            raise ValueError("this is not a PEM " + ("private key" if name == "tls_key" else "certificate"))
        if name == "tls_key" and "ENCRYPTED" in text:
            raise ValueError("the key must not have a password")

    def snapshot(self, quiet_after: float, started: float) -> Snapshot:
        """Counters and the plugin's own items. No part of any message."""
        r = self.receiver
        assert r is not None
        items: list[Item] = []
        if self.no_senders:
            items.append(Item("senders", "syslog", Severity.INFO, "no senders allowed: nothing is accepted"))
        silent = self._clock() - max(r.last_heard, started)
        if quiet_after and silent > quiet_after:
            items.append(Item("quiet", "syslog", Severity.WARN, "no message from any sender"))
        items.extend(self.rules.items())
        patterns = [*r.keep.patterns, *r.redactor.patterns, *(p for _, p in r.highlights), *self.rules.patterns]
        for p in patterns:
            if p.disabled:
                what = "lines are fully redacted" if p in r.redactor.patterns else "it is ignored"
                items.append(Item(f"pattern/{p.name}", p.name, Severity.WARN, f"pattern too slow, switched off: {what}"))
        per = r.per_second()
        facts: dict[str, Any] = {
            "seq": self.buffer.visible, "buffered": len(self.buffer.lines), "senders": len(r.senders),
            "rate": round(sum(per), 1), "rate_error": round(sum(per[:4]), 1), "rate_warning": round(per[4], 1),
            "accepted_udp": r.accepted["udp"], "accepted_tcp": r.accepted["tcp"], "accepted_tls": r.accepted["tls"],
            "connections": r.connections,
        }
        facts.update({f"dropped_{k}": v for k, v in r.dropped.items()})
        return Snapshot(items=tuple(items), facts=facts)

    async def run(self, ctx: Context) -> None:
        receiver = self.setup(ctx.config)
        quiet_after = seconds(ctx.config.get("expect_every"))
        every = 1.0 / float(ctx.config.get("updates", 2))
        context = self.context(ctx)
        mark = self._certificate_files()[1]
        self.listeners = sl.Listeners(receiver)
        await self.listeners.open(*self._ports(ctx.config), context=context)
        try:
            started = looked = self._clock()
            last: tuple[Any, Any] | None = None
            while True:
                if context is not None and self._clock() - looked >= TLS_RELOAD:
                    looked = self._clock()
                    now_mark = self._certificate_files()[1]
                    if now_mark != mark and not ctx.secret("tls_cert"):     # the server changed its certificate
                        try:
                            self.listeners.tls_context = self.context(ctx)
                            mark = now_mark
                        except ValueError:
                            ctx.logger.warning("the new certificate cannot be used yet")
                expired = self.buffer.expire()
                self.buffer.commit()
                snap = self.snapshot(quiet_after, started)
                now = (snap.items, dict(snap.facts))
                if now != last or expired:
                    last = now
                    ctx.publish(snap)
                else:
                    ctx.set_status("fresh")   # listening: silence is not staleness
                await asyncio.sleep(every)
        finally:
            await self.listeners.close()

    async def test(self, ctx: Context) -> str:
        receiver = self.setup(ctx.config)
        context = self.context(ctx)
        probe = sl.Listeners(receiver)
        host, udp, tcp, tls = self._ports(ctx.config)
        try:
            await probe.open(host, udp, tcp, tls, context)
        except OSError as e:
            raise ValueError(f"{e} (expected when this source is already running)") from None
        await probe.close()
        allow = "" if ctx.config.get("allow") else " No sender is allowed yet, so nothing would be accepted."
        if udp is None and tcp is None:
            return (f"the ports are free. Try rsyslog with the gtls driver to <this server> port {tls} "
                    f"(logger cannot send TLS).{allow}")
        port = udp if udp is not None else tcp
        flag = "-d" if udp is not None else "-T"
        return f"the ports are free. Try: logger -n <this server> -P {port} {flag} 'hello from ttywall'.{allow}"

    # -- for the web interface's live view and regex tester (web/api_syslog.py): memory only, nothing is stored

    def recent_lines(self, after: int = 0, limit: int = 500) -> list[dict[str, Any]]:
        """The newest lines after the line number ``after``, oldest first. Already redacted."""
        out: list[dict[str, Any]] = []
        for line in reversed(self.buffer.lines):
            if line.seq <= after or len(out) >= limit:
                break
            out.append({"seq": line.seq, "time": line.time, "severity": sl.SEVERITIES[line.severity],
                        "host": line.host, "app": line.app, "message": line.message})
        return out[::-1]

    def sender_rows(self) -> list[dict[str, Any]]:
        r = self.receiver
        if r is None:
            return []
        rows = [{"address": a, "allowed": True, "accepted": s.accepted, "dropped": s.dropped, "last": s.last}
                for a, s in r.senders.items()]
        rows += [{"address": a, "allowed": False, "accepted": 0, "dropped": int(n), "last": last}
                 for a, (n, last) in r.rejected.items()]
        return sorted(rows, key=lambda x: -x["last"])

    def try_pattern(self, source: str) -> dict[str, Any]:
        """``source`` (checked with ``pattern_error`` by the caller) against the newest lines in memory."""
        pattern = sl.Pattern(source, "test")
        lines = self.recent_lines(limit=sl.TEST_LINES)
        hits = []
        for line in lines:
            if pattern.search(line["message"]):
                hits.append(line)
        return {"checked": len(lines), "matched": len(hits), "too_slow": pattern.disabled,
                "lines": hits[-sl.TEST_MATCHES:]}

    async def choices(self, ctx: Context, field: str) -> list[dict[str, Any]]:
        if field != "subnets":
            raise ValueError("unknown list")
        return [{"value": net, "label": net, "detail": interface} for net, interface in sl.local_subnets()]


# ---- widgets ---------------------------------------------------------------------------------------------------------


def _empty(plugin: SyslogPlugin | None, view: SourceView, canvas: Canvas) -> None:
    if plugin is not None and plugin.no_senders:
        notice(canvas, view, "no senders allowed (option allow)")
    else:
        notice(canvas, view, "no log lines")


def _list(value: Any) -> tuple[str, ...]:
    if not value:
        return ()
    return tuple(str(v) for v in value) if isinstance(value, (list, tuple)) else (str(value),)


_OPTION_LIST = {"type": "array", "items": {"type": "string"}}


class TailWidget:
    """The newest log lines, newest at the bottom, coloured by severity. Kept in memory only."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "severity": {"enum": list(sl.SEVERITIES), "title": "This severity and worse"},
        "facilities": {**_OPTION_LIST, "title": "Facilities (names or patterns)"},
        "hosts": {**_OPTION_LIST, "title": "Hosts (names or patterns)"},
        "apps": {**_OPTION_LIST, "title": "Programs (names or patterns)"},
        "include": {**_OPTION_LIST, "title": "Only messages matching (regular expressions)"},
        "exclude": {**_OPTION_LIST, "title": "Not messages matching (regular expressions)"},
        "highlights": {**_OPTION_LIST, "title": "Highlights (colour then regular expression)"},
        "time": {"type": "boolean", "title": "Time column"},
        "host": {"type": "boolean", "title": "Host column"},
        "app": {"type": "boolean", "title": "Program column"},
        "wrap": {"type": "boolean", "title": "Wrap long lines"}}}

    def __init__(self, options: Mapping[str, Any] | None = None, plugin: SyslogPlugin | None = None) -> None:
        self.o = dict(options or {})
        self.plugin = plugin

    def _filter(self) -> sl.Filter:
        o = self.o
        include, exclude = _list(o.get("include")), _list(o.get("exclude"))
        if any(sl.pattern_error(p) for p in include + exclude) or len(include) + len(exclude) > sl.PATTERNS_MAX:
            raise ValueError("bad pattern")
        return sl.Filter(str(o.get("severity") or "debug"), _list(o.get("facilities")), _list(o.get("hosts")),
                         _list(o.get("apps")), [sl.Pattern(p, "widget include") for p in include],
                         [sl.Pattern(p, "widget exclude") for p in exclude])

    def _height(self, canvas: Canvas) -> Callable[[sl.Line], int]:
        """Rows a line takes. With ``wrap`` the message column is taken at its narrowest (the columns before it depend
        on the lines shown), so scrolling back may overlap by a few lines but never leaves one out."""
        if not self.o.get("wrap"):
            return lambda _line: 1
        w, h = canvas.w, canvas.h
        width = max(1, w - min(w // 2, 9 + 17 + 15))
        return lambda line: min(h, max(1, -(-len(line.message) // width)))

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        if self.plugin is None or canvas.w <= 0 or canvas.h <= 0:
            _empty(self.plugin, view, canvas)
            return
        o = self.o
        key = ("tail", str(o.get("severity") or "debug"),
               *(_list(o.get(k)) for k in ("facilities", "hosts", "apps", "include", "exclude")))
        anchor = canvas.scroll      # set by the keyboard: the number of the line at the bottom; 0 = live
        newer = 0
        moves: dict[str, int] = {}
        try:
            lines, new = self.plugin.buffer.view(key, self._filter)
            if anchor:
                lines, moves, newer = self.plugin.buffer.window(key, self._filter, anchor, canvas.h, self._height(canvas))
            else:
                fit = sl.fitting(reversed(lines), canvas.h, self._height(canvas))
                if len(lines) > fit:
                    moves = {"up": lines[-2].seq, "pgup": lines[-max(2, fit)].seq, "home": 1}
            if canvas.marker is not None:
                canvas.marker.moves = moves
        except ValueError:
            canvas.text_ellipsis(0, 0, "bad filter pattern in the options", canvas.w, C_RED)
            return
        if not lines:
            _empty(self.plugin, view, canvas)
            return
        w, h = canvas.w, canvas.h
        show_time = o.get("time", w >= 60) is not False
        host_w = min(16, max(len(x.host) for x in lines[-h:])) if o.get("host", w >= 80) is not False else 0
        app_w = min(14, max(len(x.app) for x in lines[-h:])) if o.get("app", w >= 100) is not False else 0
        x_msg = (9 if show_time else 0) + (host_w + 1 if host_w else 0) + (app_w + 1 if app_w else 0)
        if x_msg > w // 2:
            show_time, host_w, app_w, x_msg = False, 0, 0, 0
        own = self.plugin.buffer.view_highlights(_list(o.get("highlights")))
        width = max(1, w - x_msg)
        rows: list[tuple[sl.Line, str, bool]] = []   # bottom up: (line, the piece of the message, first piece)
        for line in reversed(lines):
            if o.get("wrap"):
                pieces = [line.message[i:i + width] for i in range(0, max(1, len(line.message)), width)][:h]
            else:
                pieces = [line.message]
            rows.extend((line, p, n == 0) for n, p in reversed(list(enumerate(pieces))))
            if len(rows) >= h:
                break
        rows = rows[:h][::-1]
        tz = zone(view.tz)
        for y, (line, piece, first) in enumerate(rows):
            colour = next((c for c, p in own if p.search(line.message)), line.colour)
            fg = COLOURS.get(colour, SEVERITY_FG[line.severity])
            if first:
                x = 0
                if show_time:
                    canvas.text(0, y, datetime.fromtimestamp(line.time, tz).strftime("%H:%M:%S"), C_DIM)
                    x = 9
                if host_w:
                    canvas.text_ellipsis(x, y, line.host, host_w, C_CYAN)
                    x += host_w + 1
                if app_w:
                    canvas.text_ellipsis(x, y, line.app, app_w, C_GREY)
            canvas.text_ellipsis(x_msg, y, piece, width, fg, bold=bool(colour))
        shown = len({line.seq for line, _, _ in rows})
        if anchor:
            paused = f" PAUSED +{newer} "
            canvas.text(max(0, w - len(paused)), 0, paused, C_YELLOW, bold=True)
        elif new > shown:
            more = f" +{new - shown} more "
            canvas.text(max(0, w - len(more)), 0, more, C_YELLOW, bold=True)


class RateWidget:
    """Messages per second by severity, with a sparkline of the last minutes."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "minutes": {"type": "integer", "minimum": 1, "maximum": 10, "title": "Minutes in the graph"}}}

    GROUPS = (("error", slice(0, 4), C_RED), ("warning", slice(4, 5), C_YELLOW), ("notice", slice(5, 6), C_WHITE),
              ("info", slice(6, 7), C_GREY), ("debug", slice(7, 8), C_DIM))

    def __init__(self, options: Mapping[str, Any] | None = None, plugin: SyslogPlugin | None = None) -> None:
        self.minutes = max(1, min(10, int((options or {}).get("minutes") or 5)))
        self.plugin = plugin

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        r = self.plugin.receiver if self.plugin else None
        if r is None:
            _empty(self.plugin, view, canvas)
            return
        per = r.per_second()
        spark_w = max(0, canvas.w - 17)
        step = max(1, self.minutes * 60 // max(1, spark_w)) if spark_w else 1
        cells = min(spark_w, self.minutes * 60 // step)
        now = int(r.buffer.clock()) // step
        series = [[0] * cells for _ in self.GROUPS]
        for row in r.rates:
            i = cells - (now - row[0] // step)   # complete steps only
            if 0 <= i < cells:
                for g, (_, part, _) in enumerate(self.GROUPS):
                    series[g][i] += sum(row[1:][part])
        for y, (name, part, fg) in enumerate(self.GROUPS[:canvas.h]):
            canvas.text(0, y, name, fg)
            canvas.text(8, y, f"{sum(per[part]):6.1f}/s", C_WHITE)
            if cells >= 2:
                spark(canvas, 17, y, cells, series[y], fg)
        if canvas.h > len(self.GROUPS):
            lost = sum(v for k, v in r.dropped.items() if k != "filtered")
            canvas.text_ellipsis(0, len(self.GROUPS), f"dropped {lost}, filtered out {r.dropped['filtered']}",
                                 canvas.w, C_YELLOW if lost else C_DIM)


class TopWidget:
    """The hosts or programs with the most lines among those kept."""

    options_schema: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": {
        "by": {"enum": ["host", "app"], "title": "Count by"}}}

    def __init__(self, options: Mapping[str, Any] | None = None, plugin: SyslogPlugin | None = None) -> None:
        self.by = "app" if (options or {}).get("by") == "app" else "host"
        self.plugin = plugin

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        buffer = self.plugin.buffer if self.plugin else None
        if buffer is None or not buffer.lines:
            _empty(self.plugin, view, canvas)
            return
        counts = buffer.counts(self.by)
        if not counts:
            _empty(self.plugin, view, canvas)
            return
        top = counts.most_common(canvas.h)
        name_w = max(8, min(24, canvas.w // 2))
        bar_w = max(0, canvas.w - name_w - 8)
        for y, (name, n) in enumerate(top):
            canvas.text_ellipsis(0, y, name or "(none)", name_w, C_WHITE)
            canvas.text(name_w + 1, y, f"{n:6d}", C_GREY)
            if bar_w:
                canvas.fill(name_w + 8, y, max(1, round(bar_w * n / top[0][1])), 1, "=", C_BLUE)


class SendersWidget:
    """Who is sending: accepted and dropped messages per address, and addresses that are refused."""

    def __init__(self, options: Mapping[str, Any] | None = None, plugin: SyslogPlugin | None = None) -> None:
        self.plugin = plugin

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        r = self.plugin.receiver if self.plugin else None
        if r is None or not (r.senders or r.rejected):
            notice(canvas, view, "nothing has been received")
            return
        now = r.buffer.clock()
        rows = [(a, f"{s.accepted} in, {s.dropped} dropped", now - s.last, C_WHITE)
                for a, s in sorted(r.senders.items(), key=lambda kv: -kv[1].last)]
        rows += [(a, f"not allowed ({int(n)})", now - last, C_YELLOW)
                 for a, (n, last) in sorted(r.rejected.items(), key=lambda kv: -kv[1][1])]
        addr_w = min(max(len(a) for a, *_ in rows), max(15, canvas.w // 2))
        for y, (address, text, age, fg) in enumerate(rows[:canvas.h]):
            canvas.text_ellipsis(0, y, address, addr_w, fg)
            canvas.text_ellipsis(addr_w + 1, y, text, max(0, canvas.w - addr_w - 8), C_GREY)
            if canvas.w >= addr_w + 16:
                age_text = f"{int(age)}s" if age < 100 else f"{int(age // 60)}m"
                canvas.text(canvas.w - len(age_text), y, age_text, C_DIM)


TailWidget.size_hints = SizeHints((40, 6), (120, 16), None, "both")
RateWidget.size_hints = SizeHints((32, 5), (60, 6), (120, 6), "width")
TopWidget.size_hints = SizeHints((24, 4), (50, 10), None, "both")
SendersWidget.size_hints = SizeHints((40, 3), (64, 8), None, "both")
SyslogPlugin.widgets = {"tail": TailWidget, "rate": RateWidget, "top": TopWidget, "senders": SendersWidget,
                        "problems": ProblemsWidget}
