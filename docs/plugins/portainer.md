# Portainer plugin (`portainer`)

Shows what Portainer reports about its Docker environments: environments that are down, and containers that are
restarting in a loop, unhealthy, paused, dead or exited with an error. For set-ups that already run Portainer; for a
single engine without Portainer use the `docker` plugin; the problems are the same as there. Read-only: only
`GET /api/endpoints`, `GET /api/endpoints/<id>/docker/containers/json?all=1` and, for exited and created containers,
`GET /api/endpoints/<id>/docker/containers/<container id>/json` (inspect, for the restart policy and the exit code).
Nothing is created, started, stopped or restarted. Only Docker environments (local, agent, edge agent) are read;
Kubernetes and Azure environments are skipped.

## The account to create

Create a user in Portainer with a read-only role (for example "Read-only user" on the environments) and create an
access token for it (My account > Access tokens). Put the token in the `api_key` secret; ttywall sends it as the
`X-API-Key` header. Redirects are not followed, so the token never travels to another host. A 401 or 403 from the
environment list shows as `auth failed`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Portainer URL.** Base URL, for example https://portainer.example.net:9443 |
| `environments` | list of text |  | **Environments.** One per line: environment names (* and ? work) to read. Empty: all Docker environments |
| `ignore` | list of text |  | **Ignore containers.** One per line: container name patterns (* and ? work) that never raise a problem |
| `exited` | `warn` / `info` / `ignore` | `"info"` | **Exited with an error.** Severity of a container without a restart policy that exited with a non-zero code (a clean exit is never a problem; with a restart policy it is crit) |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Access token of a Portainer user with read-only access to the environments (X-API-Key) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| Environment down (Portainer status "down", or an edge agent whose heartbeat is lost) | crit |
| Container restarting (a crash loop) or `dead` | crit |
| Running container whose health check says `unhealthy` | warn |
| Paused container | warn |
| Exited or never started although its restart policy (`always`, `unless-stopped`, `on-failure` with a non-zero code) should have restarted it | crit |
| Exited with a non-zero code, no restart policy | `exited` option: info (default, as in `docker`), warn or ignore |
| Exited with code 0; running healthy | ok |
| An environment the token cannot read, or whose container list fails | warn on that environment, the rest is still shown |
| Portainer not reachable or answers garbage | the source is `failed`: an unknown problem |

As in the `docker` plugin, a container with a restart policy that you stopped by hand shows as crit: list it under
`ignore` (name patterns, `*` and `?`). When the inspect of a container fails (it was removed in between, or the token may
not inspect it), the exit code from the container list decides and the restart policy is not known.

## Widgets

`summary` (running, unhealthy, restarting, stopped and an environments line), `containers` (worst first; options
`max`, `problems_only`), `problems`.

## Request rate

Every `interval` (60 s by default): one environment list, one container list per environment that is up (at most
50 environments, 300 containers each) and one inspect per exited or created container (at most 100 per environment,
4 at a time).
