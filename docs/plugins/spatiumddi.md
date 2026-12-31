# SpatiumDDI plugin (`spatiumddi`)

Shows [SpatiumDDI](https://github.com/spatiumnorth/spatiumddi) (DNS, DHCP and IP address management): platform health,
DNS and DHCP servers, queries and SERVFAIL rate, blocked queries, leases, the fullest DHCP pools and subnets, new
devices and open alerts. Read-only: only `GET`, from a fixed list of paths under `/api/v1`.

## The account and token to create

1. Create a user for the wall and give it the built-in **Viewer** role (read on every resource), or a role of your own
   with read on what you want to see: `ip_space` and `subnet`, `ip_address` (new devices), `dns_group`, `server`
   (blocked queries), `dhcp_server`, `dhcp_pool`, `alert`.
2. Signed in as that user, open **API Tokens** and create a token with **only the `read` scope** and no resource
   grants (a token bound to single subnets or zones gets the whole-estate sections withheld). SpatiumDDI refuses any
   change made with such a token, and never lets it make the server send traffic outward.
3. Enter the `sddi_...` token as the `token` secret.

What the token may not read is shown as **not permitted**, and a module that is off in SpatiumDDI as **switched off**:
never as zero, and it is not an error. Use HTTPS, with `ca_file` or `fingerprint` for an internal certificate
authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **SpatiumDDI URL.** e.g. https://ddi.example.com (the plugin adds /api/v1) |
| `servers` | boolean | `true` | **Check every server.** One item per DNS and DHCP server; off: only the group counts of the summary |
| `subnets` | boolean | `true` | **Check every subnet.** Off: only the subnets tagged ha:track in SpatiumDDI |
| `alerts` | boolean | `true` | **All open alerts.** Off: only the ten newest, which the summary already carries |
| `graphs` | boolean | `false` | **Traffic history.** DNS queries and DHCP acknowledgements of the last 24 hours |
| `warn_usage` | number | `80` | **Pool and subnet warning at (%).** |
| `crit_usage` | number | `95` | **Pool and subnet critical at (%).** |
| `hide_subnets` | boolean | `false` | **Hide subnet names and addresses.** Subnets and pools are shown by a short id; alert texts about them are left out and addresses are removed from the others |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.server_down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **server down.** |
| `severity.server_error` | `ok` / `info` / `warn` / `crit` | `"warn"` | **server error.** |
| `severity.config_failing` | `ok` / `info` / `warn` / `crit` | `"warn"` | **config failing.** |
| `severity.ha_degraded` | `ok` / `info` / `warn` / `crit` | `"warn"` | **ha degraded.** |
| `severity.usage_warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **usage warning.** |
| `severity.usage_critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **usage critical.** |
| `severity.alert_critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **alert critical.** |
| `severity.alert_warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **alert warning.** |
| `severity.alert_info` | `ok` / `info` / `warn` / `crit` | `"info"` | **alert info.** |
| `severity.platform_degraded` | `ok` / `info` / `warn` / `crit` | `"warn"` | **platform degraded.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | API token (sddi_...) with the read scope only | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| A server is unreachable, or its daemon is not serving | crit (`server_down`) |
| A server's status is `error` | warn (`server_error`) |
| The last configuration was reverted or could not be applied | warn (`config_failing`) |
| Kea HA is `partner-down`, `communications-interrupted` or `terminated` | warn (`ha_degraded`) |
| A DHCP pool or subnet is at or above `warn_usage` (80 %) / `crit_usage` (95 %) | warn (`usage_warning`) / crit (`usage_critical`) |
| An open SpatiumDDI alert | by its own severity: crit (`alert_critical`), warn (`alert_warning`), info (`alert_info`) |
| Platform health `degraded` | warn (`platform_degraded`) |
| SpatiumDDI not reachable | the source is `failed`: the last data stays on screen with its age |
| Token rejected | `auth failed`, not retried quickly |

A server in maintenance mode or disabled is not a problem. What was never reported is **unknown** (grey; listed
with the problems, as every unknown item, and never "fine"): an agent that was never seen, one that never reported its daemon
state or its configuration result, or a status
that says neither (`pending`, for example).

Items: `platform`, one per DNS server and per DHCP server (at most 200, the worst first), one per open alert (the 100 most severe), one per pool and
per subnet at or above the warning level. Only the five fullest pools are known (the summary lists no more), and at
most 100 subnets are listed in the widget.

SpatiumDDI's own alerts and the items above can report the same fault twice (a server that is down, a full pool); use
a `rules:` entry to ignore one of them.

## What is asked for

`/api/v1/summary` on every poll, and then, only for a section the summary shows:

| Option | Path | Off means |
|---|---|---|
| `servers` (on) | `/api/v1/dns/groups/{id}/servers`, `/api/v1/dhcp/servers` | no server items; the `servers` widget shows the online count of each group |
| `subnets` (on) | `/api/v1/ipam/subnets` | only the subnets tagged `ha:track` in SpatiumDDI, which the summary carries |
| `alerts` (on) | `/api/v1/alerts/events?open_only=true` | only the ten newest open alerts |
| `graphs` (off) | `/api/v1/metrics/dns/timeseries`, `/api/v1/metrics/dhcp/timeseries` | no history |

The subnet list is not paged by SpatiumDDI: with very many subnets, set a longer `interval` or switch `subnets` off.

`hide_subnets` shows subnets and pools by a short id. Alert texts about servers are kept with every address removed;
the text of every other alert (subnets, pools, addresses, zones) is left out.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | Health, DNS and DHCP servers up, queries/s with SERVFAIL, blocked in 24 h, leases, fullest pool, open alerts, new devices |
| `servers` | Every DNS and DHCP server, worst first |
| `subnets` | Subnets, fullest first, with bars |
| `pools` | The fullest dynamic DHCP pools, with bars |
| `alerts` | Open alerts, worst first |
| `traffic` | DNS queries per second and DHCP acknowledgements per minute of the last 24 hours (`graphs: true`) |
| `problems` | The problems of this source |

All render from 40x8. Facts for value boxes: `dns_servers_online`, `dns_servers_total`, `dns_qps`, `dns_servfail_pct`,
`dns_nxdomain_pct`, `dns_blocked_24h`, `dhcp_servers_online`, `dhcp_servers_total`, `dhcp_leases`,
`fullest_pool_pct`, `fullest_subnet_pct`, `spaces`, `subnets_total`, `new_devices`, `alerts_open`, `alerts_critical`,
`alerts_warning`, `health`, `version`, `update_available`. A withheld value is absent (a value box shows `--`).

With `graphs: true` the source also publishes the series `dns.queries` (q/s) and `dhcp.acks` (ack/min).

## Request rate

Every 60 seconds by default: one request for the summary, one per DNS server group, one for the DHCP servers, one for
the subnets, one for the alerts, and two more with `graphs: true`.
