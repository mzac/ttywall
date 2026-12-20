# MikroTik RouterOS plugin (`mikrotik`)

Shows the health of a MikroTik router running RouterOS 7: CPU and memory, temperature, the state of its interfaces
(down, flapping) and its BGP sessions and OSPF neighbours. One source per router. It polls the RouterOS REST API
every 30 seconds with `GET` requests only; read-only.

## The account to create

On the router, enable the `www-ssl` service (REST is served by it) and create a user in a group that can only read:

```
/user group add name=ttywall-ro policy=read,api,rest-api
/user add name=ttywall group=ttywall-ro password=<a long password>
```

Enter the user name as `username` and the password as the `password` secret (HTTP Basic authentication). RouterOS
routers usually have a self-signed certificate: either give `ca_file` or `fingerprint` (the SHA-256 of the
certificate), or, on a trusted management network only, set `verify: false`. Restrict the user to the ttywall
server's address (`/user set ttywall address=192.0.2.10/32`).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Router URL.** Base URL of the RouterOS REST API (www-ssl service), e.g. https://router1.example.net (the plugin adds /rest) |
| `username` * | string |  | **User name.** A RouterOS user of a group with the read and api/rest-api policies only |
| `interfaces` | list of text |  | **Watched interfaces.** One per line, names or patterns (ether*, sfp-sfpplus1). Empty means all enabled interfaces; ports nobody plugs in are then down: list the ones that matter |
| `ignore` | list of text |  | **Ignored interfaces.** One per line, names or patterns that are never a problem (bridge*, vlan*) |
| `bgp` | boolean | `true` | **BGP sessions.** Show BGP sessions (a router without the routing package has none) |
| `ospf` | boolean | `true` | **OSPF neighbours.** Show OSPF neighbours (a vanished neighbour is not listed by RouterOS) |
| `cpu_warn` | number | `80` | **CPU warning at.** (%) *Advanced.* |
| `cpu_crit` | number | `95` | **CPU critical at.** (%) *Advanced.* |
| `temp_warn` | number | `65` | **Temperature warning at.** (C) *Advanced.* |
| `temp_crit` | number | `80` | **Temperature critical at.** (C) *Advanced.* |
| `flap_count` | integer | `3` | **Flapping after.** Link-down events within the window that make an interface flapping *Advanced.* |
| `flap_window` | integer | `600` | **Flapping window.** (s) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.interface_down` | `ok` / `info` / `warn` / `crit` | `"warn"` | **interface down.** |
| `severity.interface_flapping` | `ok` / `info` / `warn` / `crit` | `"warn"` | **interface flapping.** |
| `severity.bgp_down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **bgp down.** |
| `severity.ospf_down` | `ok` / `info` / `warn` / `crit` | `"warn"` | **ospf down.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password of the read-only RouterOS user | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| An enabled, watched interface is not running | warn (`interface_down`) |
| An interface's `link-downs` counter rose by `flap_count` (3) within `flap_window` (10 min) | warn (`interface_flapping`) |
| A BGP session (not disabled) is not established | crit (`bgp_down`) |
| An OSPF neighbour is in a state other than `Full` or `2-Way` (Down, Init, ExStart, Exchange, Loading, Attempt) | warn (`ospf_down`) |
| CPU load from `cpu_warn` (80 %) / `cpu_crit` (95 %) | warn / crit |
| Any temperature sensor from `temp_warn` (65 C) / `temp_crit` (80 C) | warn / crit |
| Disabled interfaces | not a problem and not listed |
| Router not reachable | the source is `failed`: an unknown problem, and the last data stays on screen with its age |
| Wrong user or password, or a group without the `rest-api` policy | `auth failed`, not retried quickly |

Notes:

- An unused port is down. Name the ports that matter in `interfaces`, or list the others in `ignore`, so a free
  `ether8` does not warn. Patterns use `*` and `?`.
- Flapping needs history: ttywall counts from the first poll after it starts, so it cannot report flaps that happened
  before. A router reboot resets the counter and the history with it.
- RouterOS lists only neighbours it knows: an OSPF neighbour that vanished entirely is not in the answer and so is not
  reported. Watch the interface (and its adjacency count in your own alerting) for that.
- A router without the routing package (or without sensors, like a CHR) answers 404/400 for those paths: the plugin
  then shows no BGP/OSPF/temperature instead of failing. `bgp: false` / `ospf: false` skip the request.
- Temperatures come from `/system/health` in both forms (RouterOS 7.14 and later list objects, earlier versions one
  object); every sensor with "temperature" in its name counts.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | CPU and memory meters (amber from 80 %, red from 95 %), temperature, board, version and uptime, counts of interfaces, BGP sessions and OSPF neighbours. Renders from 40x8 |
| `interfaces` | The watched interfaces, worst first, with the interface comment. Option `max` |
| `routing` | BGP sessions and OSPF neighbours, worst first. Option `max` |
| `problems` | The problems of this source |

## Request rate

Up to five `GET` requests per poll (default every 30 seconds): resource, health, interface, and the BGP and OSPF
tables unless switched off.
