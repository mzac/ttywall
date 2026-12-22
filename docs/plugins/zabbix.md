# Zabbix plugin (`zabbix`)

Shows active Zabbix problems and the availability of monitored hosts on a ttywall screen. It uses the Zabbix
JSON-RPC API (Zabbix 6.4 or later, 7.x included). Read-only: Zabbix defines every API call as a `POST` to
`api_jsonrpc.php`, so the plugin sends `POST`s, but only methods from a fixed allow-list: `problem.get`,
`trigger.get`, `host.get`, `hostgroup.get`, `apiinfo.version`, `maintenance.get` (only with `maintenance_details`) and, only when a password is used instead of an API
token, `user.login`. Any other method (`event.acknowledge`, `*.update`, `user.logout`, ...) is refused inside the
plugin before a request is made. ttywall never acknowledges or closes a problem in Zabbix; it shows that someone did.

## The account to create

In Zabbix create a **dedicated user** (user role "User", not Admin or Super admin) in a user group with **Read**
permission on the host groups to show, and create an **API token** for it (Users > API tokens). Enter it as the
`token` secret; the plugin sends it as `Authorization: Bearer`. Alternatively give `username` and the `password`
secret: the plugin calls `user.login` and reuses the session until Zabbix drops it (an API token is better: it can
expire and be revoked on its own).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Zabbix URL.** Base URL of the frontend, e.g. https://zabbix.example.com (the plugin adds /api_jsonrpc.php) |
| `username` | string |  | **User name.** Only with the password secret instead of an API token (user.login) *Advanced.* |
| `host_groups` | list of text |  | **Host groups.** One per line, * globs (Servers/*). Only problems and hosts of these groups; empty = all |
| `tags` | list of text |  | **Problem tags.** One per line: 'tag' (exists), 'tag=value' (equals) or 'tag~value' (contains); a problem needs to match any |
| `min_severity` | `not_classified` / `information` / `warning` / `average` / `high` / `disaster` | `"not_classified"` | **Minimum severity.** Zabbix severities below this are not shown |
| `suppressed` | `ack` / `show` / `hide` | `"ack"` | **Maintenance / suppressed.** Problems suppressed by a maintenance: ack = shown as acknowledged (no flashing), show = like any other, hide = left out |
| `hosts` | boolean | `true` | **Read hosts.** Ask host.get for the availability summary (one extra request) *Advanced.* |
| `maintenance_details` | boolean | `false` | **Maintenance details.** Name and end of the maintenances that hosts are in (maintenance.get, only when a host is in one; needs Read hosts) *Advanced.* |
| `limit` | integer | `200` | **Problem limit.** At most this many problems per poll, newest first *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each Zabbix severity (and an unavailable host) means here *Advanced.* |
| `severity.not_classified` | `ok` / `info` / `warn` / `crit` | `"info"` | **not classified.** |
| `severity.information` | `ok` / `info` / `warn` / `crit` | `"info"` | **information.** |
| `severity.warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **warning.** |
| `severity.average` | `ok` / `info` / `warn` / `crit` | `"warn"` | **average.** |
| `severity.high` | `ok` / `info` / `warn` / `crit` | `"crit"` | **high.** |
| `severity.disaster` | `ok` / `info` / `warn` / `crit` | `"crit"` | **disaster.** |
| `severity.host_unavailable` | `ok` / `info` / `warn` / `crit` | `"warn"` | **host unavailable.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | API token of a dedicated user with read access (Zabbix 6.4 and later) | `token_file: /path` or `token_env: VARIABLE` |
| `password` | Password of the user, only when no API token is used (user.login) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

Use `ca_file` or `fingerprint` for an internal certificate authority; avoid `verify: false`.

## What counts as a problem

| Object | Condition | Severity (key in `severity`) |
|---|---|---|
| Problem | Zabbix severity Not classified / Information | info (`not_classified`, `information`) |
| Problem | Warning / Average | warn (`warning`, `average`) |
| Problem | High / Disaster | crit (`high`, `disaster`) |
| Problem | Acknowledged in Zabbix | same severity, shown as acknowledged, never flashes |
| Problem | Suppressed by a maintenance | `suppressed: ack` (default) as acknowledged, `show` like any other, `hide` left out |
| Host | An interface Zabbix marks unavailable (agent/SNMP/IPMI/JMX), or its active agent checks | warn (`host_unavailable`); a host in maintenance is shown as acknowledged |

Problems are the ones Zabbix lists as active (`problem.get`, not recently resolved); they clear when Zabbix resolves
them. Only problems of triggers (not internal or service events) are read. Healthy hosts have no item: they are
counted (`hosts`, `hosts_unavailable`, `hosts_maintenance`). Item keys: `problem/<eventid>`, `host/<hostid>`. Facts:
`problems`, `problems_acked`, `problems_<severity>` (`not_classified`, `information`, `warning`, `average`, `high`,
`disaster`), `problems_truncated` (true when `limit` was reached, so there may be more) and the host counts. At most
200 unavailable hosts become items; `hosts_unavailable` counts all of them.

With `maintenance_details: true` (off by default) the plugin also asks `maintenance.get` for the maintenances that
monitored hosts are in: the `hosts` widget lists each by name with the number of hosts and when it ends, an
unavailable host names its maintenance, and the fact `maintenances` (`name`, `hosts`, `until` in epoch seconds, at
most 20) carries them. The end is the maintenance's "active till": for a recurring maintenance that is the end of its
whole active period, not of the current window. A user whose role may not call `maintenance.get` sees the host count
only; the source stays up (the call is tried again an hour later).

Filters: `host_groups` (names with `*` globs; hosts and problems both follow it; a pattern that matches no group fails
the source with a clear message instead of showing everything), `tags` (a problem needs to match any line) and
`min_severity`. At most `limit` problems (default 200, newest first) are read per poll. Text from Zabbix is
untrusted: only printable characters reach the screen.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `problems` | Problems, unacknowledged and worst first, with host and age. | `max` |
| `hosts` | Hosts available, in maintenance, problem counts per Zabbix severity, and the unavailable hosts. | none |

## Request rate

Per poll, sequentially, every 60 seconds by default: `problem.get`, `trigger.get` (only when there are problems, to
get the host names), `host.get` (unless `hosts: false`), `maintenance.get` (only with `maintenance_details`, when a host is in maintenance) and `hostgroup.get` (only with `host_groups`). With a
password instead of a token one `user.login` on the first poll; when Zabbix has ended that session the request is
repeated once after a new `user.login` (the plugin never sends `user.logout`, so its session ends when Zabbix expires
it). An answer larger than 16 MiB fails the source. `Test` asks
`apiinfo.version` and `hostgroup.get`. Not a stream: if Zabbix cannot be read the source fails and the screen shows the
age of the old data; rejected credentials are `auth failed`.
