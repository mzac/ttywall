# 3D printer plugin (`printer3d`)

Shows a 3D printer's print job: state, file, progress with the time left, layer, and nozzle and bed temperatures.
Two backends: **Moonraker** (Klipper, with Fluidd or Mainsail) and **OctoPrint**. Read-only: `GET` requests, and for Moonraker a
websocket with two read methods.
ttywall **never sends G-code and never starts, pauses, resumes or cancels a print**.

Moonraker: `GET /server/info` and `GET /printer/objects/query` (`print_stats`, `display_status`, `virtual_sdcard`,
`extruder`, `heater_bed`, `webhooks`). OctoPrint: `GET /api/job` and `GET /api/printer`. Not yet verified against
real printers: if a field differs, Test and the source status say so.

With `live` (default, Moonraker only) ttywall opens `/websocket` and sends exactly two JSON-RPC methods, a closed
list in the code: `server.info` (once per `interval`, to check the link and Klipper's state) and
`printer.objects.subscribe` (asks to be told about changes of the objects above; it changes nothing on the printer).
State changes then show at once, temperatures and progress about every 2 seconds. When the websocket cannot be opened,
closes or stops answering, ttywall polls with `GET` as above and tries the websocket again after a minute; a restart
of Klipper is followed by a new subscription. `live: false` only polls.

The time left is estimated from the elapsed print time and the progress (Moonraker) or taken from OctoPrint's
`printTimeLeft`; it counts down on the display between polls. OctoPrint does not report layers.

## The account to create

- **Moonraker**: when ttywall's address is in `trusted_clients` of `moonraker.conf`, no key is needed. Otherwise create an
  API key (Moonraker `GET /access/api_key` as a logged-in user, or an `[authorization]` key) and enter it as the
  `api_key` secret; it is sent as `X-Api-Key`.
- **OctoPrint**: create an **application key** (Settings > Application Keys) or use the user's API key; it is required.
  OctoPrint's `/api/job` and `/api/printer` need only the permissions to read the job and the printer state.

Use `ca_file` or `fingerprint` for an internal certificate authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `backend` | `moonraker` / `octoprint` | `"moonraker"` | **Software.** moonraker (Klipper: Fluidd, Mainsail) or octoprint |
| `url` * | string (uri) |  | **URL.** Base URL, e.g. http://printer.example.com (Moonraker) or http://octopi.example.com (OctoPrint) |
| `name` | string |  | **Printer name.** Shown on the widgets and in problems. Empty: 'printer' |
| `show_filename` | boolean | `true` | **Show the file name.** Show the name of the file being printed on the widgets |
| `live` | boolean | `true` | **Live updates (Moonraker).** Subscribe to changes over Moonraker's websocket (read-only); polling is used when that does not work |
| `severity` | group |  | **Severity mapping.** What each printer state means here *Advanced.* |
| `severity.paused` | `ok` / `info` / `warn` / `crit` | `"warn"` | **paused.** |
| `severity.error` | `ok` / `info` / `warn` / `crit` | `"warn"` | **error.** |
| `severity.shutdown` | `ok` / `info` / `warn` / `crit` | `"crit"` | **shutdown.** |
| `severity.finished` | `ok` / `info` / `warn` / `crit` | `"info"` | **finished.** |
| `severity.offline` | `ok` / `info` / `warn` / `crit` | `"info"` | **offline.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | API key (Moonraker: only when it is not a trusted client; OctoPrint: required, an application key or the global key) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| State | Severity (key in `severity`) |
|---|---|
| Print paused | warn (`paused`) |
| Printer error (Klipper `error`; OctoPrint error state) | warn (`error`), with Klipper's message |
| Klipper in `shutdown`/`error` (thermal runaway, MCU shutdown) | crit (`shutdown`) |
| Print finished (until the next job starts) | info (`finished`) |
| Klipper not connected, OctoPrint not connected to the printer | info (`offline`) |
| Idle, printing, cancelled | ok |
| Moonraker/OctoPrint not reachable | the source is `failed`: an unknown problem, and the last data stays on screen with its age |
| Wrong or missing key | `auth failed`, not retried quickly |

Only warn and crit are problems that flash; to have a finished print flash until it is acknowledged, set `finished`
to `warn`. A powered-off printer is not a failure: set `offline` to `ok` (or leave it at `info`). Every problem clears when the
state returns to idle or printing. The item key is `printer`, its title the `name` option.

## Facts

For value widgets and the core `strip` widget: `state` (`idle`, `printing`, `paused`, `finished`, `cancelled`, `error`,
`shutdown`, `offline`), `printing`, `progress` (percent), `time_left` and `elapsed` (seconds), `eta` (epoch seconds),
`live` (true while the websocket is in use), `file`, `layer`, `layers`, `nozzle`, `nozzle_target`, `bed`, `bed_target` (degrees Celsius), `message`, `strip`
(for example `42% 27m left`).

## Widgets

| Widget | Shows |
|---|---|
| `job` | State and file name, a progress bar with the percentage, time left and layer, nozzle and bed temperature bars (green at target, amber while heating). Renders from 40x8 |
| `tile` | Compact: name, state with progress and time left, a bar, and the temperatures |
| `problems` | The problems of this source |

## Request rate

Live (Moonraker): one websocket, one `server.info` per `interval`. Polling: two `GET`s per poll (default every 15
seconds); one while Klipper is not ready. An answer or message larger than 1 MiB is refused.
