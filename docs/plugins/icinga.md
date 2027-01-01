# Icinga 2 plugin (`icinga`)

![Icinga page](../images/icinga.webp)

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

The [Icinga page](#the-icinga-page) shows more when the user may also read the following. **Every one is optional**:
without it the source works as before and the page leaves that part out.

| Permission to add | For | Without it |
|---|---|---|
| `objects/query/Downtime` | end time and comment of a downtime | the row says "downtime" and how long the problem has been open |
| `objects/query/Comment` | the comment of an acknowledgement and when it was made | the row says "acknowledged" and how long the problem has been open |
| `objects/query/Dependency` | hosts behind a down parent counted with it | each unreachable host is its own cause |

The cluster and "notifications" rows use `status/query`, which the list above already has.

Without the `events/...` permissions the source still works: Icinga answers the event stream with 403 or 404, and ttywall
logs that and reads everything every interval instead (changes then show up within one interval, not at once). It tries
the stream again at every resync (`resync`, 300 s), so granting the permission needs no restart; the log says when it works.

No `objects/modify`, no `actions/*`, no `config/*`. Authentication is HTTP basic. Icinga's certificate authority
is private: give its certificate as `ca_file` (the CA that signed the API certificate, usually
`/var/lib/icinga2/certs/ca.crt` copied to ttywall) so that the connection is verified; do not set `verify: false`.
A wrong password (401) shows `auth failed`; a missing permission (403, for example on the event subscription)
shows `auth failed` and says so.

The plugin sends these requests, all of which read: `GET /v1/objects/hosts` and `/v1/objects/services` (filter
`state != 0`, and the number of checks whose next result is more than a minute overdue), `GET /v1/status/CIB`,
`/v1/status/IcingaApplication` and `/v1/status/ApiListener`, `GET /v1/objects/comments` and
`/v1/objects/downtimes` (only while something is acknowledged or in a downtime), `GET /v1/objects/dependencies` (only
while a host is down), and **`POST /v1/events`**, which is how Icinga defines its event subscription: it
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
| `comment_authors` | boolean | `false` | **Show who acknowledged.** Put the author's name before the comment of an acknowledgement or downtime (the Icinga page; off: names are never published) *Advanced.* |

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
| `status` | What needs attention, folded into causes (see [The Icinga page](#the-icinga-page)): text, and on graphics displays a picture with the count, the first causes and the last hours. | `group_checks` (3), `agent_checks` (3), `hours` (6, 12, 24), `pixels` (`auto`, `off`) |
| `summary` | Hosts up/down, services by state, number of problems (and how many are acknowledged), and `soft N retrying` when there are soft states. **Only hard states count** (down, warning, critical, unknown); a soft state is Icinga still retrying, so it is not a problem, not in the box tag and not in the alert list unless `soft: true`. The counts, the tag and the list use the same objects. | none |
| `alerts` | Non-OK hosts and services, unacknowledged first, with age and check output. | `max`, `soft` (also show soft states) |
| `problems` | This source's problem list. | `max` |

## The Icinga page

A page with `graphics: {scene: icinga}` shows the source full screen on graphics displays. Text displays, the mirror
and `/view` show the `status` and `summary` widgets instead.

```yaml
pages:
  monitoring:
    graphics: {scene: icinga, source: icinga}
```

| Card | Shows |
|---|---|
| Needs attention | How many problems nobody has taken care of, in how many causes, by level |
| Causes | The problems folded into causes, critical first, then warning, then unknown, the newest first inside a level (a cause of `outage_problems` or more goes before the others of its level). NEW marks what is younger than 30 minutes. What does not fit is one line |
| Newest | The newest cause, large; in an outage the biggest one |
| Handled | Acknowledged and in-downtime problems, drawn as outlines: when, until when, and the comment |
| Last 12 hours | Open problems in 5-minute steps, where a problem began (not one that is in a downtime from the start) and where one recovered |
| Icinga itself | Last event, check latency, late checks, notifications, flapping, cluster endpoints |

A **cause** is a host that is down together with its services (and, with `objects/query/Dependency`, the hosts behind
it and theirs), or a host whose agent does not answer (see below), or the same check in the same state on
`group_checks` or more hosts, or else one problem on its own. Only hard states count; a soft state is Icinga still
retrying.

### A host whose agent does not answer

When a host is up but its agent is not, every check that goes through the agent fails at once. `agent_checks` or more
services of one host with the **same kind** of failure below are one cause, "<host>, agent not answering, 11 services",
with the worst of their states and the age of the oldest. Different kinds (a timeout and a refused connection), other
outputs and other hosts stay separate; acknowledged services and those in a downtime stay under Handled and are not
counted. A host that is DOWN is folded by the rule above instead.

The kind is read from the **start** of the check output (an optional `CRITICAL - `, `UNKNOWN: `, `SNMP CRITICAL - `
or `ERROR: ` may precede it; case does not matter):

| Kind | Output begins with |
|---|---|
| NRPE timeout | `CHECK_NRPE: Socket timeout after N seconds` (also `CHECK_NRPE STATE CRITICAL: ...`) |
| NRPE handshake | `CHECK_NRPE: Error - Could not complete SSL handshake` (also `CHECK_NRPE: (ssl_err != 5) ...`) |
| NRPE connection | `connect to address A port N: ` followed by a network error (*), or `CHECK_NRPE: Error - Could not connect to A: Connection reset by peer` |
| SSH (`check_by_ssh`) | `ssh: connect to host H port N: ` and a network error (*), with or without `Remote command execution failed: ` |
| SSH login | `Remote command execution failed: ... Permission denied (publickey` or `(password` |
| SSH host key | `Remote command execution failed: Host key verification failed` |
| SNMP | `Timeout: No Response from` (also after `External command error: `), `No response from remote host` (also after a short label such as `Description table: `) |
| NSClient (`check_nt`) | `could not fetch information from server`, or `connect to address A and port 12489: ` and a network error (*) |
| Icinga agent | `Remote Icinga instance 'X' is not connected` |

(*) `Connection refused`, `Connection timed out`, `No route to host`, `Host is unreachable` or `Network is
unreachable`; each is its own kind.

Deliberately **not** folded: a bare `Socket timeout` or `connect to address A and port 80: Connection refused` (that is
what `check_http` and `check_tcp` say about the one service they test), generic plugin timeouts, and NRPE answers about
one command (`Unable to read output`, `Command not defined`, `Received 0 bytes`).

![Icinga box](../images/icinga-box.webp)

| Option | Default | Description |
|---|---|---|
| `source` | | The id of an `icinga` source (required) |
| `title` | `Icinga` | Heading |
| `hours` | `12` | Hours in the chart: 6, 12 or 24 |
| `group_checks` | `3` | On this many hosts the same check is one cause (2-50) |
| `agent_checks` | `3` | This many services of one host with the same agent failure are one cause (2-50) |
| `outage_hosts` | `10` | This many hosts down make it an outage (the strip then shows only the outage and the critical count) |
| `outage_problems` | `50` | So does one cause with this many problems |
| `comments` | `true` | Show the comments of acknowledgements and downtimes. Comments are typed by people: set `false` when others can see the screen |
| `tz`, `hour_format` | server settings | For the clock and "until" times |
| `alerts` | `true` | Coloured border while there is a problem |

The **authors** of acknowledgements and downtimes are not shown and not published. With the source option
`comment_authors: true` the name is put before the comment, on the page and in the API.

Limits:

- Icinga's API has no history. ttywall keeps its own: 24 hours of counts, saved with the source's state. After a first
  start the chart is empty on the left, and time while ttywall or Icinga was not reachable stays empty. The history
  counts what the source publishes; your own alert rules (ignore, raise) do not change it.
- "Same check" trusts the service name: two different checks with one name on several hosts are folded together.
- A host with several parents counts as behind them only when all of them are down (they may be redundant).
- A check that summarises other checks is a cause beside the problems it summarises.
- Flapping is read at each resync, not from events.

## Request rate and liveness

One long-lived HTTP connection for the event stream (one of the four `ctx.http` allows), and at most ten `GET`s (above) at start and every `resync` seconds (300),
one after another. The dependencies are read when a host goes down and then at most every four minutes while one is
down, also when polling. A resync replaces the stream (new subscription first, then
the read, so nothing that happens during the read is lost) and therefore a half-open connection cannot stay silent for
more than five minutes (Icinga sends nothing when nothing changes, so silence alone proves nothing). Events are applied to the
picture immediately and published at most four times a second; `set_status("fresh")` is the keep-alive while the
stream is up. With `stream: false` the plugin does the full read every `interval` instead (30 s).
