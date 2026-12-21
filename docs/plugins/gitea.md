# Gitea / Forgejo plugin (`gitea`)

Shows what is open on a Gitea or Forgejo server (self-hosted, or Codeberg) next to the monitoring sources: issues and
pull requests that match filters (one queue per line) and the latest Actions run per repository and branch. Read-only:
only `GET` requests to a closed list of paths under `/api/v1`. Built on the shared ticketing base of the
[`github`](github.md) plugin: the same widgets, privacy modes and severity mapping.

## The account to create

An **access token** (Settings > Applications) of a dedicated user with the scopes **`read:issue`** and
**`read:repository`** and nothing that writes. Give it as the secret `token`; it is sent as `Authorization: token ...`
only to the configured `url`: a redirect to another host is not followed. For public repositories the token is
optional. Gitea does not tell a token its own scopes, so Test cannot warn about a token that may write: keep it
read-only when you create it. The token's expiry is not available through the API either, so there is no expiry item.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Server URL.** The address of the Gitea or Forgejo server, e.g. https://git.example.com (https://codeberg.org for Codeberg) |
| `queues` | list of text |  | **Queues.** One per line: name / options / filters, e.g. bugs / title=Bugs / owner=example-org&labels=bug (repo=example-org/app for one repository; kind=pr in the options for pull requests). Options: title max (1-50) warn crit oldest=4h kind=ticket/pr show=ids/titles/counts count_only=yes |
| `actions` | list of text |  | **Actions runs.** One per line: owner/repo [branch]. The latest finished run on the branch (default: the repository's default branch) |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: id, priority, age; titles adds the title; counts: only per queue |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: a ticket somebody is assigned to does not flash *Advanced.* |
| `unassigned_after` | string |  | **Unassigned too long after.** e.g. 4h or 1d; empty: off *Advanced.* |
| `show_assignee` | boolean | `false` | **Show the assignee.** *Advanced.* |
| `priority_map` | list of text |  | **Priority labels.** One per line: label = p1 (p1 to p5); adds to the defaults (P1, priority/critical = p1; P2, priority/high = p2 ...) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.p1` | `ok` / `info` / `warn` / `crit` | `"crit"` | **priority p1.** |
| `severity.p2` | `ok` / `info` / `warn` / `crit` | `"warn"` | **priority p2.** |
| `severity.unassigned_long` | `ok` / `info` / `warn` / `crit` | `"warn"` | **unassigned for too long.** |
| `severity.ci_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` | **run failed.** |
| `severity.ci_cancelled` | `ok` / `info` / `warn` / `crit` | `"info"` | **run cancelled.** |
| `in_progress_labels` | list of text |  | **In-progress labels.** One label per line (case-insensitive), e.g. status/in-progress: a ticket carrying one has the state in progress and counts as acknowledged like an assigned one *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Access token with read:issue and read:repository (nothing that writes); optional for public repositories | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Queues

One line per queue: `name | options | filters`. The filters are a query string of the server's own parameters. It needs
a scope, `owner=<user or organisation>` (the issue search over everything that owner has and the token can read) or
`repo=<owner/repo>` (one repository), and may carry only these filter names: `labels` (names, comma separated),
`milestones`, `q`, `since`, `before`, `created_by`, `assigned_by`, `mentioned_by`, `assigned`, `created`, `mentioned`,
`review_requested`, `reviewed`. Which of them apply depends on the scope: `assigned`, `created`, `mentioned`,
`review_requested` and `reviewed` (each `true`, relative to the token's user) only with `owner=`; `created_by`,
`assigned_by` and `mentioned_by` (a user name) only with `repo=`. The server would silently ignore a filter it does not
know for that request and list more than asked for, so any other name, or one in the wrong scope, fails the line when
the source is saved.

```
bugs    | title=Bugs oldest=2d | owner=example-org&labels=bug
backlog | title=Backlog        | repo=example-org/app&labels=priority/high
reviews | title=Review kind=pr | owner=example-org&review_requested=true
```

`kind=pr` in the options lists pull requests (`type=pulls`) instead of issues. Ids are `example-org/app#42` for both.
Draft pull requests are left out of the list (the open count still includes them). The other line options (`title`,
`max` 1 to 50, `warn`, `crit`, `oldest`, `show`, `count_only`) are the same as for `github`; a ticket in two queues is
listed once, under the first. Items `ticket/<repo>#<n>` / `pr/<repo>#<n>` per listed ticket and `queue/<name>` per
queue; the facts (`<queue>_open`, `_p1`, `_unassigned`, `_oldest_age`, `_more`, `_history` ...) are those of `github`.

The open count is the `X-Total-Count` header of the list answer. The server lists the newest tickets first and has no
sort option: when a queue has more tickets than `max`, the newest `max` are listed (sorted oldest first), so use
`warn=`, `crit=` and narrower filters rather than relying on `oldest=` for a long backlog. A repository or owner that
cannot be read (404, or 403) makes that queue unknown, with the path in the message; the other queues keep working.

## Priority

Gitea has no priority field: labels are mapped with `priority_map` (lines `label = p1`, case-insensitive) over these
defaults: `P0`, `P1`, `priority/critical`, `priority: critical`, `priority/p1` = p1; `P2`, `priority/high`, ... = p2;
`P3`, `priority/medium` = p3; `P4`, `priority/low` = p4. A ticket with an assignee has the state `assigned` and counts
as acknowledged upstream (it does not flash) unless `acked_when` is `never`. List the labels that mean "somebody works
on it" in `in_progress_labels`; such a ticket has the state `in_progress` and counts as acknowledged too. Use `oldest=`
and `unassigned_after` for timing.

## Actions runs

`actions` lines: `owner/repo [branch]` (without a branch, the repository's default branch, looked up again hourly).
The latest **finished** run on the branch: `GET /repos/{owner}/{repo}/actions/runs` (Gitea 1.25 and later, filtered
by branch on the server; Forgejo 12 and later, filtered by branch here), and where a server answers 404 for that
(Gitea 1.23 and 1.24, Forgejo 8 to 11), `.../actions/tasks`, which lists jobs: the jobs of one run are taken together
(the newest attempt of each job counts), so one failed job makes the run a failure. Only the newest 50 runs (or jobs)
of the repository are read, so a branch with little activity next to busy ones may show `none`. `failure` is
`ci_failed` (warn), `cancelled`, and a run whose jobs were all skipped, is `ci_cancelled` (info), `success` is ok; a
run still running or waiting does not hide the last result. Item `run/<repo>/actions@<branch>`; facts `runs_failed`
and `runs_total`. A repository that cannot be read, or a server without either list (older than Gitea 1.23 /
Forgejo 8, or Actions turned off for the repository), gives an unknown item for that line only; a branch with no
finished run gives an info item with the result `none`. Run titles are never kept.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Ticket with priority p1 | crit (`p1`) |
| Ticket with priority p2 | warn (`p2`) |
| Other tickets | info |
| Unassigned longer than `unassigned_after` | warn (`unassigned_long`) |
| Queue open count at `warn=` / `crit=`, or oldest listed ticket past `oldest=` | warn / crit |
| Last Actions run failed / cancelled | warn (`ci_failed`) / info (`ci_cancelled`) |
| A repository or owner the server does not show to this token (404, 403), or a refused filter (400, 422) | that queue or actions line is unknown, the others keep working |
| Token rejected (401) | `auth failed`, not retried quickly |
| Rate limit (429, `Retry-After`) | not an error: the last picture stays (fact `rate_limited`) for 3 intervals, then the source fails |

## Privacy

`show: ids` (default) keeps only the id, priority, state and age; `titles` adds the title cut to 80 characters;
`counts` creates no ticket items. The server's answer always contains titles, bodies and users (no field selection), so
"not requested" cannot hold for this source: the plugin drops everything it does not need before building anything and
never logs a response. Assignee names only with `show_assignee`.

## Widgets

`tickets`, `queues`, `tiles`, `runs` and `problems`, the same as for [`github`](github.md#widgets) (the `runs` widget
shows the repository in REPO and `actions` in WORKFLOW). All render from 40x8.

## Request rate

Per poll (default every 60 seconds): one `GET` list request per queue and one or two `GET` requests per `actions`
line. Gitea and Forgejo have no rate limit by default; an administrator may set one, and `429` with `Retry-After` is
honoured. Test reads `GET /version`, then one row of every queue and the repository of every `actions` line, and names
any that the server does not answer.
