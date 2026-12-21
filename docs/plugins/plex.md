# Plex plugin (`plex`)

Shows who is streaming from a Plex Media Server: one row per active session (client, user, what is playing, playing or paused,
transcoding or not), the server version and the number of transcodes. Read-only: it only reads
`/identity` and `/status/sessions` and never starts, stops or messages a session.

## The account to create

Enter the Plex token of the server owner as the `token` secret (it is sent in the `X-Plex-Token` header with `GET` requests only; see the Plex support article "Finding an authentication token"). Plex tokens are not scoped: keep it in the secret store. Use the server address (for example `http://192.0.2.10:32400`), not the Plex cloud address.

Titles and user names are shown on the wall. Turn off `show_users` and/or `show_titles` for a wall that others can see; with `show_users` off the row shows the app (for example "Plex Web") instead of the device name, which often carries a person's name.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Server URL.** Base URL including any base path, e.g. https://plex.example.com:32400 |
| `show_users` | boolean | `true` | **Show user names.** Off: no user names, and the app instead of the device name (device names often carry one) *Advanced.* |
| `show_titles` | boolean | `true` | **Show titles.** Off: sessions are listed without what is playing *Advanced.* |
| `transcode_warn` | integer |  | **Warn at transcodes.** Warn when at least this many streams are transcoded at once (empty: never) *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Plex token (X-Plex-Token) of the server owner | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

Sessions are items with severity ok: watching is not a problem. The one problem the plugin raises is a
`load/transcodes` warning when at least `transcode_warn` streams are transcoded at once (off by default).

| Condition | Result |
|---|---|
| Wrong key or token (HTTP 401/403) | `auth failed`, not retried quickly |
| Server not reachable or answering something else | the source is `failed`: an unknown problem, last data stays with its age |

Items are keyed `session/<id>`. Facts: `version`, `streams`, `playing`, `transcodes`, `users`, `strip`
(`idle` or `N streams`).

## Widgets

| Widget | Shows |
|---|---|
| `sessions` | One row per session: PLAY / PAUSE / TRANS, client, user and title. With none: `idle, nothing is playing`. Option `max` (rows); rows that do not fit end in `+N more`. Renders from 40x8 |

## Request rate

Two `GET` requests per poll, every 30 seconds by default.
