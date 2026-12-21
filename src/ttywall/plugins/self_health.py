"""self plugin: ttywall's own health (docs/plugins/self.md).

The collector table (every configured source: state, last success, duration of the last poll, last error, interval), the
number of attached viewers and the MQTT connection. It reads what the server already holds; nothing is fetched and
nothing is written. Errors are shown as the store holds them (the scheduler redacts secrets); URL credentials are cut
again here, and long errors are shortened.

Optional (``sys_topics``, off by default): the broker's own state. One long-lived read-only subscription to a fixed
list of ``$SYS`` topics on the server's broker (or ``host``), kept by a background task (reconnect with back-off), gives
clients connected, broker uptime, messages per second and the version. Each poll only reads the latest values and never
waits for the broker (except the very first one, for two seconds at most). A lost connection, or values older than
``SYS_STALE`` seconds, is a warning. Nothing is ever published (``_mqtt.Subscriber`` cannot).
"""

from __future__ import annotations

import asyncio
import re
import secrets as _secrets
import ssl
import time
from typing import Any, Callable, Mapping

from ttywall.plugin_api import AuthError, Canvas, Column, Context, Item, Plugin, Severity, SizeHints, Snapshot, SourceView, TermProfile
from ttywall.plugins._common import (C_DIM, C_GREEN, C_GREY, C_RED, C_WHITE, C_YELLOW, Cell, ProblemsWidget,
                                     draw_table, fmt_age, notice)
from ttywall.plugins._mqtt import MqttAuthError, MqttError, Subscriber, topic_matches

# Set by the application: returns ``{"sources": [{id, type, state, last_ok, last_error, interval, duration}],
# "viewers": int, "mqtt": {configured, connected, last_error}, "started": epoch, "version": str}``.
PROVIDER: Callable[[], dict[str, Any]] | None = None


def set_provider(fn: Callable[[], dict[str, Any]] | None) -> None:
    global PROVIDER
    PROVIDER = fn


_URL_AUTH = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]*@")
_QUERY = re.compile(r"(?i)([?&](?:token|key|apikey|api_key|password|secret|access_token)=)[^&\s]*")
MAX_ERROR = 200


def clean_error(text: Any) -> str:
    """One line, URL credentials and secret-looking query values removed, at most 200 characters."""
    t = " ".join(str(text or "").split())
    t = _QUERY.sub(r"\1***", _URL_AUTH.sub(r"\1***@", t))
    return t if len(t) <= MAX_ERROR else t[:MAX_ERROR - 1] + "…"


_STATE_SEV = {"fresh": Severity.OK, "stale": Severity.WARN, "failed": Severity.CRIT, "auth_failed": Severity.CRIT}
_STATE_WORD = {"fresh": "ok", "stale": "stale", "failed": "failed", "auth_failed": "auth"}


# Where each broker publishes its state. Mosquitto: ``$SYS/broker/...``. EMQX: ``$SYS/brokers/<node>/...`` (``+`` matches the
# node; a cluster has one set per node; stats and metrics names have their dots turned into ``/``, emqx_sys.erl). NanoMQ
# and HiveMQ publish no periodic $SYS values (NanoMQ only client connect/disconnect events). The filters are a fixed
# list, never ``#``.
SYS_VERSION = ("$SYS/broker/version", "$SYS/brokers/+/version")
SYS_UPTIME = ("$SYS/broker/uptime", "$SYS/brokers/+/uptime")
SYS_CLIENTS = ("$SYS/broker/clients/connected", "$SYS/broker/clients/active", "$SYS/brokers/+/stats/connections/count")
SYS_RATE = ("$SYS/broker/load/messages/received/1min", "$SYS/broker/load/messages/sent/1min")   # messages per minute
SYS_COUNTERS = ("$SYS/brokers/+/metrics/messages/received", "$SYS/brokers/+/metrics/messages/sent")   # totals: rate is derived
EMQX_UPTIME = "$SYS/brokers/+/uptime"     # EMQX 5: milliseconds as a bare number; EMQX 4: "1 days, 2 hours, ..."
SYS_FILTERS = [*SYS_VERSION, *SYS_UPTIME, *SYS_CLIENTS, *SYS_RATE, *SYS_COUNTERS]
SYS_WINDOW = 2.0          # seconds a poll listens for the (retained) $SYS values
SYS_STALE = 90.0          # seconds without any $SYS message (the broker sends them every ``sys_interval``, 10 s by default)
SYS_NODE_GONE = 300.0     # a cluster node (EMQX) silent this long while others still publish has left: its values are dropped
SYS_BACKOFF_MAX = 60.0    # reconnect back-off ceiling
SYS_TIMEOUT = 5.0         # connect and subscribe: a dead broker must not hold up the collector table for long


