# HTTP snapshot plugin (`http_snapshot`)

Reads one **snapshot** from an endpoint of your own: a small service, a script behind a web server, anything that can
answer JSON. It is the route for other languages and for what has no ready-made plugin. The format is the one of
the `exec` plugin and of ttywall's own plugins: items (things that can be a problem) and facts (values for widgets),
described by [`docs/snapshot.schema.json`](../snapshot.schema.json). Read-only: only `GET`.

## The account to create

Whatever your endpoint offers. Authentication is `none`, `bearer` (secret `token` sent as `Authorization: Bearer`) or
`header` (secret `token` sent in the header named by `header_name`). Nothing else is sent, never a body or a method
other than `GET`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **URL.** The endpoint; one GET per poll, answering a snapshot (docs/snapshot.schema.json) |
| `auth` | `none` / `bearer` / `header` | `"none"` | **Authentication.** bearer: Authorization: Bearer <token>; header: <header name>: <token> |
| `header_name` | string |  | **Header name.** For auth 'header' (X-Api-Key); the secret 'token' is its value |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Token for bearer authentication, or the value of the custom header (optional) | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

Use `ca_file` or `fingerprint` for an internal certificate authority; avoid `verify: false`.

## The answer

HTTP 200 with one JSON object:

```json
{
  "items": [
    {"key": "disk/node1", "title": "node1 disk", "severity": "warn", "detail": "91% full", "labels": {"host": "node1"}},
    {"key": "job/backup", "title": "backup", "severity": "ok", "detail": "ran 02:00"}
  ],
  "facts": {"disks": 2, "load": [0.5, 0.7, 0.6]}
}
```

Every field is optional except an item's `key`. `severity` is `ok`, `info`, `warn`, `crit` or `unknown` (warn, crit and
unknown are problems). `key` must be stable and unique (`<kind>/<object>`): a changing key looks like a problem that
resolved and a new one that appeared. The full contract, with the limits, is in
[`snapshot.schema.json`](../snapshot.schema.json) (generated from the `Snapshot` and `Item` dataclasses; a test
keeps it current).

## Untrusted input

The answer is treated like any source's text: it is size-capped (1 MiB), checked field by field, text is reduced to
printable characters and cut (title 120, detail 240, label values 64), and counts are limited (500 items, 500 facts,
16 labels per item). An unknown field, a wrong type, an unknown severity, a duplicate key or a number that is not
finite **fails the source** with a message that names where (never the value): the screen keeps the old data with its
age and a problem for the source appears. Non-JSON, HTTP errors and an answer that is too large do the same; rejected
credentials are `auth failed`. With authentication, redirects are not followed. Nothing from the answer is logged.

## What counts as a problem

Whatever the endpoint's items say: `warn`, `crit` and `unknown` severities are problems. An answer that cannot be read
(see above) makes the source failed, shown as one `unknown` problem for the source while the last items stay on screen
with their age.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `table` | State, name and detail of every item, worst first; `*` after the state means acknowledged upstream. | `max`, `problems_only`, `labels` (label names shown as extra columns) |
| `problems` | This source's problem list. | `max` |

## Request rate

One `GET` per poll, every 30 seconds by default. `Test` fetches once and checks the snapshot.
