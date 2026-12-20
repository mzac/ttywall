# ttywall health plugin (`self`)

Shows ttywall's own health: a **collector table** (every configured source with its state, time since the last
success, how long the last poll took, its interval and its last error), the number of attached viewers and the
MQTT connection. Nothing is fetched and nothing is written: it reads what the server already holds. There is no
account to create and nothing to reach.

One instance with the id `self` exists on every installation without a step (nothing is stored for it: it is not in
exports, backups or the sources list). Put its widgets on a detail page (or any page); the page editor offers them like any other source's. The built-in instance raises no
problems: its MQTT item stays `ok` and only shows "not connected". To get the MQTT warning, or `slow_after`, add your own
instance (type `self`); the built-in one then steps aside, as it does when a source with the id `self` already exists.
To remove it, turn off "built-in source self" under Settings > General (`general.self_source: false`, kept with the
other general settings). Widgets that name the source `self` then show no data. The footer's "sources N/M fresh"
counts the same states.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `mqtt_alert` | boolean | `true` | **MQTT warning.** Raise a warning while MQTT is configured but not connected (off: the item stays ok and shows the state; the built-in instance has it off) *Advanced.* |
| `slow_after` | number | `0` | **Slow poll.** Warning on a source whose last poll took longer than this many seconds (0 = off) (s) *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## Items

| Item | Severity |
|---|---|
| One per other source (the instance itself is left out), named like the source | `ok`, with the state and the last error as detail. A stale or failed source already raises its own `unknown` problem, so it is not announced twice. With `slow_after` set, `warn` when the last poll took longer |
| `Viewers` | `ok`, "N attached" |
| `MQTT` (only when MQTT is configured) | `ok` when connected, `warn` when not (with the last connection error); always `ok` with `mqtt_alert: false` (the built-in instance) |

Facts: `count`, `fresh`, `stale`, `failed`, `viewers`, `mqtt` (`up`, `down`, `off`), `uptime` (seconds), `version`.

## Widgets

| Widget | Shows |
|---|---|
| `collectors` | One row per source, failed first: SOURCE, STATE, LAST OK, TOOK, EVERY, TYPE, LAST ERROR. Renders from 40x8 (narrow boxes drop TYPE, EVERY and TOOK first, so the last error still shows at 40 columns) |
| `summary` | A KPI block: sources fresh, failed, stale, viewers, MQTT, uptime, version. From 24x5 |
| `problems` | The problems of this source |

## What is never shown

Errors are the ones the scheduler already redacted (secret values removed). They are cut again here: credentials in
URLs (`user:pw@host`) and `token=`/`key=`/`password=` query values become `***`, and an error is shortened to 200
characters. Option values and URLs of a source are never listed. "TOOK" is measured for sources that poll; a source
that streams shows `-`.

## Request rate

None: it reads the server's own state once per poll (default every 10 seconds).