def _num(payload: bytes) -> float | None:
    """A leading number of a $SYS payload ("1234 seconds", "12.5"), or None."""
    m = re.match(rb"\s*(-?\d+(?:\.\d+)?)", payload[:64])
    return float(m.group(1)) if m else None


def _uptime(topic: str, payload: bytes) -> float | None:
    """Seconds from Mosquitto's "93784 seconds", EMQX 5's milliseconds or EMQX 4's "1 days, 2 hours, 3 minutes, 4 seconds"."""
    text = payload[:120].decode("utf-8", "replace").lower()
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*(day|hour|minute|second)", text)
    if len(parts) > 1:
        return sum(float(n) * {"day": 86400, "hour": 3600, "minute": 60, "second": 1}[u] for n, u in parts)
    n = _num(payload)
    if n is not None and topic_matches(EMQX_UPTIME, topic) and re.fullmatch(r"\s*\d+\s*", text):
        return n / 1000
    return n


def _found(msgs: Mapping[str, bytes], patterns: tuple[str, ...]) -> list[tuple[str, bytes]]:
    """``(topic, payload)`` of the first pattern that has any (one per node for a ``+`` pattern)."""
    for pat in patterns:
        hit = [(t, v) for t, v in sorted(msgs.items()) if topic_matches(pat, t)]
        if hit:
            return hit
    return []


def read_sys(msgs: Mapping[str, bytes], rates: Mapping[str, float] | None = None) -> dict[str, Any]:
    """``{clients, uptime, rate, version}`` (keys absent when the broker did not say) from the $SYS payloads.

    ``rates`` holds messages per second derived from counter topics (EMQX), by topic."""
    out: dict[str, Any] = {}
    clients = [n for _, v in _found(msgs, SYS_CLIENTS) if (n := _num(v)) is not None]
    if clients:
        out["clients"] = int(sum(clients))
    ups = [n for t, v in _found(msgs, SYS_UPTIME) if (n := _uptime(t, v)) is not None]
    if ups:
        out["uptime"] = min(ups)       # a cluster: the youngest node
    per_min = [n / 60 for t in SYS_RATE if t in msgs and (n := _num(msgs[t])) is not None]
    per_s = [r for t, r in (rates or {}).items() if any(topic_matches(p, t) for p in SYS_COUNTERS)]
    if per_min or per_s:
        out["rate"] = round(sum(per_min) if per_min else sum(per_s), 2)
    ver = _found(msgs, SYS_VERSION)
    if ver:
        v = " ".join(ver[0][1][:200].decode("utf-8", "replace").split())
        out["version"] = "".join(c for c in v if c.isprintable())[:60]
    return out


def _complete(msgs: Mapping[str, bytes]) -> bool:
    """Every value the item shows has arrived (a counter-based rate needs two samples, so it is not waited for)."""
    mosq = any(t.startswith("$SYS/broker/") for t in msgs)
    return bool(_found(msgs, SYS_UPTIME) and _found(msgs, SYS_VERSION) and _found(msgs, SYS_CLIENTS)
                and (not mosq or any(t in msgs for t in SYS_RATE)))


def _counter_rates(hist: Mapping[str, list[tuple[float, float]]]) -> dict[str, float]:
    """Messages per second from the oldest to the newest sample of each counter (at least 5 s apart)."""
    out = {}
    for t, h in hist.items():
        if len(h) >= 2 and h[-1][0] - h[0][0] >= 5 and h[-1][1] >= h[0][1]:
            out[t] = (h[-1][1] - h[0][1]) / (h[-1][0] - h[0][0])
    return out


