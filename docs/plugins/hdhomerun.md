# HDHomeRun plugin (`hdhomerun`)

Shows an HDHomeRun network TV tuner: which tuners are in use (channel, signal strength, signal quality, symbol quality,
network rate), the model and firmware, whether a firmware upgrade is available, and whether a channel scan is running.
Read-only: only `GET /discover.json`, `GET /status.json` and `GET /lineup_status.json`. It never starts a channel scan
and never opens a video stream. The address of the client that is watching a tuner (`TargetIP`) is not read into the state.

## The account to create

None: the device has no authentication and is only reachable on your LAN. Give its base URL, for example
`http://hdhomerun.example.net`. Older models and the Prime have no `lineup_status.json`; the scan state is then left out.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Device URL.** Base URL of the tuner on the LAN, e.g. http://hdhomerun.example.net (the device has no authentication) |
| `strength_warn` | integer | `40` | **Signal strength warning.** Warn when an active tuner's signal strength is below this (%) |
| `quality_warn` | integer | `60` | **Signal quality warning.** Warn when an active tuner's signal quality is below this (%) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.upgrade` | `ok` / `info` / `warn` / `crit` | `"info"` | **upgrade.** |
| `severity.poor_signal` | `ok` / `info` / `warn` / `crit` | `"warn"` | **poor signal.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Firmware upgrade available (`UpgradeAvailable` in `discover.json`) | info (`upgrade`) |
| An active tuner has signal strength below `strength_warn` or quality below `quality_warn` | warn (`poor_signal`) |
| Tuner idle | ok |
| Device not reachable or answers nonsense | the source is `failed`: an unknown problem, the last data stays on screen with its age |

Tuners that are not in use are never judged by signal.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: device state, tuners in use, firmware, lineup scan. Renders from 40x8 |
| `tuners` | Table with one row per tuner: channel, signal, quality, symbol quality, rate. Box option `only_active` |
| `problems` | The problems of this source |

## Request rate

Three `GET` requests per poll (default every 30 seconds), all small.
