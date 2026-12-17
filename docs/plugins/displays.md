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
| `disk_crit` | number | `95` | **Disk critical.** |
| `disk_warn` | number | `85` | **Disk warning.** Percent of the root file system used |
| `mem_crit` | number | `95` | **Memory critical.** |
| `mem_warn` | number | `85` | **Memory warning.** Percent of memory in use (without caches) |
| `offline_after` | integer | `300` | **Offline after.** Seconds without a status frame before a display's health is no longer shown (s) *Advanced.* |
| `temp_crit` | number | `80` | **Temperature critical.** |
| `temp_warn` | number | `70` | **Temperature warning.** Degrees Celsius |
| `throttled` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Under-voltage.** Severity while a Raspberry Pi reports under-voltage or throttling now |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| Temperature at or above `temp_warn` (70 C) / `temp_crit` (80 C) | warn / crit |
| Root file system used at or above `disk_warn` (85 %) / `disk_crit` (95 %) | warn / crit |
| Memory in use (without caches) at or above `mem_warn` (85 %) / `mem_crit` (95 %) | warn / crit |
| Raspberry Pi reports under-voltage or throttling right now | `throttled` (default warn) |
| No status frame for `offline_after` (300 s) | no health item: a display that is offline is shown by the Displays page, MQTT and `/metrics` |

A device that reports nothing (an older client, or a platform without `/proc`) gets the item "no health data yet".
CPU, load and uptime are shown, not judged.

## Widgets

| Widget | Shows |
|---|---|
| `table` | One row per display: last report, CPU, memory, disk, temperature (coloured by the thresholds), load, host uptime. Renders from 40x8; narrow boxes drop LOAD and UP first. Options `temp_warn`, `temp_crit`, `disk_warn`, `disk_crit`, `mem_warn`, `mem_crit` |
| `problems` | The problems of this source |

## Request rate

None: it reads the server's own database once per poll (default every 15 seconds).