def _node_of(topic: str) -> str:
    """The node name of an EMQX ``$SYS/brokers/<node>/...`` topic, else ''."""
    parts = topic.split("/")
    return parts[2] if len(parts) > 3 and parts[:2] == ["$SYS", "brokers"] else ""


def _drop_gone_nodes(st: "_Watch", now: float, gone: float = SYS_NODE_GONE) -> None:
    """Forget the values of a node that left the cluster (silent for ``gone`` s while another node still publishes)."""
    if len(st.node_rx) < 2:
        return
    newest = max(st.node_rx.values())
    for node in [n for n, t in st.node_rx.items() if now - t > gone and newest - t > gone]:
        del st.node_rx[node]
        for t in [t for t in st.msgs if _node_of(t) == node]:
            del st.msgs[t]
        for t in [t for t in st.hist if _node_of(t) == node]:
            del st.hist[t]


def _on_reconnect(st: "_Watch", now: float) -> None:
    """A new connection: counter samples from before the gap would give a wrong rate, so they go. The last values stay
    shown (EMQX sends its $SYS values only every ``sys_msg_interval``, not retained); each known node's clock restarts,
    so a node that does not publish again is dropped ``SYS_NODE_GONE`` later (when another one does)."""
    st.hist.clear()
    st.node_rx = dict.fromkeys(st.node_rx, now)


class _Watch:
    """What the background subscription knows (read by ``poll``, written by the task)."""

    def __init__(self) -> None:
        self.connected = False
        self.hist: dict[str, list[tuple[float, float]]] = {}   # counter topic -> (monotonic, value) samples
        self.refused = False
        self.host = ""
        self.error = ""
        self.msgs: dict[str, bytes] = {}
        self.last_rx = 0.0          # time.monotonic() of the last $SYS message
        self.node_rx: dict[str, float] = {}   # EMQX node -> time.monotonic() of its last message
        self.settled = asyncio.Event()


