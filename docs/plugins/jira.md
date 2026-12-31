# Jira plugin (`jira`)

Shows open Jira and Jira Service Management (JSM) issues next to the monitoring sources: one queue per JQL search,
the priority as severity, and, for JSM, the state of the SLA clocks. Works with Jira Cloud and Jira Data Center /
Server. Read-only: a closed list of paths, `GET` for the search and `myself` and, on Cloud, one `POST` to
`/rest/api/3/search/approximate-count`, which only counts the issues of a query. With SLA field names it also `GET`s the
field list.

## The account to create

A service account that can only browse the projects you want on the wall (permission **Browse projects**; for JSM
queues also being an agent of the service project so the SLA fields are visible). It never writes.

- **Cloud** (`flavour: cloud`, the default): the account's email in `email`, an API token (id.atlassian.com, Security,
  API tokens) as the secret `token`. Sent as basic auth.
- **Data Center** (`flavour: datacenter`): a personal access token of the account as the secret `token`. Sent as a
  bearer token. No email.

The URL is the base: `https://example.atlassian.net` or `https://jira.example.com` (with a context path if you have
one, e.g. `https://example.com/jira`). An API token with scopes (it needs `read:jira-work`) works only through
Atlassian's gateway: give `https://api.atlassian.com/ex/jira/<cloud id>` as the URL (not yet tried against a real
site).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Jira URL.** https://example.atlassian.net (Cloud) or https://jira.example.com (Data Center) |
| `flavour` | `cloud` / `datacenter` | `"cloud"` | **Edition.** cloud: email + API token (basic auth); datacenter: personal access token (bearer) |
| `email` | string |  | **Account email.** Cloud only: the account the API token belongs to |
| `queues` | list of text |  | **Queues.** One per line: name / options / JQL, e.g. incidents / title=Incidents warn=5 / project = OPS AND statusCategory != Done. Options: title max (1-100) warn crit oldest=4h show=ids/titles/counts count_only=yes. ORDER BY created ASC is added when the JQL has no ORDER BY |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: key, priority, age; titles adds the summary (only then requested); counts: only per queue |
| `sla_fields` | list of text |  | **SLA fields.** Jira Service Management: one SLA field per line, by name (Time to resolution) or by custom field id (customfield_10030). A breached SLA counts as a problem, one close to breaching as a warning |
| `sla_warn_within` | string | `"30m"` | **SLA at risk within.** e.g. 30m or 2h *Advanced.* |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: an issue somebody is assigned to does not flash (not when its SLA is at stake) *Advanced.* |
| `on_hold_statuses` | list of text |  | **On-hold statuses.** One status name per line (Waiting for customer). An issue in one of them counts as acknowledged and its SLA is not judged *Advanced.* |
| `unassigned_after` | string |  | **Unassigned too long after.** e.g. 4h or 1d; empty: off *Advanced.* |
| `show_assignee` | boolean | `false` | **Show the assignee.** *Advanced.* |
| `priority_map` | list of text |  | **Priority names.** One per line: Jira priority name = p1 (p1 to p5); adds to the defaults (Highest, Blocker, Critical = p1; High, Major = p2; Medium = p3; Low, Minor = p4; Lowest, Trivial = p5) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.p1` | `ok` / `info` / `warn` / `crit` | `"crit"` | **priority p1.** |
| `severity.p2` | `ok` / `info` / `warn` / `crit` | `"warn"` | **priority p2.** |
| `severity.unassigned_long` | `ok` / `info` / `warn` / `crit` | `"warn"` | **unassigned for too long.** |
| `severity.sla_breached` | `ok` / `info` / `warn` / `crit` | `"crit"` | **SLA breached.** |
| `severity.sla_risk` | `ok` / `info` / `warn` / `crit` | `"warn"` | **SLA at risk.** |
| `severity.token_expiry` | `ok` / `info` / `warn` / `crit` | `"warn"` | **token expires within 14 days.** |
| `group_by` | `project` / `component` / `issuetype` | `"project"` | **Group by.** What the group shown with each issue is: the project key, its components or its issue type *Advanced.* |
| `token_expires` | string |  | **Token expires on.** YYYY-MM-DD, as shown when you created the token (Jira does not tell). An item warns 14 days before *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Cloud: an API token of the account in `email`; Data Center: a personal access token. The account needs only Browse projects (read) | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Queues

One line per queue: `name | options | JQL`. The JQL is sent only as the `jql` parameter of a search:

```
incidents | title=Incidents warn=5 | project = OPS AND statusCategory != Done AND priority in (Highest, High)
desk      | title="Service desk" oldest=4h | project = HELP AND resolution = Unresolved
```

Line options: `title`, `max` (1 to 100, default 25), `warn` / `crit` (open count), `oldest` (such as `4h`, the oldest
unassigned issue), `show` (`ids`, `titles`, `counts`; a queue may be stricter than the source, never looser),
`count_only=yes`. At most 20 queues. `ORDER BY created ASC` is added when the JQL has no `ORDER BY`, so the oldest
come first. Jira Cloud refuses unbounded JQL (a query with only an `ORDER BY`): that queue becomes unknown, the others
keep working. An issue in two queues is listed once, under the first.

Items `ticket/<KEY>` per listed issue and `queue/<name>` per queue; facts as for the other ticketing sources
(`<queue>_open`, `_p1`..`_p5`, `_unassigned`, `_oldest_age`, `_truncated`, `_more`, `_history`; totals `open`, `p1`,
`unassigned`, `queues`, `queues_failed`).

**Counting.** Data Center answers a `total`. The current Cloud search (`/rest/api/3/search/jql`) has none, so when a
queue has more issues than its first page (100), or is `count_only`, ttywall asks Cloud for the approximate count
(`POST /rest/api/3/search/approximate-count` with the JQL, without its `ORDER BY`); the fact `<queue>_approximate` is 1.
If the site does not answer that request, ttywall pages with `nextPageToken` up to 500 issues instead; when more exist
the fact `<queue>_capped` is 1 and the open count is "500 or more".

## Group and token expiry

`group_by` chooses the group shown with each issue: `project` (default, the key), `component` (all component names) or
`issuetype`.

Jira does not tell a client when its token expires, so enter the date in `token_expires` (`YYYY-MM-DD`, the last day
the token is valid, UTC; in a YAML file put it in quotes). The item `token/expiry` is then listed, a problem (`severity.token_expiry`, default warn) from
14 days before and after it has passed. Change the date when you replace the token.

## Priority

Jira's priority name is mapped (case-insensitive) over these defaults: Highest, Blocker, Critical, Urgent = p1; High,
Major = p2; Medium, Normal = p3; Low, Minor = p4; Lowest, Trivial = p5. Add or change names with `priority_map` (lines
`Name = p1`). An issue without a mapped priority has none and is `info`. An assigned issue is acknowledged upstream (does
not flash) unless `acked_when` is `never` or its SLA is at stake.

## SLA (Jira Service Management)

JSM exposes each SLA as a custom field on the request. Name the fields in `sla_fields`, one per line: the field name as
Jira shows it (`Time to resolution`; case does not matter) or its id (`customfield_10030`). Names are looked up in
Jira's field list (`GET /rest/api/{2,3}/field`), which is read only when a name is configured and kept for an hour; where
several fields share a name, the SLA fields are used. If a later read of the list fails, the fields found before stay in
use. A name that is no SLA field, or that the account cannot see (or a field list it may not read), is left out, the fact `sla_fields_missing` counts such names and Test lists them. For each listed issue the running
cycle of every field is read: **breached** (or a negative remaining time) is `sla_breached` (crit), a remaining time of
`sla_warn_within` (default 30m) or less is `sla_risk` (warn). A paused clock and cycles already finished are not
problems. The worst field wins. Label `sla` (`breached` / `risk`) on the item, detail text "SLA breached", facts
`sla_breached` and `sla_risk` (issues among the listed ones). Only issues that are listed (up to `max`) become items
and flash, so keep `max` large enough for the SLA queue.

Per queue the facts `<queue>_sla_breached` and `<queue>_sla_risk` count the whole queue. When every issue of the queue was
read, they come from those issues. Otherwise (more issues than `max`, or `count_only`) Jira counts them with the JSM SLA
functions (`cf[10030] = breached()`, `running()`, `paused()`, `remaining("30m")`), so a queue's count can be higher than
the source totals. That is one query, and a second one when the first finds something (Cloud: the approximate count,
Data Center: a search for the total only). If Jira refuses it (the account is no agent, or an `on_hold_statuses` name
does not exist in Jira), the queue is not asked again for an hour; a listed queue then counts its listed issues only and
a `count_only` queue has no SLA facts. After a failed request (timeout, server error, rate limit) the last counts are
kept for up to an hour and the queue is asked again after 5 minutes. These queries are not yet tried against a real site.

Issues in a status named in `on_hold_statuses` (e.g. Waiting for customer; case does
not matter) count as acknowledged even with `acked_when: never`, their SLA is not judged, and they carry the label
`state: on_hold` and "on hold" in the detail. A failed queue gets no per-queue SLA facts. Without `sla_fields` nothing about SLAs is requested.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Issue with priority p1 / p2 | crit (`p1`) / warn (`p2`) |
| Other issues | info |
| SLA breached / at risk | crit (`sla_breached`) / warn (`sla_risk`) |
| Unassigned longer than `unassigned_after` | warn (`unassigned_long`) |
| `token_expires` within 14 days or past | warn (`token_expiry`) |
| Queue open count at `warn=` / `crit=`, or oldest unassigned past `oldest=` | warn / crit |
| A JQL Jira rejects (400) | that queue is unknown, the others keep working |
| Credentials rejected (401, 403) | `auth failed`, not retried quickly |
| Rate limited (429) | the last answer is kept (fact `rate_limited` 1) for up to three intervals and nothing is asked before `Retry-After`; after that the poll fails and is retried with back-off |

## Privacy

`show: ids` (default) requests no summary: the search asks only for priority, assignee, created, project and the SLA
fields, so titles and descriptions never leave Jira. `titles` adds the summary cut to 80 characters; `counts` creates no
issue items. Assignee names only with `show_assignee` (Jira sends the `assignee` field as a whole, so without it the name
is dropped on arrival and only "has an assignee" is kept). Test reports only
"credentials accepted", not the account's name.

## Widgets

The shared ticket widgets, as for GitHub:

| Widget | Shows |
|---|---|
| `tickets` | Table of issues: ID, PRI, AGE, TITLE, QUEUE, STATE, ASSIGNEE. Box options `queue`, `max`, `sort` (`severity`/`age`), `only` (`all`/`problems`/`unassigned`) |
| `queues` | One row per queue: open, P1, P2, P3+, unassigned, oldest. Box option `max` |
| `tiles` | One tile per queue with the open count and history sparkline. Box options `queue`, `max`, `size`, `note` (`true`: a line with the unassigned count and the oldest age, in tiles four rows or taller) |
| `problems` | The problems of this source |

All render from 40x8.

## Request rate

Per poll (default every 60 seconds): one `GET` per queue on Data Center; on Cloud one, plus one count `POST` for a queue with more than
100 issues (a `count_only` queue: the `POST` alone). Without the count endpoint up to five pages. With `sla_fields`, one or
two SLA counts for each queue not read in full, and with field names the field list once an hour. Test uses
`GET /rest/api/{2,3}/myself` (and the field list).
