# HTTP JSON plugin (`http_json`)

Reads values from any HTTP endpoint that answers JSON: `GET`, a **JSON pointer** per value (RFC 6901), severity rules
per value. Several endpoints per instance. Read-only: only `GET`.

## The account to create

Whatever the service offers for read-only access. Authentication is `none`, `bearer` (secret `token` sent as
`Authorization: Bearer`), `header` (secret `token` sent in the header named by `header_name`, for example
`X-Api-Key`) or `basic` (`username` and secret `password`). The plugin does not send anything else, and it never sends a
request body or any method other than `GET`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `base_url` | string (uri) |  | **Base URL.** Optional; endpoint URLs may then be paths (/api/health) |
| `auth` | `none` / `bearer` / `header` / `basic` | `"none"` | **Authentication.** bearer: Authorization: Bearer <token>; header: <header name>: <token>; basic: username and password |
| `header_name` | string |  | **Header name.** For auth 'header' (X-Api-Key); the secret 'token' is its value |
| `username` | string |  | **Username.** For auth 'basic' |
| `endpoints` * | list of text |  | **Endpoints.** One per line: name url. The URL is absolute, or a path under the base URL (health /api/health). Each endpoint is one GET per poll |
| `values` * | list of text |  | **Values.** One per line: endpoint name pointer [options]. The pointer is RFC 6901 (/db/ok, /queues/0/depth). Options: title="DB" unit=ms warn=50 crit=200 dir=above/below crit_if=down,false warn_if=degraded* ok_if=ok,up on_missing=ok/info/warn/crit |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Token for bearer authentication, or the value of the custom header (optional) | `token_file: /path` or `token_env: VARIABLE` |
| `password` | Password for basic authentication, when a username is set (optional) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

Use `ca_file` or `fingerprint` for an internal certificate authority; avoid `verify: false`.

## Endpoints and values

`endpoints` has one line per endpoint, `name url` (the URL is absolute, or a path under `base_url`). `values` has one
line per value: `endpoint name pointer [options]`. Names are lowercase letters, digits and `_`; quote with `"..."` what has
spaces. Options (space separated): `title`, `unit`, `warn`, `crit`, `dir` (`above` default, or `below`), `crit_if`,
`warn_if`, `ok_if` (comma separated, `*` globs), `on_missing` (`ok`, `info`, `warn` default, `crit`). A line that does not
parse fails the source with a message naming the line.

```yaml
base_url: https://svc.example.net
auth: bearer
endpoints:
  - health /api/health        # or an absolute URL
values:
  - health status /status ok_if=ok,up
  - health db /db/connected crit_if=false
  - health latency /db/latency_ms unit=ms warn=50 crit=200
  - health jobs /queues/1/depth title="Job queue" warn=100 crit=1000
```

Pointers: `/a/b` object keys, `/queues/1` array index, `~1` for `/` and `~0` for `~` inside a key, empty for the whole
document. There are no wildcards: one value, one pointer.

## What counts as a problem

| Value | Condition | Severity |
|---|---|---|
| Number | `direction: above` (default): >= `crit`, >= `warn`. `below`: <= `crit`, <= `warn`. A string holding a number (`"42.5"`) counts as one | crit, warn |
| Any | `warn` or `crit` is set and the value is not a number | unknown |
| Any | Its text matches `crit_if` (globs, case-insensitive; booleans are `true`/`false`) | crit |
| Any | Its text matches `warn_if` | warn |
| Any | `ok_if` is set and the text matches none of it | warn |
| Any | The pointer finds nothing, or the value is `null` | `on_missing` (default warn: the API probably changed) |

A value that is an object or list is shown as `<list of 2>`. Items are `<endpoint>/<value>`; facts `<endpoint>_<value>`
(a number when it is one, else its text up to 60 characters), `endpoints` and `endpoints_failed`. An endpoint that
cannot be read (unreachable, HTTP error, not JSON, larger than 2 MiB) makes its values unknown, with the reason as
detail, while the other endpoints still count; when no endpoint can be read the whole source fails (the screen keeps
the old data with its age). Rejected credentials are `auth failed`. With authentication, redirects are not followed
(the token would travel to wherever they point): give the final URL. Nothing from an answer is logged.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `table` | Name, value and state of every value. | `endpoint`, `max` |
| `tiles` | KPI blocks, one per value, coloured by state. | `endpoint`, `max` |
| `kpi` | One value, large. | `value` (`endpoint/name`) |
| `problems` | This source's problem list. | `max` |

## Request rate

One `GET` per endpoint per poll, sequentially, every 60 seconds by default. `Test` fetches every endpoint once.
