# Starlink plugin (`starlink`)

Shows the local status of a Starlink dish: link state, download and upload throughput, latency, packet loss, how much
of the sky is obstructed, the dish's own alerts (thermal throttling, motors stuck, software update pending ...) and
the outages ttywall has seen in the last 24 hours. The dish answers on your own network; no Starlink account and no
password are involved, so this source has no secrets.

**Read-only.** Each poll makes one gRPC-Web `POST` to `<url>/SpaceX.API.Device.Device/Handle` carrying a `get_status`
request (that is how gRPC calls are made over HTTP; it is a read). The plugin builds no other request: it never sends
reboot, stow, factory reset, firmware or configuration calls, and the tests assert the exact request bytes.

There is no gRPC library and no `.proto` compiler: a small protobuf reader (`plugins/_grpcweb.py`) parses the
answer. The dish serves gRPC-Web over plain HTTP on port 9201 (the plain gRPC port 9200 is HTTP/2 and is not used).

**Not yet verified against a real dish.** The message layout (field numbers) is the community-documented
`SpaceX.API.Device` one, collected in one table at the top of `plugins/starlink.py`. The link state comes from the
outage in progress (current firmware has no state field; none = connected), else from the older `state` field. A
field found with another type than expected is read as absent rather than failing the source, and **Test** names it
("fields not understood ..."); an answer with nothing that says what the link is fails with "the status has no state".

## The account to create

None. The dish's local interface needs no login, so there is no account, token or permission to create, and nothing
secret to enter. The only requirement is network reachability (below).

## Reaching the dish

The dish is at `192.168.100.1` on the network of the Starlink router. ttywall must be able to reach it: with the
Starlink router in bypass mode or behind your own router, add a route to `192.168.100.0/24` (and, in Docker or
Kubernetes, make sure the container can reach it; host networking is not needed, a route is). The default `url` is
`http://192.168.100.1:9201`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` | string (uri) | `"http://192.168.100.1:9201"` | **Dish URL.** gRPC-Web endpoint of the dish: http://<dish address>:9201 (the plugin adds the path) |
| `obstruction_warn` | number | `5` | **Obstruction warning.** Share of the sky that is blocked, at or above which it is a problem. 0 turns it off (%) |
| `loss_warn` | number | `5` | **Packet loss warning.** Current ping drop rate at or above which it is a problem. 0 turns it off (%) |
| `latency_warn` | number |  | **Latency warning.** Ping latency to the satellite network at or above which it is a problem. Empty: not judged (ms) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.disconnected` | `ok` / `info` / `warn` / `crit` | `"crit"` | **disconnected.** |
| `severity.booting` | `ok` / `info` / `warn` / `crit` | `"warn"` | **booting.** |
| `severity.obstruction` | `ok` / `info` / `warn` / `crit` | `"warn"` | **obstruction.** |
| `severity.loss` | `ok` / `info` / `warn` / `crit` | `"warn"` | **loss.** |
| `severity.latency` | `ok` / `info` / `warn` / `crit` | `"warn"` | **latency.** |
| `severity.alert` | `ok` / `info` / `warn` / `crit` | `"warn"` | **alert.** |
| `severity.update` | `ok` / `info` / `warn` / `crit` | `"info"` | **update.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Link `searching` or otherwise not connected (the cause, such as "no satellites", is in the detail) | crit (`disconnected`), on the item `link` |
| Link `booting` | warn (`booting`) |
| Obstruction at or above `obstruction_warn` (default 5 %) | warn (`obstruction`), on `obstruction` |
| Current packet loss at or above `loss_warn` (default 5 %) | warn (`loss`), on `loss` |
| Latency at or above `latency_warn` (not judged unless set) | warn (`latency`), on `latency` |
| A dish alert: motors stuck, thermal throttle, mast not vertical, unexpected location, slow Ethernet link | warn (`alert`), one item `alert/<name>` each |
| Thermal shutdown | crit (unless you set `severity.alert`) |
| Software update pending, roaming | info (`update`) |
| Dish not reachable | the source is `failed`: an unknown problem, the last data stays on screen with its age |

Problems clear on the first poll without the condition.

## Facts and widgets

Facts for value widgets and rules: `state`, `uptime` (seconds), `down_mbps`, `up_mbps`, `latency_ms`, `loss_pct`,
`obstruction_pct`, `obstructed_now`, `alerts` (names), `outages_24h`, `outage_seconds_24h`, `hardware`, `software`,
`strip` (such as `180/22 Mbit/s`, or the state when not connected), `cause` (why the link is down), `outage_now`
(seconds, only during an outage), `interval`, the limits `obstruction_warn`, `loss_warn` and `latency_warn` (0 = not
judged), and the history `history_at` (time of each poll), `history_down`, `history_up`, `history_latency` and
`history_loss`: one entry per poll in each, empty (`null`) where there was no value, so all share one time axis.

| Widget | Shows |
|---|---|
| `status` | KPI blocks (link and uptime, down, up, latency, loss, obstructed) and, with room, sparklines of down, up and ping. Three compact lines below 3 tile rows |
| `outages` | One bar for the last 24 hours (a red block where the link was down) and the latest outages with age, duration and cause |
| `problems` | The problems of this source |

The sparklines hold the polls of about the last hour since ttywall started (120 to 720 samples, in memory; they leave
out polls without a value). The outage list is what ttywall
itself has seen: the dish reports only the outage in progress in its status, so an outage that ended while ttywall
was not running is not known. The list is kept in the runtime state and survives a restart.

The `status` box takes `pixels` (`auto` or `off`).

## Graphics page and picture box

Optional, per display: on a display in graphics mode ([display device](../display-device.md)) a full-screen dish page.
Text displays stay as they are.

![Starlink page](../images/starlink-page.png)

In the web interface: **Displays > Pages > New Starlink page**. In YAML:

```yaml
pages:
  uplink:
    graphics:
      scene: starlink
      source: dish             # the id of a starlink source
      title: Starlink          # optional heading
```

Further options: `hour_format` (`inherit`, `24h`, `12h`), `tz`, and `alerts: false` (no coloured border while there is a
problem). The page shows the link state, the blocked share of the sky (a number and a gauge arc; there is no
directional obstruction map, the plugin reads only the share), download and upload with the last hour's peak and
average, latency and loss against their limits, the last hour of all four on one time axis (red bands: link down), the
outages of 24 hours and the dish alerts. The scales grow when a value is above them. When the source is missing, is not
a starlink source, has failed or is stale, the values show as unknown with the reason; the history keeps its place in
time. A page without `boxes` shows the `status`, `outages` and `problems` widgets as its text version (text displays,
the mirror, `/view`); a page with `boxes` shows those.

A `starlink.status` box on a mixed page is drawn as a picture too (option `pixels: off` keeps the text). Small boxes
leave out the dome and then the lower rows; a dish alert that is a problem then takes the place of the uptime. The
border has the colour of the worst state.

![Starlink box](../images/starlink-box.png)

## Request rate

One `POST` per poll (default every 30 seconds).
