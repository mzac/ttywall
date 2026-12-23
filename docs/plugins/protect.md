# UniFi Protect plugin (`protect`)

![Camera page](../images/cameras.webp)

Cameras, sensors, lights and the console of a UniFi Protect console through its **Integration API**: the list of
cameras (with an offline problem each), sensor and light health, NVR facts, and snapshots (or, optionally, the RTSPS live stream through ffmpeg) for camera pages
([camera.md](camera.md#a-camera-page)). Read-only: the plugin has one request function that can only issue `GET`, and
only for the paths in the table below. The same API has `PATCH`, PTZ and a `POST` that creates streams: none of them is reachable.

**Needs `ffmpeg`** (in the container image) only when `stream` is not `off`; snapshots work without it. The source picker
shows a needs-tool badge when `ffmpeg` is not on the server's PATH.

Checked against Ubiquiti's published OpenAPI document for UniFi Protect 7.2.105 (`developer.ui.com/protect`):

| Use | Request |
|---|---|
| Test | `GET /proxy/protect/integration/v1/meta/info` |
| Camera list | `GET .../v1/cameras` (`id`, `name`, `state`: `CONNECTED`, `CONNECTING`, `DISCONNECTED`) |
| Sensors (option `sensors`, default on) | `GET .../v1/sensors` (`state`, `batteryStatus.percentage`/`isLow`, `stats.temperature/humidity/light.value`, `isOpened`) |
| Lights (option `lights`) | `GET .../v1/lights` (`state`, `isLightOn`) |
| NVR (option `nvr`, default on) | `GET .../v1/nvrs` (name) and the version from `meta/info` |
| Picture | `GET .../v1/cameras/{id}/snapshot?highQuality=true|false` (`image/jpeg`, 503 when the camera is offline) |
| Live stream (optional) | `GET .../v1/cameras/{id}/rtsps-stream` (`high`/`medium`/`low`/`package`: a URL or null) |

## The account to create (the API key)

Create an API key in Protect (Integrations) and give it as the `api_key` secret; it is sent in the `X-API-KEY` header.

**VERIFY on your console** (not in the published document, so unconfirmed):

1. The header is `X-API-KEY`.
2. Whether a key can be limited to reading. The document has no scopes, so **the key can probably also change
   things**: make it with a dedicated, restricted Protect user if your version allows it. ttywall only ever sends the
   `GET`s above.
3. A bad key answers 401 or 403 (both are "auth failed", not retried for 15 minutes) and what rate limit applies
   (429 backs off).
4. The size and speed of a snapshot without `high_quality` (reports say 640x360).
5. The RTSPS address looks like `rtsps://<console>:7441/<token>?enableSrtp` and ffmpeg plays it. The address carries a
   token, so ttywall treats it as a secret: never stored, logged or shown.
6. The oldest Protect version that has the snapshot endpoint.

The console has a self-signed certificate: pin it with `fingerprint` (SHA-256) or give `ca_file`; do not turn
verification off.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Console URL.** https://console.example.net (the self-signed certificate: pin it with `fingerprint`) |
| `high_quality` | boolean | `false` | **High quality snapshots.** Ask for the full resolution snapshot (larger, slower) |
| `stream` | `off` / `low` / `medium` / `high` | `"off"` | **Live stream.** off: snapshots. Otherwise ffmpeg reads this RTSPS stream (VERIFY on a console) *Advanced.* |
| `cameras` | list of text |  | **Only these cameras.** Camera names or ids, one per line (empty: all) |
| `sensors` | boolean | `true` | **Sensors.** Read the sensors (battery, leak, door/window, temperature, humidity, light) |
| `lights` | boolean | `false` | **Lights.** Read the floodlights (connected, on/off) |
| `nvr` | boolean | `true` | **NVR.** Read the console (name, version; load and storage when the console reports them. VERIFY) |
| `offline_grace` | integer | `0` | **Offline grace (seconds).** A camera or sensor counts as a problem only after it has been offline this long (120 suits a dead-camera alert); 0: at once |
| `storage_warn` | integer | `85` | **NVR storage warn (%).** Storage used at or above this is a warning when the console reports it (0: off) *Advanced.* |
| `storage_crit` | integer | `95` | **NVR storage critical (%).** Storage used at or above this is critical (0: off) *Advanced.* |
| `retention_warn_days` | number | `0` | **Retention warn (days).** Warn when the days of video kept fall below this (0: off) *Advanced.* |
| `locks` | boolean | `false` | **Locks.** Read the door locks (locked/unlocked, jammed, offline) |
| `chimes` | boolean | `false` | **Chimes.** Read the doorbell chimes (connected or offline) |
| `motion_info_minutes` | integer | `0` | **Recent motion (minutes).** A camera with motion in the last minutes shows as info (when the console reports the time; 0: off) *Advanced.* |
| `severity` | group |  | **Severity overrides.** *Advanced.* |
| `severity.camera_offline` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Camera offline.** |
| `severity.sensor_offline` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Sensor or light offline.** |
| `severity.battery_low` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Sensor battery low.** |
| `severity.leak` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Leak detected.** |
| `severity.tamper` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Sensor tampering.** |
| `severity.not_recording` | `ok` / `info` / `warn` / `crit` | `"info"` | **Camera connected but not recording.** |
| `severity.update_available` | `ok` / `info` / `warn` / `crit` | `"info"` | **Camera firmware update available.** |
| `severity.disk_failed` | `ok` / `info` / `warn` / `crit` | `"crit"` | **NVR disk failed.** |
| `severity.lock_jammed` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Lock jammed.** |
| `severity.event` | `ok` / `info` / `warn` / `crit` | `"info"` | **Events (rings, detections).** |
| `events` | boolean | `false` | **Events.** Keep a list of recent doorbell rings and detections (reads the console's event WebSocket, read only; VERIFY) |
| `event_kinds` | list of text | `["ring", "smart"]` | **Event kinds.** ring: doorbell; smart: person, vehicle, animal, package; motion; sensor: door, leak, tamper |
| `events_minutes` | integer | `60` | **Event age (minutes).** An event is shown for this long |
| `events_max` | integer | `20` | **Events shown.** At most this many events as items *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Protect API key (X-API-KEY). VERIFY: the key may not be limitable to read-only; ttywall only sends GETs | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

Camera pages use the camera's id (as listed in the facts) or its name. Pictures follow the same privacy rules as every
camera input: in memory only, shown on displays only, never in the web interface (see [camera.md](camera.md)). With
`stream` set and an address from the console, ffmpeg reads the RTSPS stream (picture every interval); otherwise snapshots
are used. Snapshots go to the console one at a time (a console answers some requests that arrive together with HTTP 500 "Unexpected error"), and a 500, 502 or 504 is retried once after half a second before the camera shows the error. A camera can also be a box on a text page (widget `<source>.camera`,
[camera.md](camera.md#a-camera-box-on-a-text-page)).

## What counts as a problem

A camera whose state is `DISCONNECTED` is an item `camera/<id>` with the severity `severity.camera_offline` (default
warn); `CONNECTING` is not a problem. A source that cannot reach the console or is refused is the usual `failed` /
`auth failed` source problem. A camera that is offline simply has no picture on a camera page (the tile says why).

### Sensors, lights and the NVR (#52)

Each is an extra list read every interval; a console or key that answers 403, 404 or 501 for one of them simply has
none of it (no failure). Items: `sensor/<id>` (severity: offline = `sensor_offline`, leak = `leak` (default crit),
tampered = `tamper`, battery low = `battery_low`; an open door or window is shown, not a problem; the detail shows
the temperature and humidity) and `light/<id>` (offline only). Facts: `sensor/<id>/{name,state,battery,temperature,
humidity,light,open,motion_at,open_at,leak_at}`, `light/<id>/{name,on}`, `nvr/{name,version}`.

Health items (#52), all from fields the console may or may not report (VERIFY, absent means no item):
`offline_grace` holds an offline camera or sensor back as "offline (grace)" (severity ok) until it has been offline that
many seconds (120 for a dead-camera alert; default 0 = at once; set `severity.camera_offline: crit` for crit). A
connected camera with `isRecording: false` whose recording mode is `always` (with motion or detection recording, not
recording between events is normal) is `severity.not_recording` (default info) and
`updateAvailable` adds "update available" (`severity.update_available`, default info). `nvr/storage` (warn at
`storage_warn` %, crit at `storage_crit` %, from `storageUsedPercent` or used/total bytes), `nvr/retention` (warn below
`retention_warn_days`) and `nvr/disk/<n>` (`severity.disk_failed`, default crit, from a `disks` list with `state` or
`healthy`). Never fetches pictures for these.

Locks, chimes, doorbell message, recent motion (#52, all VERIFY, GET only): option `locks` reads `GET .../v1/locks`
(`state`, `lockStatus`): item `lock/<id>` with detail locked/unlocked, jammed or failed to lock/unlock
(`JAMMED_*`/`FAILED_*`) = `severity.lock_jammed` (default warn), offline = `sensor_offline`; facts
`lock/<id>/{name,status,locked}`. Option `chimes` reads `GET .../v1/chimes`: item `chime/<id>` (offline only). The
message a doorbell shows now (the camera's `lcdMessage`) is the fact `camera/<id>/doorbell_message`; the NVR's default
message (`doorbellSettings`) is `nvr/doorbell_default_message` (and `nvr/doorbell_custom_messages`, a count). `motion_info_minutes` (default 0 = off) shows a
camera with `lastMotion` inside that window as info ("motion 2 min ago").

Events (#52, option `events`, default off, VERIFY): the doorbell rings and detections are only in the console's WebSocket
(`/proxy/protect/integration/v1/subscribe/events`, header `X-API-KEY`). The plugin opens that one socket, only reads
from it and never sends a message (a test checks this); the events are kept in memory (never stored) for
`events_minutes` (default 60), at most `events_max` (default 20) of them are items `event/<id>` (camera name, what:
"doorbell ring", "detected person", "motion") with `severity.event` (default info), and facts
`event/<id>/{type,camera,at,label}` and `events` (count). `event_kinds` selects `ring`, `smart` (person, vehicle, animal,
package), `motion` (camera, sensor and light motion) and `sensor` (default ring and smart). A new event publishes within about a second without reading the lists again (they keep the source's `interval`), an update that carries only the changed fields is merged into the event it names, and old events leave within a minute; a closed socket
restarts the source with back-off and a rejected key is "auth failed". Camera events of cameras left out by `cameras`
are dropped. The `events` widget shows them newest first (age, camera, what; option `max`).

Widgets: `events` (recent rings and detections), `cameras` (table of cameras, worst first; option `max`), `nvr` (meters and counts of cameras and sensors that need attention) and `sensors` (sensors and lights, worst
first; option `max`).

**What the published API does not offer:** recording mode or state, last motion, firmware and update
availability, and NVR CPU, memory, temperature, storage, retention and disk health are **not in** Ubiquiti's document
for 7.2.105 (the `nvrs` list has only the id, name and doorbell settings). The plugin reads `isRecording`,
`recordingSettings.mode`, `firmwareVersion`, `updateAvailable`, `lastMotion` on cameras and `cpuLoad`, `memoryUsage`,
`cpuTemperature`, `storageUsedPercent`, `storageUsedBytes`/`storageTotalBytes`, `retentionDays`, `disks`, `uptime` on
the NVR into facts, the `nvr` meters and the health items above **if a console reports them: VERIFY**; otherwise they
are simply absent. Events (doorbell rings, person/vehicle detections) are only in the
WebSocket stream of the API, not in a `GET`: see option `events`. The live sensor leak and tamper flags
(`isLeakDetected`, `isTampered`) are VERIFY as well.
