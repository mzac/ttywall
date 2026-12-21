# Nextcloud plugin (`nextcloud`)

Shows the state of a Nextcloud server from the serverinfo app, `GET /ocs/v2.php/apps/serverinfo/api/v1/info`
every 5 minutes. Read-only: one GET per poll, nothing in Nextcloud is changed. The serverinfo app is part of
Nextcloud (enabled by default).

## The account to create

Least privilege first: the **serverinfo token**. It only allows reading this one endpoint:

```
occ config:app:set serverinfo token --value "a-long-random-string"
```

Give that string as the `token` secret (sent as the `NC-Token` header). Alternative: an administrator's **app
password** (Settings > Security > Devices and sessions): set `username` and the `app_password` secret. An app
password can do much more than read, so prefer the token.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Nextcloud URL.** Base URL, e.g. https://cloud.example.com (add the sub-path if Nextcloud lives in one) |
| `username` | string |  | **Username.** Administrator for the app password; not needed with the serverinfo token |
| `free_warn_gb` | number | `10` | **Free space warning (GB).** Warning when the data directory has less free space than this (0: off) |
| `free_crit_gb` | number | `2` | **Free space critical (GB).** Critical below this (0: off) |
| `updates` | boolean | `true` | **Show updates as info.** A Nextcloud or app update that is available is an info item *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Serverinfo token (NC-Token; read-only), or leave empty and use an app password | `token_file: /path` or `token_env: VARIABLE` |
| `app_password` | App password of the administrator named in Username (instead of the token) | `app_password_file: /path` or `app_password_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| Free space in the data directory below `free_warn_gb` (default 10 GB) | warn |
| Free space below `free_crit_gb` (default 2 GB) | crit |
| A Nextcloud update or app updates are available (option `updates`) | info |
| Nextcloud not reachable or answer not understood | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Token or app password rejected | `auth failed`, not retried quickly |

Serverinfo reports the free space but not the total, so the thresholds are absolute. The Nextcloud update item
appears only when the server reports one.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI tiles: active users (24 h, 5 min), free space, users, files, updates. Renders from 40x8. Box option `size` |
| `system` | Version, memory and swap meters, load, database and PHP |
| `problems` | The problems of this source |

Facts for value widgets and rules: `version`, `free_bytes`, `free_gb`, `users`, `files`, `shares`, `active_5m`,
`active_1h`, `active_24h`, `app_updates`, `update_available`, `load`, `mem_total`, `mem_free`.

## Request rate

One `GET` every 5 minutes (the interval can be changed). With `updates` on (the default) the request asks for the
app and update parts too (`skipApps=false&skipUpdate=false`; Nextcloud 25 and later leave them out otherwise),
which makes it a little slower; with `updates: false` they are skipped. The serverinfo call is not cheap on big servers, so keep
the interval at a minute or more.
