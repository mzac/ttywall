# ZFS plugin (`zfs`)

Shows the health and fullness of ZFS pools on a plain Linux or FreeBSD host (for TrueNAS and Proxmox use their own
sources). It reads an exporter's `/metrics` page with one `GET` every two minutes; read-only. ttywall never runs
`zpool` or `zfs`.

## Which exporter

| Exporter | Metrics used | Gives |
|---|---|---|
| [zfs_exporter](https://github.com/pdf/zfs_exporter) (default port 9134) | `zfs_pool_health`, `zfs_pool_size_bytes`, `zfs_pool_allocated_bytes`, `zfs_pool_fragmentation_ratio`, `zfs_pool_readonly` | state, used %, size, fragmentation, read-only |
| `node_exporter` with the zfs collector (port 9100) | `node_zfs_zpool_state` | state only (no sizes, so no capacity thresholds) |

If a page carries both, `zfs_exporter`'s state wins. Scrub age and checksum error counts are **not** exported by
either, so they are not checked here; if you need them, use the `exec` source with a small script that prints
`zpool status` results as snapshot JSON.

## The account to create

None on a LAN. If a reverse proxy requires a bearer token, enter it as the `token` secret. Use `ca_file` or
`fingerprint` for an internal certificate authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Metrics URL.** The exporter's metrics page, e.g. http://node1.example.net:9134/metrics (zfs_exporter) or http://node1.example.net:9100/metrics (node_exporter) |
| `capacity_warn` | number | `80` | **Capacity warning (%).** A pool at or above this is a warning; 0 switches it off (needs zfs_exporter: node_exporter has no pool sizes) |
| `capacity_crit` | number | `90` | **Capacity critical (%).** As above, critical; 0 switches it off |
| `ignore` | list of text |  | **Ignored pools.** One per line: a pool name that is never a problem *Advanced.* |
| `severity` | group |  | **Severity mapping.** degraded: pool DEGRADED; faulted: FAULTED, UNAVAIL, SUSPENDED, REMOVED; offline: OFFLINE *Advanced.* |
| `severity.degraded` | `ok` / `info` / `warn` / `crit` | `"crit"` | **degraded.** |
| `severity.faulted` | `ok` / `info` / `warn` / `crit` | `"crit"` | **faulted.** |
| `severity.offline` | `ok` / `info` / `warn` / `crit` | `"crit"` | **offline.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token, only when a proxy in front of the exporter requires one (empty otherwise) | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Pool DEGRADED | crit (`degraded`) |
| Pool FAULTED, UNAVAIL, SUSPENDED, REMOVED | crit (`faulted`) |
| Pool OFFLINE | crit (`offline`) |
| Pool read-only | warn |
| Used at or above `capacity_warn` (80) / `capacity_crit` (90), `zfs_exporter` only | warn / crit (0 = off) |
| Pool in `ignore` | not a problem |
| Page not reachable, or no ZFS metrics on it | the source is `failed`: an unknown problem, the last data stays with its age |
| Wrong bearer token | `auth failed`, not retried quickly |

Every pool gets one item (`pool/<name>`), so a healthy host shows "no problems". The worst condition decides.

## Widgets

| Widget | Shows |
|---|---|
| `pools` | One row per pool, worst first: state, name, used %, size, fragmentation. Option `max`. Renders from 32x4 |
| `problems` | The problems of this source |

Facts for value widgets: `pool_count`, `unhealthy`, `problem_count`, `used_pct_max`.

## Request rate

One `GET` per poll (default every 120 seconds).
