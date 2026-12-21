# Technitium DNS plugin (`technitium`)

Shows whether Technitium DNS Server is blocking, with query counts, the blocked share, clients and the health of its
zones. It polls the HTTP API every 60 seconds; read-only, only `GET /api/dashboard/stats/get`,
`GET /api/settings/get` and `GET /api/zones/list`. It never changes a setting, a zone or the blocking state.

## The account to create

In the Technitium web console create a **dedicated user** in a group that has only **View** permission on
*Dashboard*, *Settings* and *Zones* (no Modify, no Delete), then create a **non-expiring API token** for it (the user
menu, "Create API Token") and enter it as the `token` secret. Technitium takes the token as a query parameter, so
keep ttywall's connection to it on a trusted network or HTTPS (console port 53443); ttywall never writes the token
into logs or error texts. Use `ca_file` or `fingerprint` for an internal certificate authority; avoid
`verify: false`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Technitium URL.** Base URL of the web console, e.g. https://dns.example.com:53443 (the plugin adds /api) |
| `stats_range` | `LastHour` / `LastDay` / `LastWeek` / `LastMonth` | `"LastHour"` | **Statistics period.** The period the query counts and the blocked share cover |
| `protection_crit_after` | integer | `3600` | **Disabled is critical after.** Seconds blocking may stay disabled before it is critical instead of a warning (s) |
| `check_zones` | boolean | `true` | **Check zones.** Raise a problem for an expired zone or a failed zone transfer or notify |
| `top_blocked` | boolean | `false` | **Show top blocked domain.** Off by default: domain names reveal what people browse *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.protection_off` | `ok` / `info` / `warn` / `crit` | `"warn"` | **protection off.** |
| `severity.protection_long` | `ok` / `info` / `warn` / `crit` | `"crit"` | **protection long.** |
| `severity.dns_down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **dns down.** |
| `severity.zone_expired` | `ok` / `info` / `warn` / `crit` | `"crit"` | **zone expired.** |
| `severity.zone_sync_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` | **zone sync failed.** |
| `severity.zone_notify_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` | **zone notify failed.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | API token of a Technitium user with view-only access (Dashboard, Zones, Settings) | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Blocking disabled; a timed pause (`temporaryDisableBlockingTill`) adds "back on in 10m" | warn (`protection_off`) |
| Blocking disabled for longer than `protection_crit_after` (default 1 hour; measured from when ttywall first saw it off, kept in the runtime state) | crit (`protection_long`) |
| A secondary zone has expired | crit (`zone_expired`) |
| A zone transfer from the primary failed | warn (`zone_sync_failed`) |
| A notify to a secondary failed | warn (`zone_notify_failed`) |
| Technitium not reachable | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Token rejected or access denied | `auth failed`, not retried quickly |

Disabled zones are ignored. At most 50 zone problems are listed (worst first). `zone_*` items exist only while the
condition lasts. `severity.dns_down` is kept for the shared widgets: when the API answers, the server runs, so a down
server shows as a failed source instead.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: blocking on/OFF, queries, blocked %, clients (and the top blocked domain when `top_blocked` is on). Renders from 40x8 |
| `redundancy` | Every DNS blocker source (`adguard`, `pihole` and `technitium` mixed) in one table, see [AdGuard Home](adguard.md#redundancy-a-pair-of-resolvers) |
| `problems` | The problems of this source, zones included |

The query counts cover the `stats_range` period (last hour by default). `top_blocked` is off by default because
domain names reveal what people browse. Facts for value boxes: `queries`, `blocked`, `blocked_pct`, `clients`,
`zones`, `zones_problem`, `protection`, `version`.

## Request rate

Three `GET` requests per poll (two with `check_zones: false`), default every 60 seconds.
