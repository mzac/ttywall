# Frigate plugin (`frigate`)

Shows the health of a [Frigate](https://frigate.video) NVR: which cameras deliver frames, how fast the detectors
infer, how full the recording storage is, and the version. It polls `GET /api/stats` every 30 seconds, plus
`GET /api/config` (to leave out cameras switched off) and `GET /api/version`; read-only. It never asks for events,
snapshots, thumbnails, clips or any picture.

## The account to create

None on Frigate's unauthenticated port (5000, inside a trusted network). If Frigate's authenticated port or a proxy
in front of it asks for a token, create a viewer-level credential and enter it as the `token` secret. It is sent as
`Authorization: Bearer ...`, or as the raw value of another header when you set `auth_header` (for example
`X-Api-Key` behind a proxy). Leave it empty otherwise. Use `ca_file` or `fingerprint` for an internal certificate
authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Frigate URL.** Base URL of Frigate, e.g. http://node1.example.net:5000 (the plugin adds /api/...) |
| `auth_header` | string | `"Authorization"` | **Authentication header.** Header that carries the token; Authorization sends it as Bearer *Advanced.* |
| `offline_after` | number | `120` | **Camera offline after (s).** A camera delivering 0 fps for this long is a problem |
| `inference_warn` | number | `100` | **Slow detector (ms).** A detector whose inference takes this long or longer is a warning; 0 switches it off |
| `warn_usage` | number | `90` | **Storage warning (%).** A storage path this full is a warning; 0 switches it off |
| `crit_usage` | number | `98` | **Storage critical (%).** A storage path this full is critical; 0 switches it off *Advanced.* |
| `ignore` | list of text |  | **Ignored cameras.** One per line: a camera name that is never a problem *Advanced.* |
| `severity` | group |  | **Severity mapping.** camera_offline: no frames; detector_slow: inference too slow; storage: over the warning level; storage_full: over the critical level *Advanced.* |
| `severity.camera_offline` | `ok` / `info` / `warn` / `crit` | `"crit"` | **camera_offline.** |
| `severity.detector_slow` | `ok` / `info` / `warn` / `crit` | `"warn"` | **detector_slow.** |
| `severity.storage` | `ok` / `info` / `warn` / `crit` | `"warn"` | **storage.** |
| `severity.storage_full` | `ok` / `info` / `warn` / `crit` | `"crit"` | **storage_full.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Token for the authentication header, only when Frigate or a proxy in front of it asks for one (empty on the unauthenticated port) | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| A camera delivers 0 fps for `offline_after` seconds (default 120, 0 = never) | crit (`camera_offline`) |
| A detector's inference takes `inference_warn` ms or more (default 100, 0 = off) | warn (`detector_slow`) |
| A storage path is `warn_usage` % full (default 90, 0 = off) | warn (`storage`) |
| A storage path is `crit_usage` % full (default 98, 0 = off) | crit (`storage_full`) |
| Camera switched off in Frigate's configuration, or listed in `ignore` | not a problem |
| Frigate not reachable | the source is `failed`: an unknown problem, the last data stays with its age |
| Wrong token | `auth failed`, not retried quickly |

A camera with 0 fps is not a problem straight away: the time is counted by ttywall from the first poll that saw it
(kept over a restart), so a Frigate restart or a short network gap stays quiet. Every camera, detector and storage
path gets one item, so a healthy box shows "no problems" rather than "no data".

Frigate deletes the oldest recordings by itself when less than about an hour of recording space is left, so a
recordings disk with a long `retain` can sit near full on purpose. If that is how your Frigate runs, raise
`warn_usage`/`crit_usage` or map `storage`/`storage_full` to `info` in `severity`. `/api/config` and `/api/version`
are optional: when they answer 403 (or are missing) the stats alone are used.

## Widgets

| Widget | Shows |
|---|---|
| `cameras` | One row per camera, worst first: state, name, capture fps, detection fps. Option `max`. Renders from 40x8 |
| `detectors` | One row per detector (inference time) and per storage path (fill), worst first. Option `max` |
| `problems` | The problems of this source |

Facts for value widgets: `camera_count`, `cameras_offline`, `detector_count`, `problem_count`, `inference_max`,
`storage_max_pct`, `fps_total`, `uptime`, `version`.

## Request rate

Three `GET`s per poll (default every 30 seconds).
