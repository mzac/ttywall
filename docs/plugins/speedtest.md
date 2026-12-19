# Speedtest Tracker plugin (`speedtest`)

Shows the latest internet speed test of [Speedtest Tracker](https://github.com/alexjustesen/speedtest-tracker):
download, upload and ping, with sparklines of the last runs, and a warning when your line keeps delivering less than
you pay for. It polls `GET /api/v1/results` every 10 minutes; read-only. ttywall **never starts a speed test**
(Speedtest Tracker runs them on its own schedule). `GET /api/v1/results/latest` is used by Test.

Written against the Speedtest Tracker 1.x API (`/api/v1`, bearer token). The older 0.x `/api/speedtest/latest` is not
supported. Not yet verified against a real instance: if a field differs, Test and the source status say so.

## The account to create

In Speedtest Tracker open the profile, **API tokens**, and create a token with **only the `results:read` ability**
(no `results:write`, no `speedtests:run`). Enter it as the `token` secret; the plugin sends it as
`Authorization: Bearer ...`. Use `ca_file` or `fingerprint` for an internal certificate authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Speedtest Tracker URL.** Base URL, e.g. https://speedtest.example.com (the plugin adds /api/v1) |
| `subscribed_download` | number |  | **Subscribed download.** Speed you pay for, in Mbit/s. Empty: download is not judged (Mbit/s) |
| `subscribed_upload` | number |  | **Subscribed upload.** Speed you pay for, in Mbit/s. Empty: upload is not judged (Mbit/s) |
| `min_share` | number | `70` | **Slow below.** A run is slow when it is below this share of the subscribed speed (%) |
| `runs` | integer | `3` | **Slow runs in a row.** It is a problem when this many of the latest completed runs are all slow |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.slow` | `ok` / `info` / `warn` / `crit` | `"warn"` | **slow.** |
| `severity.failed` | `ok` / `info` / `warn` / `crit` | `"info"` | **failed.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | API token of Speedtest Tracker (Settings > API tokens) with only the 'results:read' ability | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| The latest `runs` (default 3) completed runs are **all** below `min_share` (default 70 %) of `subscribed_download` | warn (`slow`), on the item `download` |
| The same for `subscribed_upload` | warn (`slow`), on the item `upload` |
| The latest run failed | info (`failed`), on the item `last_run` |
| A speed without a subscribed value | never judged (shown only) |
| Speedtest Tracker not reachable | the source is `failed`: an unknown problem, and the last data stays on screen with its age |
| Wrong token | `auth failed`, not retried quickly |

Failed runs are not counted as slow runs. The problem clears with the first run that is back above the limit.
Speeds are shown in Mbit/s (the plugin prefers the `download_bits` field and falls back to `download` in bytes per
second times eight). Keep the interval slow: results only change when Speedtest Tracker runs a test.

## Strip text

The source publishes the fact `strip` for the core `strip` widget, such as `940/480 Mbit/s` (last good run).

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: download, upload and ping of the latest completed run (amber below the share of the subscribed speed), and "FAILED" when the latest test failed. Renders from 40x8 |
| `history` | Sparklines of download, upload and ping over the last 20 runs, each with the latest value, and "N runs, latest 3h ago" |
| `problems` | The problems of this source |

## Request rate

One `GET` per poll (default every 10 minutes).
