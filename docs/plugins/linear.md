# Linear plugin (`linear`)

Shows the open issues of Linear next to the monitoring sources, one queue per filter, with priority and SLA. Built on
the shared ticketing base of the [`github`](github.md) plugin: the same widgets, privacy modes and severity mapping.
Not yet tested against a real Linear workspace.

## Read-only

Linear's API is GraphQL, which is always a `POST`. The plugin sends only query documents that are constants in its code
(one for counting and four for listing, depending on whether titles and assignee names are shown) to
`<url>/graphql`, and checks each against that list before the request. It never sends a mutation. A queue line becomes
the `filter` variable of the query; its text is never part of a document.

## The key and permission to create

A **personal API key** (Settings > Security & access) with the permission **Read** only, limited to the teams shown
where your plan allows that. Give it as the secret `api_key`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `queues` * | list of text |  | **Queues.** One per line: name / options / filters, e.g. net / title=Network / team=NET priority<=2 (filters: team state priority label project assignee). Options: title max (1-100) warn crit oldest=4h show=ids/titles/counts count_only=yes |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: id, priority, age; titles adds the title; counts: only per queue |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: a ticket somebody is assigned to does not flash *Advanced.* |
| `unassigned_after` | string |  | **Unassigned too long after.** e.g. 4h or 1d; empty: off *Advanced.* |
| `show_assignee` | boolean | `false` | **Show the assignee.** *Advanced.* |
| `sla_warn_before` | string | `"30m"` | **SLA at risk before.** e.g. 30m or 4h *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.p1` | `ok` / `info` / `warn` / `crit` | `"crit"` | **priority p1 (urgent).** |
| `severity.p2` | `ok` / `info` / `warn` / `crit` | `"warn"` | **priority p2 (high).** |
| `severity.unassigned_long` | `ok` / `info` / `warn` / `crit` | `"warn"` | **unassigned for too long.** |
| `severity.sla_breached` | `ok` / `info` / `warn` / `crit` | `"crit"` | **SLA breached.** |
| `severity.sla_risk` | `ok` / `info` / `warn` / `crit` | `"warn"` | **SLA at risk.** |
| `url` | string (uri) | `"https://api.linear.app"` | **API URL.** Leave as it is (the plugin adds /graphql) *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Personal API key restricted to Read and to the teams shown | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## Queues

One line per queue: `name | options | filters`. The filters are terms separated by spaces; all must match.

| Term | Meaning |
|---|---|
| `team=NET` or `team=NET,APP` | team keys |
| `state=started` | state types: `triage`, `backlog`, `unstarted`, `started` (default all four) |
| `priority=1`, `priority<=2` | 1 urgent to 4 low (`<=` leaves issues without a priority out) |
| `label="needs triage",prod` | any of these labels |
| `project="Core network"` | projects by name |
| `assignee=none` or `assignee=any` | unassigned or assigned issues |

Names must be ASCII. Completed and canceled issues are never asked for. An empty filter is not possible: give at least
one term.

```
net    | title=Network warn=20  | team=NET
urgent | title=Urgent oldest=4h | priority<=2 state=triage,unstarted
```

The line options are `title`, `max` (1 to 100), `warn`, `crit`, `oldest`, `show`, `count_only`; Linear has no pull
requests, so there is no `kind=pr`. One request reads at most the 250 newest issues of a queue: the open count stops at
250, and narrow the filter if a queue is that long. Of the issues read, the `max` most severe (then oldest) are listed.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Priority urgent (p1) | crit (`p1`) |
| Priority high (p2) | warn (`p2`) |
| Other issues | info |
| SLA breach time passed | crit (`sla_breached`) |
| SLA breaches within `sla_warn_before` (default 30m) | warn (`sla_risk`) |
| Unassigned longer than `unassigned_after` | warn (`unassigned_long`) |
| Queue open count at `warn=` / `crit=`, or oldest unassigned issue past `oldest=` | warn / crit |
| A query Linear answers with an error | that queue is unknown, the others keep working |
| Key rejected | `auth failed`, not retried quickly |
| Rate limit (`RATELIMITED` or 429) | not an error: the last picture stays (fact `rate_limited`) for 3 intervals, then the source fails |

An assigned or started issue counts as acknowledged upstream (it does not flash) unless `acked_when` is `never`; an
issue with an SLA at risk or breached flashes all the same.

## Privacy

`show: ids` (default) asks only for the identifier, priority, times, team key, state type and an assignee id; `titles`
adds the title (cut to 80 characters) and `show_assignee` the assignee's display name to the query. Descriptions and
comments are never asked for. `counts` creates no ticket items.

## Widgets

`tickets`, `queues`, `tiles` and `problems`, the same as for [`github`](github.md#widgets). All render from 40x8.

## Request rate

One query per queue per poll (default every 60 seconds, so 60 requests an hour per queue). Linear limits requests and
query complexity per hour and key; with many queues or a large workspace raise `interval`. Test sends one query per
queue for a single issue.
