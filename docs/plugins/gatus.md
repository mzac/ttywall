# Gatus plugin (`gatus`)

Shows the health of the endpoints a Gatus server checks, from `GET /api/v1/endpoints/statuses` every 30 seconds.
Read-only. The latest result of each endpoint decides: success is fine, a failed result is down; the detail names the
first failed condition or error. Gatus also covers cron jobs and backups that push their results.

## The account to create

None: the Gatus API is unauthenticated. If you put Gatus behind an authenticating proxy, give the proxy's bearer token
as the optional `token` secret. Use `ca_file` or `fingerprint` for an internal certificate authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Gatus URL.** Base URL, e.g. https://status.example.com |
| `groups` | list of text |  | **Groups.** Only endpoints of these groups (patterns with * allowed); empty: all |
| `severity` | group |  | **Severity mapping.** What an unhealthy endpoint means here *Advanced.* |
| `severity.down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **endpoint down.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token, only when Gatus sits behind an authenticating proxy (optional) | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Latest result failed | crit (`down`) |
| Endpoint without any result yet | ok |
| Gatus not reachable | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Proxy rejects the token | `auth failed`, not retried quickly |

The option `groups` limits the endpoints to those groups (`*` patterns allowed). Endpoints are named `group/name`.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: endpoints, up, down, other. Renders from 40x8 |
| `monitors` | Table of the endpoints, worst first, with the response time or the failed condition. Box options `max` and `only_problems` |
| `problems` | The problems of this source |

## Request rate

One `GET` per poll (default every 30 seconds) with `page=1&pageSize=1`: Gatus pages the results of each endpoint, so this returns every endpoint with only its newest result.
