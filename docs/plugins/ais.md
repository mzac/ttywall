# AIS plugin (`ais`)

Ships heard by your own AIS receiver, or given by a regional online service: a list, a few statistics and the latest
arrivals and departures, on any text display from 40x8. The receiver is a separate program or box. Your own receiver is
the real answer; ttywall takes what it heard in one of three ways (`input`), and the [online inputs](#online-inputs)
are for those without one:

| `input` | What ttywall does | For |
|---|---|---|
| `aiscatcher` (default) | reads the API of [AIS-catcher](https://github.com/jvde-github/AIS-catcher) (RTL-SDR, Airspy, HackRF or a serial receiver) | AIS-catcher v0.71 or later |
| `nmea_tcp` | **connects** to `host:port` and only reads `!AIVDM` sentences; no listening socket | rtl-ais `-T`, AIS-catcher `-S`, ser2net or kplex in front of a serial receiver, open NMEA streams |
| `nmea_udp` | receives datagrams of `!AIVDM` sentences on one address and port | senders that can only push |

**Not for navigation or for any safety decision.** The wall shows what a receiver happened to hear: positions are late,
vessels without AIS (or with it switched off) are missing, what a ship says of itself is typed by its crew, and
nothing here is checked.

Read-only. AIS-catcher input: only `GET /api/v1/vessels`, `/api/v1/events`, `/api/v1/statistics` and `/api/v1/health`,
and the page cursors those answers give (refused when they point anywhere else); redirects are not followed. NMEA
inputs: nothing is ever written to the TCP connection or sent over UDP. Online inputs: see their section. Nothing is
configured, fed or shared (ttywall makes nobody a contributor), and only `nmea_udp` opens a listening socket.

Vessels are **facts, not items**: a harbour with 200 ships must not flood the problem list, the header's ok count or
Home Assistant.

## The account to create

For the `aiscatcher` input. The NMEA inputs have no account: see [Raw NMEA](#raw-nmea). For the services see
[Online inputs](#online-inputs).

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

## Raw NMEA

ttywall decodes the sentences itself (`!xxVDM`, any talker; after the
[AIVDM description](https://gpsd.gitlab.io/gpsd/AIVDM.html)): message types 1, 2, 3, 4, 5, 9, 14, 18, 19, 21, 24 and
27. Other types are counted and ignored. The list, widgets, ships page, facts, items and the `identity` rules are the
same as with AIS-catcher. **Set the `location` secret**: without it there are no distances, bearings or chart
positions, and `max_range` is not applied (the feed item says so).

An NMEA stream has no login and no encryption, and anyone who can send to it can invent ships. Keep it on a network
you trust, and set `allow_from` for UDP.

Not run against a real receiver or stream: the decoder is tested with the published example sentences and invented
ones, the inputs with fakes.

### rtl-ais

Start it as a TCP listener (`-T`, port 10110 unless `-P` says otherwise) on the machine with the RTL-SDR stick:

```bash
rtl_ais -T -P 10110
```

```yaml
sources:
  - id: harbour
    type: ais
    input: nmea_tcp
    host: receiver.example.com
    port: 10110
    location_env: AIS_LOCATION   # or set the secret in the web interface
```

### AIS-catcher's NMEA server

`AIS-catcher -S 5010` serves the sentences to up to 64 readers; use `input: nmea_tcp` with `port: 5010`. Prefer the
`aiscatcher` input where the API is on: it also knows the flag, the station's places and its reception health.

### A serial receiver (dAISy and others)

Put [ser2net](https://github.com/cminyard/ser2net) in front of the serial port (38400 baud for most AIS receivers),
read only. `/etc/ser2net.yaml` of ser2net 4:

```yaml
connection: &ais
  accepter: tcp,10110
  connector: serialdev,/dev/ttyACM0,38400n81,local
  options:
    max-connections: 4
```

Then `input: nmea_tcp` with that host and `port: 10110`. [kplex](https://github.com/stripydog/kplex) with a TCP server
output works the same way, as does the NMEA forward of a chart plotter or of OpenCPN.

### Without a radio: the Norwegian open stream

The Norwegian Coastal Administration publishes the AIS reports of the Norwegian economic zone as an open NMEA stream
(no registration, data under the NLOD licence; fishing vessels under 15 m and leisure craft under 45 m are left out).
Take the current host and port from
[its page](https://www.kystverket.no/en/sea-transport-and-ports/ais/access-to-ais-data/) and use `input: nmea_tcp`. It
carries the whole coast: set the `location` secret to a place on it and `max_range` (e.g. 10), which is applied before
a vessel enters the list (distress devices and safety messages, both off by default, are taken from the whole stream). ttywall skips the tag blocks before the sentences; this recipe has not been tried against
the live stream.

### Pushed over UDP

For a sender that cannot be connected to (rtl-ais without `-T` sends to `-h host -P port`, AIS-catcher with
`-u host port`):

```yaml
sources:
  - id: harbour
    type: ais
    input: nmea_udp
    bind: 192.0.2.20              # this machine's address; the default 127.0.0.1 hears only itself
    listen_port: 10110
    allow_from: ["192.0.2.10"]
```

`bind` has no all-interfaces default; enter `0.0.0.0` only if you mean every interface. ttywall never replies and joins
no multicast or broadcast group. **In a container** set `bind: 0.0.0.0` (the container's own interfaces) and publish
the port on one address of the host, e.g. `"192.0.2.20:10110:10110/udp"` in compose; the sender's address may then be
the container network's, so check `senders_refused` if `allow_from` is set. A sender that can only reach another
machine: forward its datagrams from there with `ttywall relay udp --listen 0.0.0.0:10110 --to <host>:<port>` (as in
[weatherflow](weatherflow.md)) or any UDP forwarder; `allow_from` then names the relay. In the Home Assistant app and on
Kubernetes use `nmea_tcp`: neither publishes a UDP port for this source.

### Limits and silence

A line is at most 512 bytes and needs a correct checksum; a message of several sentences is put together from at most 9
parts within 5 seconds, 32 at a time; at most 5000 vessels are kept (the one heard longest ago goes first). A position
that would mean more than 100 knots since the last one is dropped (three in a row are believed), and a long range
report (type 27) does not replace a fresh exact position. The source is **failed** after `silence` seconds (120) without
a good AIS sentence ("no AIS sentences for 120 s"); a TCP connection is then opened anew, after 1 s doubling to 30 s.
The vessels heard so far stay until they expire; ones
that expired during a silence are not reported as gone, and what is heard in the 6 minutes after it is not "first heard". **Test** reads for 6 seconds and counts the sentences (over UDP only while
the source is not already running: the port can be opened once).

Differences from the AIS-catcher input: no flag column, no places, no `health`; aircraft (SAR, type 9) are not listed
unless you set `hide` without `aircraft`; vessels heard in the first 6 minutes are not reported as "first heard".

## Online inputs

There is no free, sign-up-only, worldwide AIS service. These four are regional, or only for people who run a station.

| `input` | Covers | What you need | Asked every | Credit shown |
|---|---|---|---|---|
| `digitraffic` | Finnish waters, northern Baltic | nothing | 60 s | Source: Fintraffic / digitraffic.fi, license CC 4.0 BY |
| `barentswatch` | Norwegian economic zone, Svalbard, Jan Mayen | a BarentsWatch user and API client | 60 s | AIS: Norwegian Coastal Administration / BarentsWatch, NLOD |
| `aiscatcher_community` | where stations feed the aiscatcher.org community map | a key for a station that has fed it for two weeks | 120 s | AIS data: AIS-catcher community (aiscatcher.org) |
| `aishub` | where AISHub members have stations | a key, given to members who share a station | 60 s | Data: AISHub contributors, https://www.aishub.net |

All need the `location` secret and `max_range` (at most 60 nm; with `units: metric` 111 km):

```yaml
sources:
  - id: harbour
    type: ais
    input: digitraffic
    max_range: 20
    location_env: AIS_LOCATION   # or set the secret in the web interface
```

**Your area goes to the service.** The request holds an area round your location **rounded to 0.1 degree** (about
11 km) and enlarged to cover `max_range`: a radius for Digitraffic, a box for the others. It is the same for every
place in one 0.1 degree cell. The service also sees your network address, as with any request. The URL and body of a
request are never logged or shown; an error names the service and the HTTP status or the kind of failure.

**How they are asked.** The times above are floors: a shorter `interval` still shows the data with its age counting up
but asks no more often, and a longer one is used as it is. A failed request is never repeated sooner. After HTTP 403,
429 or 5xx nothing is sent for 1, 2, 4 ... minutes up to an hour, or as long as `Retry-After` says. Redirects are not
followed. Requests accept gzip and name only the project (`User-Agent: ttywall`, with its repository address).

**What differs from your own receiver.** Positions are a minute old or more (the list shows the age; the chart draws no
course line for a position older than 3 minutes). No events, places, message rate, reception health or flag column
(the community API has flags). The feed item is "AIS feed" and counts vessels. A vessel leaves the list when the service
no longer gives it, or after `expire`. The ships page and the widgets show the service's name and credit line; it
cannot be switched off. Under `identity: commercial`, where the service does not say whether a vessel is Class A
(Digitraffic, AISHub), only one that has sent an IMO number, a draught, a destination or an ETA counts as Class A; the
others are shown without a name, and `hide: [class_b]` does not work there.

Only Digitraffic's requests and field names have been checked against the live service. BarentsWatch, AISHub and the
community API need an account: they were built from their documentation, tested against fakes and **not tried live**.

Not built: aisstream.io (closed to new accounts, stops at the end of 2026), VesselFinder and MarineTraffic/Kpler (paid),
the Danish Maritime Authority and the US Coast Guard (no free live feed found).

### Digitraffic

Open data of Fintraffic (Finland), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/): no account, no key. The
[terms](https://www.digitraffic.fi/en/terms-of-service/) ask for the credit above, gzip and, by choice, the
application's name (`Digitraffic-User: ttywall`). ttywall reads `GET /api/ais/v1/locations` for the area every poll and
`GET /api/ais/v1/vessels` (names and sizes of all vessels heard; no location in the request) every 10 minutes.

### BarentsWatch

Register at [barentswatch.no](https://www.barentswatch.no/), create an API client on "My page", and set the secrets
`client_id` and `client_secret`. ttywall requests a token (`POST https://id.barentswatch.no/connect/token`, client
credentials, `scope=ais`; kept in memory only) and reads the latest positions inside your box
(`POST /live/v1/latest/combined`, a query: it changes nothing). The data is the Norwegian Coastal Administration's under
[NLOD](https://data.norge.no/nlod/en/2.0); fishing vessels under 15 m and leisure craft under 45 m are left out. The
service states no request limit. The same data without sign-up is the [open NMEA
stream](#without-a-radio-the-norwegian-open-stream).

### AIS-catcher community API

For a station that has [fed the community map](https://jvde-github.github.io/AIS-catcher-docs/api/community/) for two
weeks: request a key on aiscatcher.org (reviewed weekly) and set it as `api_key`. The feeding is done by your
AIS-catcher, never by ttywall. A key has 30 calls an hour; ttywall makes one every 2 minutes, of 100 vessels, newest
first: a listing of the area once, then what changed since (`truncated` in the facts when there are more; vessels are
kept between calls until `expire`). So a second program
or a second ttywall source on the same key will run into the limit, as may Test. The box is at most 4 degrees a side,
so far north `max_range` must be smaller than 60 nm. Its
[terms](https://jvde-github.github.io/AIS-catcher-docs/api/community/#terms-of-use) (read January 2027): not for
navigation, and the community is named wherever the data is shown, which ttywall does. They say nothing about screens in
public places.

### AISHub

For members of [AISHub](https://www.aishub.net/join-us) who share their own station (their criteria: at least 10 vessels
and 90 % uptime). Set your key (their "username") as `api_key`. One call a minute for each key; another program using
it, or Test right after a poll, gets "too frequent". The service takes the key in the request's address: ttywall never
logs or shows it. Its [terms](https://www.aishub.net/terms) (read January 2027) allow showing ships, also to the public,
with the credit above clearly visible near the data; passing on the raw data (messages, positions, tracks) is not
allowed, and the key is for you only. Not for navigation.

## Position and privacy

`location` (secret, optional) is the observer as `lat,lon` or a grid square of 6 or 8 characters. Without it,
distances and bearings are the station's own (the online inputs need it). No latitude or longitude is published: every position becomes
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
| `input` | `aiscatcher` / `nmea_tcp` / `nmea_udp` / `digitraffic` / `barentswatch` / `aiscatcher_community` / `aishub` | `"aiscatcher"` | **Input.** aiscatcher: the read API of AIS-catcher v0.71 or later. nmea_tcp: connect to a stream of AIVDM sentences and only read (rtl-ais -T, AIS-catcher -S, ser2net). nmea_udp: receive AIVDM datagrams that a sender pushes here. Online, and each of these tells the service roughly where you are (an area from your location, rounded to 0.1 degree): digitraffic (Finnish waters, no account), barentswatch (Norway), aiscatcher_community (for stations that feed it), aishub (for members who share a station) |
| `url` | string (uri) |  | **Station URL.** aiscatcher input only, required there. The address of AIS-catcher's server, e.g. http://192.0.2.10:8100 (the plugin adds /api/v1) |
| `host` | string |  | **NMEA host.** nmea_tcp only, required there: host name or address to connect to, without a port |
| `port` | integer | `10110` | **NMEA port.** nmea_tcp only: the TCP port (rtl-ais 10110, AIS-catcher -S 5010) |
| `bind` | string | `"127.0.0.1"` | **Listen address.** nmea_udp only: the IP address to receive on. 127.0.0.1 hears this machine (or container) alone; enter its own network address, or 0.0.0.0 for every interface |
| `listen_port` | integer | `10110` | **UDP port.** nmea_udp only: the port to receive on |
| `allow_from` | list of text |  | **Only from.** nmea_udp only: one address or network per line (192.0.2.10, 192.0.2.0/24); datagrams from others are dropped. Empty: any sender |
| `silence` | integer | `120` | **Failed after silence of.** NMEA inputs: no good AIS sentence for this long and the source is failed (a TCP connection is opened anew). A quiet bay is normal (s) *Advanced.* |
| `own_ship` | boolean | `false` | **Show own ship.** NMEA inputs: also take VDO sentences (the receiver's own vessel) *Advanced.* |
| `units` | `nautical` / `metric` | `"nautical"` | **Units.** nautical: knots and nautical miles; metric: km/h and km |
| `max_range` | number | `0` | **Ignore vessels beyond.** nm or km; 0 keeps everything. The online inputs need it, at most 60 nm (111 km) |
| `expire` | integer | `600` | **Forget after.** A vessel not heard this long is dropped (the station's own limit wins when shorter) (s) |
| `hide` | list of text | `["aton", "base_station"]` | **Do not list.** Any of: aton (navigation aids), base_station, moored, class_b, aircraft. The NMEA inputs leave out aircraft too while this is not set |
| `identity` | `all` / `commercial` / `none` | `"all"` | **Show names of.** all: every vessel; commercial: not Class B, sailing and pleasure craft or small fishing vessels; none: kind, speed and distance only |
| `show_mmsi` | boolean | `true` | **Show MMSI.** An MMSI column for the vessels whose name is shown |
| `watch` | list of text |  | **Watch list.** One per line: an MMSI, an IMO number, a name or call sign pattern with * and ?, or class:passenger. A match is an item, severity 'watch' (info by default) |
| `arrive_within` | number | `0` | **Watched vessels count within.** nm or km; 0 = anywhere heard *Advanced.* |
| `distress` | boolean | `false` | **Report distress devices.** AIS-SART, man overboard and EPIRB devices. They are often tests, and ttywall alerts no one: it is not a rescue tool *Advanced.* |
| `safety_messages` | boolean | `false` | **Report safety messages.** *Advanced.* |
| `safety_ttl` | integer | `600` | **Keep a safety message for.** (s) *Advanced.* |
| `trail_points` | integer | `20` | **Trail length.** Points kept per vessel for a chart (0 = none) *Advanced.* |
| `trail_step` | number | `30` | **Trail point every.** (s) *Advanced.* |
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
| `location` | Observer position as 'lat,lon' or a grid square (locator) of 6 or 8 characters. Optional: without it the station's own distances and bearings are used. It is converted to km on arrival. Never sent anywhere, except by the online inputs: they send the service an area round it, rounded to 0.1 degree | `location_file: /path` or `location_env: VARIABLE` |
| `api_key` | aiscatcher: the station's bearer key, if it has keys (sent only over https or to an address on the local network). aiscatcher_community and aishub: your key of that service | `api_key_file: /path` or `api_key_env: VARIABLE` |
| `client_id` | barentswatch only: the id of your API client | `client_id_file: /path` or `client_id_env: VARIABLE` |
| `client_secret` | barentswatch only: the secret of your API client | `client_secret_file: /path` or `client_secret_env: VARIABLE` |
<!-- END GENERATED:options -->

`interval` is at least 5 s. `watch` takes one entry per line: an MMSI (9 digits), an IMO number (7 digits or
`imo:1234567`), a name or call sign pattern with `*` and `?`, or `class:passenger` (the classes are `cargo`, `tanker`,
`passenger`, `high_speed`, `fishing`, `special`, `class_b`, `other`).

## What counts as a problem

| Condition | Item | Default |
|---|---|---|
| The receiver answers | `receiver/feed` "N vessels, M msg/min" | ok |
| With `min_message_rate` or `quiet_after` set: the rate is below it, nothing was heard that long, or the station calls its reception `degraded` or `down` | `receiver/feed` | warn (`severity.receiver`); off |
| NMEA inputs: no good sentence for `silence` seconds, or no connection | source `failed` | unknown |
| A `watch` vessel is heard (inside `arrive_within` if set); resolves when it leaves or is forgotten | `watch/<mmsi>` | info (`severity.watch`) |
| `distress: true` and an AIS-SART (970...), man overboard (972...) or EPIRB (974...) device or navigation status "SART active" is heard | `distress/<mmsi>` | warn (`severity.distress`); **off** |
| `safety_messages: true` and a safety broadcast arrives; kept `safety_ttl` | `safety/<id>` | info (`severity.safety`); off |
| The station cannot be read, or rejects the key | source `failed` / `auth_failed` | unknown |

Distress devices are often tested on board, and nobody at a wall can act on one: ttywall alerts no one and is not a
rescue tool.

## Ships page

`graphics: {scene: ships, source: <this source>}` is a full-screen harbour chart for displays in graphics mode; text
displays, the mirror and `/view` show the `list`, `stats` and `movements` widgets instead. In the web interface: Pages,
New page, **Ships page**. **Not for navigation**: the footer says so at every size. Not run on real hardware.

![Ships page with an invented harbour](../images/ships.webp)

- **Chart**, north up. Ships whose hull is at least 8 pixels long at the range are drawn to scale, turned to their
  heading; others are an arrow (under way), a disc (moored) or a diamond (at anchor). A course line shows where a vessel
  is in 1 minute (3 up to 5 nm, 6 beyond), dots where it was. Positions older than 3 minutes are outlines. Colour says the
  class; the lists also give a three-letter code. Closest vessel under way: white ring. Watched: cyan ring. Distress
  device (with `distress: true`): a ring with a cross in the item's severity colour, pulsing once a second.
- **Side panel**: the watched vessel in range, else the closest under way; the vessels under way (and at rest when few
  move); the last arrivals and departures. A distress device adds a card on top. Below 1024 pixels wide the arrivals are
  left out, below 800 the panel.
- A source that cannot be read shows the chart without ships and the reason.

| Option | Default | |
|---|---|---|
| `source` | | the id of an `ais` source (required) |
| `title` | | the name of the water, on the chart |
| `range` | `1` | half the chart's height: `0.5`, `1`, `2`, `5`, `10`, `20` or `40` (nm, or km with `units: metric`), or `auto` (90 % of the vessels, changed after 2 minutes) |
| `offset` | | chart centre from you, `"<bearing> <distance>"`, e.g. `"135 2.5"` |
| `map` | `detailed` | `detailed`, `coarse` (bundled coast, no download) or `none` |
| `overpass_url`, `map_file`, `map_refresh_days` | | as for the radar ([adsb](adsb.md)) |
| `rings` | `true` | range rings round the chart centre |
| `labels` | `all` | `all`, `moving`, `watch` or `off` |
| `max_labels` | `25` | |
| `vector_minutes` | `auto` | length of the course line, 0 = none |
| `trails` | `true` | dots of the last 5 minutes (15 above 1 nm, 20 above 5 nm), at most what the source keeps: `trail_points` x `trail_step`, 10 minutes by default |
| `panel` | `right` | `off`: the chart takes the page |
| `legend` | `true` | |
| `show_observer` | `false` | mark your position |
| `tz`, `hour_format`, `alerts` | | as on the other full-screen pages |

Names that find no free place are left out; small craft at rest are named up to 2 nm only.

**The map** comes from OpenStreetMap: one download of the area's coast, water, piers, breakwaters, docks, marinas, ferry
routes and names from an Overpass server (the request holds the chart centre rounded to 0.05 degrees), kept under
`<data dir>/cache/osm`; (c) OpenStreetMap contributors, ODbL, named on the picture. It needs the `location` secret:
without it there is no map. Until it is there, and with `coarse`, the bundled Natural Earth coast is drawn, which knows
no piers.

**Your position.** No latitude or longitude is in the page's options, and you are not marked unless you ask. But a chart
with a coast shows where the display is to anyone who looks at it or its mirror (without `offset` its centre is you), and distance and bearing "from you" to a
named ship, together with that ship's public AIS position, give your position away too, also with `map: none`. Use
`identity: none` where that matters.

## Widgets

All render from 40x8.

| Widget | Shows |
|---|---|
| `list` | Vessels, nearest first: name, type (`CGO` `TNK` `PAX` `HSC` `FSH` `TUG` `SAR` `PLS` `SAIL` ...), speed, course, distance, bearing, and as room allows status, destination, ETA (UTC, as broadcast), length, flag, age, MMSI. Positions older than 3 minutes are dim, watched vessels in the accent colour, distress devices red. Options: `sort` (distance, name, speed, age), `only` (under_way, watch or a class), `max`, `max_range` |
| `stats` | Vessels, under way, nearest, fastest, farthest now and today, messages per minute, receiver health |
| `chart` | On graphics displays the chart of the ships page with one line for the closest vessel (from about 320x200 pixels); text displays and smaller boxes show `list`. Options: `title`, `range`, `offset`, `map`, `overpass_url`, `map_file`, `rings`, `labels`, `pixels: off` |
| `movements` | Arrivals and departures, newest first. Options: `max`, `range` (also `IN` and `OUT`: first and last heard), `timezone` |

A **departure** is a vessel that lay still for 10 minutes and then reports a status other than moored or anchored, or
moves faster than 1 kn for 2 minutes. An **arrival** is one that was moving and becomes moored or anchored, or stays
still for 2 minutes. When the station has places configured, its `place_enter` and `place_exit` events appear too
(`to`/`from` the place). Vessels hidden with
`hide: [moored]` still arrive and depart here. "Today" is the UTC day. Movements are lost when ttywall restarts.

## Facts

Online inputs add `feed` (the service), `credit`, `credit_required`, `licence`/`licence_url` where there is one.

For value widgets and rules: `count`, `with_position`, `under_way`, `nearest_nm`, `nearest_name` (per `identity`),
`max_range_nm`, `farthest_today_nm`, `messages_per_min`, `health` (`ok`, `degraded`, `down`), `units`, `count_series`,
`rate_series`; NMEA inputs also `bad_sentences`, `jumps_dropped` and, over UDP, `senders_refused`. Distances in facts are nautical miles.

For the widgets and the chart: `tracks` (14 numbers per vessel, nearest first: east km, north km, speed kn,
course, heading, length m, beam m, class code, status code, position age s, flags, draught m, antenna to bow m, antenna to port m; -1 or 0 = not known), `names` (one
tab-separated line per vessel in the same order, already reduced per `identity`), `trails` (index, east, north), `trail_points`, `trail_step` and `interval` (seconds) and
`movements` (time, `ARR`/`DEP`/`IN`/`OUT`, name, place).

At most 1000 vessels are listed (the nearest).

## Request rate

AIS-catcher input (the NMEA inputs request nothing; they publish every `interval`):

Every `interval` (default 10 s): the vessels that changed since the last request, the new events, the health and the
statistics, four small requests to your own station. After HTTP 429 the plugin waits as long as `Retry-After` says. A
public or "limited" AIS-catcher server with an hourly quota is not what this is for (the community API has its own
input). Online inputs: see [Online inputs](#online-inputs).
