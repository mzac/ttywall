# Freshservice / Freshdesk plugin (`freshservice`)

Shows open Freshservice or Freshdesk tickets next to the monitoring sources: one queue per filter query, the priority
as severity, unassigned tickets as unacknowledged. One source type for both products (option `product`). Read-only:
only `GET` requests to the ticket filter (and, with `first_response`, to single tickets). Not yet tried against a real
account.

## The account and permission to create

The API key of a dedicated agent whose role only views tickets (there is no read-only key; the key acts as its agent).
It is the secret `token`, sent as the user name of basic authentication. ttywall only reads with it.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Helpdesk URL.** https://example.freshservice.com or https://example.freshdesk.com |
| `product` | `freshservice` / `freshdesk` | `"freshservice"` | **Product.** |
| `workspace` | string |  | **Workspace (Freshservice).** A workspace number, or all. Empty: Freshservice answers with the primary workspace only *Advanced.* |
| `queues` | list of text |  | **Queues.** One per line: name / options / filter query, e.g. urgent / title=Urgent warn=5 / status:2 AND priority:4. Options: title max (1-100) warn crit oldest=4h show=ids/titles/counts count_only=yes |
| `show` | `ids` / `titles` / `counts` | `"ids"` | **What to show.** ids: number, priority, age; titles adds the ticket subject; counts: only per queue |
| `acked_when` | `assigned` / `never` | `"assigned"` | **Counts as acknowledged.** assigned: a ticket with an agent does not flash *Advanced.* |
| `unassigned_after` | string |  | **Unassigned too long after.** e.g. 4h or 1d; empty: off *Advanced.* |
| `sla` | boolean | `false` | **Judge the due time.** A ticket past its due_by is breached, one close to it at risk (not while waiting) *Advanced.* |
| `sla_warn_within` | string | `"1h"` | **Due soon within.** e.g. 30m or 4h *Advanced.* |
| `first_response` | boolean | `false` | **Judge the first response time.** With the due time: a ticket past or close to fr_due_by that nobody has answered. One more request per such ticket (at most 20 per poll) *Advanced.* |
| `on_hold_statuses` | list of text |  | **Waiting statuses.** Status numbers that count as waiting, one per line. Empty: 3 (Freshdesk: 3, 6, 7) *Advanced.* |
| `priority_map` | list of text |  | **Priority numbers.** One per line: number = p1 (p1 to p5); changes the defaults (4 = p1, 3 = p2, 2 = p3, 1 = p4) *Advanced.* |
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
| `token` | The API key of an agent whose role only views tickets (there is no read-only key); it is only used to read | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Queues

One line per queue: `name | options | filter query`. The query is the product's filter syntax; ttywall puts the double
quotes around it, so quote values with single quotes:

```
urgent  | title=Urgent warn=1 | status:2 AND priority:4
waiting | title=Waiting oldest=2d | status:3
```

Freshservice uses `GET /api/v2/tickets/filter`, Freshdesk `GET /api/v2/search/tickets`. Line options: `title`, `max`
(1 to 100, default 25), `warn` / `crit` (open count), `oldest`, `show`, `count_only=yes`. At most 20 queues. The filter
cannot sort, so ttywall reads the pages (at most 500 tickets for Freshservice, 300 for Freshdesk) and lists the oldest
first; in a longer queue the oldest tickets may be among those not read. Without a total in the answer the count stops
at the tickets read and the fact `<queue>_capped` is 1. The priority and unassigned counts cover the listed tickets
only.

Freshservice accounts with several workspaces: without `workspace` the API answers with the primary workspace only. Set
its number, or `all` (then only global fields can be used in the query). Freshdesk has no workspaces and ignores it.

## Priority, state and due time

The API's numbers: 4 (urgent) = p1, 3 = p2, 2 = p3, 1 (low) = p4; change with `priority_map` (`3 = p1`). A ticket with
an agent (`responder_id`) counts as acknowledged (`acked_when`). Status 3 (pending) is shown as on hold; for Freshdesk
also 6 and 7. Set `on_hold_statuses` if your helpdesk uses other numbers.

With `sla: true`, a ticket past `due_by` is breached and one within `sla_warn_within` (1h) is at risk; either flashes
even when assigned. Tickets on hold, resolved (4) or closed (5) are not judged.

With `first_response: true` as well, `fr_due_by` is judged the same way for tickets nobody has answered. The filter does
not say whether a ticket has been answered, so each listed ticket whose first-response time is passed or due soon is
read on its own (`GET /api/v2/tickets/<id>?include=stats`, at most 20 per poll, the longest unread first) until
`first_responded_at` is set; after that it is not read again. A ticket not read yet, or one the agent may
not open, is not judged on its first response. A rate limit hit while reading them keeps the ticket list.
These requests count against the plan's rate limit (on Freshworks an include costs extra credits).

## Privacy

Neither the filter nor a single ticket can limit the fields, so subject, text and custom fields do arrive at ttywall;
they are dropped on arrival. With `show: ids` (default) only the ticket number, priority, state and age are kept. `titles` keeps the
subject cut to 80 characters; `counts` creates no ticket items. No requester, agent name or group is ever shown.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Priority p1 / p2 | crit (`p1`) / warn (`p2`) |
| Other tickets | info |
| Unassigned longer than `unassigned_after` | warn (`unassigned_long`) |
| Past the due time / due soon (with `sla`) | crit (`sla_breached`) / warn (`sla_risk`) |
| Queue open count at `warn=` / `crit=`, or oldest unassigned past `oldest=` | warn / crit |
| A query the API rejects (400) | that queue is unknown, the others keep working |
| Credentials rejected (401, 403) | `auth failed`, not retried quickly |

Items `ticket/<number>` per listed ticket and `queue/<name>` per queue; facts as for the other ticketing sources
(`<queue>_open`, `_p1`..`_p5`, `_unassigned`, `_oldest_age`, `_truncated`, `_more`, `_history`; totals `open`, `p1`,
`unassigned`, `queues`, `queues_failed`). A ticket in two queues is listed once, under the first.

## Widgets

The shared ticket widgets (`tickets`, `queues`, `tiles`, `problems`), as for GitHub and Jira; all render from 40x8.

## Request rate

Per poll (default 120 s): one `GET` per page of each queue (100 tickets per page for Freshservice, 30 for Freshdesk),
plus with `first_response` at most 20 single-ticket reads.
The plans limit requests per minute; raise the interval for many or long queues. Test runs the first queue's filter.
A `429` is not an authentication failure: nothing is asked again before `Retry-After`, the last good answer is kept
for three intervals (fact `rate_limited`), then the source counts as failed.
