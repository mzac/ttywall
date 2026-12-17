# Alerts plugin (`alerts`)

Shows the firing alerts of **Alertmanager**, **Prometheus** or **VictoriaMetrics (vmalert)** as ttywall problems. One
plugin covers everything that already has alert rules. Read-only: only `GET` requests.

## The account to create

Usually none: in a cluster these endpoints are open. If a reverse proxy protects them, create a read-only credential
for it and enter it as the secret `token` (sent as `Authorization: Bearer`) or, with `username`, as the secret
`password` (basic authentication). Nothing here can create or delete a silence: the plugin never writes.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **URL.** Base URL of Alertmanager, Prometheus or vmalert, e.g. http://alertmanager.example.net:9093 |
| `flavor` | `alertmanager` / `prometheus` / `vmalert` | `"alertmanager"` | **Kind.** alertmanager reads /api/v2/alerts and honours silences and inhibitions; prometheus and vmalert read /api/v1/alerts (alerting rules) |
| `username` | string |  | **Username.** For basic authentication (the password is the secret) |
| `severity_label` | string | `"severity"` | **Severity label.** The alert label that carries the severity |
| `ignore_alerts` | list of text | `["Watchdog", "InfoInhibitor"]` | **Ignored alert names.** One per line, * globs allowed. These never show as problems |
| `match` | list of text |  | **Only alerts with labels.** One per line, 'label=value' with * globs (namespace=prod*). All must match; empty means every alert |
| `group_by` | list of text |  | **Group by labels.** Label names, one per line (alertname, namespace). Alerts with the same values become one problem with a count; empty shows each alert |
| `include_pending` | boolean | `false` | **Show pending alerts.** Prometheus/vmalert alerts that wait for their 'for:' time, as info *Advanced.* |
| `watchdog` | boolean | `false` | **Watch the alert pipeline.** Warn when the always-firing Watchdog alert is absent: alerts may not be evaluated or delivered *Advanced.* |
| `watchdog_name` | string | `"Watchdog"` | **Watchdog alert name.** *Advanced.* |
| `watchdog_missing_after` | integer | `600` | **Watchdog missing after.** Seconds without the Watchdog alert before it is a problem (s) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each value of the severity label means here ('other' = any other value or no label) *Advanced.* |
| `severity.critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **critical.** |
| `severity.warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **warning.** |
| `severity.info` | `ok` / `info` / `warn` / `crit` | `"info"` | **info.** |
| `severity.none` | `ok` / `info` / `warn` / `crit` | `"info"` | **none.** |
| `severity.other` | `ok` / `info` / `warn` / `crit` | `"warn"` | **other.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token, when the endpoint needs one (optional) | `token_file: /path` or `token_env: VARIABLE` |
| `password` | Password for basic authentication, when a username is set (optional) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

Use `ca_file` or `fingerprint` for an internal certificate authority; avoid `verify: false`.

## What counts as a problem

| Object | Condition | Severity |
|---|---|---|
| Alert | Alertmanager: active alert (`/api/v2/alerts`). Prometheus / vmalert: rule state `firing` (`/api/v1/alerts`) | from the severity label, see below |
| Alert | Prometheus / vmalert state `pending`, with `include_pending` | info |
| Alert | Alertmanager alert that is silenced or inhibited | same severity, shown as silenced, never flashes (`upstream_ack`) |
| Pipeline | `watchdog` on and no `Watchdog` alert for `watchdog_missing_after` (default 10 minutes) | warn |

The severity comes from the label named by `severity_label` (default `severity`): `critical` -> crit, `warning` ->
warn, `info` and `none` -> info, anything else or no label -> `other` (warn). Each of the five is changeable in
`severity`.
`Watchdog` and `InfoInhibitor` are never shown as alerts (`ignore_alerts`, globs allowed). `match` keeps only alerts whose
labels match (`namespace=prod*`).

With `group_by` (for example `alertname`) alerts with the same label values become one problem, `HighLatency (3)`,
with the worst severity of its members that are not silenced; it counts as silenced (with the worst severity of all
members) only when every member is. Without it every alert is its own
item `alert/<alertname>/<fingerprint>`, titled `alertname @ instance` (instance, pod, node, job or namespace,
whichever label is present first), with the `summary` annotation as detail. Grouped items are `group/<values>`.
Facts: `alerts` (firing, without pending), `alerts_crit`, `alerts_warn`, `alerts_acked`, `alerts_pending`, `watchdog_ok`. A healthy source has
the item `status` (ok).

The watchdog check needs the always-firing `Watchdog` rule that kube-prometheus-stack and most rule sets ship. Its
clock starts when ttywall starts polling, so after a restart a missing watchdog is reported after the full time again.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `summary` | Firing alerts by severity, silenced or inhibited, pending, pipeline state. | none |
| `alerts` | Alerts, unsilenced and worst first, with age and summary. | `max` |
| `problems` | This source's problem list. | `max` |

## Request rate

One `GET` per poll (`/api/v2/alerts?active=true&silenced=true&inhibited=true&unprocessed=true` or `/api/v1/alerts`),
every 30 seconds by default. `Test` makes the same request. If the endpoint cannot be read the source fails and the screen
shows the age of the old data; rejected credentials are `auth failed`.