class SelfPlugin(Plugin):
    api = 1
    name = "self"
    title = "ttywall health"
    category = "builtin"
    summary = "ttywall's own health: every source's state, viewers, MQTT."
    keywords = ("collectors", "status", "sources", "health", "monitoring")
    default_interval = 10.0
    inherits_server_mqtt = True      # no host: the broker ttywall itself uses (only read with sys_topics)
    secrets = {"password": "Password of the MQTT user for $SYS (optional; empty uses the server's own MQTT password when no broker is named)"}
    config_schema = {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "slow_after": {"type": "number", "minimum": 0, "default": 0, "title": "Slow poll",
                           "description": "Warning on a source whose last poll took longer than this many seconds "
                                          "(0 = off)", "x-ttywall": {"unit": "s", "advanced": True}},
            "mqtt_alert": {"type": "boolean", "default": True, "title": "MQTT warning",
                           "description": "Raise a warning while MQTT is configured but not connected (off: the item "
                                          "stays ok and shows the state; the built-in instance has it off)",
                           "x-ttywall": {"advanced": True}},
            "sys_topics": {"type": "boolean", "default": False, "title": "Broker $SYS topics",
                           "description": "Read the MQTT broker's own state (clients, uptime, messages per second, "
                                          "version) from its $SYS topics; read-only. Off by default: the broker's access "
                                          "rules must let this user read $SYS/broker/# (EMQX: $SYS/brokers/#). A broker that cannot be reached is a warning",
                           "x-ttywall": {"order": 10}},
            "sys_stale": {"type": "number", "minimum": 0, "default": 90, "title": "$SYS stale after",
                          "description": "Only with $SYS topics: warn when no $SYS message arrived for this many seconds "
                                         "(0 = never: for a broker without periodic $SYS values, such as NanoMQ or HiveMQ). "
                                         "Raise it for a broker that sends them rarely",
                          "x-ttywall": {"unit": "s", "advanced": True}},
            "host": {"type": "string", "maxLength": 253, "title": "Broker",
                     "description": "Only with $SYS topics: another broker's host name. Empty: the broker ttywall uses "
                                    "(Settings > MQTT), with its port, TLS and login", "x-ttywall": {"advanced": True}},
            "port": {"type": "integer", "minimum": 1, "maximum": 65535, "title": "Port",
                     "description": "Default 1883, or 8883 with TLS", "x-ttywall": {"advanced": True}},
            "tls": {"type": "boolean", "title": "TLS", "description": "Connect with TLS (ca_file and verify apply)",
                    "x-ttywall": {"advanced": True}},
            "username": {"type": "string", "maxLength": 128, "title": "User name",
                         "description": "Only when the broker needs a login to read $SYS", "x-ttywall": {"advanced": True}},
        },
    }

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self._now = now
        self._watch_state: _Watch | None = None
        self._watch_task: asyncio.Task | None = None

    async def run(self, ctx: Context) -> None:
        try:
            await super().run(ctx)
        finally:
            await self.close()

    async def close(self) -> None:
        """Stop the background subscription (the source stopped or restarts)."""
        t, self._watch_task, self._watch_state = self._watch_task, None, None
        if t is not None:
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)

    async def poll(self, ctx: Context) -> Snapshot:
        data = dict(PROVIDER()) if PROVIDER else {}
        if ctx.config.get("sys_topics"):
            data["broker"] = await self._latest_broker(ctx)
        return build_snapshot(data, ctx.config, self._now(), ctx.id)

    async def _latest_broker(self, ctx: Context) -> dict[str, Any]:
        """What the background subscription holds now. Starts it on the first call; only that call waits (briefly)."""
        res: dict[str, Any] = {"reachable": False, "host": "", "error": "", "sys": {}, "refused": False}
        if self._watch_task is None or self._watch_task.done():
            try:
                self._sub(ctx)                    # a missing broker is reported at once, without a task
            except ValueError as e:
                res["error"] = clean_error(str(e))
                return res
            first = self._watch_state is None
            st = self._watch_state = self._watch_state or _Watch()
            self._watch_task = asyncio.create_task(self._watch(ctx, st), name="self-broker")
            if first:
                try:
                    await asyncio.wait_for(st.settled.wait(), SYS_WINDOW)
                except asyncio.TimeoutError:
                    pass
        st = self._watch_state
        assert st is not None
        res["host"], res["refused"] = st.host, st.refused
        age = time.monotonic() - st.last_rx if st.last_rx else None
        limit = float(ctx.config.get("sys_stale", SYS_STALE))
        if st.connected and not st.refused and age is not None and limit > 0 and age > limit:
            res["error"] = f"no $SYS update for {int(age)} s"
        elif st.connected:
            res["reachable"], res["sys"] = True, read_sys(st.msgs, _counter_rates(st.hist))
        else:
            res["error"] = st.error or "connecting"
        return res

    async def _watch(self, ctx: Context, st: "_Watch") -> None:
        """The long-lived read-only subscription: connect, subscribe, keep the latest payloads; reconnect with back-off."""
        delay = 1.0
        while True:
            sub = None
            try:
                sub = self._sub(ctx)
                st.host = f"{sub.host}:{sub.port}"
                await sub.connect()
                _on_reconnect(st, time.monotonic())
                refused = await sub.subscribe(SYS_FILTERS)
                st.refused = len(refused) == len(SYS_FILTERS)
                st.connected, st.error, delay = True, "", 1.0
                st.last_rx = time.monotonic()     # the stale clock starts at the connect: a broker that never sends warns
                if st.refused:
                    st.settled.set()
                while True:
                    m = await sub.next(1.0)
                    if m is not None and m[1]:
                        st.msgs[m[0]] = m[1]
                        if node := _node_of(m[0]):
                            st.node_rx[node] = time.monotonic()
                        if any(topic_matches(p, m[0]) for p in SYS_COUNTERS) and (n := _num(m[1])) is not None:
                            h = st.hist.setdefault(m[0], [])
                            if h and n < h[-1][1]:
                                h.clear()                 # a counter that went back: the broker restarted
                            h.append((time.monotonic(), n))
                            del h[:-40]
                            while len(h) > 2 and h[-1][0] - h[1][0] >= 60:
                                del h[0]                   # about a minute of samples
                        st.last_rx = time.monotonic()
                        _drop_gone_nodes(st, st.last_rx)
                        if not st.settled.is_set() and _complete(st.msgs):
                            st.settled.set()      # the first poll waits for a full set (or SYS_WINDOW), not just the SUBACK
            except asyncio.CancelledError:
                raise
            except (MqttAuthError, AuthError) as e:
                st.error = f"login refused: {e}"
            except (MqttError, OSError, asyncio.TimeoutError, ssl.SSLError, ValueError) as e:
                st.error = f"{type(e).__name__}: {e}"
            except Exception as e:  # noqa: BLE001 anything else: keep the task alive, retry with back-off
                st.error = type(e).__name__
            finally:
                st.connected = False
                if sub is not None:
                    await asyncio.shield(sub.close())
            st.error = clean_error(st.error)
            st.settled.set()
            await asyncio.sleep(delay)
            delay = min(delay * 2, SYS_BACKOFF_MAX)

    async def test(self, ctx: Context) -> str:
        if not ctx.config.get("sys_topics"):
            return "nothing to reach: the source reads ttywall's own state (turn on $SYS topics to read the broker)"
        b = await self._read_broker(ctx)
        if not b["reachable"]:
            raise MqttError(b["error"])
        return f"connected to {b['host']}; {len(b['sys'])} $SYS value(s) read" if b["sys"] else \
            f"connected to {b['host']}; the broker sent no $SYS values (access rules?)"

    def _sub(self, ctx: Context) -> Subscriber:
        host = str(ctx.config.get("host") or "")
        if not host:
            raise ValueError("no broker: set a host here or configure MQTT in the settings")
        tls = bool(ctx.config.get("tls"))
        port = int(ctx.config.get("port") or (8883 if tls else 1883))
        sslctx = None
        if tls:
            sslctx = ssl.create_default_context(cafile=ctx.config.get("ca_file") or None)
            if ctx.config.get("verify") is False:
                sslctx.check_hostname = False
                sslctx.verify_mode = ssl.CERT_NONE
        user = ctx.value("username") or None
        pw = (ctx.secret("password") or None) if user else None
        return Subscriber(host, port, client_id=f"ttywall-self-{_secrets.token_hex(4)}", username=user, password=pw,
                          tls=sslctx, timeout=min(float(ctx.config.get("timeout") or SYS_TIMEOUT), SYS_TIMEOUT), qos=0)

    async def _read_broker(self, ctx: Context) -> dict[str, Any]:
        """One short read of the $SYS values. A failure is data (``reachable`` false), never an exception."""
        res: dict[str, Any] = {"reachable": False, "host": "", "error": "", "sys": {}, "refused": False}
        try:
            sub = self._sub(ctx)
        except ValueError as e:
            res["error"] = str(e)
            return res
        res["host"] = f"{sub.host}:{sub.port}"
        try:
            await sub.connect()
            res["reachable"] = True
            refused = await sub.subscribe(SYS_FILTERS)
            res["refused"] = len(refused) == len(SYS_FILTERS)
            msgs: dict[str, bytes] = {}
            loop = asyncio.get_running_loop()
            end = loop.time() + SYS_WINDOW
            while not res["refused"] and loop.time() < end:
                m = await sub.next(max(0.05, end - loop.time()))
                if m is not None and m[1]:
                    msgs[m[0]] = m[1]
                if _complete(msgs):
                    break
            res["sys"] = read_sys(msgs)
        except (MqttAuthError, AuthError) as e:
            res["reachable"], res["error"] = False, f"login refused: {e}"
        except (MqttError, OSError, asyncio.TimeoutError, ssl.SSLError) as e:
            res["reachable"], res["error"] = False, f"{type(e).__name__}: {e}"
        finally:
            await sub.close()
        res["error"] = clean_error(res["error"])
        return res


