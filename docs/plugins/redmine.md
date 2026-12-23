# Redmine plugin (`redmine`)

Shows open Redmine issues next to the monitoring sources: one queue per filter, the priority as severity, issues
nobody is assigned to as unassigned. Read-only: only `GET` requests to `issues.json` and `users/current.json`.

## The account to create

A user that may only view the projects you want on the wall. Enable the REST API (Administration, Settings, API) and
give the user's API access key (My account) as the secret `api_key` (sent as `X-Redmine-API-Key`).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Redmine URL.** https://redmine.example.com (with a path if Redmine is in a sub-URI) |
| `queues` | list of text |  | **Queues.** One per line: name / options / filter, e.g. bugs / title=Bugs warn=10 / project_id=ops&status_id=open&tracker_id=1. The filter is the query string of the issues list. Options: title max (1-100) warn crit oldest=4h show=ids/titles/counts count_only=yes |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: number, priority, age; titles adds the subject; counts: only per queue |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: an issue somebody is assigned to does not flash *Advanced.* |
| `unassigned_after` | string |  | **Unassigned too long after.** e.g. 4h or 1d; empty: off *Advanced.* |
| `show_assignee` | boolean | `false` | **Show the assignee.** *Advanced.* |
| `priority_map` | list of text |  | **Priority names.** One per line: Redmine priority name = p1 (p1 to p5); adds to the defaults (Immediate, Urgent = p1; High = p2; Normal = p3; Low = p4) *Advanced.* |
| `sla` | boolean | `false` | **Judge the due date.** An open issue past its due date is breached, one close to it at risk (the date ends at midnight) *Advanced.* |
| `sla_warn_within` | string | `"1d"` | **Due soon within.** e.g. 30m, 4h or 2d *Advanced.* |
| `timezone` | string | `"UTC"` | **Time zone of due dates.** *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.p1` | `ok` / `info` / `warn` / `crit` | `"crit"` | **priority p1.** |
| `severity.p2` | `ok` / `info` / `warn` / `crit` | `"warn"` | **priority p2.** |
| `severity.unassigned_long` | `ok` / `info` / `warn` / `crit` | `"warn"` | **unassigned for too long.** |
| `severity.sla_breached` | `ok` / `info` / `warn` / `crit` | `"crit"` | **due time passed.** |
| `severity.sla_risk` | `ok` / `info` / `warn` / `crit` | `"warn"` | **due soon.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | The REST API key of a Redmine user (My account, API access key); the user needs only to view the issues | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## Queues

One line per queue: `name | options | filter`. The filter is the query string of Redmine's issue list; it is sent only
as the parameters of `GET /issues.json`:

```
bugs | title=Bugs warn=10 | project_id=ops&status_id=open&tracker_id=1
desk | title="Help desk" oldest=4h | project_id=help&status_id=open&assigned_to_id=!*
```

Line options: `title`, `max` (1 to 100, default 25), `warn` / `crit` (open count), `oldest`, `show`, `count_only=yes`.
At most 20 queues. `sort=created_on:asc` is added unless the filter has a `sort`. `limit`, `offset`, `include`,
`format`, `key` and `group_by` are set by ttywall and refused in a filter (the line is flagged when saving). Redmine
answers `total_count`, so the open count is exact.

## Priority

Redmine's priority name is mapped (case-insensitive): Immediate and Urgent = p1, High = p2, Normal = p3, Low = p4.
Rename or add with `priority_map` (`Name = p1`).

## Due date

With `sla: true` an open issue's `due_date` is judged. A due date is a whole day: the issue is breached once that day is
over in `timezone` (default UTC), and at risk within `sla_warn_within` of the end of the day (default `1d`: during the
due day). Either flashes even when somebody is assigned. Closed issues (`status.is_closed`) and issues without a due
date are not judged. Only the listed issues are judged (`max`, oldest first); `sort=due_date:asc` in the filter lists
the most urgent first. With `sla`, the facts `sla_breached` and `sla_risk` count the listed tickets.

## Privacy

Redmine cannot limit the fields of the list, so subject and description do arrive at ttywall and are dropped on
arrival. With `show: ids` (default) only the issue number, priority, project and age are kept. `titles` keeps the
subject cut to 80 characters; `counts` creates no issue items. The assignee's name only with `show_assignee`. Test
reports only "credentials accepted".

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Priority p1 / p2 | crit (`p1`) / warn (`p2`) |
| Other tickets | info |
| Unassigned longer than `unassigned_after` | warn (`unassigned_long`) |
| Past the due time / due soon (with `sla`) | crit (`sla_breached`) / warn (`sla_risk`) |
| Queue open count at `warn=` / `crit=`, or oldest unassigned past `oldest=` | warn / crit |
| A filter Redmine rejects (422) or ttywall refuses | that queue is unknown, the others keep working |
| Credentials rejected (401, 403) | `auth failed`, not retried quickly |

Items `ticket/<id>` per listed ticket and `queue/<name>` per queue; facts as for the other ticketing sources
(`<queue>_open`, `_p1`..`_p5`, `_unassigned`, `_oldest_age`, `_truncated`, `_more`, `_history`; totals `open`, `p1`,
`unassigned`, `queues`, `queues_failed`). A ticket in two queues is listed once, under the first. Somebody assigned
counts as acknowledged (`acked_when`). Nothing is ever written to Redmine.

## Widgets

The shared ticket widgets (`tickets`, `queues`, `tiles`, `problems`), as for GitHub and Jira; all render from 40x8.

## Request rate

Per poll (default 60 s): one `GET` per queue. Test uses `GET /users/current.json`.
