# Ceph plugin (`ceph`)

Shows the health of a Ceph cluster: overall state and every active health check, OSDs down or out, placement groups
that are not clean, and raw and per-pool capacity. It reads the **manager's Prometheus module** page (`/metrics`,
port 9283 by default) with one `GET` every minute; read-only.

## Why this page

Ceph offers three read interfaces: the dashboard API and the `restful` module (both need a login, i.e. a `POST` for a
token), the `ceph` command (a shell command, which a plugin may not run) and the Prometheus module. The last is a
plain `GET`, needs no account on a LAN install, and has been stable for years. Enable it on the cluster with
`ceph mgr module enable prometheus`. Only the active manager serves it; after a manager failover point `url` at the
new active one (or at a name that follows it).

## The account to create

None on a plain LAN. If a reverse proxy in front of the page requires a bearer token, enter it as the `token`
secret; leave it empty otherwise. Use `ca_file` or `fingerprint` for an internal certificate authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Metrics URL.** The manager's Prometheus module page, e.g. http://node1.example.net:9283/metrics |
| `capacity_warn` | number | `75` | **Capacity warning (%).** Raw cluster usage at or above this is a warning; 0 switches it off. Ceph's own nearfull/full checks show up as health checks as well |
| `capacity_crit` | number | `90` | **Capacity critical (%).** As above, critical; 0 switches it off |
| `ignore_checks` | list of text |  | **Ignored health checks.** One per line: a health check code (e.g. OSD_SCRUB_ERRORS) that is never a problem here *Advanced.* |
| `severity` | group |  | **Severity mapping.** osd_down: an OSD that is down; osd_out: up but out; pg: PGs that are degraded, undersized or inconsistent (inactive, incomplete, down and stale PGs are always critical) *Advanced.* |
| `severity.osd_down` | `ok` / `info` / `warn` / `crit` | `"warn"` | **osd_down.** |
| `severity.osd_out` | `ok` / `info` / `warn` / `crit` | `"info"` | **osd_out.** |
| `severity.pg` | `ok` / `info` / `warn` / `crit` | `"warn"` | **pg.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token, only when a proxy in front of the metrics page requires one (empty otherwise) | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Overall `HEALTH_ERR` | crit (item `health`) |
| Overall `HEALTH_WARN` | warn |
| Each active health check (item `check/<CODE>`) | warn, or crit when Ceph rates it `HEALTH_ERR` |
| OSD down (`osd/osd.N`) | warn (`osd_down`) |
| OSD up but out | info (`osd_out`) |
| PGs degraded, undersized, inconsistent, peering, toofull (`pg/<state>`) | warn (`pg`) |
| PGs inactive, incomplete, down, stale, unknown | crit |
| Raw usage at or above `capacity_warn` (75) / `capacity_crit` (90) | warn / crit (0 = off) |
| Check code in `ignore_checks` | not a problem (the overall state follows the remaining checks) |
| Page not reachable, or not Prometheus text | the source is `failed`: an unknown problem, the last data stays with its age |
| Wrong bearer token | `auth failed`, not retried quickly |

The overall `health` item always exists, so a healthy cluster shows "no problems" rather than "no data". Releases that
do not export `ceph_health_detail` show the overall state without the check names. Backfilling, recovering and
scrubbing PGs are shown on the `osds` widget but are not problems.

## Widgets

| Widget | Shows |
|---|---|
| `health` | `HEALTH_OK`/`WARN`/`ERR` and one row per check. Option `max` |
| `osds` | OSDs up and in, PGs clean, the PG states that are not, the OSDs down and out. Renders from 30x4 |
| `capacity` | Raw usage as a meter, then pools by fullness. Option `max` |
| `problems` | The problems of this source |

Facts for value widgets: `status`, `osd_total`, `osd_up`, `osd_in`, `osd_down`, `osd_out`, `used_pct`,
`used_bytes`, `capacity_bytes`, `problem_count`.

## Request rate

One `GET` per poll (default every 60 seconds). Large clusters answer with a few MB; the plugin reads at most 16 MB.
