# Syncthing plugin (`syncthing`)

Shows what Syncthing already knows: folders that stay out of sync or report errors, and devices that have not been
seen for a while. It polls the REST API of one Syncthing instance every 60 seconds and is read-only: it never
pauses, rescans, overrides or reverts a folder and never changes a device.

## The account to create

Nothing to create: Syncthing has one API key per instance (Actions, Settings, GUI, API Key). Enter it as the
`api_key` secret; it is sent as `X-API-Key`. The key has full control in Syncthing, so keep it in the secret store;
ttywall only issues GET requests. Point `url` at the web interface, for example `http://node1.example.net:8384`.
Use `ca_file` or `fingerprint` for the self-signed certificate of an HTTPS interface.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Syncthing URL.** Address of the web interface, e.g. http://node1.example.net:8384 (the plugin adds /rest) |
| `out_of_sync_minutes` | integer | `60` | **Out of sync for (minutes).** A folder that still needs files after this long is a warning (0: at once). Folder errors are a warning at once |
| `device_hours` | integer | `24` | **Device not seen for (hours).** A device that is not connected and was last seen longer ago is a warning |
| `ignore` | list of text |  | **Ignored folders and devices.** One per line, folder IDs or labels and device names or IDs that are never a problem *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Syncthing API key (Actions, Settings, GUI, API Key) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| Folder with errors (`errors` or `pullErrors`, or state `error`) | warn, at once (its age counts from the first poll that saw the error) |
| Folder that still needs files for longer than `out_of_sync_minutes` | warn (the time is counted from the first poll that saw it behind) |
| Folder behind for less than that, or syncing normally | ok, the detail says what is needed |
| Folder paused | info |
| Device not connected and last seen longer ago than `device_hours` | warn |
| Device never seen | warn once it has been away for `device_hours` since ttywall first noticed |
| Device paused | info |
| Folders and devices listed in `ignore` | not shown |
| Syncthing not reachable | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Wrong API key | `auth failed`, not retried quickly |

Facts: `folders` (state, files and bytes still needed, errors per folder), `devices` (connected, last seen),
`need_bytes`, `need_files`, `folders_out_of_sync`, `devices_away`, `in_rate` and `out_rate` (bytes per second,
over the whole instance, from the change of the byte counters between two polls). Each `devices` row also has
`in_rate` and `out_rate` for that device (0 while it is not connected).

The times a folder has been behind, has had errors, or a device has been away are saved with the source's state, so a
restart of ttywall does not restart the `out_of_sync_minutes` and `device_hours` clocks.

## Widgets

| Widget | Shows |
|---|---|
| `folders` | One row per folder, folders with a problem first: state and what is still needed (files and bytes, or the error count). Option `max`. Renders from 40x8 |
| `devices` | One row per remote device: online, away or paused and when it was last seen; the transfer rate per device in the last column and the total on the last line. Option `max`. Renders from 40x8 |
| `problems` | The problems of this source |

## Request rate

Per poll: five requests plus one `GET /rest/db/status` per folder that is not paused (so 5 + N). The folder
requests run at most four at a time, because Syncthing documents `/rest/db/status` as an expensive call; with
many folders, raise `interval`.
