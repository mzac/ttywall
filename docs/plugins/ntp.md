# NTP plugin (`ntp`)

![Studio clock page](../images/studio-clock.webp)

Watches time servers and ttywall's own clock: the offset and round-trip delay of each server, its stratum, reference
(`GPS`, `PPS` or the upstream address), root delay and dispersion, the leap indicator, a short history for
sparklines, and a problem when a server is unreachable, unsynchronised, off by too much, higher in the hierarchy than
you expect, or when the clock of the machine ttywall runs on has drifted away from the servers. The time on a wall
display is only worth looking at when it is right.

Read-only in the only way a time query can be: plain SNTP client requests (RFC 4330 / 5905, mode 3, version 4, UDP port
123). ttywall never configures or steers a server and never sets any clock.

## The account to create

None: a time query needs no login. The ttywall host must be allowed to send UDP to port 123 of the servers and receive the
answers. In a container that is the default; a firewall that drops outgoing UDP 123 makes every server "unreachable".
Prefer **your own** servers (a stratum-1 GPS/PPS box, the router, a chrony/ntpd host) over hammering the public pool.
The query reveals nothing but the source address of ttywall to the server.

## Request rate and Kiss-o'-Death

One request (48 bytes) per server and poll. The default interval is **64 seconds** (the usual minimum poll of NTP), the
interval is never accepted below **16 seconds**, a random jitter of up to 10 % spreads the polls, start times inside a
poll are spread over a second and at most 8 servers are queried at the same time.

A server may answer with a *kiss-o'-death* packet (stratum 0 and a code). ttywall honours it:

| Code | What ttywall does |
|---|---|
| `RATE` | Stops asking that server for at least twice the interval, doubling after every further `RATE` (at most one hour). The row shows `WAIT`, the problem is a warning (`kiss`) |
| `DENY`, `RSTR` | The server refuses us: no request for an hour, then one try |
| any other (`INIT`, `STEP`, ...) | Not a request to go away: the server has no time to give yet. Shown as unsynchronised (`UNSYNC`), polled as usual |

While a server is in back-off nothing is sent to it. A server that answers once without a kiss starts over.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `targets` * | list of text |  | **Servers.** One per line: 'host' or 'name=host', then optional key=value pairs: port=123, version=4, warn_ms=50, crit_ms=500, expected_stratum=1. Example: gps=ntp1.example.net expected_stratum=1 |
| `fail_after` | integer | `3` | **Failed polls in a row.** A server that does not answer this many polls in a row is unreachable |
| `warn_ms` | number | `100` | **Offset warning.** Difference between the server's clock and ttywall's that is a warning (ms) |
| `crit_ms` | number | `1000` | **Offset critical.** Difference that is critical (ms) |
| `expected_stratum` | integer |  | **Expected stratum (default).** A server with a higher stratum is a warning (e.g. 1 for a GPS box that fell back to network time). Empty: not judged |
| `check_own_clock` | boolean | `true` | **Check ttywall's own clock.** Compare the clock of the ttywall host with the median of the servers |
| `own_clock_ms` | number | `500` | **Own clock tolerance.** Difference of ttywall's clock from the servers' median that is a problem, and the limit for the NTP lock lamp (ms) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **down.** |
| `severity.unsynced` | `ok` / `info` / `warn` / `crit` | `"crit"` | **unsynced.** |
| `severity.offset` | `ok` / `info` / `warn` / `crit` | `"warn"` | **offset.** |
| `severity.stratum` | `ok` / `info` / `warn` / `crit` | `"warn"` | **stratum.** |
| `severity.kiss` | `ok` / `info` / `warn` / `crit` | `"warn"` | **kiss.** |
| `severity.own_clock` | `ok` / `info` / `warn` / `crit` | `"warn"` | **own clock.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

A server is one line: `host` or `name=host`, optionally followed by `key=value` pairs separated by spaces:

```
gps=ntp1.example.net expected_stratum=1 warn_ms=5 crit_ms=50
router=192.0.2.1
lab=198.51.100.7 port=1123 version=3
v6=2001:db8::1
```

IPv4 and IPv6 (a bare address or a name; the first address the name resolves to is used). `warn_ms`, `crit_ms` and
`expected_stratum` per server override the source's defaults; names must be unique, at most 20 servers. `timeout`
(runtime option, default 2 s) is how long to wait for an answer.

Offset is the server's clock minus ttywall's (positive: the server is ahead), computed from the four timestamps of the
exchange: `offset = ((T2-T1) + (T3-T4)) / 2`, `delay = (T4-T1) - (T3-T2)`.

## What counts as a problem

One item per server (`target/<name>`), cleared by the next good poll, plus one for ttywall's own clock.

| Condition | Severity (key in `severity`) |
|---|---|
| No answer for `fail_after` polls in a row (default 3), or the name does not resolve | crit (`down`) |
| The same, fewer polls in a row | info, not a problem yet |
| Stratum 16, leap indicator "alarm", or an answer without a time | crit (`unsynced`) |
| Offset at or above `warn_ms` (default 100 ms) | warn (`offset`) |
| Offset at or above `crit_ms` (default 1000 ms) | crit |
| Stratum above `expected_stratum` (a GPS box that lost its fix and fell back to network time) | warn (`stratum`) |
| Leap second announced (indicator 1 or 2) | info |
| Kiss-o'-death `RATE` / `DENY` / `RSTR` | warn (`kiss`) |
| ttywall's clock differs from the **median offset of the servers that answered** by more than `own_clock_ms` (default 500 ms) | warn (`own_clock`), item `clock/ttywall` |

A wrong clock on the ttywall host means wrong clocks, schedules and ages on every display. The median is robust against one
bad server, so list at least three servers if you want the own-clock check to be trusted; with one server it is that server's
word. Turn it off with `check_own_clock: false`.

## Facts

| Fact | Value |
|---|---|
| `lock` | `locked`: a synchronised server answered and ttywall's clock is within `own_clock_ms` of the median; `free-run`: no usable reference, only unsynchronised servers, or the clock is further off; `unknown`: nothing known yet. The lamps of the studio clock (`lamps:` with `fact: lock`, `on: locked`) use it |
| `offset_ms` | Median offset of the servers that answered (ttywall's clock against them) |
| `stratum`, `refid`, `best` | Stratum, reference and name of the best server (lowest stratum, then smallest offset) |
| `max_offset_ms`, `synced`, `reachable`, `total` | The summary numbers |
| `summary` | e.g. `4/4 synced, max offset 0.8 ms, stratum 1 via GPS` |
| `targets` | One row per server: `name`, `host`, `port`, `state` (`ok warn crit down pending unsync backoff`), `stratum`, `refid`, `offset_ms`, `delay_ms`, `jitter_ms` (RMS of successive offset differences), `root_delay_ms`, `root_dispersion_ms`, `leap`, `note`, `history` (offsets), `delay_history` |

## Widgets

| Widget | Shows |
|---|---|
| `list` | One row per server, worst first: state (`SYNC`, `OFF`, `BAD`, `DOWN`, `UNSYNC`, `WAIT`), stratum, reference, offset, delay, jitter and an offset sparkline (from 72 columns). Renders from 40x8; columns that do not fit drop, low priority first |
| `summary` | `4/4 synced, max offset 0.8 ms, stratum 1 via GPS`, the lock state (`NTP LOCK` / `NTP FREE-RUN`) with the clock offset, then the servers that are not fine |

Both are drawn in text; the studio clock scene (docs/display-device.md, graphics scenes) shows `lock` as a lamp.
