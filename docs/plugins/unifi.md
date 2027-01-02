# UniFi Network plugin (`unifi`)

Shows WAN state, adopted devices, client counts and gateway load of one UniFi Network site, and turns an offline
WAN or device into a problem. Polling only; read-only (only `GET`).

## The account to create

On the gateway (UniFi OS) create a **dedicated local admin with the View Only role** (not your own account, not a
cloud/SSO account), sign in as that user and create an **API key** (Control Plane, Integrations). Enter the key as the
`api_key` secret; it is sent in the `X-API-KEY` header. A key has the rights of the admin that made it, so a View Only
admin keeps it read-only.

- **VERIFY** which paths a View Only key may read on your firmware: some classic and v2 statistics paths have needed a
  full admin. If a path is refused (HTTP 403) the source shows `auth failed` and the message names the path and the
  role; switch to `api: integration` (smaller, official) or widen the role knowingly. A rejected key (401) is also
  `auth failed`.
- The gateway has a self-signed certificate. Do not turn verification off: pin it with `fingerprint` (SHA-256 of the
  certificate, shown by your browser) or give `ca_file`.
- `api: classic` reads `/proxy/network/api/s/<site>/stat/health`, `stat/device` and `stat/sta` (WAN health, device
  load and temperature, clients). `api: integration` reads the official Integration API
  `/proxy/network/integration/v1/sites`, `.../devices` (paged) and `.../clients?limit=1` (count only); it has no WAN
  health, so there are no WAN items, loads or temperatures. For a standalone Network Application set `base_path` to
  an empty value. The v2 API and the undocumented WebSocket event feed are not used.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Gateway URL.** https://gateway.example.com (the self-signed certificate: pin it with `fingerprint`) |
| `site` | string | `"default"` | **Site.** Site name (classic: the short name in the URL; integration: name or reference) |
| `api` | `classic` / `integration` | `"classic"` | **API family.** classic has WAN health, temperatures and loads; integration is the official, smaller API |
| `base_path` | string | `"/proxy/network"` | **Path prefix.** /proxy/network on UniFi OS gateways; empty for a standalone Network Application *Advanced.* |
| `device_interval` | integer | `30` | **Device poll.** (s) *Advanced.* |
| `client_interval` | integer | `60` | **Client poll.** (s) *Advanced.* |
| `unreachable_after` | integer | `180` | **Unreachable after.** Seconds of failed requests before the gateway counts as unreachable (s) *Advanced.* |
| `temp_warn` | number | `85` | **Temperature warning.** Gateway temperature in degrees C (C) |
| `mem_warn` | number | `90` | **Memory warning.** Gateway memory use in percent (%) |
| `wan_loss_warn` | number | `2` | **WAN loss warning.** Percent loss (100 minus availability) over 3 polls; 0 turns it off (%) |
| `wan_latency_warn` | number | `150` | **WAN latency warning.** Milliseconds over 3 polls; 0 turns it off (ms) |
| `wan_history` | boolean | `true` | **WAN traffic history.** Read the 24 h WAN traffic and latency history every 5 minutes (classic API) for the graph widget *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.wan_down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **wan down.** |
| `severity.device_offline` | `ok` / `info` / `warn` / `crit` | `"crit"` | **device offline.** |
| `severity.ap_offline` | `ok` / `info` / `warn` / `crit` | `"warn"` | **ap offline.** |
| `severity.upgrading` | `ok` / `info` / `warn` / `crit` | `"info"` | **upgrading.** |
| `severity.hot` | `ok` / `info` / `warn` / `crit` | `"warn"` | **hot.** |
| `severity.memory` | `ok` / `info` / `warn` / `crit` | `"warn"` | **memory.** |
| `severity.wan_quality` | `ok` / `info` / `warn` / `crit` | `"warn"` | **wan quality.** |
| `talkers` | `off` / `hidden` / `short` / `full` | `"off"` | **Top talkers.** The clients using the most traffic now, for the talkers widget (classic API). Client names are personal: full names, short (initials), hidden (client 1, client 2), or off |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Local API key (X-API-KEY) made by a dedicated local View Only admin | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Object | Condition | Severity (key in `severity`) |
|---|---|---|
| WAN / WAN 2 | Health status `error` (down) or `warning` (degraded, failed over to the other WAN) | crit (`wan_down`) |
| Device | Adopted gateway or switch offline (disconnected, heartbeat missed, isolated) | crit (`device_offline`) |
| Device | Adopted access point offline | warn (`ap_offline`) |
| Device | Upgrading, provisioning or adopting | info (`upgrading`) |
| Gateway | Temperature at or above `temp_warn` (85 C) | warn (`hot`) |
| Gateway | Memory use at or above `mem_warn` (90 %) | warn (`memory`) |
| WAN | Loss over `wan_loss_warn` (2 %, computed as 100 minus the reported availability) or latency over `wan_latency_warn` (150 ms), for 3 polls in a row | warn (`wan_quality`) |

