# Zammad plugin (`zammad`)

Shows open Zammad tickets next to the monitoring sources: one queue per search, the priority as severity, unassigned
tickets as unacknowledged. Self-hosted Zammad and Zammad cloud. Read-only: only `GET` requests to the ticket search
and `users/me`.

## The account to create

A dedicated agent user that can see only the groups you want on the wall, with an access token (Profile, Token Access)
holding the permission `ticket.agent`. The token is the secret `token` (sent as `Authorization: Token token=...`). It
is never used to write.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Zammad URL.** https://zammad.example.com |
| `queues` | list of text |  | **Queues.** One per line: name / options / search, e.g. support / title=Support warn=10 / state.name:(new OR open) AND group.name:Support. Options: title max (1-100) warn crit oldest=4h show=ids/titles/counts count_only=yes |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: number, priority, age; titles adds the ticket title; counts: only per queue |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: a ticket with an owner does not flash *Advanced.* |
| `unassigned_after` | string |  | **Unassigned too long after.** e.g. 4h or 1d; empty: off *Advanced.* |
| `show_assignee` | boolean | `false` | **Show the owner.** *Advanced.* |
| `priority_map` | list of text |  | **Priority names.** One per line: Zammad priority name = p1 (p1 to p5); adds to the defaults (1 low = p4, 2 normal = p3, 3 high = p2, 4 very high = p1) *Advanced.* |
| `sla` | boolean | `false` | **Judge the escalation time.** A ticket past its escalation_at (Zammad SLAs) is breached, one close to it at risk *Advanced.* |
| `sla_warn_within` | string | `"1h"` | **Due soon within.** e.g. 30m, 4h or 2d *Advanced.* |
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
| `token` | An access token of a Zammad user (Profile, Token Access) with the permission ticket.agent; it is only used to read | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Queues

One line per queue: `name | options | search`. The search is Zammad's search syntax (Elasticsearch query string) and is
sent only as the `query` parameter of `GET /api/v1/tickets/search`:

```
support | title=Support warn=10 | state.name:(new OR open) AND group.name:Support
sales   | title="Sales desk" oldest=4h | state.name:new AND group.name:Sales
```

Line options: `title`, `max` (1 to 100, default 25), `warn` / `crit` (open count), `oldest` (such as `4h`, the oldest
unassigned ticket), `show`, `count_only=yes`. At most 20 queues. Oldest first. The search has no total: ttywall reads
up to 500 tickets (5 pages of 100) per queue; beyond that the fact `<queue>_capped` is 1 and the count is "500 or
more". Make the search narrower.

## Priority and owner

Zammad's priority name is mapped (case-insensitive): `1 low` = p4, `2 normal` = p3, `3 high` = p2, `4 very high` = p1.
Rename or add with `priority_map` (`Name = p1`). A ticket whose owner is Zammad's placeholder user ("nobody") is
unassigned.

## Escalation time

With `sla: true` a ticket's `escalation_at` (the next deadline of its Zammad SLA) is judged: passed is breached, within
`sla_warn_within` (1h) is at risk; either flashes even when the ticket has an owner. A ticket without an
`escalation_at` (no SLA applies) and a ticket in the state `pending reminder`, `pending close`, `closed` or `merged` is
not judged. Only the listed tickets are judged (`max`, oldest first). With `sla`, the facts `sla_breached` and `sla_risk` count the listed tickets.

## Privacy

Zammad cannot limit the fields of a search, so title, customer and text do arrive at ttywall; they are dropped on
arrival. With `show: ids` (default) only the ticket number, priority, group and age are kept. `titles` keeps the title
cut to 80 characters; `counts` creates no ticket items. The owner only with `show_assignee`, as the login
(Zammad's search gives no name) without anything from `@` on. Test reports only
"credentials accepted".

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Priority p1 / p2 | crit (`p1`) / warn (`p2`) |
| Other tickets | info |
| Unassigned longer than `unassigned_after` | warn (`unassigned_long`) |
| Past the due time / due soon (with `sla`) | crit (`sla_breached`) / warn (`sla_risk`) |
| Queue open count at `warn=` / `crit=`, or oldest unassigned past `oldest=` | warn / crit |
| A search Zammad rejects (400, 422) | that queue is unknown, the others keep working |
| Credentials rejected (401, 403) | `auth failed`, not retried quickly |

Items `ticket/<number>` per listed ticket and `queue/<name>` per queue; facts as for the other ticketing sources
(`<queue>_open`, `_p1`..`_p5`, `_unassigned`, `_oldest_age`, `_truncated`, `_more`, `_history`; totals `open`, `p1`,
`unassigned`, `queues`, `queues_failed`). A ticket in two queues is listed once, under the first. Somebody assigned
counts as acknowledged (`acked_when`). Nothing is ever written to Zammad.

## Widgets

The shared ticket widgets (`tickets`, `queues`, `tiles`, `problems`), as for GitHub and Jira; all render from 40x8.

## Request rate

Per poll (default 60 s): one to five `GET`s per queue (pages of 100). Test uses `GET /api/v1/users/me`.
