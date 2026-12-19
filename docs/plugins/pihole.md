# Pi-hole plugin (`pihole`)

Shows whether Pi-hole is blocking, with query counts, the blocked share, active clients and the gravity list. It
supports the **v6 API** (default) and, as `api_version: 5`, the old `/admin/api.php`. Read-only towards Pi-hole: it
never toggles blocking, never edits lists, never flushes anything.

## The account to create

v6: in the Pi-hole web interface create an **application password** (Settings, Web interface / API, Configure app
password) and enter it as the `password` secret. Leave the secret empty when your Pi-hole has no password. v5: enter
the API token (Settings, API) as the `password` secret (it is optional for the summary).

- **One session.** Pi-hole v6 limits the number of concurrent API sessions. The plugin logs in once
  (`POST /api/auth`), sends the session id in `X-FTL-SID` on every poll, logs in again once if Pi-hole answers 401,
  and closes the session with `DELETE /api/auth` when the source stops and after **Test**. These two are the only
  requests that are not `GET`; they change nothing about the Pi-hole configuration. If another client holds every
  seat, the login answers 429 and the source shows `failed` until a seat is free (this is not an authentication error).
- **v5.** The API key is part of the query string (`auth=`) because v5 requires it; the plugin never logs a URL
  and its errors never quote it. Check the access logs of any reverse proxy in front of Pi-hole.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Pi-hole URL.** Base URL, e.g. https://pihole.example.com |
| `api_version` | `6` / `5` | `"6"` | **API version.** 6 for Pi-hole v6 (session login), 5 for the old /admin/api.php |
| `protection_crit_after` | integer | `3600` | **Disabled is critical after.** Seconds blocking may stay disabled before it is critical instead of a warning (s) |
| `gravity_max_age_days` | integer | `14` | **Gravity older than.** Days since the gravity list was updated before it is a problem (d) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.protection_off` | `ok` / `info` / `warn` / `crit` | `"warn"` | **protection off.** |
| `severity.protection_long` | `ok` / `info` / `warn` / `crit` | `"crit"` | **protection long.** |
| `severity.dns_down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **dns down.** |
| `severity.gravity_old` | `ok` / `info` / `warn` / `crit` | `"warn"` | **gravity old.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Application password (v6) or API key (v5) of Pi-hole; empty when Pi-hole has none | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Blocking disabled (`/api/dns/blocking` is `disabled`, or v5 `status`); a timed disable adds "back on in 5m" | warn (`protection_off`) |
| Blocking disabled for longer than `protection_crit_after` (default 1 hour, from when ttywall first saw it off; kept in the runtime state across a ttywall restart) | crit (`protection_long`) |
| Blocking `failed` (FTL runs but cannot filter) | crit (`dns_down`) |
| Gravity list older than `gravity_max_age_days` (default 14) | warn (`gravity_old`) |
| Pi-hole / FTL not reachable (the web server is FTL itself) | the source is `failed`: an unknown problem, last data stays with its age |
| Wrong password (v5: missing or wrong API key, which v5 answers with an empty list) | `auth failed`, not retried quickly |

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: blocking and DNS state, queries, blocked %, active clients, gravity domains and its age. Renders from 40x8 |
| `redundancy` | Every DNS blocker source (`adguard` and `pihole` mixed) in one table with state, blocking, queries, blocked %; see "Redundancy" in [adguard.md](adguard.md) |
| `problems` | The problems of this source |

For the redundancy view of several resolvers (`adguard` and `pihole` mixed) see "Redundancy" in
[adguard.md](adguard.md).

## Request rate

v6: `GET /api/stats/summary` and `GET /api/dns/blocking` per poll (default every 30 seconds), one login per
session. v5: one `GET /admin/api.php` per poll.
