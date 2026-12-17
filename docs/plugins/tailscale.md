# Tailscale plugin (`tailscale`)

Watches the devices of your tailnet that you mark as infrastructure (routers, servers) through the Tailscale cloud
API. Phones and laptops are counted but are never problems. Needs outbound internet access from the ttywall server.

## The account to create

In the Tailscale admin console (Settings, OAuth clients) create an **OAuth client** with the single read-only scope
**`devices:core:read`** (add a routes read scope only if you want route approval shown and your tailnet offers it
as a separate scope; the device list already carries advertised and enabled routes). Enter the client ID as the `client_id` option and
the client secret as the `client_secret` secret. No API key and no write scope are needed or used.

- The plugin exchanges the client credentials for an access token (`POST /api/v2/oauth/token`, form
  `grant_type=client_credentials`); this is the **only** non-`GET` request, and it changes nothing at Tailscale. The
  access token lasts an hour; the plugin keeps it in memory only, replaces it two minutes before it expires and once
  after a `401`. The client secret is read from ttywall's secret store at each exchange, never logged.
- A rejected client (wrong secret, revoked) shows `auth failed`; a missing scope shows `auth failed` with the scope
  named. Neither is retried quickly.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `client_id` * | string |  | **OAuth client ID.** ID of the OAuth client (the client secret is a secret option) |
| `tailnet` | string | `"-"` | **Tailnet.** Tailnet name, or - for the one the OAuth client belongs to |
| `api_base` | string (uri) | `"https://api.tailscale.com"` | **API base URL.** Only changes for a self-hosted control server or a test *Advanced.* |
| `infra_tags` | list of text |  | **Infrastructure tags.** One per line, e.g. tag:infra. Devices with one of these tags are watched |
| `infra_names` | list of text |  | **Infrastructure names.** One per line, host names or * globs (router*). Also watched |
| `watch_routes` | list of text |  | **Watched routes.** Subnets (192.0.2.0/24) that must have an online router with the route approved |
| `offline_after` | integer | `300` | **Offline after.** Seconds a watched device may be offline before it is a problem (s) |
| `key_expiry_warn_days` | integer | `14` | **Key expiry warning.** Days before a node key expires at which to warn (d) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.offline` | `ok` / `info` / `warn` / `crit` | `"crit"` | **offline.** |
| `severity.key_expiring` | `ok` / `info` / `warn` / `crit` | `"warn"` | **key expiring.** |
| `severity.key_expired` | `ok` / `info` / `warn` / `crit` | `"crit"` | **key expired.** |
| `severity.route_unapproved` | `ok` / `info` / `warn` / `crit` | `"warn"` | **route unapproved.** |
| `severity.no_router` | `ok` / `info` / `warn` / `crit` | `"crit"` | **no router.** |
| `severity.update` | `ok` / `info` / `warn` / `crit` | `"info"` | **update.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `client_secret` | Secret of an OAuth client with the read-only scope devices:core:read | `client_secret_file: /path` or `client_secret_env: VARIABLE` |
<!-- END GENERATED:options -->

Choose the watched devices with `infra_tags` (ACL tags such as `tag:infra`) and `infra_names` (host names, `*` globs).
A device matching either is watched; with neither set nothing is watched and the box only shows counts.

## What counts as a problem

Only for watched devices:

| Condition | Severity (key in `severity`) |
|---|---|
| Offline for longer than `offline_after` (default 5 minutes; shorter outages are `info`) | crit (`offline`) |
| Node key expires in less than `key_expiry_warn_days` (default 14); devices with key expiry disabled are skipped | warn (`key_expiring`) |
| Node key already expired | crit (`key_expired`) |
| Subnet route advertised but not approved | warn (`route_unapproved`) |
| A route in `watch_routes` that no online device has approved | crit (`no_router`) |
| Client update available | info (`update`) |

"Online" is `connectedToControl`; the offline time is counted from `lastSeen`. A watched route is served when any
online device of the tailnet (watched or not) has it among its enabled routes. `<host>` is the first label of the
device's MagicDNS name, which is unique in the tailnet (an old entry of a reinstalled machine that kept its OS host name
is its own item, `router1-1`); `infra_names` matches that name or the OS host name. Item keys: `device/<host>`,
`key/<host>`, `routes/<host>`, `update/<host>`, `route/<cidr>`. Nothing is acknowledgeable upstream: Tailscale has no
acknowledgement concept.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `devices` | Watched devices: state, time offline, days until key expiry, client version. | `max` |
| `summary` | Devices online, watched devices online, watched routes served, problems. | none |
| `problems` | This source's problem list. | `max` |

## Request rate

One `GET /api/v2/tailnet/<tailnet>/devices?fields=all` every 60 seconds, plus one token exchange per hour. There
is no stream (webhooks need a public endpoint). `Test` lists the devices once. A later alternative is the LocalAPI of
a `tailscaled` sidecar, which gives realtime peer state at the price of one tailnet device.
