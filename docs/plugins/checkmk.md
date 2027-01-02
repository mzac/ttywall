# Checkmk plugin (`checkmk`)

Shows the hosts and services that are not OK in Checkmk (2.2 or newer, any edition), and honours acknowledgements and
scheduled downtimes made in Checkmk. Read-only: it uses `GET` only and never acknowledges, schedules or changes anything.

## The account to create

Create an **automation user** in Checkmk (Setup, Users) with a role that may only see the hosts and services you want on
the wall: the built-in **Normal monitoring user** role is enough, and **Guest** is enough for read access to everything
if guests are allowed to see all hosts. It needs no permission to act on objects (no acknowledging, no downtimes, no
commands). Copy its **automation secret** into ttywall as the `automation_secret` secret; the `username` option is the
user's ID. The plugin sends `Authorization: Bearer <user> <secret>`.

Checkmk's certificate is often private: give its CA as `ca_file` rather than setting `verify: false`.
A wrong user or secret (401) or a role without access (403) shows `auth failed`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Checkmk URL.** https://checkmk.example.com (without the site name) |
| `site` * | string |  | **Site.** Name of the Checkmk site (the first part of the path in the web interface) |
| `username` * | string |  | **Automation user.** ID of the automation user (the secret is a secret option) |
| `host_labels` | list of text | `[]` | **Host labels.** Only hosts with all of these labels (key:value), and their services |
| `service_labels` | list of text | `[]` | **Service labels.** Only services with all of these labels (key:value); hosts are not filtered by it |
| `folders` | list of text | `[]` | **Folders.** Only hosts in one of these Setup folders or below (servers/linux; / = all), and their services |
| `severity` | group |  | **Severity mapping.** What each state means here *Advanced.* |
| `severity.host_down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **host down.** |
| `severity.host_unreachable` | `ok` / `info` / `warn` / `crit` | `"warn"` | **host unreachable.** |
| `severity.service_critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **service critical.** |
| `severity.service_warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **service warning.** |
| `severity.service_unknown` | `ok` / `info` / `warn` / `crit` | `"warn"` | **service unknown.** |
| `severity.soft` | `ok` / `info` / `warn` / `crit` | `"info"` | **soft.** |
| `hide_down_host_services` | boolean | `true` | **Hide services of down hosts.** No items for the services of a host that is down or unreachable (hard state): the host item says it |
| `host_groups` | list of text | `[]` | **Host groups.** Only hosts in at least one of these host groups (the name, not the alias), and their services |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `automation_secret` | Automation secret of the Checkmk automation user (read-only role, see the docs page) | `automation_secret_file: /path` or `automation_secret_env: VARIABLE` |
<!-- END GENERATED:options -->

## Filters

`host_labels` and `folders` limit the wall to some hosts (and their services); `service_labels` limits the services
only. Labels are `key:value` as Checkmk shows them (`env:prod`, `cmk/os_family:linux`); an object must carry all the
labels listed. A folder is the path in Setup (`servers/linux`) and takes its subfolders in; `/` is every folder.
Several folders are OR-ed. `host_groups` takes in the hosts that are in at least one of the listed host groups (the
group's name, not its alias), and their services. Filters of different kinds must all hold.
Host counts (`hosts_up`, ...) count only the hosts that pass the filters.

```yaml
sources:
  - id: cmk
    type: checkmk
    url: https://checkmk.example.com
    site: mysite
    username: ttywall-ro
    automation_secret_file: /run/secrets/checkmk
    host_labels: ["env:prod"]
    folders: ["servers", "network/core"]
    host_groups: ["linux"]
```

The filters are part of the livestatus `query` of both requests, so Checkmk sends only what passes them. ttywall checks
the answer again (the filter columns are only requested when a filter is set). If Checkmk does not take the query
(HTTP 400 or 500) the plugin asks again without the filters, filters the full answer itself and tries the query again
after an hour; the result is the same, only more is sent. The filters are not an access limit: a role that sees only the
wanted hosts is.

Fields used, from the [REST API](https://docs.checkmk.com/latest/en/rest_api.html) `query` parameter
(`{"op": ..., "left": <column>, "right": <value>}`, combined with `and`/`or`) over the livestatus tables `hosts` and
`services` ([operators](https://docs.checkmk.com/latest/en/livestatus.html)):

| Filter | Host column | Service column | Query |
|---|---|---|---|
| `host_labels` | `labels` | `host_labels` | `=` `'key' 'value'` (dictionary column) |
| `folders` | `filename` | `host_filename` | `~` a regular expression on the path |
| `host_groups` | `groups` | `host_groups` | `>=` (the list contains the group) |
| `service_labels` | | `labels` | `=` `'key' 'value'` |

Not tried against a real Checkmk site.

## What counts as a problem

| Object | Condition | Severity (key in `severity`) |
|---|---|---|
| Host | DOWN, hard state | crit (`host_down`) |
| Host | UNREACHABLE, hard state | warn (`host_unreachable`) |
| Service | CRIT, hard state | crit (`service_critical`) |
| Service | WARN, hard state | warn (`service_warning`) |
| Service | UNKNOWN, hard state | warn (`service_unknown`) |
| Host or service | Any non-OK **soft** state (Checkmk is still retrying) | info (`soft`) |
| Host or service | Acknowledged in Checkmk, or in a scheduled downtime (its own, or its host's for a service) | same severity, shown as acknowledged, never flashes |

Services of a host that is down or unreachable (hard state) have no items and are not counted in the facts: the
host item says it (option `hide_down_host_services`, on by default). Only objects that are not OK have items (`host/<name>`, `service/<host>!<service>`). The detail is the check's plugin
output (first line); the age counts from the last state change. Facts: `hosts_up`, `hosts_down`, `hosts_unreachable`,
`services_warning`, `services_critical`, `services_unknown` (hard states only), `soft`, `acked`, `problems_hosts`,
`problems_services`. Services that are OK are not read, so there is no count of them.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `summary` | Hosts up/down/unreachable, service problems by state, number of problems (and how many are acknowledged), `soft N retrying` when there are soft states. | none |
| `alerts` | Non-OK hosts and services, unacknowledged first, with age and plugin output. | `max`, `soft` (also show soft states) |
| `problems` | This source's problem list. | `max` |

## Requests and rate

Every `interval` (30 s) two `GET`s on `<url>/<site>/check_mk/api/1.0`: `/domain-types/host/collections/all` (all hosts,
seven columns each (plus `labels`/`filename` when a filter needs them), to count up hosts) and `/domain-types/service/collections/all` with the livestatus query
`{"op":"!=","left":"state","right":"0"}` (only services that are not OK), plus the filters. Services of a host that is down are listed
as well (Checkmk keeps their last state). **Test** calls `GET /version`. Answers larger
than 32 MiB are refused.
