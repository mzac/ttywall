# Fleet plugin (`fleet`)

Shows what [Fleet](https://fleetdm.com) (device management on osquery) knows about your hosts: how many are online,
which have not checked in for too long, and which global policies hosts fail. Every 10 minutes it reads the counts
from `GET /api/v1/fleet/host_summary`, lists only the offline hosts with `GET /api/v1/fleet/hosts?status=offline`
(paged, 500 per page) and reads `GET /api/v1/fleet/global/policies`. Read-only:
it never queries a host, runs a script, locks or wipes a device, or changes a policy.

## The account to create

In Fleet, create an **API-only user** with the **global Observer** role and enter its API token as the `api_token`
secret (Fleet shows it once). Observer can read hosts and policies and nothing else. The user's token is sent as
`Authorization: Bearer`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Fleet URL.** Base URL of the Fleet server, for example https://fleet.example.com |
| `offline_days` | number | `7` | **Offline for more than (days).** A host that has not checked in for longer than this is a problem |
| `policies` | boolean | `true` | **Failing policies.** Report the global policies that at least one host fails |
| `min_failing` | integer | `1` | **Policy needs at least this many failing hosts.** *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.offline` | `ok` / `info` / `warn` / `crit` | `"info"` | **host offline too long.** |
| `severity.policy` | `ok` / `info` / `warn` / `crit` | `"info"` | **policy failing.** |
| `severity.critical_policy` | `ok` / `info` / `warn` / `crit` | `"warn"` | **critical policy failing.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_token` | API token of an API-only user with the global Observer role | `api_token_file: /path` or `api_token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Host offline for more than `offline_days` (default 7), or never seen | info (`offline`) |
| A global policy that at least `min_failing` hosts fail (default 1) | info (`policy`) |
| The same, for a policy marked critical in Fleet | warn (`critical_policy`) |
| Fleet not reachable | the source is `failing`: an unknown problem, the last data stays on screen with its age |
| Wrong API token | `auth failed`, not retried quickly |

Hosts that are online, new, or offline for less than `offline_days` are only counted (facts `total`, `online`,
`offline`, `new` from the host summary, `stale` = offline too long). At most 20,000 offline hosts are listed. Policies that Fleet has not
computed yet (no failing count) are skipped. `policies: false` turns the policy part off (the facts `failing_policies` and `policies` are then absent, the widgets say the policies are not read). Team policies are not read.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: hosts, online, offline too long, failing policies. Renders from 40x8 |
| `hosts` | Hosts offline too long, longest first: platform, team, days. Box option `max` |
| `policies` | Failing policies, critical first (`!`), failing and passing host counts. Box option `max` |
| `problems` | The problems of this source |

## Request rate

Per poll (default every 10 minutes): one `GET /api/v1/fleet/host_summary`, one `GET /api/v1/fleet/hosts` per 500
offline hosts (at least one) and one `GET /api/v1/fleet/global/policies`. Online hosts are never listed, so a large
fleet costs little.
