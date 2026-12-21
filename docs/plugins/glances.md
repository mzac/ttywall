# Glances plugin (`glances`)

Shows CPU, memory, swap and load of a host as meters, and the alerts Glances itself raises (it decides when a value is
careful, warning or critical). One source per host. It polls `GET /api/4/quicklook`, `/api/4/alert`,
`/api/4/system` and `/api/4/sensors` (optional) every 30 seconds; read-only.

## The account to create

None: start Glances in web server mode (`glances -w`, port 61208) on the host. If you protect it with `--password`,
Glances has a single user (`glances` by default) and no read-only role: enter that name as `username` and the
password as the `password` secret (sent as HTTP Basic authentication). Leave `username` empty for an open server (with a password set and no `username`, the plugin uses `glances`). Use
`ca_file` or `fingerprint` for an internal certificate authority. For Glances 3.x choose API version 3 (its alerts come as lists; the plugin reads both forms).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Glances URL.** Base URL of the Glances web server, e.g. http://node1.example.net:61208 (the plugin adds /api/4) |
| `username` | string |  | **User name.** Only when Glances was started with --password; empty with a password set means its default user 'glances' |
| `api_version` | `4` / `3` | `"4"` | **API version.** 4 for Glances 4.x (/api/4), 3 for Glances 3.x (/api/3) *Advanced.* |
| `ignore` | list of text |  | **Ignored alert types.** One per line, Glances alert types (CPU_USER, MEM, LOAD...) that are never a problem *Advanced.* |
| `severity` | group |  | **Severity mapping.** What Glances' alert level means here *Advanced.* |
| `severity.critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **critical.** |
| `severity.warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **warning.** |
| `severity.careful` | `ok` / `info` / `warn` / `crit` | `"info"` | **careful.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password for the Glances web server (only when it was started with --password) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Active alert in state `CRITICAL` | crit (`critical`) |
| Active alert in state `WARNING` | warn (`warning`) |
| Active alert in state `CAREFUL` | info (`careful`) |
| Alert type listed in `ignore` (for example `LOAD`) or an alert that has ended | not a problem |
| Glances not reachable | the source is `failed`: an unknown problem, and the last data stays on screen with its age |
| Wrong user or password | `auth failed`, not retried quickly |

When Glances reports several active alerts of one type (`CPU_USER`), the worst one is shown. The host itself is one OK
item, so a quiet box shows "no problems".

## Widgets

| Widget | Shows |
|---|---|
| `summary` | Meters for CPU, memory, swap and load (amber from 70 %, red from 90 %) and the number of active alerts. Renders from 40x8 |
| `alerts` | The active alerts, worst first: level, host and type, age, state with average and maximum. Option `max` |
| `sensors` | Temperatures and fans of the host (Glances `/api/4/sensors`), hottest first, amber/red from Glances' own warning and critical limits. Option `max`. Shows "no sensors" when Glances has no sensors plugin (the rest keeps working). Sensors are OK items: Glances' alerts stay the only problems |
| `problems` | The problems of this source |

## Request rate

Three `GET` requests per poll (default every 30 seconds).
