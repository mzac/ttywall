# ServiceNow plugin (`servicenow`)

Shows open ServiceNow incidents, changes, requests and tasks next to the monitoring sources: one queue per encoded
query, the priority as severity and, optionally, the state of the SLA clocks. Read-only: only `GET` requests to the
Table API and the Aggregate API of your instance (a closed list of paths, checked before every request). The only
`POST` is the OAuth token request, when you choose OAuth.

## The account to create

A dedicated integration user ("Web service access only") with read access to the tables you use and the role
**`snc_read_only`**, which blocks writes even when another role (for example `itil`, usually needed to read incidents)
would allow them. Either:

- **Basic** (`auth: basic`, the default): the user name in `username`, the password as the secret `password`.
- **OAuth 2.0 client credentials** (`auth: oauth`; Washington DC and later; the administrator enables the system
  property `glide.oauth.inbound.client.credential.grant_type.enabled` and sets the OAuth application user): the client
  id in `client_id`, the secret `client_secret`. The password grant is not offered. The access token is kept in memory
  only and is fetched again when it expires or the instance rejects it.

The URL is the address of the instance as it appears in the browser, such as `https://snow.example.com`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Instance URL.** https://snow.example.com |
| `auth` | `basic` / `oauth` | `"basic"` | **Sign-in.** basic: user name + password; oauth: OAuth 2.0 client credentials |
| `username` | string |  | **User name.** Basic auth: the integration user |
| `client_id` | string |  | **OAuth client id.** OAuth: the client id of the OAuth application |
| `queues` | list of text |  | **Queues.** One per line: name / options / encoded query, e.g. incidents / title=Incidents warn=5 / priority<=2^assignment_group.name=Network. Options: table (default incident; change_request, sc_req_item, ...) title max (1-100) warn crit oldest=4h show=ids/titles/counts count_only=yes. active=true is added unless the query sets active; ORDERBY priority, opened_at unless it has an ORDERBY |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: number, priority, age; titles adds the short description (only then requested); counts: only per queue |
| `sla` | boolean | `false` | **Read the SLAs.** One more request per queue (task_sla): a breached SLA is a problem, one close to breaching a warning. Needs read access to task_sla |
| `sla_warn_within` | string | `"30m"` | **SLA at risk within.** e.g. 30m or 2h *Advanced.* |
| `state_map` | list of text |  | **In-progress states.** One per line: table:value = in_progress (or value = in_progress for every table); adds to the defaults (incident 2, problem 104, change_request -1, sc_req_item 2, sc_task 3) *Advanced.* |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: a ticket somebody is assigned to does not flash (not when its SLA is at stake) *Advanced.* |
| `unassigned_after` | string |  | **Unassigned too long after.** e.g. 4h or 1d; empty: off *Advanced.* |
| `show_assignee` | boolean | `false` | **Show the assignee.** *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.p1` | `ok` / `info` / `warn` / `crit` | `"crit"` | **priority 1.** |
| `severity.p2` | `ok` / `info` / `warn` / `crit` | `"warn"` | **priority 2.** |
| `severity.unassigned_long` | `ok` / `info` / `warn` / `crit` | `"warn"` | **unassigned for too long.** |
| `severity.sla_breached` | `ok` / `info` / `warn` / `crit` | `"crit"` | **SLA breached.** |
| `severity.sla_risk` | `ok` / `info` / `warn` / `crit` | `"warn"` | **SLA at risk.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Basic auth: the password of the integration user (role snc_read_only) | `password_file: /path` or `password_env: VARIABLE` |
| `client_secret` | OAuth: the client secret of the OAuth application | `client_secret_file: /path` or `client_secret_env: VARIABLE` |
<!-- END GENERATED:options -->

## Queues

One line per queue: `name | options | encoded query`. The query is what the list filter's "Copy query" gives:

```
incidents | title=Incidents warn=5 | priority<=2^assignment_group.name=Network
changes   | table=change_request title="Changes" | type=normal
requests  | table=sc_req_item oldest=4h | cat_item.name=VPN access
```

Line options: `table` (default `incident`; also `problem`, `change_request`, `sc_req_item`, `sc_task`,
`sn_si_incident` or any other table, lowercase letters, digits and `_`), `title`, `max` (1 to 100, default 25),
`warn` / `crit` (open count), `oldest` (such as `4h`, the oldest unassigned ticket), `show` (`ids`, `titles`,
`counts`; a queue may be stricter than the source, never looser), `count_only=yes`. At most 20 queues.

`active=true` is added in front unless the query sets `active` itself (in a query with `^NQ`, to every part that
does not). `^ORDERBYpriority^ORDERBYopened_at` is added
unless the query has an `ORDERBY`. A ticket in two queues is listed once, under the first.

**A wrong filter is not an error.** By default ServiceNow ignores a term it does not understand (a misspelled field)
and returns more rows, not an error; whether it returns nothing instead depends on the instance property
`glide.invalid_query.returns_no_rows`, which ttywall cannot set. **Test** therefore shows the open count of every
queue ("incidents: 4 open"): a number far too large means the filter is wrong. A query the instance does reject (400)
makes only that queue unknown.

Items `ticket/<NUMBER>` per listed ticket (`INC0012345`, `CHG0030001`) and `queue/<name>` per queue; facts as for the
other ticketing sources (`<queue>_open`, `_p1`..`_p5`, `_unassigned`, `_oldest_age`, `_truncated`, `_more`, `_history`;
totals `open`, `p1`, `unassigned`, `queues`, `queues_failed`; with `sla` also `sla_breached`, `sla_risk`).

## Priority and state

`priority` 1 to 5 is p1 to p5 (the value, so renamed labels do not matter). A ticket without one is info. An assigned
ticket (`assigned_to` not empty) is acknowledged upstream and does not flash, unless `acked_when` is `never` or its
SLA is at stake. A ticket in an *in progress* state also counts as worked on. Defaults, per table (VERIFY on your
release; the numbers are the `state` values): incident and `sn_si_incident` 2, problem 104, `change_request` -1
(Implement), `sc_req_item` 2, `sc_task` 3. Add more with `state_map`, one per line: `change_request:-2 = in_progress`,
or `4 = in_progress` for every table. Closed states are never fetched.

## SLA

With `sla: true` one more request per queue reads the running `task_sla` rows of the listed tickets
(`taskIN<sys_ids>^active=true`, fields `task,stage,has_breached,planned_end_time`). `has_breached` or a planned end
in the past is `sla_breached` (crit), a planned end within `sla_warn_within` (default 30m) is `sla_risk` (warn); a
paused clock (`stage=paused`) has no countdown. ServiceNow computes the business time; ttywall only compares the
planned end with now. The worst SLA of a ticket wins. Needs read access to `task_sla`: without it that queue is unknown
("no access to task_sla: check the ACL"). Only listed tickets (up to `max`) are judged.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Ticket with priority 1 / 2 | crit (`p1`) / warn (`p2`) |
| Other tickets | info |
| SLA breached / at risk | crit (`sla_breached`) / warn (`sla_risk`) |
| Unassigned longer than `unassigned_after` | warn (`unassigned_long`) |
| Queue open count at `warn=` / `crit=`, or oldest unassigned past `oldest=` | warn / crit |
| A query the instance rejects (400) | that queue is unknown, the others keep working |
| No access to a table (403) | that queue is unknown: "no access to incident: check the ACL" |
| Credentials rejected (401) | `auth failed`, not retried quickly |
| Rate limited (429) | the last answer is kept (fact `rate_limited` 1) for up to three intervals and nothing is asked before `Retry-After` / `X-RateLimit-Reset`; after that the poll fails and is retried with back-off |

## Privacy

`show: ids` (default) requests no `short_description`: the list asks only for number, sys_id, priority, state,
assigned_to (a sys_id), assignment_group.name and opened_at, as values (`sysparm_display_value=false`). `titles` adds
the short description cut to 80 characters; `counts` creates no ticket items. The assignee's name
(`assigned_to.name`) is requested and shown only with `show_assignee`; otherwise only "has an assignee" is kept. The
assignment group (a group name) is shown. `description`, `work_notes`, `comments` and `caller_id` are never requested.

## Widgets

The shared ticket widgets: `tickets`, `queues`, `tiles`, `problems` (as for Jira and GitHub). All render from 40x8.

## Request rate

Per poll (default every 60 seconds), per queue: one count (`/api/now/stats/<table>` with `sysparm_count=true` and
`sysparm_group_by=priority`), one list (`/api/now/table/<table>` with `sysparm_fields`, `sysparm_limit`,
`sysparm_display_value=false`, `sysparm_exclude_reference_link=true`, `sysparm_no_count=true`) and,
with `sla`, one `task_sla` read; `count_only` skips the list. Rate limits are whatever the administrator configured
(Rate Limit Rules): `429`, `Retry-After` and `X-RateLimit-Reset` are honoured.
