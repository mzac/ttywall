# PagerDuty plugin (`pagerduty`)

Shows open PagerDuty incidents (triggered and acknowledged) next to the monitoring sources, and who is on call for the
schedules or escalation policies you choose. Read-only: only `GET` requests to `/incidents`, `/oncalls` and
`/abilities`, checked before every request. For the EU service region use `url: https://api.eu.pagerduty.com`.

## The account to create

A **REST API key** (Integrations > API Access Keys, under Developer Tools in newer menus; account admin or owner) with **Read-only API Key** ticked, as the secret `api_key`.
Such a key cannot change anything. A user-level token also works; use a read-only one. The key is sent as
`Authorization: Token token=...`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` | string (uri) | `"https://api.pagerduty.com"` | **API URL.** https://api.pagerduty.com, or https://api.eu.pagerduty.com for the EU service region |
| `queues` | list of text |  | **Incident queues.** One per line: name / options / filter, e.g. prod / title=Production warn=5 / services=PABC123,PDEF456 urgency=high (filters: services teams urgency; * is everything). Triggered and acknowledged incidents. Options: title max (1-200) warn crit oldest=4h show=ids/titles/counts count_only=yes |
| `oncalls` | list of text |  | **On call.** One per line: name / options / filter, e.g. primary / title=Primary level=1 / schedules=PSCHED1 (filters: schedules policies; * is everything). Options: title level (deepest escalation level, default 1) |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: number, urgency, service, age; titles adds the incident title; counts: only per queue |
| `names` | `full` / `initials` / `hidden` | `"full"` | **People's names.** How on-call people and assignees appear: full name, initials or not at all |
| `show_assignee` | boolean | `false` | **Show the assignee.** The user an incident is assigned to (subject to People's names) *Advanced.* |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: an acknowledged incident does not flash *Advanced.* |
| `unassigned_after` | string |  | **Not acknowledged after.** e.g. 15m: a triggered incident not acknowledged for this long is raised to the 'unassigned_long' severity; empty: off *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here. High urgency is p1, low urgency p3; a PagerDuty priority P1 to P5 on the incident wins *Advanced.* |
| `severity.p1` | `ok` / `info` / `warn` / `crit` | `"crit"` | **high urgency / priority P1.** |
| `severity.p2` | `ok` / `info` / `warn` / `crit` | `"warn"` | **priority P2.** |
| `severity.p3` | `ok` / `info` / `warn` / `crit` | `"info"` | **low urgency / priority P3.** |
| `severity.unassigned_long` | `ok` / `info` / `warn` / `crit` | `"warn"` | **not acknowledged for too long.** |
| `severity.nobody_oncall` | `ok` / `info` / `warn` / `crit` | `"warn"` | **nobody on call for a line.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | PagerDuty REST API key, read-only (a General Access REST API key with Read-only access) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## Incident queues

One line per queue: `name | options | filter`. The filter is a list of `services=ID,ID`, `teams=ID,ID` and
`urgency=high|low` (ids look like `PABC123`), or `*` for everything; the statuses are always `triggered` and
`acknowledged`, oldest first.

```
prod | title=Production warn=5 | services=PABC123,PDEF456
urgent | title=High urgency oldest=15m | urgency=high
```

Line options: `title`, `max` (1 to 200, default 25), `warn` / `crit` (open count), `oldest` (such as `15m`: the oldest
incident not acknowledged), `show` (`ids`, `titles`, `counts`; a queue may be stricter than the source, never looser),
`count_only=yes` (one row requested, only the count). At most 20 queues. Lists are read page by page (100 per request,
at most 5 pages); `<queue>_open` is PagerDuty's `total` and `<queue>_more` how many were not listed.

Items `ticket/#<number>` per incident and `queue/<name>` per queue; facts `<queue>_open`, `_p1` ... `_p5`,
`_unassigned`, `_oldest_age`, `_more`, `_history` (last 48 counts, memory only), `_triggered`, `_acknowledged`,
`_high`, `_low` (PagerDuty status and urgency of the listed incidents; not with `count_only`) and `open`, `p1`,
`unassigned`, `queues`, `queues_failed`, `triggered`, `acknowledged`, `high`, `low`.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| High urgency (no PagerDuty priority set) | crit (`p1`) |
| Low urgency | info (`p3`) |
| Incident priority P1 / P2 / P3 (the priority wins over urgency) | `p1` / `p2` / `p3` |
| Triggered, not acknowledged for longer than `unassigned_after` | warn (`unassigned_long`) |
| Queue open count at `warn=` / `crit=`, or the oldest unacknowledged incident past `oldest=` | warn / crit |
| Nobody on call for an `oncalls` line | warn (`nobody_oncall`) |
| Key rejected (401, 403) | `auth failed`, not retried quickly |
| Rate limit (429) | not an error: the last picture stays (fact `rate_limited`) for 3 intervals, then the source fails |

An **acknowledged** incident counts as acknowledged upstream (it does not flash) unless `acked_when` is `never`; the
tickets widget shows its state as `assigned`.

## On call

`oncalls` lines: `name | options | filter` with `schedules=ID,ID` and `policies=ID,ID` (or `*`), option `title` and
`level` (deepest escalation level shown, default 1, 1 to 10). One item `oncall/<name>/...` per person and
schedule/policy (the person on call now, repeated entries removed), fact `<name>_oncall` (people listed) and
`oncall_empty`. A line with nobody on call gives the item `oncall/<name>/none` (severity `nobody_oncall`).

## Privacy

Nobody's name is requested unless you add `oncalls` lines (without them `/oncalls` is never called) or turn on
`show_assignee`. `names` (default `full`) then controls every person's name: `full`, `initials` (`A.E.`) or `hidden`
(neither the name nor the PagerDuty user id is kept; the widget says "on call"). Assignees of incidents appear only with `show_assignee` and follow `names`. Incident titles
only with `show: titles`; the service name is kept unless `show: counts`. Incident bodies, alert details, notes, log
entries, e-mail addresses and contact methods are never kept. The plugin never logs an answer.

## Widgets

| Widget | Shows |
|---|---|
| `tickets` | Incidents: ID, PRI (P1 high urgency), AGE, TITLE, QUEUE, STATE, ASSIGNEE. Box options `queue`, `max`, `sort` (`severity`/`age`), `only` (`all`/`problems`/`unassigned`) |
| `queues` | One row per queue: open, P1, P2, P3+, unassigned, oldest. Box option `max` |
| `tiles` | One tile per queue with the open count and its history. Box options `queue`, `max`, `size` |
| `oncall` | ON CALL FOR (schedule or policy), WHO, LVL, LEFT (time until the shift ends). Box options `line`, `max` |
| `problems` | The problems of this source |

All render from 40x8 (28x4 for `oncall`).

## Request rate

Per poll (default 30 s: incidents are the urgent kind): one `GET /incidents` per queue and page (100 incidents a
page) and one `GET /oncalls` per `oncalls` line and page. With three queues and one on-call line that is 8 requests a
minute. PagerDuty limits REST requests per minute per key (the published number has changed over time; see PagerDuty's
rate limit documentation). On `429` the `ratelimit-reset` / `retry-after` header is honoured and no request is made
before it. Test uses `GET /abilities`.

Not verified against a real PagerDuty account yet.
