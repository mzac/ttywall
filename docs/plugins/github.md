# GitHub plugin (`github`)

Shows what is open on GitHub next to the monitoring sources: issues and pull requests that match search queries (one
queue per query) and the latest GitHub Actions result per workflow. Read-only: only `GET` requests to a closed list of
paths. It also works against GitHub Enterprise Server (`url: https://github.example.com/api/v3`).

## The account to create

A **fine-grained personal access token**, limited to the repositories you want on the wall, with repository
permissions **Issues: read**, **Pull requests: read** and (only when `actions` is used) **Actions: read**; Metadata
read is implied. Such a token cannot write. For public repositories only, a token with no permissions works, or no
token at all (the search limit is then 10 requests a minute instead of 30). Give it as the secret `token`.

Do not use a classic token for private repositories: its `repo` scope is read **and write**.

When GitHub reports the token's expiry (header `github-authentication-token-expiration`, read as
`YYYY-MM-DD HH:MM:SS UTC`, with a `+hhmm` offset, or ISO 8601), the item `token/expiry`
turns warn 14 days before it ends. Not supported: GitHub App installation tokens, Projects fields, Dependabot and
code scanning alerts.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` | string (uri) | `"https://api.github.com"` | **API URL.** https://api.github.com, or https://github.example.com/api/v3 for GitHub Enterprise Server |
| `queues` | list of text |  | **Queues.** One per line: name / options / GitHub search query, e.g. reviews / title="Review" kind=pr / is:pr is:open review:required org:example-org. Options: title max (1-100) warn crit oldest=4h kind=ticket/pr show=ids/titles/counts count_only=yes |
| `actions` | list of text |  | **Actions runs.** One per line: owner/repo [branch] [workflow file]. The latest completed run per workflow on the branch (default: the repository's default branch) |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: id, priority, age; titles adds the title; counts: only per queue |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: a ticket somebody is assigned to does not flash *Advanced.* |
| `unassigned_after` | string |  | **Unassigned too long after.** e.g. 4h or 1d; empty: off *Advanced.* |
| `show_assignee` | boolean | `false` | **Show the assignee.** *Advanced.* |
| `priority_map` | list of text |  | **Priority labels.** One per line: label = p1 (p1 to p5); adds to the defaults (P0, P1, priority: critical, sev1 = p1; P2, priority: high, sev2 = p2 ...) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.p1` | `ok` / `info` / `warn` / `crit` | `"crit"` | **priority p1.** |
| `severity.p2` | `ok` / `info` / `warn` / `crit` | `"warn"` | **priority p2.** |
| `severity.unassigned_long` | `ok` / `info` / `warn` / `crit` | `"warn"` | **unassigned for too long.** |
| `severity.ci_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` | **run failed.** |
| `severity.ci_cancelled` | `ok` / `info` / `warn` / `crit` | `"info"` | **run cancelled.** |
| `severity.token_expiry` | `ok` / `info` / `warn` / `crit` | `"warn"` | **token expires within 14 days.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Fine-grained personal access token, read only (Issues, Pull requests, Actions: read); optional for public repositories | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Queues

One line per queue: `name | options | query`. The query is GitHub search syntax and is sent only as the `q` parameter
of `GET /search/issues`, oldest first:

```
incidents | title=Incidents warn=5 | is:issue is:open label:incident org:example-org
reviews   | title=Review kind=pr oldest=4h | is:pr is:open review:required repo:example-org/app
```

Line options: `title`, `max` (1 to 100, default 25), `warn` / `crit` (open count), `oldest` (such as `4h`), `kind`
(`ticket` or `pr`, default from the query), `show` (`ids`, `titles`, `counts`; a queue may be stricter than the
source, never looser), `count_only=yes` (only the count, one row requested). At most 20 queues. Pull request queries
get `draft:false` added unless the query contains `draft:`. A ticket matching two queues is listed once, under the first.

An item `ticket/<owner>/<repo>#<n>` (or `pr/...`) per listed ticket and an item `queue/<name>` per queue. Only the
first page of results is read, so counts of priorities, unassigned and the oldest age cover the listed tickets; the
open count (`<queue>_open`) is GitHub's `total_count`, and `<queue>_truncated` is 1 when more matched than were listed.
`<queue>_more` is how many matched but were not listed (not set for `count_only` or `show: counts`), and
`<queue>_history` is the last 48 open counts, one per poll, for a sparkline (kept in memory: it starts again when
ttywall restarts).

## Priority

