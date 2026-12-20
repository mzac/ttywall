# TrueNAS plugin (`truenas`)

Shows a TrueNAS (SCALE or CORE) system: its alerts, how full each pool is and whether it is healthy, disks with
errors, and replication and snapshot tasks whose last run failed. It polls the REST API `/api/v2.0` every 60 seconds
with `GET` only, from a closed list of paths (`/alert/list`, `/pool`, `/replication`, `/pool/snapshottask`). It never
dismisses or changes an alert, starts a scrub or touches a task.

## The account to create

Create a local user with a **read-only administrator role** (SCALE: role `READONLY_ADMIN`) and an API key for it
(Credentials, Local Users, the user, API Keys). Enter the key as the `api_key` secret. The key is sent as
`Authorization: Bearer`; use HTTPS (set `ca_file` or `fingerprint` for a self-signed certificate). The exact role
names differ by TrueNAS version: check that the key can list alerts and pools and nothing more.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **TrueNAS URL.** e.g. https://nas.example.com |
| `pools` | list of text |  | **Pools.** Only these; empty: every pool |
| `warn_usage` | number | `85` | **Pool warning at (%).** |
| `crit_usage` | number | `95` | **Pool critical at (%).** |
| `include_dismissed` | boolean | `true` | **Show dismissed alerts.** Dismissed alerts stay on the list as acknowledged (and end when TrueNAS drops them); off: they are not shown |
| `tasks` | boolean | `true` | **Replication and snapshot tasks.** A task whose last run failed is a problem |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.alert_info` | `ok` / `info` / `warn` / `crit` | `"info"` | **alert level INFO or NOTICE.** |
| `severity.alert_warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **alert level WARNING.** |
| `severity.alert_error` | `ok` / `info` / `warn` / `crit` | `"crit"` | **alert level ERROR.** |
| `severity.alert_critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **alert level CRITICAL, ALERT or EMERGENCY.** |
| `severity.pool_unhealthy` | `ok` / `info` / `warn` / `crit` | `"crit"` | **pool not ONLINE or not healthy.** |
| `severity.pool_full` | `ok` / `info` / `warn` / `crit` | `"warn"` | **pool above the warning level.** |
| `severity.pool_critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **pool above the critical level.** |
| `severity.scrub_errors` | `ok` / `info` / `warn` / `crit` | `"warn"` | **last scrub found errors.** |
| `severity.disk_errors` | `ok` / `info` / `warn` / `crit` | `"warn"` | **a disk has read, write or checksum errors.** |
| `severity.disk_faulted` | `ok` / `info` / `warn` / `crit` | `"crit"` | **a disk is not ONLINE.** |
| `severity.task_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` | **replication or snapshot task failed.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | TrueNAS API key (Credentials, Local Users or API Keys), of a user with a read-only role | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Alert level INFO / NOTICE | info (`alert_info`) |
| Alert level WARNING | warn (`alert_warning`) |
| Alert level ERROR | crit (`alert_error`) |
| Alert level CRITICAL / ALERT / EMERGENCY | crit (`alert_critical`) |
| Alert with a level this plugin does not know | as WARNING (`alert_warning`) |
| Alert dismissed in TrueNAS | acknowledged (shown dim; hidden with `include_dismissed: false`) |
| Pool not ONLINE or not healthy | crit (`pool_unhealthy`) |
| Pool above `warn_usage` (85 %) | warn (`pool_full`) |
| Pool above `crit_usage` (95 %) | crit (`pool_critical`) |
| Last scrub found errors | warn (`scrub_errors`) |
| A disk with read, write or checksum errors | warn (`disk_errors`) |
| A disk not ONLINE (a spare that is AVAIL or INUSE is fine) | crit (`disk_faulted`) |
| Replication or snapshot task whose last run failed | warn (`task_failed`) |
| TrueNAS not reachable | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Wrong API key | `auth failed`, not retried quickly |

A problem ends when TrueNAS no longer reports the condition. Disabled tasks are ignored; a TrueNAS version without
the replication or snapshot task endpoints just shows no tasks.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: alerts (and the worst level), fullest pool, failed tasks. Renders from 40x8 |
| `pools` | One bar per pool: how full it is; the state instead of the size when it is not ONLINE |
| `alerts` | Table of the alerts, worst first, dismissed ones dim. Box options `max` and `only_active` |
| `problems` | The problems of this source |

## Request rate

Per poll (default every 60 seconds): one GET each of `/alert/list` and `/pool`, plus `/replication` and
`/pool/snapshottask` unless `tasks` is off.
