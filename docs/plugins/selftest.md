# Self-test plugin (`selftest`)

Scripted fake problems to exercise the dashboard, flashing, acknowledgement and staleness without a real source. With no scenario a built-in demo runs (critical after 30 s, resolves after 2 min, a flapping warning, a 3-minute loop). Fake problems are marked as demo items; never leave it enabled on a screen people rely on.

## The account to create

None: this plugin reads nothing from outside ttywall.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `events` | list of groups |  |  |
| `fail` | list of groups |  |  |
| `flaps` | list of groups |  |  |
| `items` | list of groups |  |  |
| `loop` | any |  |  |
| `stale` | list of groups |  |  |
| `wan_series` | boolean | `false` | **Synthetic WAN series.** Also publish 24 h of made-up WAN traffic and latency as series (wan.rx ...) and a WAN address fact (wan/ip, 203.0.113.7), for the graph widget (demo and screenshots) |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

Only what the scenario declares (items, events, flaps, stale windows, failures). Durations are seconds or `30s`, `5m`.

## Widgets

Widgets: `summary` (counts and worst severity), `items` (rows; options `all`, `max`).

## Request rate

None (no network). Interval 5 s by default.