def build_snapshot(data: Mapping[str, Any], cfg: Mapping[str, Any], now: float, own_id: str = "") -> Snapshot:
    slow = float(cfg.get("slow_after") or 0)
    rows = [r for r in data.get("sources") or ()]
    items: list[Item] = []
    table: list[dict[str, Any]] = []
    for r in rows:
        sid = str(r.get("id"))
        state = str(r.get("state") or "stale")
        entry = {"id": sid, "type": str(r.get("type") or ""), "state": state, "interval": r.get("interval"),
                 "duration": r.get("duration"), "age": None if r.get("last_ok") is None else max(0.0, now - float(r["last_ok"])),
                 "error": clean_error(r["last_error"]) if r.get("last_error") else ""}
        table.append(entry)
        if sid == own_id:
            continue
        # A stale or failed source already makes an ``unknown`` problem of its own: these items are ok (data), except a
        # slow poll, so that one fault is not announced twice.
        sev, detail = Severity.OK, _STATE_WORD.get(state, state)
        d = entry["duration"]
        if state == "fresh" and slow > 0 and isinstance(d, (int, float)) and d > slow:
            sev, detail = Severity.WARN, f"slow: last poll took {d:.1f}s"
        elif state != "fresh" and entry["error"]:
            detail = f"{detail}: {entry['error']}"
        items.append(Item(sid, sid, sev, detail, labels={"kind": "source"}))
    viewers = int(data.get("viewers") or 0)
    items.append(Item("viewers", "Viewers", Severity.OK, f"{viewers} attached", labels={"kind": "viewers"}))
    mq = data.get("mqtt") or {}
    configured, connected = bool(mq.get("configured")), bool(mq.get("connected"))
    if configured:
        items.append(Item("mqtt", "MQTT", Severity.OK if connected or not cfg.get("mqtt_alert", True) else Severity.WARN,
                          "connected" if connected else "not connected" + (f": {clean_error(mq['last_error'])}" if mq.get("last_error") else ""),
                          labels={"kind": "mqtt"}))
    bk = data.get("broker")
    if bk is not None:
        sysv = bk.get("sys") or {}
        if not bk.get("reachable"):
            items.append(Item("broker", "MQTT broker", Severity.WARN,
                              "not reachable" + (f": {bk['error']}" if bk.get("error") else ""), labels={"kind": "broker"}))
        else:
            bits = []
            if "clients" in sysv:
                bits.append(f"{sysv['clients']} clients")
            if "uptime" in sysv:
                bits.append(f"up {fmt_age(sysv['uptime'])}")
            if "rate" in sysv:
                bits.append(f"{sysv['rate']:g} msg/s")
            if sysv.get("version"):
                bits.append(str(sysv["version"]))
            items.append(Item("broker", "MQTT broker", Severity.OK,
                              ", ".join(bits) or ("reachable, $SYS not readable" if bk.get("refused") else "reachable, no $SYS values"),
                              labels={"kind": "broker"}))
    others = [e for e in table if e["id"] != own_id]
    facts: dict[str, Any] = {
        "kind": "self", "sources": table, "count": len(others),
        "fresh": sum(e["state"] == "fresh" for e in others),
        "stale": sum(e["state"] == "stale" for e in others),
        "failed": sum(e["state"] in ("failed", "auth_failed") for e in others),
        "viewers": viewers, "mqtt": "off" if not configured else "up" if connected else "down",
    }
    if bk is not None:
        facts["broker"] = "up" if bk.get("reachable") else "down"
        for k, fk in (("clients", "broker_clients"), ("uptime", "broker_uptime"), ("rate", "broker_rate"),
                      ("version", "broker_version")):
            if k in (bk.get("sys") or {}):
                facts[fk] = bk["sys"][k]
    if data.get("started") is not None:
        facts["uptime"] = max(0.0, now - float(data["started"]))
    if data.get("version"):
        facts["version"] = str(data["version"])
    return Snapshot(items=items, facts=facts)


