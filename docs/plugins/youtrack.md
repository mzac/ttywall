# YouTrack plugin (`youtrack`)

Shows the unresolved issues of JetBrains YouTrack (Cloud or self-hosted) next to the monitoring sources, one queue per
search query. Read-only: the only request is `GET <url>/api/issues`. Built on the shared ticketing base of the
[`github`](github.md) plugin: the same widgets, privacy modes and severity mapping. Not yet tested against a real
YouTrack.

## The account to create

A dedicated user whose role in the projects shown allows **Read Issue** and nothing that writes, and a **permanent
token** of that user (Profile > Account Security). Give it as the secret `token`; it is sent as
`Authorization: Bearer ...` to the configured `url` only (redirects are not followed). A permanent token carries the
user's permissions, so the role is what makes it read-only.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Server URL.** The address of YouTrack, e.g. https://youtrack.example.com (with the path, if it is served under one: https://example.com/youtrack) |
| `queues` * | list of text |  | **Queues.** One per line: name / options / YouTrack search query with #Unresolved, e.g. net / title=Network / project: NET #Unresolved. Options: title max (1-100) warn crit oldest=4h show=ids/titles/counts count_only=yes |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: id, priority, age; titles adds the title; counts: only per queue |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: a ticket somebody is assigned to does not flash *Advanced.* |
| `unassigned_after` | string |  | **Unassigned too long after.** e.g. 4h or 1d; empty: off *Advanced.* |
| `show_assignee` | boolean | `false` | **Show the assignee.** *Advanced.* |
| `priority_map` | list of text |  | **Priority values.** One per line: value = p1 (p1 to p5); adds to the defaults (Show-stopper, Critical = p1; Major = p2; Normal = p3; Minor = p4) *Advanced.* |
| `priority_field` | string | `"Priority"` | **Priority field.** *Advanced.* |
| `state_field` | string | `"State"` | **State field.** *Advanced.* |
| `assignee_field` | string | `"Assignee"` | **Assignee field.** *Advanced.* |
| `in_progress_states` | list of text |  | **In-progress states.** One per line (case-insensitive); empty: In Progress *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.p1` | `ok` / `info` / `warn` / `crit` | `"crit"` | **priority p1.** |
| `severity.p2` | `ok` / `info` / `warn` / `crit` | `"warn"` | **priority p2.** |
| `severity.unassigned_long` | `ok` / `info` / `warn` / `crit` | `"warn"` | **unassigned for too long.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Permanent token of a user whose role only reads issues in the projects shown | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Queues

One line per queue: `name | options | query`. The query is a YouTrack search query, sent as it is. It **must contain
`#Unresolved`**, so that only open issues are read. Put parentheses around an `or`, so that `#Unresolved` applies to all of
it; a resolved issue the server answers anyway is dropped.

```
net  | title=Network warn=20 oldest=2d | project: NET #Unresolved
crit | title=Critical                  | #Unresolved Priority: Critical
```

The line options are `title`, `max` (1 to 100), `warn`, `crit`, `oldest`, `show`, `count_only`; YouTrack has no pull
requests, so there is no `kind=pr`. At most 500 issues are read per queue: the open count stops at 500, and narrow the
query if a queue is that long. Of the issues read, the `max` most severe (then oldest) are listed.

## Priority and state

Priority, State and Assignee are custom fields whose names a site can change: set `priority_field`, `state_field` and
`assignee_field` if yours differ. Priority values are mapped with `priority_map` (lines `value = p1`,
case-insensitive) over the defaults `Show-stopper`, `Critical` = p1; `Major` = p2; `Normal` = p3; `Minor` = p4. An issue
in one of `in_progress_states` (default `In Progress`) has the state `in_progress`. Assigned and in-progress issues
count as acknowledged upstream (they do not flash) unless `acked_when` is `never`.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Issue with priority p1 | crit (`p1`) |
| Issue with priority p2 | warn (`p2`) |
| Other issues | info |
| Unassigned longer than `unassigned_after` | warn (`unassigned_long`) |
| Queue open count at `warn=` / `crit=`, or oldest unassigned issue past `oldest=` | warn / crit |
| A refused query (400) or a refused search (403) | that queue is unknown, the others keep working |
| Token rejected (401) | `auth failed`, not retried quickly |
| Rate limit (429) | not an error: the last picture stays (fact `rate_limited`) for 3 intervals, then the source fails |

## Privacy

`show: ids` (default) keeps only the id, priority, state and age, and does not ask for the summary; `titles` adds it,
cut to 80 characters; `counts` creates no ticket items. Descriptions and comments are never asked for, and only the
priority, state and assignee custom fields are. YouTrack answers the assignee's name with that field even when
`show_assignee` is off; the plugin then drops it.

## Widgets

`tickets`, `queues`, `tiles` and `problems`, the same as for [`github`](github.md#widgets). All render from 40x8.

## Request rate

One `GET /api/issues` per queue per poll (default every 60 seconds). Test asks for one row of every queue.
