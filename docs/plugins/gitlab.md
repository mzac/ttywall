# GitLab plugin (`gitlab`)

Shows what is open on GitLab next to the monitoring sources: issues, incidents and merge requests that match filters
(one queue per line) and the latest pipeline result per project and ref. Works with gitlab.com and self-managed
instances (`url: https://gitlab.example.com`). Read-only: only `GET` requests to a closed list of paths under
`/api/v4`. Built on the shared ticketing base of the [`github`](github.md) plugin: the same widgets, privacy modes and
severity mapping.

## The account to create

A **group or project access token** with the role **Reporter** and the scope **`read_api`** (or a personal access token
with `read_api` of a dedicated user). Never `api`: that scope writes, and Test warns when the token has a scope beyond
reading. Reporter is needed for merge requests and pipelines of private projects; Guest is enough for issues only
(VERIFY per GitLab version). For public projects the token is optional (GitLab.com then limits requests per IP).
Give it as the secret `token`; it is sent as `PRIVATE-TOKEN` only to the configured `url`: a redirect to another host
is not followed.

Confidential issues are visible to a Reporter token, so they can appear on the wall: scope the token to the groups you
want shown, or add `confidential=false` to the query.

The token's expiry (`GET /personal_access_tokens/self`, looked up once an hour) turns the item `token/expiry` warn 14
days before it ends. Where GitLab does not answer that request, no item is made.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` | string (uri) | `"https://gitlab.com"` | **GitLab URL.** https://gitlab.com, or the address of a self-managed instance such as https://gitlab.example.com |
| `queues` | list of text |  | **Queues.** One per line: name / options / filters, e.g. incidents / title=Incidents / group=example-group&issue_type=incident&labels=prod (project=example-group/app for one project; kind=pr in the options for merge requests). Options: title max (1-100) warn crit oldest=4h kind=ticket/pr show=ids/titles/counts count_only=yes |
| `pipelines` | list of text |  | **Pipelines.** One per line: group/project [ref]. The latest finished pipeline on the ref (default: the project's default branch) |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: id, priority, age; titles adds the title; counts: only per queue |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: a ticket somebody is assigned to does not flash *Advanced.* |
| `unassigned_after` | string |  | **Unassigned too long after.** e.g. 4h or 1d; empty: off *Advanced.* |
| `show_assignee` | boolean | `false` | **Show the assignee.** *Advanced.* |
| `priority_map` | list of text |  | **Priority labels.** One per line: label = p1 (p1 to p5); adds to the defaults (P1, priority::1, severity::1 = p1; P2, priority::2 ... = p2 ...). Incidents use their own severity *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.p1` | `ok` / `info` / `warn` / `crit` | `"crit"` | **priority p1.** |
| `severity.p2` | `ok` / `info` / `warn` / `crit` | `"warn"` | **priority p2.** |
| `severity.unassigned_long` | `ok` / `info` / `warn` / `crit` | `"warn"` | **unassigned for too long.** |
| `severity.ci_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` | **pipeline failed.** |
| `severity.ci_cancelled` | `ok` / `info` / `warn` / `crit` | `"info"` | **pipeline cancelled.** |
| `severity.token_expiry` | `ok` / `info` / `warn` / `crit` | `"warn"` | **token expires within 14 days.** |
| `severity.sla_breached` | `ok` / `info` / `warn` / `crit` | `"crit"` | **past the due date (due_date_as_sla).** |
| `severity.sla_risk` | `ok` / `info` / `warn` / `crit` | `"warn"` | **due today (due_date_as_sla).** |
| `in_progress_labels` | list of text |  | **In-progress labels.** One label per line (case-insensitive), e.g. workflow::in progress: a ticket carrying one has the state in progress and counts as acknowledged like an assigned one *Advanced.* |
| `due_date_as_sla` | boolean | `false` | **Due date as SLA.** An issue due today is SLA at risk, one past the end of its due day (server time zone) SLA breached *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Project or group access token (role Reporter, scope read_api) or a personal access token with read_api; optional for public projects | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Queues

One line per queue: `name | options | filters`. The filters are a query string of GitLab's own parameters. It needs a
scope, `group=<path>` or `project=<path>` (nested groups: `example-group/sub`), and may carry only these filter names:
`labels`, `not[labels]`, `milestone`, `assignee_username`, `assignee_id` (`None` = unassigned), `author_username`,
`reviewer_username`, `issue_type`, `severity`, `search`, `in`, `confidential`, `created_after`, `created_before`,
`updated_after`, `updated_before`, `target_branch`, `source_branch`, `wip`, `draft`, `environment`. Any other name fails
the line when the source is saved.

```
incidents | title=Incidents warn=5 | group=example-group&issue_type=incident&labels=prod
bugs      | title=Bugs oldest=2d   | project=example-group/app&labels=bug,priority::1
reviews   | title=Review kind=pr   | group=example-group&reviewer_username=someone
```

