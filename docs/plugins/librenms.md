# LibreNMS plugin (`librenms`)

Shows LibreNMS alerts, device state and port counts on a ttywall screen. It polls the LibreNMS REST API; read-only,
only `GET` requests.

## The account to create

In LibreNMS create a **dedicated local user** with the **global read** role (Global Read, not Admin), and create an
API token for it (user menu, API Settings). Enter the token as the `token` secret; the plugin sends it in
`X-Auth-Token`. Nothing else is needed: the plugin never writes (it cannot acknowledge an alert in LibreNMS; it only
shows that someone did).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **LibreNMS URL.** Base URL, e.g. https://librenms.example.com (the plugin adds /api/v0) |
| `poller_stale_after` | integer | `900` | **Poller stale after.** Seconds since a device was last polled before it is a problem (s) |
| `timezone` | string | `"UTC"` | **LibreNMS time zone.** IANA name of the LibreNMS server's time zone (Europe/Berlin): its API returns times without a zone, and poller staleness depends on reading them right |
| `port_watch` | list of text |  | **Watched ports.** One per line, 'host/ifName' with * globs (core*/Ethernet1). A watched port that is admin up and oper down is a problem; other ports are only counted |
| `ports` | boolean | `true` | **Read ports.** Ask for /ports (one extra request; off for very large installations) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.alert_critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **alert critical.** |
| `severity.alert_warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **alert warning.** |
| `severity.device_down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **device down.** |
| `severity.poller_stale` | `ok` / `info` / `warn` / `crit` | `"warn"` | **poller stale.** |
| `severity.port_down` | `ok` / `info` / `warn` / `crit` | `"warn"` | **port down.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | API token (X-Auth-Token) of a dedicated user with the global read role | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

Use `ca_file` or `fingerprint` for an internal certificate authority; avoid `verify: false`.

## What counts as a problem

| Object | Condition | Severity (key in `severity`) |
|---|---|---|
| Alert | Active alert (`/alerts?state=1`) whose rule severity is `critical` | crit (`alert_critical`) |
| Alert | Active alert with any other severity (warning, ...) | warn (`alert_warning`) |
| Alert | Acknowledged in LibreNMS (`state=2`) | same severity, shown as acknowledged, never flashes |
| Device | `status` is down (not disabled, not ignored) | crit (`device_down`) |
| Device | Last polled more than `poller_stale_after` ago (default 15 minutes) | warn (`poller_stale`) |
| Port | Listed in `port_watch`, admin up and oper down | warn (`port_down`) |

A device item follows its alerts: when a device is down and LibreNMS holds acknowledged alerts for it and no
unacknowledged ones, the device item is shown as acknowledged too. Devices that are disabled or ignored in LibreNMS
are not shown. Healthy devices have an `ok` item (`device/<name>`); alerts exist only while active or acknowledged.
Ports are counted for every device (`ports`, `ports_down`) but only the ones matching `port_watch` are problems: most
switch ports are legitimately down. Item keys: `device/<sysName>`, `poller/<sysName>`, `alert/<id>` (the alert's `id` in LibreNMS),
`port/<sysName>/<ifName>`.

`last_polled` and alert timestamps come without a zone, in the LibreNMS server's local time: set `timezone` to that
zone (IANA name; default UTC). A wrong zone shifts every age by the difference, and a LibreNMS server west of UTC
read as UTC would show every device as a stale poller. An unknown zone name fails the source with a clear message.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `summary` | Devices up, alerts (active, acknowledged), stale pollers, ports (`ports 736  (26 down)`: all ports, and how many are admin up and oper down). | none |
| `alerts` | Alerts, unacknowledged first, with age. | `max` |
| `problems` | This source's problem list. | `max` |

## Request rate

Four `GET` requests per poll (`/alerts?state=1`, `/alerts?state=2`, `/devices`, `/ports?columns=...`), sequentially,
every 60 seconds by default. LibreNMS polls its devices every 5 minutes itself, so a faster interval buys nothing.
`ports: false` removes the `/ports` request. `Test` asks `/api/v0/system`. Not a stream: if LibreNMS cannot be read the
source fails and the screen shows the age of the old data; a rejected token is `auth failed`.

To have alerts pushed instead of polled, use the LibreNMS alert transport with a ttywall webhook (docs/webhooks.md, "LibreNMS pushing alerts").
