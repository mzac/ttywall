# AIS plugin (`ais`)

Ships heard by your own AIS receiver: a list, a few statistics and the latest arrivals and departures, on any text
display from 40x8. The receiver is [AIS-catcher](https://github.com/jvde-github/AIS-catcher) (RTL-SDR, Airspy, HackRF
or a serial receiver), a separate program; ttywall only reads its API.

**Not for navigation or for any safety decision.** The wall shows what a receiver happened to hear: positions are late,
vessels without AIS (or with it switched off) are missing, what a ship says of itself is typed by its crew, and
nothing here is checked.

Read-only: only `GET /api/v1/vessels`, `/api/v1/events`, `/api/v1/statistics` and `/api/v1/health`, and the page
cursors those answers give (refused when they point anywhere else). Redirects are not followed. Nothing is configured,
fed or shared, and the plugin opens no listening socket.

Vessels are **facts, not items**: a harbour with 200 ships must not flood the problem list, the header's ok count or
Home Assistant.

## The account to create

AIS-catcher **v0.71 or later** with its API on. It has no accounts; it can ask for a bearer key, and its configuration
holds only the key's SHA-256. Give ttywall a key with the scope `data` only (never `system`).

A server with the API but no key answers only on its own machine. For a decoder in its own container, with the USB
receiver passed to it and the API not published on the host:

```yaml
services:
  ais-catcher:
    image: ghcr.io/jvde-github/ais-catcher:latest
    command: ["-C", "/etc/aiscatcher.json"]
    devices:
      - /dev/bus/usb:/dev/bus/usb
    volumes:
      - ./aiscatcher.json:/etc/aiscatcher.json:ro
    restart: unless-stopped
    # no "ports:": only containers on this compose network reach the API
```

```json
{
  "config": "aiscatcher",
  "version": 1,
  "services": [
    {
      "port": 8100,
      "bind": "0.0.0.0",
      "api": true,
      "keys": [{ "name": "ttywall", "sha256": "<SHA-256 of the key, in hex>", "scopes": ["data"] }]
    }
  ]
}
```

Make a key and its hash with `KEY=$(openssl rand -hex 24); printf %s "$KEY" | sha256sum; echo "$KEY"`. Then in
ttywall:

```yaml
sources:
  - id: harbour
    type: ais
    url: http://ais-catcher:8100
    api_key_env: AIS_API_KEY   # or set the secret in the web interface
```

Without a key, `AIS-catcher -N 8100 api on` serves ttywall on the same machine only (`url: http://127.0.0.1:8100`).
**Test** reads `/api/v1/health` and the vessel count, or says how to switch the API on.

The key is sent only over https, or over plain http to an address on the local network (a private or loopback
address, a one-word host name, `.local`, `.lan`, `.home.arpa`, `.internal`). Anywhere else it is withheld.

If AIS-catcher runs behind a reverse proxy with `public_url` set, that address must be the one in `url`: a page link to
another host is refused.

The API was built from AIS-catcher's source and tested against a fake; it has not been run against a live station.

## Position and privacy

`location` (secret, optional) is the observer as `lat,lon` or a grid square of 6 or 8 characters. Without it,
distances and bearings are the station's own. No latitude or longitude is published: every position becomes
kilometres east and north of the observer on arrival, and the coordinates are dropped. Nothing is stored: the vessel
table, trails and movements live in memory only.

An MMSI is a public radio identity, but the name and MMSI of a private yacht or a one-man fishing boat lead to a
person, and a screen in a shop or a club room publishes them. `identity` decides what is shown:

| `identity` | Name, call sign, destination, ETA, flag and MMSI are shown for |
|---|---|
| `all` (default) | every vessel; for your own use, e.g. at home |
| `commercial` | Class A vessels of a known type that are neither sailing vessels nor pleasure craft (fishing vessels from 15 m), navigation aids, base stations and search and rescue units. Everything else is `class B #3`, `sailing vessel #4`, `pleasure craft #5`, `fishing vessel #6`. A Class A vessel is nameless until its ship type has been heard. Use this where the public can see the screen |
| `none` | no vessel: kind, size, speed, course and distance only |

The number after a nameless vessel is good until ttywall restarts. `show_mmsi: false` removes the MMSI column.
MMSIs are in item keys only for distress devices (970, 972, 974), for vessels your own `watch` list names by MMSI, IMO,
name or call sign, and for a `class:` match whose MMSI is shown anyway. Otherwise the key has the vessel's number
(`watch/n3`).

