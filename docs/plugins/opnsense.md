# OPNsense plugin (`opnsense`)

Shows an OPNsense firewall: the status, latency and packet loss of its gateways, available firmware updates and a
pending reboot, and optionally the state of chosen interfaces and services. One source per firewall. It polls the
OPNsense API every 30 seconds with `GET` requests only, to a fixed allow-list of read endpoints; read-only.

## The account to create

In OPNsense create a user (System > Access > Users), give it only the privileges it needs (for example "Status:
Gateways", "System: Firmware" and, if used, "Status: Interfaces Overview" and "Status: Services"), then create an API
key for that user (the key file holds `key` and `secret`). Enter them as the `api_key` and `api_secret` secrets (HTTP
Basic authentication). Firewalls often have a self-signed certificate: give `ca_file` or `fingerprint`, or, on a trusted
management network only, set `verify: false`.

pfSense has no stable official API: watch it through SNMP and the `promql` source instead.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Firewall URL.** Base URL of the OPNsense web interface, e.g. https://fw1.example.net |
| `gateways` | list of text |  | **Watched gateways.** One per line, names or patterns (WAN_*). Empty means all gateways |
| `firmware` | boolean | `true` | **Firmware updates.** Report available updates, upgrades and a pending reboot |
| `interfaces` | list of text |  | **Watched interfaces.** One per line, names or patterns (wan, lan, opt*). Empty means none: interfaces are not asked for |
| `services` | list of text |  | **Watched services.** One per line, service names or patterns (unbound, dhcpd, openvpn*). Empty means none: services are not asked for |
| `loss_warn` | number | `10` | **Packet loss warning at.** (%) *Advanced.* |
| `delay_warn` | number | `200` | **Latency warning at.** (ms) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.gateway_down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **gateway down.** |
| `severity.gateway_degraded` | `ok` / `info` / `warn` / `crit` | `"warn"` | **gateway degraded.** |
| `severity.firmware_update` | `ok` / `info` / `warn` / `crit` | `"info"` | **firmware update.** |
| `severity.firmware_error` | `ok` / `info` / `warn` / `crit` | `"warn"` | **firmware error.** |
| `severity.reboot_required` | `ok` / `info` / `warn` / `crit` | `"info"` | **reboot required.** |
| `severity.interface_down` | `ok` / `info` / `warn` / `crit` | `"warn"` | **interface down.** |
| `severity.service_stopped` | `ok` / `info` / `warn` / `crit` | `"warn"` | **service stopped.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | API key of a read-only OPNsense user | `api_key_file: /path` or `api_key_env: VARIABLE` |
| `api_secret` | API secret belonging to the key | `api_secret_file: /path` or `api_secret_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| A gateway is `down` or forced down | crit (`gateway_down`) |
| OPNsense reports a gateway with packet loss or latency (over the gateway's own thresholds), or its loss is at `loss_warn` (10 %) or its latency at `delay_warn` (200 ms) | warn (`gateway_degraded`) |
| A firmware update or upgrade is available | info (`firmware_update`) |
| The firmware check reports an error | warn (`firmware_error`) |
| The firewall needs a reboot | info (`reboot_required`) |
| A watched interface is not up (including "no carrier") | warn (`interface_down`) |
| A watched service is not running | warn (`service_stopped`) |
| Firewall not reachable | the source is `failed`: an unknown problem, and the last data stays on screen with its age |
| Wrong key or secret, or missing privileges | `auth failed`, not retried quickly |

Notes:

- Interfaces and services are opt-in: nothing is requested until `interfaces` or `services` has an entry. Patterns use
  `*` and `?`; interfaces match the identifier (`wan`, `opt1`), the device (`igb0`) or the description. Disabled
  interfaces are skipped.
- A gateway that OPNsense reports as pending (no measurement yet) is shown as such and is not a problem.
- The firmware status is what OPNsense last checked; the plugin never starts a check or an update.

## Widgets

| Widget | Shows |
|---|---|
| `gateways` | The gateways, worst first, with state, latency (`MS`) and loss. Option `max` |
| `status` | Gateway counts, firmware state, interfaces, services and the version. Renders from 28x4 |
| `problems` | The problems of this source |

## Request rate

Up to four `GET` requests per poll (default every 30 seconds): gateway status, firmware status, and the interface and
service tables only when asked for.

## Facts

`gw_up`, `gw_down`, `gw_degraded`, `has_firmware`, `firmware_status` (`none`, `update`, `upgrade`, `error`),
`updates` (package count), `needs_reboot`, `version`, `if_up`, `if_down`, `svc_running`, `svc_stopped` (the last four
only when asked for). Gateway items carry the labels `delay_ms` and `loss`.
