# JSM Operations alerts plugin (`jsm_ops`)

Shows the open alerts of Jira Service Management (JSM) Operations next to the monitoring sources: one queue per alert
search, the alert priority (P1 to P5) as severity. It is the successor of Opsgenie, which Atlassian ends on
5 April 2027. Read-only: only `GET` requests to the alert list (and, when configured, the team and schedule lists and who is on
call); it never acknowledges, closes or snoozes an alert, never adds a note and never changes a schedule.

## The account to create

A dedicated Atlassian account that can only view alerts. The account's email goes in `email`, an API token
(id.atlassian.com, Security, API tokens) is the secret `token`; both are sent as basic auth to
`https://api.atlassian.com/jsm/ops/api/<cloud id>/v1`. The cloud id of the site is shown at
`https://<site>.atlassian.net/_edge/tenant_info`.

Not yet tried against a real site (VERIFY before relying on it): users report that this API refuses tokens with
scopes and service accounts, so use an unscoped token of a minimal account, and check the paths and the answer
format against the current Atlassian reference. If the account lacks the permission the source shows `auth_failed`. For
`schedules` or `group_by_team` the account must also be allowed to view the schedules or teams; without that only
those parts show as unknown or empty, the alerts stay.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `cloud_id` * | string |  | **Cloud ID.** The cloud id of the site (https://example.atlassian.net/_edge/tenant_info) |
| `email` * | string |  | **Account email.** The account the API token belongs to |
| `queues` | list of text |  | **Queues.** One per line: name / options / alert search, e.g. netops / title=NetOps warn=5 / priority: (P1 OR P2) AND responders: netops. Options: title max (1-100) warn crit oldest=4h show=ids/titles/counts count_only=yes. `status: open` is added when the search has no status |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: tiny id, priority, age; titles adds the alert message; counts: only per queue |
| `schedules` | list of text |  | **On-call schedules.** Names of schedules to show who is on call now, one per line |
| `oncall_names` | boolean | `false` | **Show who is on call.** Off: only how many are on call. On: the names (people) reach the screen |
| `group_by_team` | boolean | `false` | **Alert group: first team.** Reads the team list and shows the first team of an alert as its group (team names only, never people) |
| `acked_when` | `acknowledged` / `never` | `"acknowledged"` | **Counts as acknowledged.** acknowledged: an acknowledged or snoozed alert does not flash *Advanced.* |
| `unacked_after` | string |  | **Unacknowledged too long after.** e.g. 15m or 1h; empty: off *Advanced.* |
| `api_url` | string (uri) |  | **API base.** Default https://api.atlassian.com/jsm/ops/api; the cloud id is appended *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each priority means here *Advanced.* |
| `severity.p1` | `ok` / `info` / `warn` / `crit` | `"crit"` | **priority P1.** |
| `severity.p2` | `ok` / `info` / `warn` / `crit` | `"warn"` | **priority P2.** |
| `severity.p3` | `ok` / `info` / `warn` / `crit` | `"info"` | **priority P3.** |
| `severity.unassigned_long` | `ok` / `info` / `warn` / `crit` | `"warn"` | **unacknowledged for too long.** |
| `severity.nobody_on_call` | `ok` / `info` / `warn` / `crit` | `"warn"` | **nobody on call.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | An API token of the account in `email`. The account needs only to view alerts | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Queues

One line per queue: `name | options | search`. The search uses the alert search syntax inherited from Opsgenie and
is sent only as the `query` parameter:

```
netops | title=NetOps warn=5 | priority: (P1 OR P2) AND responders: netops
all    | title=All count_only=yes | tag: prod
```

`status: open AND (...)` is put around the search unless it mentions `status`, so closed alerts are never fetched
(and a closed alert in an answer is ignored). Line options: `title`, `max` (1 to 100, default 25), `warn` / `crit`
(open count), `oldest` (such as `15m`, the oldest unacknowledged alert), `show`, `count_only=yes`. At most 20 queues,
one request per queue, **only the first page** (100 alerts, oldest first) is read: when more exist the fact
`<queue>_capped` is 1 and the open count means "100 or more". Make the search narrower.

Items `alert/<tiny id>` per listed alert and `queue/<name>` per queue; facts as for the other ticketing sources
(`<queue>_open`, `_p1`..`_p5`, `_unassigned`, `_oldest_age`, `_truncated`, `_more`, `_history`; totals `open`, `p1`,
`unassigned`, `queues`, `queues_failed`). "Unassigned" there means unacknowledged; on the screen an alert reads
"acknowledged" or "unacknowledged". The queue option `kind` of the other ticketing sources is not accepted here.

## What counts as a problem

A warn or crit alert (by default P1 and P2, not acknowledged or snoozed ones, which only show as upstream-acknowledged),
plus one unknown item when the source is unreachable or the credentials are refused. With `schedules`: a schedule
with nobody on call (`severity.nobody_on_call`, warn by default), and an unknown item for a schedule that is not found
or cannot be read.

## Mapping

- Priority `P1`..`P5` is `p1`..`p5` (an alert without one: `none`). Severity by default: P1 crit, P2 warn, the rest
  info; change it under `severity`.
- An acknowledged alert is an upstream acknowledgement (does not flash); so is a snoozed one (`acked_when: never`
  turns this off). `unacked_after` raises an alert nobody acknowledged for that long (`severity.unassigned_long`).
- Privacy: by default only the tiny id, priority and age. `show: titles` adds the alert `message`. The description,
  details, notes, alias and responders (names or ids) are never read into the display.

## On-call schedules and the alert group

`schedules` lists schedule names (up to 10). Each gives an item `oncall/<name>` showing how many people are on call
now (fact `oncall_<name>_count`); nobody on call is `severity.nobody_on_call` (default warn). By default only the
count reaches the screen: the people are named only with `oncall_names`. The `oncall` widget lists the schedules
(option `max`; nobody on call reads "nobody"). Names are matched without regard to case; two names that differ only
in punctuation or spaces are refused, as they would share one item. Requests: `GET /v1/schedules` (names to ids, read
every 10 minutes, and again after a schedule disappears) and `GET /v1/schedules/<id>/on-calls?flat=true` (at most once
a minute per schedule).

`group_by_team` reads `GET /v1/teams` (every 10 minutes) and shows the first team of an alert (the alert's `teams`
field) as its group; team names only, never people. Off by default.

An account that may view alerts but not the team or schedule lists keeps its alerts: a refused (HTTP 403) team list
leaves the group empty (fact `teams_denied`), a refused schedule list or on-call request shows the schedule as unknown
("no permission"). A team or schedule list the site does not offer (HTTP 400 or 404) is handled the same way (the
schedule reads "schedule list not available"). A refusal is asked again only after the cache time above, not on every
poll.

Not yet checked against a real site (VERIFY): the paths and answer fields of the schedule and team lists and of
`on-calls` (`onCallRecipients`), and the `teams` field of an alert, are taken from the Opsgenie API this one inherits.

## Widgets

| Widget | Shows |
|---|---|
| `tickets` | the listed alerts (tiny id, priority, age, group; the message with `show: titles`) |
| `queues` | one line per queue: open count, P1, unacknowledged, oldest |
| `tiles` | one tile per queue |
| `problems` | the source's problems (alerts and schedules with nobody on call) |
| `oncall` | one line per schedule: how many are on call and, with `oncall_names`, who (option `max`) |

## Behaviour

Polled every 30 s by default, one request per queue. `429` with `Retry-After` is honoured: the last answer is kept
for three intervals, then the source fails with "rate limited".
