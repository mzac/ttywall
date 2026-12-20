# Display health plugin (`displays`)

Turns the health that every display device reports about itself into problems and a table. **Nothing is fetched
from a display** (decision D23): the display client pushes CPU, memory, disk, temperature, load, uptime and, on a
Raspberry Pi, the under-voltage state in its `S` status frames (every 30 seconds; see `docs/wire.md` 2.6), the server
keeps the last one, and this source reads it from the server. There is no account to create and nothing to reach.
Read-only: it never talks to a device.

Add one instance (type `displays`). Every enabled, paired display gets one item named like the display. The item is
`ok` ("healthy"), or the worst condition below with what is wrong in its detail ("temp 83C, disk 97%").

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `clock_crit` | number | `3600` | **Clock off critical.** Critical when the difference is this many seconds (0 = off) |
| `clock_warn` | number | `60` | **Clock off warning.** Warning when a display's clock differs from the server's by this many seconds (0 = off). The server's own clock is the reference |
| `disk_crit` | number | `97` | **Disk critical.** |
| `disk_warn` | number | `90` | **Disk warning.** Percent of the root file system used |
| `load_factor` | number | `2` | **Load per core.** Warning when the one-minute load is above this many times the CPU cores (0 = off) |
| `mem_crit` | number | `97` | **Memory critical.** |
| `mem_warn` | number | `90` | **Memory warning.** Percent of memory in use (without caches) |
| `offline_after` | integer | `300` | **Offline after.** Seconds without a status frame before a display's health is no longer shown (s) *Advanced.* |
| `offline_unknown` | integer | `0` | **Unknown when offline for.** Seconds without a status frame before a display becomes an unknown problem (0 = never: a display switched off at night is no problem) (s) *Advanced.* |
| `temp_crit` | number | `85` | **Temperature critical.** |
| `temp_warn` | number | `80` | **Temperature warning.** Degrees Celsius |
| `throttled` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Under-voltage.** Severity while a Raspberry Pi reports under-voltage or throttling now |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| Temperature at or above `temp_warn` (80 C) / `temp_crit` (85 C) | warn / crit |
| Root file system used at or above `disk_warn` (90 %) / `disk_crit` (97 %) | warn / crit |
| Memory in use (without caches) at or above `mem_warn` (90 %) / `mem_crit` (97 %) | warn / crit |
| One-minute load above `load_factor` (2) x the CPU cores the device reports | warn |
| The display's clock differs from the server's by `clock_warn` (60 s) / `clock_crit` (3600 s) or more (the client sends its time in every status frame; the server compares at receipt, so network delay of a second or two is the noise floor) | warn / crit (0 turns a level off) |
| Raspberry Pi reports under-voltage or throttling right now | `throttled` (default warn; `ok` ignores it) |
| No status frame for `offline_after` (300 s) | no health item (its readings are stale; the table marks it with `!`) |
| No status frame for `offline_unknown` seconds (0 = never, the default) | unknown ("offline (no status for over ...)") |

`offline_unknown` is off by default so that a display switched off at night is not a problem; the Displays page, MQTT
and `/metrics` show the connection state either way. Alert rules can cap or raise any of these.

A device that reports nothing (an older client, or a platform without `/proc`) gets the item "no health data yet".
CPU and uptime are shown, not judged. A client with `report_health = no` in its `client.conf` sends none of
these values (nor temperature and under-voltage).

Beyond these, a client also reports load over 5 and 15 minutes, memory and swap in MB, disk size, Wi-Fi signal,
CPU clock, interface, IP, OS, kernel, model and client version (docs/wire.md, `health` object). They are shown in
the display's settings dialog (Health), the `health` widget, MQTT diagnostic sensors and metrics, not judged.

## Widgets

| Widget | Shows |
|---|---|
| `table` | One row per display: last report, CPU, memory, disk, temperature (coloured by the thresholds), load, host uptime. Renders from 40x8; narrow boxes drop LOAD and UP first. Options `temp_warn`, `temp_crit`, `disk_warn`, `disk_crit`, `mem_warn`, `mem_crit` |
| `health` | The fuller table (#16): state, CPU/memory/disk meters, temperature, uptime, link (interface and Wi-Fi signal) and client version. Renders from 40x8 (narrow boxes keep name, state, memory and disk). Wi-Fi signal and swap are shown, not judged |
| `summary` | One line: `3/4 displays online, 1 critical, 0 warning` (`3/4 online, 1 crit, 0 warn` when narrow). Facts `online`, `count`, `warn`, `crit` serve KPI blocks |
| `problems` | The problems of this source |

## Request rate

None: it reads the server's own database once per poll (default every 15 seconds).

## Metrics

Besides the percentages, the server exports `ttywall_display_memory_used_bytes`, `ttywall_display_memory_total_bytes`,
`ttywall_display_disk_used_bytes`, `ttywall_display_disk_total_bytes` and `ttywall_display_disk_used_ratio` (0 to 1) per
`display`, from the `health` object of the status frame.
