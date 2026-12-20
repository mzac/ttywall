# Scrutiny plugin (`scrutiny`)

Shows the SMART health of the disks a [Scrutiny](https://github.com/AnalogJ/scrutiny) web app watches, across all
hosts that report to it. It polls `GET /api/summary` every 15 minutes (disks change slowly); read-only.

## The account to create

None on a LAN install: Scrutiny's API needs no login by default, and ttywall only reads. If a reverse proxy in front
of Scrutiny requires a bearer token, enter it as the `token` secret (sent as `Authorization: Bearer ...`); leave it
empty otherwise. Use `ca_file` or `fingerprint` for an internal certificate authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Scrutiny URL.** Base URL of the Scrutiny web app, e.g. http://node1.example.net:8080 (the plugin adds /api/summary) |
| `temp_warn` | number | `55` | **Temperature warning (C).** A disk at or above this temperature is a warning; 0 switches it off |
| `ignore` | list of text |  | **Ignored disks.** One per line: a WWN, device name (sda) or label that is never a problem *Advanced.* |
| `severity` | group |  | **Severity mapping.** failed: SMART itself reports failure; warning: Scrutiny's own thresholds are crossed; temperature: over the limit above *Advanced.* |
| `severity.failed` | `ok` / `info` / `warn` / `crit` | `"crit"` | **failed.** |
| `severity.warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **warning.** |
| `severity.temperature` | `ok` / `info` / `warn` / `crit` | `"warn"` | **temperature.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token, only when a proxy in front of Scrutiny requires one (empty on a plain LAN install) | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Scrutiny's device status says SMART failed | crit (`failed`) |
| Scrutiny's device status says its own thresholds are crossed (SMART warning) | warn (`warning`) |
| Disk temperature at or above `temp_warn` (default 55 C, 0 = off) | warn (`temperature`) |
| Disk listed in `ignore` (WWN, device name with or without `/dev/`, or label; case does not matter) | not a problem |
| Disk archived in Scrutiny | left out, as on Scrutiny's own dashboard |
| Disk muted in Scrutiny | its problem counts as acknowledged upstream (shown, but does not flash) |
| Scrutiny not reachable | the source is `failed`: an unknown problem, and the last data stays on screen with its age |
| Wrong bearer token | `auth failed`, not retried quickly |

Every disk gets one item (`disk/<wwn>`), so a healthy box shows "no problems" rather than "no data". When both a
failure and a warning apply, the worst is shown.

## Widgets

| Widget | Shows |
|---|---|
| `disks` | One row per disk, worst first: state, host and device, model, temperature, power-on time (days, years from one year), size; the temperature is yellow at or over `temp_warn`. Option `max`. Renders from 40x8 |
| `problems` | The problems of this source |

Facts for value widgets: `disk_count`, `failed`, `warning`, `problem_count`, `temp_max`.

## Request rate

One `GET` per poll (default every 15 minutes).
