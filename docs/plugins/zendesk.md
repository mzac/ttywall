# Zendesk plugin (`zendesk`)

Shows open Zendesk tickets next to the monitoring sources: one queue per search or view, the priority as severity,
unassigned tickets as unacknowledged. Read-only: only `GET` requests to the ticket search, a view's tickets and
`users/me`. Not yet tried against a real Zendesk account.

## The account and permission to create

Preferred: an OAuth access token with the scope `read`, with `email` left empty (sent as `Authorization: Bearer`).
Alternative: an API token together with `email` of the agent. An API token acts as its agent and can write, so give it
to a dedicated light agent. ttywall only reads with either.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Zendesk URL.** https://example.zendesk.com |
| `email` | string |  | **Agent email (API token only).** Empty: the token is an OAuth access token. Set: it is an API token of this agent (an API token can also write; prefer OAuth) |
| `queues` | list of text |  | **Queues.** One per line: name / options / search or view:ID, e.g. support / title=Support warn=10 / status<solved group:Support. Options: title max (1-100) warn crit oldest=4h show=ids/titles/counts count_only=yes |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: number, priority, age; titles adds the ticket subject; counts: only per queue |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: a ticket with an assignee does not flash *Advanced.* |
| `unassigned_after` | string |  | **Unassigned too long after.** e.g. 4h or 1d; empty: off *Advanced.* |
| `priority_map` | list of text |  | **Priority names.** One per line: Zendesk priority = p1 (p1 to p5); replaces the defaults (urgent = p1, high = p2, normal = p3, low = p4) name by name *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.p1` | `ok` / `info` / `warn` / `crit` | `"crit"` | **priority p1.** |
| `severity.p2` | `ok` / `info` / `warn` / `crit` | `"warn"` | **priority p2.** |
| `severity.unassigned_long` | `ok` / `info` / `warn` / `crit` | `"warn"` | **unassigned for too long.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | An OAuth access token with the scope read (preferred), or, with `email` set, an API token of that agent; it is only used to read | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Queues

One line per queue: `name | options | query`. The query is Zendesk's search syntax, or `view:<id>` for a view (the
way Zendesk teams usually define their queues):

```
support | title=Support warn=10 | status<solved group:Support
triage  | title=Triage oldest=4h | view:360001
```

`type:ticket` is added to every search; another `type:` term is refused (a user search would return people). Line
options: `title`, `max` (1 to 100, default 25), `warn` / `crit` (open count), `oldest`, `show`, `count_only=yes`. At
most 20 queues. Oldest first. The count is the one Zendesk answers (view counts are cached by Zendesk). The priority
and unassigned counts cover the listed tickets only.

## Priority and state

`urgent` = p1, `high` = p2, `normal` = p3, `low` = p4; a ticket without a priority has none. Change with `priority_map`.
A ticket with an assignee counts as acknowledged (`acked_when`); `pending` and `hold` are shown as on hold and do not
flash.

## Privacy

The search cannot limit the fields, so subject and text do arrive at ttywall; they are dropped on arrival. With
`show: ids` (default) only the ticket number, priority, state and age are kept. `titles` keeps the subject cut to 80
characters; `counts` creates no ticket items. No requester, assignee name or group name is ever requested or shown.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Priority p1 / p2 | crit (`p1`) / warn (`p2`) |
| Other tickets | info |
| Unassigned longer than `unassigned_after` | warn (`unassigned_long`) |
| Queue open count at `warn=` / `crit=`, or oldest unassigned past `oldest=` | warn / crit |
| A search Zendesk rejects (400, 422) or a view it does not find | that queue is unknown, the others keep working |
| Credentials rejected (401, 403) | `auth failed`, not retried quickly |

Items `ticket/<number>` per listed ticket and `queue/<name>` per queue; facts as for the other ticketing sources
(`<queue>_open`, `_p1`..`_p5`, `_unassigned`, `_oldest_age`, `_truncated`, `_more`, `_history`; totals `open`, `p1`,
`unassigned`, `queues`, `queues_failed`). A ticket in two queues is listed once, under the first.

## Widgets

The shared ticket widgets (`tickets`, `queues`, `tiles`, `problems`), as for GitHub and Jira; all render from 40x8.

## Request rate

One `GET` per queue per poll (default 60 s); Test uses `GET /api/v2/users/me.json`. A `429` is not an authentication failure: nothing is asked again before `Retry-After`, the last good answer is kept
for three intervals (fact `rate_limited`), then the source counts as failed.

## Not yet

SLA policies (`include=slas`) are not read, and group names are not shown.
