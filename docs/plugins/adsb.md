# ADS-B plugin (`adsb`)

Shows the aircraft your own ADS-B receiver hears: a table of nearby traffic, a few statistics, and (see
[the radar widget](#the-radar-widget)) a radar scope. It polls the decoder's `aircraft.json` every 2 seconds. Read-only: only
`GET`. Nothing is ever sent to the decoder or to any third party.

Aircraft are **facts**, not items: eighty aircraft changing every two seconds must not flood the problem list, the
header's ok count or the Home Assistant sensors. The items are the receiver's health, the Flightradar24 feeder's
health (optional) and emergency squawks.

## The account to create

None. The decoder's `aircraft.json` is public inside your network and read-only by nature (readsb, dump1090-fa,
dump1090-mutability, tar1090, PiAware/SkyAware and the ultrafeeder containers all serve the same format). Give the
plugin the URL it is served under.

| Install | `url` |
|---|---|
| tar1090 | `http://192.0.2.10/tar1090` |
| PiAware / SkyAware | `http://192.0.2.10/skyaware` (or the dump1090-fa port, `http://192.0.2.10:8080`) |
| dump1090-fa | `http://192.0.2.10/dump1090-fa` |
| dump1090-mutability | `http://192.0.2.10/dump1090` |
| readsb with its own web server | `http://192.0.2.10:8080` |
| any of them, the file itself | `http://192.0.2.10/tar1090/data/aircraft.json` |

The plugin appends `/data/aircraft.json` unless the URL already ends in `.json`. **Test** tries `/data`,
`/tar1090/data`, `/skyaware/data`, `/dump1090-fa/data` and `/dump1090/data` under the URL and tells you which one
answered. `receiver.json` and (with `use_stats`) `stats.json` are read from the same directory.

A **Flightradar24 feeder** (`fr24feed`) has no aircraft list of its own: run the decoder it feeds from (readsb or
dump1090-fa, which fr24feed's own installer sets up) and point `url` at that. Set `fr24feed_url` (for example
`http://192.0.2.10:8754`) to read the feeder's `monitor.json` too: only its health (`feed_status`, aircraft count) is
shown, as the `feeder/fr24` item.

## Privacy: the home location

Your receiver's position is your address. The plugin is built so that it does not need to keep it:

1. **No coordinates at all.** When the decoder sends the distance and bearing of every aircraft (`r_dst`, `r_dir` in
   recent readsb and tar1090) the plugin uses those.
2. Otherwise the receiver position from the decoder's own `receiver.json` (`lat`, `lon`), read when needed and held
   **in memory only** (re-read every 10 minutes while unknown).
3. Otherwise the **secret** `location` (`lat,lon`, decimal degrees): write-only in the web interface, encrypted in the
   store, `location_file:` / `location_env:` in a bootstrap file.

Every aircraft position is converted to **east/north kilometres relative to the receiver on arrival** and the
latitude and longitude are dropped. Facts, items, labels, logs, errors, metrics, MQTT and API answers never hold a
latitude or longitude of the receiver or of an aircraft (an aircraft position plus its distance and bearing would give
the receiver away). Text from the feed (callsign, type, registration) is reduced to printable ASCII and capped. What
remains and is inherent: anyone who can see the scope or its text mirror can estimate your location by comparing it
with a public tracker. The mirror is behind the login; the scope is on a wall in your house.

Receiver altitude is not needed (ground distance only). Tests and documentation use a receiver at latitude 0,
longitude 0 and made-up callsigns, hexes and registrations.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Decoder URL.** Base URL of readsb, dump1090-fa, tar1090 or PiAware, e.g. http://192.0.2.10/tar1090 (the plugin adds /data/aircraft.json unless the URL already ends in .json) |
| `units` | `aviation` / `metric` | `"aviation"` | **Units.** aviation: feet, knots, nautical miles; metric: metres, km/h, km |
| `fr24feed_url` | string (uri) |  | **Flightradar24 feeder URL.** Optional, e.g. http://192.0.2.10:8754: reads monitor.json for the feeder's health only |
| `max_range` | number |  | **Ignore aircraft beyond.** Distance in nm (aviation) or km (metric); 0 keeps everything |
| `hide_ground` | boolean | `false` | **Ignore aircraft on the ground.** |
| `trail_points` | integer | `6` | **Trail length.** Points kept per aircraft for the radar trails (0 = none) |
| `trail_step` | number | `10` | **Trail point every.** (s) |
| `alert_range` | number |  | **Emergencies only within.** nm or km; 0 or empty = any distance (needs a position) *Advanced.* |
| `min_message_rate` | number |  | **Warn below messages per second.** 0 = off (an empty sky at night is normal) *Advanced.* |
| `quiet_after` | integer |  | **Warn when no aircraft for.** Seconds; 0 = off (s) *Advanced.* |
| `range_hold` | integer | `60` | **Auto range changes after.** Seconds the radar's auto range must want another step before it changes (s) *Advanced.* |
| `use_stats` | boolean | `false` | **Read stats.json too.** Adds the decoder's one-minute peak signal to the stats widget *Advanced.* |
| `stale_after` | integer | `30` | **Feed stopped after.** Seconds the decoder's own clock (now) may stand still before the source counts as failed (s) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here (an emergency squawk is a warning by default: critical flashes the whole screen for something nobody in the house can act on) *Advanced.* |
| `severity.emergency` | `ok` / `info` / `warn` / `crit` | `"warn"` | **emergency.** |
| `severity.feeder_down` | `ok` / `info` / `warn` / `crit` | `"warn"` | **feeder down.** |
| `severity.low_rate` | `ok` / `info` / `warn` / `crit` | `"warn"` | **low rate.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | Receiver position as 'lat,lon' (only when the decoder reports no distances and no position; it never leaves ttywall: positions are converted to km from it on arrival) | `location_file: /path` or `location_env: VARIABLE` |
<!-- END GENERATED:options -->

Use `ca_file` or `fingerprint` for a decoder behind an internal certificate authority.

## What counts as a problem

| Condition | Item | Severity (key in `severity`) |
|---|---|---|
| Healthy | `receiver/feed` "N aircraft, M msg/s" | ok |
| Message rate below `min_message_rate` (off by default) | `receiver/feed` | warn (`low_rate`) |
| No aircraft for `quiet_after` seconds (off by default: an empty sky at night is normal) | `receiver/feed` | warn (`low_rate`) |
| Squawk 7500, 7600 or 7700, or the decoder's `emergency` field set (general, minfuel, nordo, unlawful, downed), within `alert_range` if set | `emergency/<hex>`; disappears (and so resolves) with the aircraft | warn (`emergency`) |
| FR24 feeder reachable but `feed_status` is not `connected`, or `monitor.json` not readable | `feeder/fr24` | warn (`feeder_down`) |
| `aircraft.json` whose own `now` has not advanced for `stale_after` seconds (a stopped decoder) | the source fails: the usual `unknown` problem; the last data stays on screen with its age | unknown |
| Decoder not reachable, HTTP error, not JSON, no `now` | the source is `failed` | unknown |

An emergency squawk is a **warning by default**: critical would flash the whole screen until acknowledged for
something nobody in the house can act on. Set `severity: {emergency: crit}` if you want that.

## Widgets

| Widget | Shows |
|---|---|
| `list` | A table, nearest first: FLIGHT, ALT (flight level from 18000 ft, `GND` on the ground, `^` or `v` while climbing or descending), DIST, BRG, SPD, TYPE (when the decoder has its database), SQWK; low-priority columns drop when narrow, `+N more` at the end. Positions older than 15 s are dim, emergencies red. Options: `sort` (`distance`, `altitude`, `callsign`, `speed`), `max`, `hide_ground`, `max_range`, `min_altitude`, `max_altitude` (display units) |
| `radar` | The radar scope, see below. Falls back to the compact list below 30x12 cells |
| `stats` | Tiles: aircraft and the number with a position (with a sparkline), farthest now and today, messages per second (with a sparkline), strongest signal, the FR24 feeder. Renders from 40x8 |

Units follow the `units` option: `aviation` (feet, knots, nautical miles; the default) or `metric` (metres, km/h, km).

## The radar widget

`adsb.radar` is a north-up radar scope drawn as **vector graphics** (`PixelCanvas`, plugin API 1.2) rasterised into
cells: the receiver `+` in the centre, range rings with their distance on the south axis (round steps: 25, 50, 75, 100),
N E S W letters, a tick and a bearing label every 30 degrees, and every aircraft as a **target plus a leader line**
(the distance it covers in `lead` minutes, drawn at any angle) with a **two-line data block**: callsign (or hex), then
altitude in hundreds of feet (hundreds of metres in `metric`), a climb mark `^` `v` or `-`, and speed in tens of knots
(`360-45` = 36000 ft, level, 450 kt; `082v24` = 8200 ft descending, 240 kt; `GND` on the ground). Short trails come
from a ring buffer in the plugin. Traffic is drawn over the map: where a target or leader sits on the centre mark, a
ring distance or a bearing label, that character of the map text is left out.

| Profile | How it is drawn |
|---|---|
| `linux-blocks` (patched console font), `xterm` | Each cell is two square pixels (`▀ ▄ █`): smooth rings, leader lines at any angle, targets one full cell |
| `linux` (stock console font) | One pixel per cell: dotted rings (`·`), a target `o` and one line glyph (`│ ─ / \`) in the cell it is heading for: eight directions, as on a real scope |
| `xterm-ascii` | The same with `.` for the rings |

Colours are palette roles: green scope, white aircraft, cyan on the ground, grey trails, dim for a stale position, red
and bold for an emergency squawk (also listed at the bottom as `! 7700 CALLSIGN`).

**Labels** are placed greedily (emergencies first, then the nearest) in one of four corners around the target, never on
another target, leader, label or compass letter, with one blank cell between blocks. A label keeps its corner while it
is free (sticky), so labels do not hop from update to update and the differ sends fewer bytes. No room: callsign only,
then target only. Small scopes (radius under 14 cells) show callsigns only, under 9 none.

**Range** is `auto` by default: the smallest of 10, 20, 30, 50, 75, 100, 150, 200, 300, 400 (nm or km) that holds the
95th percentile of the distances, changed only after the plugin has wanted another step for `range_hold` seconds (60),
so the scope does not repaint on every aircraft. Zooming in also needs the traffic within 85% of the smaller range, so
aircraft near a step's edge do not flip the range back and forth; an empty sky starts at 100. Give a number to fix it. Aircraft beyond the range are not drawn (`+N out`).

Options: `range` (number or `auto`), `rings` (count; default round steps), `labels` (`full`, `callsign`, `off`),
`max_labels`, `trails`, `lead` (minutes, 0 = no leader), `hide_ground`, `list` (`auto`: the flight list on the right
inside the box when it is at least 110 wide and 20 high; `right`; `off`).

Bandwidth: every poll that changes the data repaints the scope; with 40 aircraft the differ sends roughly 1 kB per
update, so the 2 s default interval is the frame rate and a radar page is the busiest page ttywall has, still trivial on
a LAN.

A ready page (radar, list and stats; and a full-screen variant) is in `examples/adsb-radar.yaml`:

```yaml
plugins:
  - {id: sky, type: adsb, url: "http://192.0.2.10/tar1090", interval: 2s}
pages:
  radar:
    title: Air traffic
    min_size: {cols: 80, rows: 24}
    grid: {cols: 12, rows: 12}
    boxes:
      - {widget: sky.radar, at: [0, 0, 8, 12], title: Radar, options: {list: off}}
      - {widget: sky.list, at: [8, 0, 4, 8], title: Traffic}
      - {widget: sky.stats, at: [8, 8, 4, 4], title: Receiver}
```

## Facts

For people writing their own widgets (nothing here is a latitude or longitude): `count`, `with_position`,
`max_range_km`, `max_range_today_km`, `messages_per_s`, `count_series`, `rate_series`, `rssi_best`,
`range_auto_km`, `units`, and the aircraft as `tracks` (10 numbers per aircraft, nearest first: east km, north km,
altitude ft, ground speed kt, track, vertical rate, squawk, position age, flags, rssi), `names` (a line per aircraft:
`hex flight type registration`) and `trails` (triples of aircraft index, east km, north km). The exact layout is in the
docstring of `src/ttywall/plugins/_adsb.py`.

## Request rate

One `GET` of `aircraft.json` per poll (default every 2 seconds; the interval is the radar's frame rate), plus
`receiver.json` once (and again every 10 minutes only while the position is unknown), plus one `GET` of `monitor.json`
per poll when `fr24feed_url` is set and one of `stats.json` with `use_stats`. The response is capped at 2 MiB.