The text of a safety message is shown as broadcast (printable ASCII only); it can name people or vessels whatever
`identity` says, and the option that reports it is off by default.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `input` | `aiscatcher` | `"aiscatcher"` | **Input.** aiscatcher: the read API of AIS-catcher v0.71 or later |
| `url` | string (uri) |  | **Station URL.** Required. The address of AIS-catcher's server, e.g. http://192.0.2.10:8100 (the plugin adds /api/v1) |
| `units` | `nautical` / `metric` | `"nautical"` | **Units.** nautical: knots and nautical miles; metric: km/h and km |
| `max_range` | number | `0` | **Ignore vessels beyond.** nm or km; 0 keeps everything |
| `expire` | integer | `600` | **Forget after.** A vessel not heard this long is dropped (the station's own limit wins when shorter) (s) |
| `hide` | list of text | `["aton", "base_station"]` | **Do not list.** Any of: aton (navigation aids), base_station, moored, class_b, aircraft |
| `identity` | `all` / `commercial` / `none` | `"all"` | **Show names of.** all: every vessel; commercial: not Class B, sailing and pleasure craft or small fishing vessels; none: kind, speed and distance only |
| `show_mmsi` | boolean | `true` | **Show MMSI.** An MMSI column for the vessels whose name is shown |
| `watch` | list of text |  | **Watch list.** One per line: an MMSI, an IMO number, a name or call sign pattern with * and ?, or class:passenger. A match is an item, severity 'watch' (info by default) |
| `arrive_within` | number | `0` | **Watched vessels count within.** nm or km; 0 = anywhere heard *Advanced.* |
| `distress` | boolean | `false` | **Report distress devices.** AIS-SART, man overboard and EPIRB devices. They are often tests, and ttywall alerts no one: it is not a rescue tool *Advanced.* |
| `safety_messages` | boolean | `false` | **Report safety messages.** *Advanced.* |
| `safety_ttl` | integer | `600` | **Keep a safety message for.** (s) *Advanced.* |
| `trail_points` | integer | `20` | **Trail length.** Points kept per vessel for a chart (0 = none) *Advanced.* |
| `trail_step` | number | `60` | **Trail point every.** (s) *Advanced.* |
| `min_message_rate` | number | `0` | **Warn below messages per minute.** 0 = off. With this or the next one set, a station that calls itself degraded or down is a warning too *Advanced.* |
| `quiet_after` | integer | `0` | **Warn when nothing heard for.** Seconds; 0 = off (an empty bay at night is normal) (s) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.receiver` | `ok` / `info` / `warn` / `crit` | `"warn"` | **receiver.** |
| `severity.watch` | `ok` / `info` / `warn` / `crit` | `"info"` | **watch.** |
| `severity.distress` | `ok` / `info` / `warn` / `crit` | `"warn"` | **distress.** |
| `severity.safety` | `ok` / `info` / `warn` / `crit` | `"info"` | **safety.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | Observer position as 'lat,lon' or a grid square (locator) of 6 or 8 characters. Optional: without it the station's own distances and bearings are used. It is converted to km on arrival and never sent anywhere | `location_file: /path` or `location_env: VARIABLE` |
| `api_key` | AIS-catcher bearer key, if the station has keys. Sent only over https or to an address on the local network | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

`interval` is at least 5 s. `watch` takes one entry per line: an MMSI (9 digits), an IMO number (7 digits or
`imo:1234567`), a name or call sign pattern with `*` and `?`, or `class:passenger` (the classes are `cargo`, `tanker`,
`passenger`, `high_speed`, `fishing`, `special`, `class_b`, `other`).

## What counts as a problem

| Condition | Item | Default |
|---|---|---|
| The receiver answers | `receiver/feed` "N vessels, M msg/min" | ok |
| With `min_message_rate` or `quiet_after` set: the rate is below it, nothing was heard that long, or the station calls its reception `degraded` or `down` | `receiver/feed` | warn (`severity.receiver`); off |
| A `watch` vessel is heard (inside `arrive_within` if set); resolves when it leaves or is forgotten | `watch/<mmsi>` | info (`severity.watch`) |
| `distress: true` and an AIS-SART (970...), man overboard (972...) or EPIRB (974...) device or navigation status "SART active" is heard | `distress/<mmsi>` | warn (`severity.distress`); **off** |
| `safety_messages: true` and a safety broadcast arrives; kept `safety_ttl` | `safety/<id>` | info (`severity.safety`); off |
| The station cannot be read, or rejects the key | source `failed` / `auth_failed` | unknown |

Distress devices are often tested on board, and nobody at a wall can act on one: ttywall alerts no one and is not a
rescue tool.

## Widgets

All render from 40x8.

| Widget | Shows |
|---|---|
| `list` | Vessels, nearest first: name, type (`CGO` `TNK` `PAX` `HSC` `FSH` `TUG` `SAR` `PLS` `SAIL` ...), speed, course, distance, bearing, and as room allows status, destination, ETA (UTC, as broadcast), length, flag, age, MMSI. Positions older than 3 minutes are dim, watched vessels in the accent colour, distress devices red. Options: `sort` (distance, name, speed, age), `only` (under_way, watch or a class), `max`, `max_range` |
| `stats` | Vessels, under way, nearest, fastest, farthest now and today, messages per minute, receiver health |
| `movements` | Arrivals and departures, newest first. Options: `max`, `range` (also `IN` and `OUT`: first and last heard), `timezone` |

A **departure** is a vessel that lay still for 10 minutes and then reports a status other than moored or anchored, or
moves faster than 1 kn for 2 minutes. An **arrival** is one that was moving and becomes moored or anchored, or stays
still for 2 minutes. When the station has places configured, its `place_enter` and `place_exit` events appear too
(`to`/`from` the place). Vessels hidden with
`hide: [moored]` still arrive and depart here. "Today" is the UTC day. Movements are lost when ttywall restarts.

## Facts

For value widgets and rules: `count`, `with_position`, `under_way`, `nearest_nm`, `nearest_name` (per `identity`),
`max_range_nm`, `farthest_today_nm`, `messages_per_min`, `health` (`ok`, `degraded`, `down`), `units`, `count_series`,
`rate_series`. Distances in facts are nautical miles.

For the widgets and a later chart page: `tracks` (11 numbers per vessel, nearest first: east km, north km, speed kn,
course, heading, length m, beam m, class code, status code, position age s, flags; -1 or 0 = not known), `names` (one
tab-separated line per vessel in the same order, already reduced per `identity`), `trails` (index, east, north) and
`movements` (time, `ARR`/`DEP`/`IN`/`OUT`, name, place).

At most 1000 vessels are listed (the nearest).

## Request rate

Every `interval` (default 10 s): the vessels that changed since the last request, the new events, the health and the
statistics, four small requests to your own station. After HTTP 429 the plugin waits as long as `Retry-After` says. A
public or "limited" AIS-catcher server with an hourly quota is not what this is for.