`kind=pr` in the options reads merge requests (`/merge_requests`) instead of issues; their ids are
`example-group/app!17`, issues are `example-group/app#42`. Draft merge requests are left out (`wip=no` is added)
unless the query contains `wip` or `draft`. The other line options (`title`, `max` 1 to 100, `warn`, `crit`, `oldest`,
`show`, `count_only`) are the same as for `github`; a ticket in two queues is listed once, under the first. Items
`ticket/<project>#<n>` / `pr/<project>!<n>` per listed ticket and `queue/<name>` per queue; the facts
(`<queue>_open`, `_p1`, `_unassigned`, `_oldest_age`, `_more`, `_history` ...) are those of `github`.

The open count is the `X-Total` header of the list answer. GitLab omits it above 10,000 rows: the plugin then uses
`GET .../issues_statistics` for issues; for merge requests the count is then the rows read. A project or group that
cannot be read (404, or 403) makes that queue unknown, with the path in the message, and the other queues keep working.

## Priority

Incidents carry GitLab's own severity: `CRITICAL` = p1, `HIGH` = p2, `MEDIUM` = p3, `LOW` = p4, `UNKNOWN` = none. Labels
are mapped with `priority_map` (lines `label = p1`, case-insensitive) over these defaults: `P0`, `P1`, `priority::1`,
`severity::1`, `priority::critical` = p1; `P2`, `priority::2`, `severity::2`, `priority::high` = p2; `P3`, `priority::3`,
`severity::3`, `priority::medium` = p3; `P4`, `priority::4`, `severity::4`, `priority::low` = p4. The most urgent of
severity and labels wins. A ticket with an assignee has the state `assigned` and counts as acknowledged upstream (it does
not flash) unless `acked_when` is `never`. GitLab has no "in progress" state: list the labels that mean it in
`in_progress_labels` (case-insensitive, e.g. `workflow::in progress`); a ticket carrying one has the state `in_progress`
and counts as acknowledged like an assigned one. Use `oldest=` and `unassigned_after` for timing.

With `due_date_as_sla` on, an issue's `due_date` (a date without a time, read in the server's time zone) works as a
service level: due today is `sla_risk` (warn), past the end of its due day is `sla_breached` (crit). A ticket with a
service level at stake flashes even when assigned or in progress. Merge requests have no due date. Not built: the paid
tiers' incident SLA timer (GraphQL only).

## Pipelines

`pipelines` lines: `group/project [ref]` (without a ref, the project's default branch: one `GET /projects/{id}`,
looked up again hourly). The latest **finished** pipeline on the ref (`GET /projects/{id}/pipelines?scope=finished`):
`failed` is `ci_failed` (warn), `canceled`, `skipped` and `manual` are `ci_cancelled` (info), `success` is ok; a pipeline
still running or pending does not hide the last result. Item `run/<project>/pipeline@<ref>`; facts `runs_failed` and
`runs_total`. A project that cannot be read gives an unknown item for that line only; a ref with no finished pipeline
gives an info item with the result `none`.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Ticket with priority p1 | crit (`p1`) |
| Ticket with priority p2 | warn (`p2`) |
| Other tickets | info |
| Unassigned longer than `unassigned_after` | warn (`unassigned_long`) |
| Queue open count at `warn=` / `crit=`, or oldest ticket past `oldest=` | warn / crit |
| Last pipeline failed / cancelled | warn (`ci_failed`) / info (`ci_cancelled`) |
| Token expires within 14 days | warn (`token_expiry`) |
| A project or group GitLab does not show to this token (404, 403), or a filter value GitLab refuses (400) | that queue or pipeline line is unknown, the others keep working |
| Token rejected (401) | `auth failed`, not retried quickly |
| Rate limit (429, `Retry-After`, or `RateLimit-Remaining: 0`) | not an error: the last picture stays (fact `rate_limited`) for 3 intervals, then the source fails |

## Privacy

`show: ids` (default) keeps only the id, priority, state and age; `titles` adds the title cut to 80 characters;
`counts` creates no ticket items. GitLab's REST answer always contains titles, descriptions and users (no field
selection), so "not requested" cannot hold for this source: the plugin drops everything it does not need before building
anything and never logs a response. Assignee names only with `show_assignee`.

## Widgets

`tickets`, `queues`, `tiles`, `runs` and `problems`, the same as for [`github`](github.md#widgets) (the `runs` widget
shows the project in REPO and `pipeline` in WORKFLOW). All render from 40x8.

## Request rate

Per poll (default every 60 seconds): one `GET` list request per queue (plus one `issues_statistics` when `X-Total` is
missing) and one `GET /projects/{id}/pipelines` per `pipelines` line. Limits depend on the plan and, on self-managed
instances, on the administrator; there is no fixed budget in the plugin. `429` with `Retry-After`, and `RateLimit-Reset`
when no requests are left, are honoured. Test uses `GET /personal_access_tokens/self` (scopes, expiry), then reads one row of every queue and pipelines line and names any project or query GitLab does not answer.
