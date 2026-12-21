# Sonarr / Radarr / Prowlarr plugin (`servarr`)

Shows the health checks of the Sonarr family: Sonarr, Radarr, Lidarr, Readarr and Prowlarr (indexer failures, no
download client, missing root folder, update available, ...). Read-only: it only reads `/system/status` and
`/health` and never triggers a search, a command or a settings change.

## The account to create

The applications have no read-only role. Copy the API key from Settings > General and enter it as the `api_key`
secret; the plugin only sends `GET` requests with it (`X-Api-Key` header). With authentication set to "Required" the
key is still honoured. Sonarr and Radarr use the `/api/v3` path, Lidarr, Readarr and Prowlarr `/api/v1`: choose the
application in `app`. If the application runs under a URL base, put it into `url`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Application URL.** Base URL including any URL base, e.g. https://sonarr.example.com |
| `app` | `lidarr` / `prowlarr` / `radarr` / `readarr` / `sonarr` | `"sonarr"` | **Application.** Which application this is (selects the API version path) |
| `severity` | group |  | **Severity mapping.** What each health check type means here *Advanced.* |
| `severity.notice` | `info` / `warn` / `crit` | `"info"` | **Type 'notice'.** |
| `severity.warning` | `info` / `warn` / `crit` | `"warn"` | **Type 'warning'.** |
| `severity.error` | `info` / `warn` / `crit` | `"crit"` | **Type 'error'.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | API key of the application (Settings > General) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Health check type | Severity (key in `severity`) |
|---|---|
| `notice` (an update is available) | info (`notice`) |
| `warning` (an indexer is unavailable, a client is slow) | warn (`warning`) |
| `error` (no download client, missing root folder) | crit (`error`) |
| any other type (one a newer release adds) | warn |
| Wrong API key (HTTP 401/403) | `auth failed`, not retried quickly |
| Application not reachable or answering something else | the source is `failed`: an unknown problem, last data stays with its age |

There is one item per health message, keyed `health/<source>` (a second message of the same check gets `/2`, `/3`,
in the order the application lists them). A healthy application publishes no items; the facts are `version`,
`checks`, `issues` and `strip` (`ok` or `N issues`).

## Widgets

| Widget | Shows |
|---|---|
| `health` | One row per health check, worst first: severity word, check name, message. With no failing check it says `all checks pass` and the version. Option `max` (rows). Renders from 40x8 |

## Request rate

Two `GET` requests per poll, every 60 seconds by default (the applications refresh their health checks every few
minutes, so a shorter `interval` gains nothing).