GitHub has no priority. Labels are mapped with `priority_map` (lines `label = p1`, case-insensitive; the most urgent
label wins) over these defaults: `P0`, `P1`, `priority: critical`, `sev1` = p1; `P2`, `priority: high`, `sev2` = p2;
`P3`, `priority: medium`, `sev3` = p3; `P4`, `priority: low`, `sev4` = p4. A ticket without a mapped label has no
priority and is `info`. A ticket with an assignee has the state `assigned` and counts as acknowledged upstream (it does
not flash) unless `acked_when` is `never`. GitHub has no SLA: use `oldest=` and `unassigned_after` instead.

## Actions runs

`actions` lines: `owner/repo [branch] [workflow file]` (without a branch, the repository's default branch is used: one `GET /repos/{owner}/{repo}` per repository, looked up again hourly so a renamed default branch is followed, `main` if it cannot be read). The latest completed run per
workflow on that branch (from the newest 100 runs): `failure`, `timed_out` and `startup_failure` are `ci_failed` (warn),
`cancelled` is `ci_cancelled` (info), a run still in progress does not hide the last result. Items
`run/<owner>/<repo>/<file>@<branch>`; facts `runs_failed` (failed runs, whatever severity they map to) and
`runs_total`. A repository that cannot be read (404, or 403 when the token lacks Actions: read for it) gives an unknown
item for that line only. A line naming a workflow file with no completed run among the newest 100 on the branch gives
an info item with the result `none`. Without a workflow file the line also lists every active workflow of the repository from `GET /repos/{owner}/{repo}/actions/workflows` (info, `no completed run`, when it has no run on that branch); if that list cannot be read, only the workflows with runs are shown.

The search budget (20 requests a minute with a token, 8 without) is checked when the source is saved (the web interface knows whether a token is stored, so an anonymous source over 8 is refused there) and again when it polls against the real one.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Ticket with priority p1 | crit (`p1`) |
| Ticket with priority p2 | warn (`p2`) |
| Other tickets | info |
| Unassigned longer than `unassigned_after` | warn (`unassigned_long`) |
| Queue open count at `warn=` / `crit=`, or oldest ticket past `oldest=` | warn / crit |
| Last Actions run failed / cancelled | warn (`ci_failed`) / info (`ci_cancelled`) |
| Token expires within 14 days | warn (`token_expiry`) |
| A search query GitHub rejects (422) | that queue is unknown, the others keep working |
| Token rejected (401, or a 403 on search, `/user` or `/rate_limit` that is not a rate limit) | `auth failed`, not retried quickly |
| Rate limit (403/429 with `retry-after`, or no requests left) | not an error: the last picture stays (marked by fact `rate_limited`) for 3 intervals, then the source fails |

## Privacy

`show: ids` (default) keeps only the id (`owner/repo#42`), priority, state and age; `titles` adds the title cut to 80
characters; `counts` creates no ticket items. GitHub's search always returns titles, bodies and users in its answer
(there is no field selection), so "not requested" cannot hold for this source: the plugin drops everything it does not
need before building anything and never logs a response. Assignee names only with `show_assignee`.

## Widgets

| Widget | Shows |
|---|---|
| `tickets` | Table of tickets and pull requests: ID, PRI, AGE, TITLE, QUEUE, STATE, ASSIGNEE (narrow: ID, PRI, AGE first). Box options `queue`, `max`, `sort` (`severity`/`age`), `only` (`all`/`problems`/`unassigned`). With `only: all`, a last row `+N more` counts what the search found beyond the queue's `max` plus the rows the box has no room for |
| `queues` | One row per queue: open, P1, P2, P3+, unassigned, oldest. Box option `max` |
| `tiles` | One tile per queue: the open count (big digits when the box is tall), coloured by the queue's severity, with P1 count in the label and the history as a sparkline. Box options `queue`, `max`, `size` (`auto`/`small`/`big`), `note` (`true`: a line with the unassigned count and the oldest age, in tiles four rows or taller). The history is kept over a restart of ttywall |
| `runs` | REPO, WORKFLOW, BRANCH, RESULT, AGE. Box options `max`, `only_problems` |
| `problems` | The problems of this source |

All render from 40x8.

## Request rate

Per poll (default every 60 seconds): one `GET /search/issues` per queue (GitHub allows 30 search requests a minute per
token, 10 without one) and one `GET /repos/{owner}/{repo}/actions/runs` per `actions` line (5000 requests an hour,
sent with `If-None-Match`: a 304 does not count). The source refuses to poll when the queues need more than 20 search
requests a minute (8 without a token): raise the interval or drop queues. The `retry-after` and `x-ratelimit-reset`
headers are honoured. Test uses `GET /user` and `GET /rate_limit` (GitHub Enterprise Server with rate limiting off answers 404 there: Test
then says "no rate limit reported").
