# Healthchecks plugin (`healthchecks`)

Shows the checks of a Healthchecks project (healthchecks.io or a self-hosted instance): jobs, backups and cron tasks
that must ping in time. It polls `GET /api/v3/checks/` every 60 seconds; read-only, it never pauses, resumes or
deletes a check and sends no pings.

## The account to create

In the project, Settings, API Access, create a **read-only API key** and enter it as the `api_key` secret. A read-only
key can list checks and nothing else. One key covers one project: add an instance per project.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) | `"https://healthchecks.io"` | **Healthchecks URL.** https://healthchecks.io, or your own instance |
| `tags` | list of text |  | **Tags.** Only checks with all of these tags; empty: every check of the project |
| `severity` | group |  | **Severity mapping.** What each state means here *Advanced.* |
| `severity.down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **check down.** |
| `severity.grace` | `ok` / `info` / `warn` / `crit` | `"warn"` | **check grace.** |
| `severity.paused` | `ok` / `info` / `warn` / `crit` | `"info"` | **check paused.** |
| `severity.new` | `ok` / `info` / `warn` / `crit` | `"ok"` | **check new.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Read-only API key (project Settings, API Access, read-only key) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Check down (no ping within period and grace) | crit (`down`) |
| Check in its grace period (late, not yet down) | warn (`grace`) |
| Check paused | info (`paused`) |
| New check, never pinged | ok (`new`) |
| Healthchecks not reachable | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Wrong API key | `auth failed`, not retried quickly |

The option `tags` limits the checks to those with all the given tags.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: checks, up, down, other. Renders from 40x8 |
| `monitors` | Table of the checks, worst first, with the time of the last ping. Box options `max` and `only_problems` |
| `problems` | The problems of this source |

## Request rate

One `GET /api/v3/checks/` per poll (default every 60 seconds).
