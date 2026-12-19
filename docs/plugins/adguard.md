# AdGuard Home plugin (`adguard`)

Shows whether AdGuard Home is blocking and answering DNS, with query counts, the blocked share and the average
processing time. It polls the control API every 30 seconds; read-only, only `GET /control/status` and
`GET /control/stats`. It never switches protection on or off.

## The account to create

AdGuard Home has **no read-only role**: every user is an administrator. Create a **dedicated user** for ttywall
(Settings, in `AdGuardHome.yaml` under `users:`) and treat its password as admin-equivalent. Enter the user name as
the `username` option and the password as the `password` secret; the plugin sends them as HTTP Basic
authentication. Leave `username` empty when your AdGuard Home has no authentication. Use `ca_file` or `fingerprint`
for an internal certificate authority; avoid `verify: false`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **AdGuard Home URL.** Base URL, e.g. https://adguard.example.com (the plugin adds /control) |
| `username` | string |  | **User name.** Leave empty when AdGuard Home has no authentication |
| `protection_crit_after` | integer | `3600` | **Disabled is critical after.** Seconds blocking may stay disabled before it is critical instead of a warning (s) |
| `top_blocked` | boolean | `false` | **Show top blocked domain.** Off by default: domain names reveal what people browse *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.protection_off` | `ok` / `info` / `warn` / `crit` | `"warn"` | **protection off.** |
| `severity.protection_long` | `ok` / `info` / `warn` / `crit` | `"crit"` | **protection long.** |
| `severity.dns_down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **dns down.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password of the AdGuard Home user (AdGuard has no read-only role: use a dedicated user) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Protection (blocking) disabled; a timed pause (`protection_disabled_duration`) adds "back on in 10m" | warn (`protection_off`) |
| Protection disabled for longer than `protection_crit_after` (default 1 hour; measured from when ttywall first saw it off; that time is kept in the runtime state, so a ttywall restart does not restart the clock) | crit (`protection_long`) |
| DNS server not running | crit (`dns_down`) |
| AdGuard Home not reachable | the source is `failed`: an unknown problem, and the last data stays on screen with its age |
| Wrong user or password | `auth failed`, not retried quickly |

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: blocking on/OFF and DNS state, queries, blocked %, average processing time (and the top blocked domain when `top_blocked` is on). Renders from 40x8 |
| `redundancy` | **Every** DNS blocker source (`adguard` and `pihole` mixed) in one table: resolver (the source id), state `UP` / `OFF` (answering, not blocking) / `DOWN` / `STALE`, blocking, queries, blocked %, kind; a last line "2 of 3 blocking, 1 down" (`ALL RESOLVERS DOWN` in red), and `N/M up` at the top right. Box option `only_self: true` shows this source alone |
| `problems` | The problems of this source |

`top_blocked` is off by default because domain names reveal what people browse.

## Redundancy (a pair of resolvers)

Configure one source per resolver (for example `dns1` and `dns2`, of type `adguard` or `pihole`) and put **one**
`redundancy` box on a page, for example `dns1.redundancy`: it lists every configured DNS blocker, which ones are
blocking and which are down. Its border follows the worst problem of all of them (a down resolver shows as that
source's `unknown` problem, a resolver whose DNS is not running as its crit), and the title says `1/2 up` in amber
when some answer and red when none does; a page with that box holds on a crit of any resolver.

What is not built: a separate "one down = warn, all down = crit" problem across instances. Each source still raises
its own problems, so for a pair you may want `severity: {dns_down: warn}` on each and rely on the box: both down
then shows two warnings plus `0/2 up` and `ALL RESOLVERS DOWN` in red.

## Request rate

Two `GET` requests per poll (default every 30 seconds).
