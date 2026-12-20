"""A fake exporter serving a Prometheus text page (synthetic data only). Only GET is allowed."""

from __future__ import annotations

from aiohttp import web

from tests.plugins.fakes.base import FakeBase


class FakeMetrics(FakeBase):
    def __init__(self, text: str = "", token: str | None = None) -> None:
        super().__init__()
        self.text = text
        self.token = token
        self.status_override: int | None = None

    async def handle(self, request: web.Request) -> web.StreamResponse:
        if self.token is not None and request.headers.get("Authorization") != f"Bearer {self.token}":
            return web.Response(status=401, text="Unauthorized")
        if self.status_override:
            return web.Response(status=self.status_override)
        if request.path == "/metrics":
            return web.Response(text=self.text, content_type="text/plain")
        return web.Response(status=404)


def ceph_page(*, status: int = 0, checks: dict[str, str] | None = None, osds: int = 4, down: tuple[int, ...] = (),
              out: tuple[int, ...] = (), pgs: dict[str, int] | None = None, used: float = 4e12, total: float = 12e12) -> str:
    lines = ["# HELP ceph_health_status Cluster health status", "# TYPE ceph_health_status untyped",
             f"ceph_health_status {status}.0"]
    for name, sev in (checks or {}).items():
        lines.append(f'ceph_health_detail{{name="{name}",severity="{sev}"}} 1.0')
    for i in range(osds):
        lines.append(f'ceph_osd_up{{ceph_daemon="osd.{i}"}} {0.0 if i in down else 1.0}')
        lines.append(f'ceph_osd_in{{ceph_daemon="osd.{i}"}} {0.0 if i in out or i in down else 1.0}')
    p = {"total": 128, "active": 128, "clean": 128, **(pgs or {})}
    for k, v in p.items():
        lines.append(f"ceph_pg_{k} {v}.0")
    lines += [f"ceph_cluster_total_bytes {total}", f"ceph_cluster_total_used_bytes {used}",
              'ceph_pool_metadata{pool_id="1",name="rbd-pool"} 1.0', 'ceph_pool_metadata{pool_id="2",name="cephfs_data"} 1.0',
              'ceph_pool_percent_used{pool_id="1"} 0.31', 'ceph_pool_percent_used{pool_id="2"} 0.8']
    return "\n".join(lines) + "\n"


def zfs_exporter_page(pools: dict[str, tuple[int, float, float]]) -> str:
    """name -> (health code, size, allocated)"""
    lines = []
    for n, (h, size, alloc) in pools.items():
        lines += [f'zfs_pool_health{{pool="{n}"}} {h}', f'zfs_pool_size_bytes{{pool="{n}"}} {size}',
                  f'zfs_pool_allocated_bytes{{pool="{n}"}} {alloc}', f'zfs_pool_fragmentation_ratio{{pool="{n}"}} 0.12',
                  f'zfs_pool_readonly{{pool="{n}"}} 0']
    return "\n".join(lines) + "\n"


def node_exporter_page(pools: dict[str, str]) -> str:
    lines = ["# TYPE node_zfs_zpool_state gauge"]
    for n, state in pools.items():
        for s in ("online", "degraded", "faulted", "offline", "removed", "unavail", "suspended"):
            lines.append(f'node_zfs_zpool_state{{state="{s}",zpool="{n}"}} {1 if s == state else 0}')
    lines.append('node_cpu_seconds_total{cpu="0",mode="idle"} 12345.6')
    return "\n".join(lines) + "\n"