COLUMNS = (
    Column("SOURCE", 6, 10, max_width=24),
    Column("STATE", 5, 9),
    Column("LAST OK", 7, 7, "r"),
    Column("TOOK", 5, 3, "r"),
    Column("EVERY", 5, 2, "r"),
    Column("TYPE", 4, 1, max_width=14),
    Column("LAST ERROR", 10, 6, max_width=MAX_ERROR),
)


def _took(d: Any) -> str:
    if not isinstance(d, (int, float)):
        return "-"
    return f"{d * 1000:.0f}ms" if d < 1 else f"{d:.1f}s"


class CollectorsWidget:
    """One row per source: state, time since the last success, duration of the last poll, interval, type, last error
    (redacted). Failed sources come first. Narrow boxes drop type, interval and duration first, so a 40-column box still shows the error."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        shown = view.facts.get("sources") or ()
        if not shown:
            notice(canvas, view, "no sources" if view.items or view.facts else "no data")
            return
        order = {"failed": 0, "auth_failed": 0, "stale": 1, "fresh": 2}
        rows = []
        for e in sorted(shown, key=lambda e: (order.get(e["state"], 1), e["id"])):
            st = e["state"]
            fg = C_GREEN if st == "fresh" else C_YELLOW if st == "stale" else C_RED
            iv = e.get("interval")
            rows.append((Cell(e["id"], C_WHITE if st == "fresh" else fg, st != "fresh"),
                         Cell(_STATE_WORD.get(st, st), fg, st != "fresh"),
                         Cell(fmt_age(e.get("age")), C_GREY), Cell(_took(e.get("duration")), C_GREY),
                         Cell(fmt_age(iv) if isinstance(iv, (int, float)) else "-", C_DIM),
                         Cell(e.get("type") or "-", C_DIM), Cell(e.get("error") or "", C_RED)))
        draw_table(canvas, COLUMNS, rows)


class SummaryWidget:
    """A KPI block: sources fresh/stale/failed, viewers, MQTT, uptime."""

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        pass

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        f = view.facts
        if "count" not in f:
            notice(canvas, view, "no data")
            return
        bad = f["failed"] + f["stale"]
        mq = f.get("mqtt", "off")
        lines = [("sources", f"{f['fresh']}/{f['count']} fresh", C_GREEN if not bad else C_RED if f["failed"] else C_YELLOW),
                 ("failed", str(f["failed"]), C_RED if f["failed"] else C_GREY),
                 ("stale", str(f["stale"]), C_YELLOW if f["stale"] else C_GREY),
                 ("viewers", str(f["viewers"]), C_WHITE),
                 ("mqtt", {"up": "connected", "down": "NOT connected", "off": "off"}.get(mq, mq),
                  C_GREEN if mq == "up" else C_RED if mq == "down" else C_DIM)]
        if f.get("broker") in ("up", "down"):
            lines.append(("broker", "reachable" if f["broker"] == "up" else "NOT reachable",
                          C_GREEN if f["broker"] == "up" else C_RED))
            if f.get("broker_clients") is not None:
                lines.append(("clients", str(f["broker_clients"]), C_WHITE))
            if f.get("broker_rate") is not None:
                lines.append(("msg/s", f"{f['broker_rate']:g}", C_GREY))
            if f.get("broker_uptime") is not None:
                lines.append(("broker up", fmt_age(f["broker_uptime"]), C_GREY))
            if f.get("broker_version"):
                lines.append(("broker v", str(f["broker_version"]), C_DIM))
        if f.get("uptime") is not None:
            lines.append(("uptime", fmt_age(f["uptime"]), C_GREY))
        if f.get("version"):
            lines.append(("version", str(f["version"]), C_DIM))
        w = max(len(k) for k, _, _ in lines) + 1
        for y, (k, v, fg) in enumerate(lines[:canvas.h]):
            canvas.text(0, y, k.ljust(w), C_GREY)
            canvas.text_ellipsis(w + 1, y, v, max(0, canvas.w - w - 1), fg)


SelfPlugin.widgets = {"collectors": CollectorsWidget, "summary": SummaryWidget, "problems": ProblemsWidget}

CollectorsWidget.size_hints = SizeHints((40, 6), (100, 14), None, "both")
SummaryWidget.size_hints = SizeHints((24, 5), (40, 8), None, "both")
