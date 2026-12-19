# Icinga 2 plugin (`icinga`)

Shows the hosts and services that are not OK in Icinga 2, with changes on screen in under a second, and honours
acknowledgements and downtimes made in Icinga. Read-only.

## The account to create

Create an **ApiUser** object in Icinga with **only** these permissions (`/etc/icinga2/conf.d/api-users.conf`):

```
object ApiUser "ttywall-ro" {
  password = "..."            # the password goes into ttywall as the `password` secret
  permissions = [
    "objects/query/Host",
    "objects/query/Service",
    "status/query",
    "events/StateChange",
    "events/AcknowledgementSet",
    "events/AcknowledgementCleared",
    "events/DowntimeStarted",
    "events/DowntimeRemoved"
  ]
}
```

Without the `events/...` permissions the source still works: Icinga answers the event stream with 403 or 404, and ttywall
logs that and reads everything every interval instead (changes then show up within one interval, not at once). It tries
the stream again at every resync (`resync`, 300 s), so granting the permission needs no restart; the log says when it works.

No `objects/modify`, no `actions/*`, no `config/*`. Authentication is HTTP basic. Icinga's certificate authority
is private: give its certificate as `ca_file` (the CA that signed the API certificate, usually
`/var/lib/icinga2/certs/ca.crt` copied to ttywall) so that the connection is verified; do not set `verify: false`.
A wrong password (401) shows `auth failed`; a missing permission (403, for example on the event subscription)
shows `auth failed` and says so.

The plugin sends these requests, all of which read: `GET /v1/objects/hosts` and `/v1/objects/services` (filter
`state != 0`), `GET /v1/status/CIB`, and **`POST /v1/events`**, which is how Icinga defines its event subscription: it
creates a queue named `ttywall-<instance id>` that lives while the connection is open and changes nothing in your
monitoring.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Icinga API URL.** https://icinga.example.com:5665 (the CA is private: pin it with ca_file) |
| `username` * | string |  | **API user.** Name of the ApiUser object (the password is a secret option) |
| `stream` | boolean | `true` | **Use the event stream.** Changes arrive at once; off = poll every interval instead |
| `resync` | integer | `300` | **Full resync every.** Seconds between complete reads that repair anything the stream missed (s) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each state means here *Advanced.* |
| `severity.host_down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **host down.** |
| `severity.service_critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **service critical.** |
| `severity.service_warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **service warning.** |
| `severity.service_unknown` | `ok` / `info` / `warn` / `crit` | `"warn"` | **service unknown.** |
| `severity.soft` | `ok` / `info` / `warn` / `crit` | `"info"` | **soft.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password of the Icinga ApiUser (read-only permissions, see the docs page) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Object | Condition | Severity (key in `severity`) |
|---|---|---|
| Host | DOWN, hard state | crit (`host_down`) |
| Service | CRITICAL, hard state | crit (`service_critical`) |
| Service | WARNING, hard state | warn (`service_warning`) |
| Service | UNKNOWN, hard state | warn (`service_unknown`) |
| Host or service | Any non-OK **soft** state (Icinga is still retrying) | info (`soft`) |
| Host or service | Acknowledged in Icinga, or in a downtime | same severity, shown as acknowledged, never flashes |

Only objects that are not OK have items (`host/<name>`, `service/<host>!<service>`); counts of everything come from
`status/CIB` as facts. The item's detail is the check output (first line), its age counts from Icinga's last state
change. If the event stream cannot be opened or is lost for more than 60 seconds the source is **stale** (the box
shows the age of the picture, and the stream reconnects with back-off); a failing REST read fails the source.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `summary` | Hosts up/down, services by state, number of problems (and how many are acknowledged), and `soft N retrying` when there are soft states. **Only hard states count** (down, warning, critical, unknown); a soft state is Icinga still retrying, so it is not a problem, not in the box tag and not in the alert list unless `soft: true`. The counts, the tag and the list use the same objects. | none |
| `alerts` | Non-OK hosts and services, unacknowledged first, with age and check output. | `max`, `soft` (also show soft states) |
| `problems` | This source's problem list. | `max` |

## Request rate and liveness

One long-lived HTTP connection for the event stream (one of the four `ctx.http` allows), and three `GET`s (hosts,
services, CIB) at start and every `resync` seconds (300). A resync replaces the stream (new subscription first, then
the read, so nothing that happens during the read is lost) and therefore a half-open connection cannot stay silent for
more than five minutes (Icinga sends nothing when nothing changes, so silence alone proves nothing). Events are applied to the
picture immediately and published at most four times a second; `set_status("fresh")` is the keep-alive while the
stream is up. With `stream: false` the plugin does the full read every `interval` instead (30 s).
