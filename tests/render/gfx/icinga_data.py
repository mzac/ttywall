"""Synthetic data of the Icinga page (#832): a normal day, all clear and a big outage, as the ``icinga`` source
publishes them. Every name, address and number is invented."""
from __future__ import annotations

from datetime import datetime, timezone

from ttywall.core.state import Item, Severity, SourceState, SourceStatus, SourceView

NOW = datetime(2026, 12, 22, 14, 27, 30, tzinfo=timezone.utc).timestamp()
SEV = {"DOWN": Severity.CRIT, "CRITICAL": Severity.CRIT, "WARNING": Severity.WARN, "UNKNOWN": Severity.WARN}


def item(host: str, service: str | None, word: str, mins: float, output: str, **labels: str) -> Item:
    lb = {"host": host, "kind": "service" if service else "host", "state": word, **labels}
    if service:
        lb["service"] = service
    key = f"service/{host}!{service}" if service else f"host/{host}"
    return Item(key, f"{host} / {service}" if service else host, SEV[word], output[:90], since=NOW - mins * 60,
                upstream_ack="handled" in lb, labels=lb)


def normal_items() -> list[Item]:
    ack = lambda d, note="", **kw: {"handled": "ack", "handled_since": str(int(NOW - d * 86400)),  # noqa: E731
                                    **({"comment": note} if note else {}), **kw}
    down = {"handled": "downtime", "until": str(int(NOW + 3 * 3600 + 33 * 60)), "comment": "upgrade"}
    return [
        item("db-02", None, "DOWN", 12, "PING CRITICAL - Packet loss = 100%"),
        *(item("db-02", s, "CRITICAL", 11, "connect timed out") for s in ("postgres", "disk", "load", "backup")),
        item("web-01.example.net", "http", "CRITICAL", 26, "HTTP CRITICAL: HTTP/1.1 503 Service Unavailable - 0.012 s"),
        item("nas-01", "disk /srv", "CRITICAL", 300, "DISK CRITICAL - free space: /srv 4 GiB (2% inode=71%)"),
        item("ups-rack", "load", "WARNING", 100, "UPS WARNING - load 82 %, runtime 38 min"),
        item("node3", "memory", "WARNING", 1140, "MEMORY WARNING - 91.4 % used (29.2 of 32 GiB)"),
        *(item(h, "certificate", "WARNING", 4320 + n, "expires in 12 days")
          for n, h in enumerate(("node1", "node2", "node4", "web-02", "git-01"))),
        item("backup-01", "last backup", "UNKNOWN", 4400, "check timed out after 60 seconds"),
        item("printer-2f", "toner", "WARNING", 59040, "black 8 %"),
        *(item("mail-01", s, "CRITICAL", 200, "connection refused", **down) for s in ("smtp", "imap", "queue")),
        item("node5", "raid", "CRITICAL", 8700, "RAID degraded", **ack(6, "disk ordered")),
        item("sw-core-02", "port 14 errors", "WARNING", 2900, "CRC errors", **ack(2)),
        item("cam-gate", "ping", "WARNING", 17500, "packet loss", **ack(12, until=str(int(NOW + 2 * 86400 + 600)))),
    ]


def outage_items() -> list[Item]:
    keep = [i for i in normal_items() if i.labels["host"] not in ("db-02", "web-01.example.net", "ups-rack")]
    root = "host/core-sw-01"
    out = [item("core-sw-01", None, "DOWN", 47, "PING CRITICAL - Packet loss = 100%")]
    for n in range(38):
        out.append(item(f"edge-{n:02d}", None, "DOWN", 46, "PING CRITICAL", parent=root))
    for n in range(412):
        out.append(item(f"edge-{n % 38:02d}", f"port {n}", "CRITICAL", 45, "no response", parent=root))
    out.append(item("ups-rack", "input", "CRITICAL", 47, "UPS CRITICAL - on battery, runtime 21 min"))
    out += [item(f"node{n}", "ntp", "CRITICAL", 44 + n / 60, "no response from time server") for n in range(1, 12)]
    out.append(item("web-01.example.net", "http", "CRITICAL", 46,
                    "HTTP CRITICAL: connect to address 192.0.2.80 and port 443: timed out"))
    return out + keep


def series(kind: str, hours: int = 24) -> tuple[tuple[int, ...], ...]:
    """History rows as the source keeps them: (bucket, crit, warn, handled, began, recovered)."""
    last = int(NOW // 300)
    rows = []
    for ago in range(hours * 12 - 1, -1, -1):
        m = ago * 5
        crit = (m <= 300) + (m <= 25) + 5 * (m <= 10) + 3 * (500 < m <= 540)
        warn = 8 + (m <= 100) + 2 * (335 < m <= 360)
        handled = 3 + 3 * (m <= 120)
        began = {10: 3, 25: 3, 100: 2, 300: 3, 360: 2, 540: 3}.get(m, 0)
        rec = 1 if m in (335, 500) else 0
        if kind == "outage":
            crit, warn, handled = (m <= 300) + 440 * (m <= 45) + 24 * (m <= 40), 8, 3 + 3 * (m <= 140)
            began, rec = {45: 3, 40: 3, 300: 3}.get(m, 0), 0
        elif kind == "clear":
            crit = (190 < m <= 200) + 2 * (560 < m <= 610)
            warn, handled = (400 < m <= 450) + 3 * (640 < m <= 700), 3
            began = {200: 3, 450: 2, 610: 3}.get(m, 0)
            rec = 1 if m in (190, 400, 560, 640) else 0
        rows.append(((last - ago) * 300, int(crit), int(warn), int(handled), began, rec))
    return tuple(rows)


def facts(kind: str) -> dict:
    base = {"hosts_up": 95, "hosts_down": 1, "services_ok": 1219, "services_warning": 10, "services_critical": 10,
            "services_unknown": 1, "soft": 2, "stream": "connected", "read_every": 300, "last_event": int(NOW - 4),
            "latency_avg": 0.3, "latency_max": 1.8, "late_checks": 0, "notifications": True, "checks_off": False,
            "flapping": 1, "flapping_name": "sw-edge-03 / uplink", "endpoints": 3, "endpoints_connected": 3,
            "endpoints_missing": "", "history": series(kind)}
    if kind == "outage":
        base.update(hosts_up=57, hosts_down=39, services_ok=800, services_warning=9, services_critical=430, soft=14,
                    latency_avg=4.6, latency_max=31.0, late_checks=37, flapping=3, flapping_name="",
                    endpoints_connected=2, endpoints_missing="sat-b", last_event=int(NOW - 1))
    elif kind == "clear":
        base.update(hosts_up=96, hosts_down=0, services_ok=1237, services_warning=1, services_critical=2,
                    services_unknown=0, soft=0, flapping=0, flapping_name="", last_event=int(NOW - 130),
                    last_recovered=("web-01.example.net / http", "CRITICAL", NOW - 192 * 60, 540.0))
    return base


def items(kind: str) -> list[Item]:
    if kind == "outage":
        return outage_items()
    if kind == "clear":
        return [i for i in normal_items() if i.labels["host"] in ("node5", "cam-gate")] + [
            item("mail-02", "queue", "CRITICAL", 90, "queue 4000", handled="downtime",
                 until=str(int(NOW - NOW % 86400 + 36 * 3600)), comment="migration")]
    return normal_items()


def view(kind: str = "normal", state: SourceState = SourceState.FRESH, now: float = NOW, **over) -> SourceView:
    return SourceView("icinga", tuple(items(kind)), {**facts(kind), **over},
                      SourceStatus(state=state, last_ok=now), now, "UTC")
