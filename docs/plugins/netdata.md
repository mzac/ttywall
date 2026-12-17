# Netdata plugin (`netdata`)

Shows the alarms Netdata already raises: one plugin covers every host a Netdata agent or parent watches. It polls
`GET /api/v1/alarms?active` every 30 seconds; read-only. (`GET /api/v1/info` is used by Test.)

## The account to create

None on a LAN agent: Netdata's API needs no login by default, and ttywall only reads. If a reverse proxy or your
Netdata requires a bearer token, enter it as the `token` secret (it is sent as `Authorization: Bearer ...`); leave it
empty otherwise. Do not use a Netdata Cloud token with write scopes. For a **parent** that receives the metrics of
child nodes, point `url` at the parent and list the child hostnames in `hosts`: each one is read with
`/host/<name>/api/v1/alarms`. Use `ca_file` or `fingerprint` for an internal certificate authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Netdata URL.** Base URL of an agent or parent, e.g. http://node1.example.net:19999 (the plugin adds /api/v1) |
| `hosts` | list of text |  | **Child hosts.** One per line. Empty: only the agent you gave the URL of. On a parent, list the child nodes (their hostnames) to watch each one |
| `ignore` | list of text |  | **Ignored alarms.** One per line, alarm names (exact, case-insensitive) that are never a problem *Advanced.* |
| `severity` | group |  | **Severity mapping.** What Netdata's status means here *Advanced.* |
| `severity.critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **critical.** |
| `severity.warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **warning.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token, only when a proxy or Netdata requires one (leave empty on a plain LAN agent) | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Alarm in status `CRITICAL` | crit (`critical`) |
| Alarm in status `WARNING` | warn (`warning`) |
| Alarm muted (silenced) in Netdata | the same severity, but acknowledged (ends when it clears or rises) |
| Alarm listed in `ignore` | not a problem |
| `CLEAR`, `UNDEFINED`, `UNINITIALIZED` or disabled alarms | not a problem |
| Netdata not reachable | the source is `failed`: an unknown problem, and the last data stays on screen with its age |
| Wrong bearer token | `auth failed`, not retried quickly |

Every host gets one OK item (`host/<name>`), so a quiet box shows "no problems" rather than "no data".

## Widgets

| Widget | Shows |
|---|---|
| `summary` | One row per host: critical, warning and muted alarm counts; a last line "all clear" or the totals when several hosts are listed. Renders from 40x8 |
| `alarms` | The active alarms, worst first, muted ones last: severity, host and alarm name, age, value with units and Netdata's description. Option `max` |
| `problems` | The problems of this source |

## Request rate

One `GET` per host per poll (default every 30 seconds): a single request for a lone agent.
