# apt-ui plugin (`apt_ui`)

Shows the package updates of a fleet of Debian systems as [apt-ui](https://github.com/mzac/apt-ui) knows them:
pending and security updates per server, reboots needed, unreachable servers, failed and old checks, open CVEs and the
history of pending packages. Read-only: only `GET`, of three fixed paths. It never starts a check or an upgrade, and
never calls `/api/servers/reachability` (that request can start SSH checks).

## The account and token to create

1. Sign in to apt-ui (any account; a read-only one is enough), open the user menu, **Account**, **API Tokens**.
2. Give the token a name and tick **only the `read` scope** (the preset "CI read-only"). Do not leave the scopes
   empty: apt-ui gives a token without scopes full access. An expiry is optional.
3. Copy the `aptui_...` token (it is shown once) and enter it as the `token` secret.

Such a token can call the versioned API and read-only `GET` routes, and cannot start checks or upgrades. Use HTTPS,
with `ca_file` or `fingerprint` for an internal certificate authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **apt-ui URL.** e.g. https://apt.example.com (without /api) |
| `cves` | boolean | `true` | **CVE counts.** Open, critical and high CVEs and the median time to fix |
| `trend` | boolean | `true` | **Update history.** Pending and security packages of the last 30 days |
| `max_age_hours` | number | `48` | **Last check is old after (hours).** Longer than the check schedule of apt-ui (daily by default) |
| `severity` | group |  | **Severity mapping.** What each condition of a server means here *Advanced.* |
| `severity.security` | `ok` / `info` / `warn` / `crit` | `"warn"` | **security.** |
| `severity.updates` | `ok` / `info` / `warn` / `crit` | `"info"` | **updates.** |
| `severity.reboot` | `ok` / `info` / `warn` / `crit` | `"warn"` | **reboot.** |
| `severity.unreachable` | `ok` / `info` / `warn` / `crit` | `"crit"` | **unreachable.** |
| `severity.check_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` | **check failed.** |
| `severity.stale` | `ok` / `info` / `warn` / `crit` | `"warn"` | **stale.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | API token (aptui_...) with the read scope only | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

One item per **enabled** server (disabled servers are left out). Its severity is that of its worst condition; the
detail names them all.

| Condition | Severity (key in `severity`) |
|---|---|
| The server is not reachable (apt-ui's last TCP check) | crit (`unreachable`) |
| The last check failed | warn (`check_failed`) |
| Security updates are pending | warn (`security`) |
| A reboot is required | warn (`reboot`) |
| The last check is older than `max_age_hours` (48) | warn (`stale`) |
| Other updates are pending | info, not a problem (`updates`) |
| The server was never checked | **unknown** (grey; listed with the problems, as every unknown item) |
| apt-ui not reachable | the source is `failed`: the last data stays on screen with its age |
| Token rejected, or without the `read` scope | `auth failed`, not retried quickly |

A server whose check failed or never ran has unknown package counts (`-`), not zero, and is not counted as up to
date; neither is an unreachable server or one with an old check. Items: at most 500, the worst first. Only the
server's name in apt-ui is shown, not its host name or address field.

## What is asked for

| Option | Path | If it does not answer |
|---|---|---|
| (always) | `/api/v1/servers` | the source fails |
| `cves` (on) | `/api/security/summary` | the CVE counts are left out |
| `trend` (on) | `/api/stats/trend?days=30` | the history is left out |

The last two are not part of apt-ui's versioned API: an answer that is refused, missing or changed leaves out that
part, says so in the widget, and does not fail the source. `/api/v1/overview` is not asked for, because its totals
include disabled servers; the totals here are counted from the server list.

apt-ui takes its CVE data from Ubuntu's security notices, so for Debian hosts the counts and severities are
approximate, and they include servers that are disabled in apt-ui. "Fixed 7 days" is apt-ui's own number: CVEs that
are fixed and were first seen in the last seven days. "Time to fix" is the median apt-ui can prove from its own check history (`--` when it has none).

## Widgets

| Widget | Shows |
|---|---|
| `summary` | Servers up to date, with security updates, pending packages, reboots, unreachable, failed and old checks, open CVEs |
| `servers` | Every enabled server, worst first; option `problems: true` shows only those with a problem |
| `cves` | Critical, high and open CVEs, fixed in 7 days, median time to fix |
| `trend` | Security and pending packages of the last 30 days |
| `problems` | The problems of this source |

All render from 40x8. Facts for value boxes: `servers_total`, `up_to_date`, `with_updates`, `security_servers`,
`pending_packages`, `security_packages`, `reboot_required`, `unreachable`, `check_failed`, `stale`, `never_checked`,
`cve_open`, `cve_critical`, `cve_high`, `cve_fixed_7d`, `cve_mttr_hours`. A part that is left out has no value (a value
box shows `--`). With `trend: true` the source also publishes the series `apt.pending` and `apt.security`.

## Request rate

Every 300 seconds by default: one request for the servers and one each for the CVE counts and the history. apt-ui
computes the CVE counts from its whole check history; with a large fleet use a longer `interval` or switch `cves` off.
