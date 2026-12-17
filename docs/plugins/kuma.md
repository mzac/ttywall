# Uptime Kuma plugin (`kuma`)

Shows the monitors of an Uptime Kuma server, read from its Prometheus endpoint `GET /metrics` every 30 seconds.
Read-only: it never changes monitors, pauses or maintenance windows.

## The account to create

In Uptime Kuma, Settings, **API Keys**, create a key for ttywall. A key can only read `/metrics`. Enter it as the
`api_key` secret; the plugin sends it as the Basic-auth password with an empty user name, as Uptime Kuma expects.
Leave the secret unset when metrics authentication is switched off in Uptime Kuma. Use `ca_file` or `fingerprint`
for an internal certificate authority; avoid `verify: false`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Uptime Kuma URL.** Base URL, e.g. https://kuma.example.com (the plugin adds /metrics) |
| `cert_warn_days` | integer | `14` | **Certificate warning.** Warn when a monitored certificate expires within this many days; 0 turns it off (days) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **down.** |
| `severity.pending` | `ok` / `info` / `warn` / `crit` | `"info"` | **pending.** |
| `severity.maintenance` | `ok` / `info` / `warn` / `crit` | `"info"` | **maintenance.** |
| `severity.cert` | `ok` / `info` / `warn` / `crit` | `"warn"` | **cert.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Uptime Kuma API key (Settings, API Keys); it can only read /metrics. Leave unset when metrics authentication is disabled | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Monitor down | crit (`down`) |
| Monitor pending (a retry is running) | info (`pending`) |
| Monitor in maintenance | info (`maintenance`) |
| Certificate of a monitor expires within `cert_warn_days` (default 14; 0 = off) | warn (`cert`) |
| Uptime Kuma not reachable | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Wrong API key | `auth failed`, not retried quickly |

Monitors with the same name are told apart as `name`, `name #2`.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: monitors, up, down, other. Renders from 40x8 |
| `monitors` | Table of the monitors, worst first, with the response time. Box options `max` and `only_problems` |
| `problems` | The problems of this source |

## Request rate

One `GET /metrics` per poll (default every 30 seconds).
