# Traefik plugin (`traefik`)

Shows the routers, services and middlewares of a Traefik v2/v3 instance that have errors, from the read-only API
(`GET /api/http/routers`, `/services`, `/middlewares`, every 60 seconds). A router with a bad rule or a missing
service, a middleware with a bad configuration and a service whose servers fail their health check are warnings.
Read-only.

## The account to create

Traefik has no accounts. Expose the API (`api: {insecure: true}` on a dedicated entry point, or `api@internal`
behind a router) on an internal entry point only and point `url` at it. If a proxy in front asks for a token, give it
as the optional `token` secret; for basic authentication give `username` and the `password` secret. Use `ca_file` or
`fingerprint` for an internal certificate authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Traefik API URL.** Base URL of the API entry point, e.g. http://traefik.example.com:8080 |
| `username` | string |  | **User name.** Only for HTTP basic authentication (with the password secret) |
| `ignore` | list of text |  | **Ignore.** Names to leave out (patterns with *), e.g. dashboard@internal, *@file |
| `tcp_udp` | boolean | `false` | **Also TCP and UDP.** Also count TCP routers and services (more requests) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **status warning.** |
| `severity.error` | `ok` / `info` / `warn` / `crit` | `"warn"` | **status disabled (error).** |
| `severity.server_down` | `ok` / `info` / `warn` / `crit` | `"warn"` | **a service server is down.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token, only when the API sits behind an authenticating proxy (optional) | `token_file: /path` or `token_env: VARIABLE` |
| `password` | Password for HTTP basic authentication (optional, with username) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Router, service or middleware with status `warning` | warn (`warning`) |
| Status `disabled` (Traefik found an error; the first error text is the detail) | warn (`error`) |
| A service reports servers down (needs a health check on the service) | warn (`server_down`) |
| Everything enabled | no item |
| Traefik not reachable | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Wrong credentials | `auth failed`, not retried quickly |

Only things with a problem become items (key `router:name@provider`). `ignore` leaves out names (`*` patterns), for
example `*@internal`. With `tcp_udp` the TCP and UDP routers and services are counted too.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: routers, services, middlewares and how many have errors. Renders from 40x8 |
| `entries` | Table of the entries with errors. Box option `max` |
| `problems` | The problems of this source |

## Request rate

Three `GET`s per poll (routers, services, middlewares; five more with `tcp_udp`: UDP has no middlewares, and a TCP/UDP endpoint an older Traefik lacks (404) counts as empty), each in pages of 500 following
`X-Next-Page`. The optional Prometheus metrics (request error rates) are not read.
