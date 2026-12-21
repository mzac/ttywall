# Unraid plugin (`unraid`)

Shows an Unraid server: the array state, each disk (data, parity, cache) with its status, temperature and errors,
the parity check, and how full the cache devices are. It polls the GraphQL API of Unraid (the Unraid API, built in
from Unraid 7.2, available as a plugin on older 7.x releases) every 60 seconds. GraphQL is sent with `POST`, so the
plugin is read-only by construction: it sends one fixed document, a plain `query` (it refuses anything that is not
that exact text, and the tests fail if a `mutation` or `subscription` ever leaves the process). It never starts or
stops the array, starts a parity check or spins a disk up or down.

The field names follow the published schema of the Unraid API; check them against your version (open the API
explorer on the server) if a field is missing: the plugin then reports a GraphQL error instead of guessing.

## The account to create

In Settings, Management Access, API Keys create a key with a **read-only role** (the `VIEWER` role is enough: it
can query the array and its disks and change nothing). Enter it as the `api_key` secret. It is sent in the
`x-api-key` header; use HTTPS (set `ca_file` or `fingerprint` for a self-signed certificate). `url` is the address of
the server; `/graphql` is added unless you give it.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Unraid URL.** e.g. https://tower.example.com (the /graphql path is added) |
| `warn_cache` | number | `90` | **Cache warning at (%).** Per cache pool device |
| `warn_temp` | number | `55` | **Disk temperature warning (C).** 0: no temperature check |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.array_stopped` | `ok` / `info` / `warn` / `crit` | `"crit"` | **array stopped.** |
| `severity.array_degraded` | `ok` / `info` / `warn` / `crit` | `"crit"` | **array in another state than started (a disk missing or disabled).** |
| `severity.array_rebuilding` | `ok` / `info` / `warn` / `crit` | `"warn"` | **array rebuilding a disk.** |
| `severity.disk_disabled` | `ok` / `info` / `warn` / `crit` | `"crit"` | **a disk is disabled or invalid.** |
| `severity.disk_missing` | `ok` / `info` / `warn` / `crit` | `"crit"` | **a disk is missing.** |
| `severity.disk_errors` | `ok` / `info` / `warn` / `crit` | `"warn"` | **a disk reports errors.** |
| `severity.disk_hot` | `ok` / `info` / `warn` / `crit` | `"warn"` | **a disk is above the temperature warning.** |
| `severity.parity_errors` | `ok` / `info` / `warn` / `crit` | `"warn"` | **the parity check found errors.** |
| `severity.parity_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` | **the parity check failed.** |
| `severity.cache_full` | `ok` / `info` / `warn` / `crit` | `"warn"` | **a cache device is above the warning level.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Unraid API key with a read-only role (Settings, Management Access, API Keys) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Array stopped | crit (`array_stopped`) |
| Array rebuilding a disk (`RECON_DISK`, `NEW_ARRAY`) | warn (`array_rebuilding`) |
| Any other state than started (a disk missing, disabled, too many missing ...) | crit (`array_degraded`) |
| A disk disabled, invalid or wrong | crit (`disk_disabled`) |
| A disk missing (`DISK_NP_MISSING`) | crit (`disk_missing`) |
| A disk reports errors (`numErrors` above 0) | warn (`disk_errors`) |
| A disk at or above `warn_temp` (55 C, 0 turns it off) | warn (`disk_hot`) |
| A cache device at or above `warn_cache` (90 %) | warn (`cache_full`) |
| The last parity check found errors | warn (`parity_errors`) |
| The last parity check failed | warn (`parity_failed`) |
| Unraid not reachable | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Wrong API key or a role that may not read the array | `auth failed`, not retried quickly |

Empty slots (`DISK_NP`) are ignored. A parity check in progress is not a problem (it shows its progress). A problem
ends when Unraid no longer reports the condition. Usage of data disks is shown but never a problem: Unraid fills
disks on purpose.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: array state and usage, disks (with problems), parity check (progress, errors), fullest cache. Renders from 40x8 |
| `disks` | Table of the disks: name, type, status, temperature, errors, usage. Box option `only_problems` |
| `problems` | The problems of this source |

## Request rate

One `POST` to `/graphql` per poll (default every 60 seconds).
