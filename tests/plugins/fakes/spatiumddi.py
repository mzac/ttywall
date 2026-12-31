"""A fake SpatiumDDI REST API (synthetic data). Only GET is allowed; the token is a bearer header."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


def uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


DNS_GROUP, DHCP_GROUP = uid(1), uid(2)
SEEN = "2027-01-15T07:59:30Z"


def server(n: int, name: str, service: str, **extra: Any) -> dict[str, Any]:
    s = {"id": uid(n), "name": name, "host": f"192.0.2.{n}", "status": "active", "maintenance_mode": False,
         "is_agentless": False, "config_apply_status": "ok"}
    s.update({"is_enabled": True, "last_seen_at": SEEN, "group_id": DNS_GROUP} if service == "dns" else
             {"agent_last_seen": SEEN, "ha_state": "hot-standby", "server_group_id": DHCP_GROUP})
    s.update(extra)
    return s


def subnet(n: int, network: str, name: str, pct: float, used: int, total: int = 254) -> dict[str, Any]:
    return {"id": uid(n), "network": network, "name": name, "kind": "unicast", "utilization_percent": pct,
            "allocated_ips": used, "total_ips": total}


def alert(n: int, severity: str, kind: str, subject: str, message: str) -> dict[str, Any]:
    return {"id": uid(n), "severity": severity, "subject_type": kind, "subject_display": subject, "message": message,
            "fired_at": "2027-01-15T07:00:00Z", "resolved_at": None}


class FakeSpatiumDdi(FakeBase):
    def __init__(self, token: str = "sddi_synthetic-token-0001") -> None:
        super().__init__()
        self.token = token
        self.subnets = [subnet(21, "192.0.2.0/24", "lab-net", 87.0, 221), subnet(22, "198.51.100.0/24", "iot-net", 40.0, 101),
                        subnet(23, "203.0.113.0/24", "guest-net", 12.0, 30)]
        self.events = [alert(31, "warning", "subnet", "192.0.2.0/24 (lab-net)", "Subnet 192.0.2.0/24 is 87% used")]
        self.dns_servers = [server(11, "node1", "dns"), server(12, "node2", "dns")]
        self.dhcp_servers = [server(13, "kea1", "dhcp")]
        self.pools = [{"pool_id": uid(41), "name": "dyn", "scope_id": uid(42), "scope_name": "192.0.2.0/24",
                       "group_id": DHCP_GROUP, "assigned": 90, "total": 100, "occupancy_percent": 90.0}]
        self.health = "ok"
        self.withheld: dict[str, str] = {}
        self.raw: str | None = None
        self.status_override: int | None = None
        self.denied: dict[str, int] = {}  # path prefix -> HTTP status

    def summary(self) -> dict[str, Any]:
        def group(gid: str, name: str, servers: list[dict[str, Any]]) -> dict[str, Any]:
            return {"id": gid, "name": name, "servers_total": len(servers),
                    "servers_online": sum(s["status"] == "active" for s in servers), "servers_config_failing": 0}

        by: dict[str, int] = {}
        for a in self.events:
            by[a["severity"]] = by.get(a["severity"], 0) + 1
        doc: dict[str, Any] = {
            "generated_at": SEEN,
            "platform": {"version": "1.0.0", "health": self.health, "maintenance_mode": False,
                         "update_available": False, "latest_version": None, "release_check_enabled": True},
            "ipam": {"spaces": 1, "subnets": len(self.subnets),
                     "tracked_subnets": [{**self.subnets[1]}]},
            "new_devices": {"new": 3, "new_randomized": 1, "new_last_24h": 2, "acknowledged": 0, "known": 55,
                            "allowlist": 4},
            "dns": {"window_minutes": 5, "blocklists": [], "rpz_blocked_24h": 1204,
                    "groups": [{**group(DNS_GROUP, "internal", self.dns_servers), "queries_total": 300,
                                "queries_per_second": 1.0, "nxdomain_rate": 0.0667, "servfail_rate": 0.0333}]},
            "dhcp": {"groups": [{**group(DHCP_GROUP, "lan", self.dhcp_servers), "active_leases": 87}],
                     "fullest_pools": self.pools},
            "alerts": {"open_total": len(self.events), "open_by_severity": by, "newest": self.events[:10]},
            "withheld": dict(self.withheld),
        }
        for key in self.withheld:
            head, _, field = key.partition(".")
            if not field:
                doc[head] = None
            elif doc.get(head):
                doc[head][{"rpz": "rpz_blocked_24h", "pools": "fullest_pools", "blocklists": "blocklists"}[field]] = None
        return doc

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.json_response({"detail": "invalid token"}, status=401)
        if self.status_override:
            return web.Response(status=self.status_override)
        for prefix, status in self.denied.items():
            if request.path.startswith(prefix):
                return web.json_response({"detail": "no"}, status=status)
        if self.raw is not None:
            return web.Response(text=self.raw, content_type="application/json")
        p = request.path
        if p == "/api/v1/summary":
            return web.json_response(self.summary())
        if p == "/api/v1/alerts/events":
            return web.json_response(self.events)
        if p == f"/api/v1/dns/groups/{DNS_GROUP}/servers":
            return web.json_response(self.dns_servers)
        if p == "/api/v1/dhcp/servers":
            return web.json_response(self.dhcp_servers)
        if p == "/api/v1/ipam/subnets":
            return web.json_response(self.subnets)
        if p in ("/api/v1/metrics/dns/timeseries", "/api/v1/metrics/dhcp/timeseries"):
            field = "queries_total" if "/dns/" in p else "ack"
            points = [{"t": f"2027-01-15T0{h}:00:00Z", "covered_seconds": 300, field: 300 * (h + 1)}
                      for h in range(8)]
            return web.json_response({"window": "24h", "bucket_seconds": 300, "points": points})
        return web.json_response({"detail": "Not Found"}, status=404)