Devices that are not adopted are not shown. A `/` in a device name becomes `_`; a second device with the same name gets
the end of its MAC address appended. Item keys: `wan/wan`, `wan/wan2`, `device/<name>`, `hot/<name>`,
`mem/<name>`, `wanloss/<wan>`, `wanlat/<wan>`. There is no acknowledgement in UniFi, so nothing is shown as
acknowledged upstream.

**The gateway is unreachable only after `unreachable_after` seconds (180) of failed requests** in a row: single
timeouts are normal on these devices and are ignored (the previous picture stays and the source stays fresh). A
rejected key, a malformed answer, an unknown site or a certificate that does not match (CA or pinned `fingerprint`)
fail at once, without that grace. After the grace the source is `failed` and the box shows the age of the old data. The field names of the
health answer (`uptime_stats`, `gw` stats) differ between firmware versions: VERIFY on yours; absent fields just
mean the facts and checks that need them are skipped.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `summary` | WAN state, address, latency and loss; devices online; clients (wired/wifi); gateway cpu, memory, temperature. | none |
| `wan` | One row per WAN uplink (WAN, WAN 2): state, latency, packet loss and address. Needs the classic API (the integration API reports no WAN health). Traffic per uplink is not published. | none |
| `devices` | Adopted devices, offline first: state, kind, firmware. | `max` |
| `talkers` | Busiest clients now: name, download and upload rate, bar ([Top talkers](#top-talkers)). | `max` (10, up to 20), `names` |
| `problems` | This source's problem list. | `max` |
| `graph` | The 24 h WAN traffic and latency graph (classic API; [docs/graph.md](../graph.md)). | see the page |

## Top talkers

The `talkers` widget lists the clients using the most traffic now. It needs the source option `talkers` (off by
default, because the names of devices are personal) and the classic API; it makes **no extra request**, the rates are
in the `stat/sta` answer already read for the client counts. They are as fresh as `client_interval` (60 s; lower it for
a livelier list).

```yaml
sources:
  - {id: unifi, type: unifi, url: "https://gateway.example.com", api_key_env: UNIFI_KEY, talkers: short}
pages:
  net:
    boxes:
      - {widget: unifi.talkers, at: [0, 0, 12, 4], options: {max: 5}}
```

| `talkers` | What is kept of a client's name |
|---|---|
| `off` (default) | Nothing; the list is not built |
| `hidden` | No name: `client 1`, `client 2` (by rank, so a number does not follow one device) |
| `short` | Initials: `alex-phone` is `A.P.` |
| `full` | The alias set in UniFi, else the hostname, else `unnamed` |

The setting applies before anything leaves the plugin: the state, the API and every display only ever get what it
allows. The box option `names` (`full`, `short`, `hidden`) can hide more in one box, never less. Addresses and MAC
addresses are never kept. Rates are bit/s; `DOWN` is what the client receives. The bar compares download plus upload
with the busiest client. Up to 20 clients with traffic are kept. **VERIFY** the rate fields (`tx_bytes-r`,
`rx_bytes-r`, `wired-tx_bytes-r`, `wired-rx_bytes-r`) on your firmware.

## Request rate

The WAN history (`wan_history`, classic API only) is one more read-only `GET` on `/proxy/network/v2/api/site/<site>/aggregated-dashboard`
(`historySeconds=86400`) every 5 minutes. If the key may not read it or the controller has no such endpoint, the graph stays
empty and the source is not affected; set `wan_history: false` to stop asking.


Classic: `stat/health` every `interval` (10 s), `stat/device` every `device_interval` (30 s), `stat/sta` every
`client_interval` (60 s), about 0.2 requests per second. Integration: devices every 30 s (one request per 200
devices), clients every 60 s, and the site id once. **At most 2 requests are in flight at any time** (the gateway
times out under bursts). Not a stream. `Test` makes one request.

The source publishes the fact `strip` for the core `strip` widget, such as `ok 14 ms` (WAN status and latency; `down` or `degraded` when not ok; `2 off` added when devices are offline).
