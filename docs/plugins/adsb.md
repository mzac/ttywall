# ADS-B plugin (`adsb`)

![ADS-B radar page](../images/radar.webp)

Shows the aircraft your own ADS-B receiver hears (or, if you have none, a [public feed](#public-feeds-opt-in) you opt in to): a table of nearby traffic, a few statistics, and (see
[the radar widget](#the-radar-widget)) a radar scope. It polls the decoder's `aircraft.json` every 2 seconds, reads
the live [SBS-1 stream](#sbs-1-stream-port-30003) (`input: sbs`), or talks to a
[Flightradar24 receiver box](#flightradar24-receiver-box) (`input: fr24_receiver`, by default over the same stream).
Read-only: only `GET` over HTTP, and the stream is only read (nothing is ever written to the socket). Nothing is ever
sent to the decoder. With your own receiver your position is never sent to any third party; the opt-in
[public feeds](#public-feeds-opt-in) do send it, rounded.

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

## SBS-1 stream (port 30003)

Many receivers (dump1090, readsb, the Flightradar24 receiver box, PiAware) offer the SBS-1 / BaseStation feed on
**TCP port 30003**: CSV lines `MSG,<type>,...` pushed as messages arrive, with no login. It gives positions within a
second instead of every poll. Set **Input** to `sbs`:

| Option | What to enter |
|---|---|
| `host` | the receiver's host name or address, e.g. `192.0.2.10` |
| `port` | default `30003` |
| `location` (secret) | the receiver position, `lat,lon` or a grid square of 6 or 8 characters (a plain SBS stream has none; without it the list shows no distances and the radar says "set a location or use a receiver with GPS") |

How it behaves:

- One TCP connection that **only reads**. It reconnects with back-off (1 s, doubling to 30 s). After **10 s without
  data** the connection is dropped and the source is marked failed ("no data from the SBS stream"), so a frozen
  receiver is noticed; the aircraft table is kept for the reconnect. Freshness follows the bytes, not the connection:
  a short drop that comes back with data within 10 s is not reported, and a connection that is open but silent never
  counts as fresh. With a password (FR24 box), a status page that does not answer clears the status facts, so old
  numbers are never shown as current.
- Message types read: 1 callsign; 2 surface position, speed, track; 3 altitude, position; 4 speed, track, vertical
  rate; 5 altitude, callsign; 6 altitude, squawk, emergency flag; 7 altitude; 8 on-ground. The stream carries no type
  or registration (filled in from the downloaded aircraft database, see "Aircraft types" below), no signal strength and no military/interesting flags.
- Times in the lines are the receiver's local time and are ignored: aircraft are stamped when the line arrives.
- An aircraft expires **60 s** after its last message, its position after **30 s** (it then shows without position).
- Limits: a line over 512 bytes is dropped, the table holds 4000 aircraft (no more are added until some expire), the
  display list at most 500; malformed lines are dropped and counted, never published.
- The store gets a snapshot **at most once per second**. The message rate (`msg/s`) is counted from the stream itself.
- **Test** connects, reads for 3 s and reports `SBS stream: N aircraft, M msg/s`.

## Flightradar24 receiver box

The FR24 Receiver (web interface "FR24 Receiver", firmware 2.x) has no `aircraft.json`. Set **Input** to
`fr24_receiver`. The box offers two things, and what each setting gives you:

| Port | What | Login | Used for |
|---|---|---|---|
| 30003 (TCP) | SBS-1 stream | none | **the aircraft**, live (the default) |
| 80 (HTTP) | web interface: `flights.js`, `stats.json`, status page | HTTP Digest | status, GPS position (and the aircraft when the stream is off) |

| Option | What to enter |
|---|---|
| `url` | `http://<box>` (port 80, no path); the stream is read from the same host |
| `stream_port` | `30003` (the default): aircraft come from the SBS stream. `0`: do not use the stream, poll `flights.js` over HTTP as before (then the username and password are required) |
| `username` | the user name of the box's web interface (from its sticker or setup sheet); optional with the stream on |
| `password` (secret) | its password: write-only in the web interface, `password_file:` / `password_env:` in a bootstrap file; optional with the stream on |

Modes:

- **Stream, no password** (the shortest setup): aircraft only, from port 30003. No status items. The receiver position
  comes from the `location` secret (the box's GPS needs the login).
- **Stream, with username and password**: the aircraft come live from the stream, and the box's status page is read
  over HTTP **every 60 s** for feeding, uptime, temperature, GPS status, satellites and the GPS position (used, in
  memory only, to place aircraft unless `location` is set). `flights.js` and `stats.json` are not requested. A wrong
  password makes the item `receiver/login` (warn) and the aircraft keep coming from the stream.
- **`stream_port: 0`**: everything over HTTP as described below, with a login.

The HTTP part below applies whenever the login is used.

The box asks for HTTP Digest authentication (RFC 7616: SHA-256 with `userhash`, `qop=auth`; MD5 is understood too).
Digest never sends the password, only a hash; the nonce is reused with a counting `nc` and renewed when the box says it
is stale (or answers a kept nonce with a plain 401). Basic authentication sends the password in clear, so ttywall
answers it only over `https`. The same `username` and `password` also work for an `aircraft_json` decoder behind a
login. Wrong credentials make the source `auth_failed`; requests that carry a login do not follow redirects.

What is read, all with `GET` (the plugin never calls `systemctl.php`, `settings.php` or anything that changes the
box; the box has a reboot button, ttywall cannot press it):

- `/flights.js` every poll (the box's own page uses 1.5 s; only with `stream_port: 0`): the aircraft. It is JSONP with empty array slots, so it is
  read with a small tolerant parser (no `eval`); aircraft at latitude/longitude 0/0 have no position.
- `/stats.json` every 10 s (only with `stream_port: 0`): messages per second (`f1090`), temperature, GPS satellites.
- `/` (the overview page) every 60 s: `FR24 feeding`, uptime, temperature, GPS status, antenna status, satellites and
  the GPS position. Nothing else on the page is looked at.

Items: **FR24 feeder** (`feeder/fr24`, warn when feeding is NO), **FR24 receiver GPS** (`receiver/gps`, warn when the GPS
status or the antenna status is not OK), **FR24 receiver temperature** (`receiver/temp`, warn above `max_temp`, default
70 C) and the usual receiver feed item (message-rate drop with `min_message_rate`). Severities: `feeder_down` and
`receiver_fault` in the severity mapping. **Test** reports for example `FR24 receiver: 77 aircraft (64 with position),
feeding YES` and nothing private.

Privacy: the box's GPS position is used (in memory only) to place aircraft, like `receiver.json`; it, the radar code,
the IP addresses and the MAC address are never put into facts, items, logs, errors, metrics, the API or any rendered
text. Without a position (no GPS fix and no `location` secret) the list shows no distances and the radar shows "set a
location or use a receiver with GPS".

## Public feeds (opt-in)

For people without a receiver: `input: adsb_fi` or `input: adsb_lol`. Neither is ever the default.

**Read this first: these feeds send your position to a third party.** Every request asks for "aircraft around this
point". The point is your `location` secret rounded to `public_centre_rounding` degrees (default and minimum 0.1,
about 11 km) with the radius enlarged by a fixed margin (the same for every home that rounds to that point), but it is still roughly where you live, together with your public IP
address. If that is not acceptable, use a receiver.

| `input` | Service | Terms (checked 2026-12, check them again yourself) | Request | Fastest rate here |
|---|---|---|---|---|
| `adsb_fi` | [adsb.fi](https://adsb.fi) | Personal, non-commercial use only; adsb.fi must be cited with a link to its home page; 1 request a second; refused requests count towards a temporary IP block ([open data terms](https://github.com/adsbfi/opendata)) | `GET https://opendata.adsb.fi/api/v3/lat/<lat>/lon/<lon>/dist/<nm>` | 10 s (default 30 s) |
| `adsb_lol` | [adsb.lol](https://adsb.lol) | Data and API under [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) (attribution); without a key 500 requests a day per IP address, over it `429` with `Retry-After` ([API page](https://www.adsb.lol/docs/open-data/api/)) | `GET https://api.adsb.lol/v2/point/<lat>/<lon>/<nm>` | without a key 3 minutes; with a key (`token` secret, sent as `x-api-key`) 10 s (default 30 s) |

Settings: the `location` secret (required; no decoder or GPS position is used), `max_range` as the radius asked for
(default 50 nm, at most 250 nm), and optionally `interval`. The limits are enforced in code whatever `interval` says,
also across restarts of the source. Sources and other programs behind the same public IP address share a provider's
allowance: use one adsb.lol source without a key. With an adsb.lol key, set an `interval` that fits the key's daily allowance (30 s
is 2880 requests a day). On `429` the source fails with a clear status and waits as long as `Retry-After` asks (else
longer each time, up to an hour); after a refused request (400, 401, 403, 404) it waits 15 minutes. Redirects are not followed, and
the request URL never appears in a log, status or error.

```yaml
plugins:
  - id: sky
    type: adsb
    input: adsb_fi
    location_env: ADSB_LOCATION   # or set the secret in the web interface
    max_range: 40
```

Attribution: the widgets and the graphics radar show `via adsb.fi` or `via adsb.lol (ODbL)`; data from
[adsb.fi](https://adsb.fi) or [adsb.lol](https://adsb.lol).

With these feeds positions are one poll apart (30 s by default, 3 minutes for adsb.lol without a key). The text views
show the last answer; the graphics radar moves each aircraft along its track between answers, so treat it as an
estimate. There is no receiver behind the source: no message rate, signal strength or feeder items.

Not built, and why:

| Service | Reason |
|---|---|
| airplanes.live | Its own guide, terms and plans pages could not be read (HTTP 403), so current terms and limits are not confirmed; its pricing appears to have changed |
| OpenSky Network | Its API documentation says "research and non-commercial purposes" and its terms page could not be read; personal home use is not confirmed |
| ADS-B Exchange | Paid (about 10 USD a month for 10 000 requests, one every 4 minutes); the community API path is not published on its own page |
| Flightradar24 API | Paid, credits per returned flight |
| Route and registration lookups (adsbdb, hexdb.io) | adsbdb: the route data "may not be copied, published, or incorporated into other databases" without permission. hexdb.io: free for personal projects that are not public-facing, and its definition of public-facing includes a published plugin. Neither clearly allows it. Types and registrations come from the feed and the local [database](#aircraft-types-and-registrations) |

## Aircraft types and registrations

Neither the SBS-1 stream nor most FR24 receiver boxes carry an aircraft's type or registration. With `aircraft_db: auto`
(the default) the source downloads an aircraft database once, keeps it, and looks every aircraft up in it **locally**:
the hex address of a plane is never sent anywhere. The result fills the TYPE column of the list widgets, the radar
flight list, the labels (with `data: plain` the label shows the type) and the registration in the selected-flight label.
A type or registration the receiver reports itself (the `t` and `r` fields of `aircraft.json`) is kept; the database
fills only what is missing.

- **Database**: by default the [tar1090-db](https://github.com/wiedehopf/tar1090-db) `aircraft.csv.gz` (about 650 000
  aircraft, 9 MB, maintained for readsb and tar1090 from the Mictronics database and public registers). Change it with
  `aircraft_db_url`: another `http(s)` URL or the path of a local file (`/data/my-aircraft.csv.gz`, which is read again
  when it changes and never downloaded). Formats (plain or gzip, detected from the file): the tar1090-db / readsb
  `aircraft.csv` (`hex;registration;type;flags;description;year;owner`, no header) and the OpenSky Network
  `aircraftDatabase.csv` (header with `icao24`, `registration`, `typecode`). Only the hex address, registration and
  ICAO type code are kept; the owner / operator column is dropped on load and never stored or shown.
- **Refresh and cache**: the file is stored in `<data dir>/cache/aircraftdb` (a cache: it is not part of a backup or an
  export; delete it to force a download) and asked for again every 7 days with `If-None-Match` / `If-Modified-Since`
  (a 304 costs nothing). A download is capped at 160 MiB, checked by loading it, and replaces the cached copy atomically
  only when it is a usable database; a failed download is logged once and the cached copy keeps serving, so it works
  offline. The request carries `User-Agent: ttywall/<version> (+https://github.com/mzac/ttywall)`. Without a data
  directory (memory-only run) nothing can be cached, so only a local file works.
- **Cost**: the index takes about 16 bytes per aircraft (about 10 MB for the default file); loading takes a second or
  two in a background thread and never blocks the radar or the web interface. Rows with neither a registration nor a type are skipped. Until it is loaded, types show `-`.
- **Licence and attribution**: the default file is published by the tar1090-db project
  ([wiedehopf/tar1090-db](https://github.com/wiedehopf/tar1090-db)), built from the aircraft database maintained by
  Mictronics (<https://www.mictronics.de/aircraft-database/>) and public registers. Neither project states a licence for
  the data (the repository has no licence file; the GPL of the readsb / tar1090 software covers the code, not this
  file). ttywall does not ship or redistribute it: your instance downloads it to your own data directory for your own
  use, the same way readsb and tar1090 installations fetch it. If that does not suit you, set `aircraft_db: off` or
  point `aircraft_db_url` at a file whose terms you accept (the OpenSky Network database, for example, is offered for
  research and non-commercial use under OpenSky's terms).
- **Privacy**: the only thing that leaves your network is that one download of the database file; no hex address,
  position or callsign is sent in any lookup. `aircraft_db: off` makes no request at all.

## Privacy: the home location

Your receiver's position is your address. The plugin is built so that it does not need to keep it:

1. **No coordinates at all.** When the decoder sends the distance and bearing of every aircraft (`r_dst`, `r_dir` in
   recent readsb and tar1090) the plugin uses those.
2. Otherwise the **secret** `location` (`lat,lon` in decimal degrees, or a Maidenhead grid square of 6 or 8
   characters such as `JJ00aa`; 4 characters are refused, the radar is centred on the position) when it is set: it wins over the next one, for both
   inputs. Write-only in the web interface, encrypted in the store, `location_file:` / `location_env:` in a bootstrap
   file.
3. Otherwise the receiver position from the decoder's own `receiver.json` (`lat`, `lon`) or the FR24 box's GPS, read
   when needed and held **in memory only** (`receiver.json` is re-read every 10 minutes while unknown, the box's page
   every 60 s).

Every aircraft position is converted to **east/north kilometres relative to the receiver on arrival** and the
latitude and longitude are dropped. Facts, items, labels, logs, errors, metrics, MQTT and API answers never hold a
latitude or longitude of the receiver or of an aircraft (an aircraft position plus its distance and bearing would give
the receiver away). Text from the feed (callsign, type, registration) is reduced to printable ASCII and capped. What
remains and is inherent: anyone who can see the scope or its text mirror can estimate your location by comparing it
with a public tracker. The mirror is behind the login; the scope is on a wall in your house.

The one exception to "it never leaves ttywall" is a [public feed](#public-feeds-opt-in), which you choose yourself: the
rounded position goes to that provider.

Receiver altitude is not needed (ground distance only). Tests and documentation use a receiver at latitude 0,
longitude 0 and made-up callsigns, hexes and registrations.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `input` | `aircraft_json` / `sbs` / `fr24_receiver` / `adsb_fi` / `adsb_lol` | `"aircraft_json"` | **Input.** aircraft_json: a dump1090/readsb decoder over HTTP. sbs: the SBS-1 stream (TCP port 30003) of any receiver, live, no login. fr24_receiver: a Flightradar24 receiver box: aircraft from its SBS stream on port 30003 (no login), and, with a username and password, its status and GPS position from port 80. adsb_fi, adsb_lol: for people without a receiver, a public feed on the internet (https://adsb.fi, personal non-commercial use; https://adsb.lol, ODbL data). These send your position, rounded, to that third party |
| `url` | string (uri) |  | **Receiver URL.** Required for the aircraft_json and fr24_receiver inputs. aircraft_json: base URL of readsb, dump1090-fa, tar1090 or PiAware, e.g. http://192.0.2.10/tar1090 (the plugin adds /data/aircraft.json unless the URL already ends in .json). fr24_receiver: the box's web page without a port, e.g. http://192.0.2.10; aircraft are read live from the same host on the SBS stream port below (30003) |
| `host` | string |  | **Receiver host.** sbs input only: host name or address of the receiver, e.g. 192.0.2.10 (no http://, no port); the stream is read from the SBS port below (30003) |
| `port` | integer | `30003` | **SBS port.** sbs input only: TCP port of the SBS-1 / BaseStation stream (usually 30003) |
| `stream_port` | integer | `30003` | **SBS stream port (FR24 box).** fr24_receiver only: the box's SBS stream, read live from the host of the URL; no login needed. Default 30003. 0 = do not use the stream: poll flights.js over HTTP instead (needs username and password). With the stream on, the username and password are optional and only add the box's status and GPS position |
| `username` | string |  | **Username.** For HTTP Digest authentication (Basic only over https) when the receiver asks for it (the FR24 box always does; optional when the SBS stream is used); the password is a write-only secret |
| `public_centre_rounding` | number | `0.1` | **Round the position to.** Public feeds (adsb_fi, adsb_lol) only: your position goes to that third party, rounded to this many degrees (0.1 is about 11 km) with the radius enlarged to match |
| `units` | `aviation` / `metric` | `"aviation"` | **Units.** aviation: feet, knots, nautical miles; metric: metres, km/h, km |
| `fr24feed_url` | string (uri) |  | **Flightradar24 feeder URL.** Optional, e.g. http://192.0.2.10:8754: reads monitor.json for the feeder's health only |
| `max_range` | number |  | **Ignore aircraft beyond.** Distance in nm (aviation) or km (metric); 0 keeps everything. For a public feed it is the radius asked for (0 = 50 nm, at most 250 nm) |
| `hide_ground` | boolean | `false` | **Ignore aircraft on the ground.** |
| `trail_points` | integer | `6` | **Trail length.** Points kept per aircraft for the radar trails (0 = none) |
| `trail_step` | number | `10` | **Trail point every.** (s) |
| `alert_range` | number |  | **Emergencies only within.** nm or km; 0 or empty = any distance (needs a position) *Advanced.* |
| `watch` | list of text |  | **Watch list.** One entry per line: an ICAO hex (e.g. a00001), a callsign or registration pattern with * and ? (TST*), an aircraft type code (B738), or the words military or interesting (decoder database flags). hex:, flight:, reg: and type: prefixes limit an entry to one field. A match is an item, severity 'watch' (info by default) |
| `min_message_rate` | number |  | **Warn below messages per second.** 0 = off (an empty sky at night is normal) *Advanced.* |
| `quiet_after` | integer |  | **Warn when no aircraft for.** Seconds; 0 = off (s) *Advanced.* |
| `range_hold` | integer | `60` | **Auto range changes after.** Seconds the radar's auto range must want another step before it changes (s) *Advanced.* |
| `use_stats` | boolean | `false` | **Read stats.json too.** Adds the decoder's one-minute peak signal to the stats widget *Advanced.* |
| `stale_after` | integer | `30` | **Feed stopped after.** Seconds the decoder's own clock (now) may stand still before the source counts as failed (aircraft_json only; the SBS stream is stale after 10 s without data) (s) *Advanced.* |
| `max_temp` | number | `70` | **Warn above temperature.** Degrees Celsius; FR24 receiver box only *Advanced.* |
| `aircraft_db` | `auto` / `off` | `"auto"` | **Aircraft types database.** auto: download an aircraft database (hex -> type, registration) once a week and look aircraft up in it locally; nothing about an aircraft is ever sent. off: no download, only types the receiver reports itself *Advanced.* |
| `aircraft_db_url` | string |  | **Aircraft database URL or file.** Empty = the tar1090-db aircraft.csv.gz (https://github.com/wiedehopf/tar1090-db/raw/csv/aircraft.csv.gz). Another http(s) URL, or a path of a local file (/path/aircraft.csv.gz); tar1090-db and OpenSky CSV formats, plain or gzip *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here (an emergency squawk is a warning by default: critical flashes the whole screen for something nobody in the house can act on) *Advanced.* |
| `severity.emergency` | `ok` / `info` / `warn` / `crit` | `"warn"` | **emergency.** |
| `severity.feeder_down` | `ok` / `info` / `warn` / `crit` | `"warn"` | **feeder down.** |
| `severity.low_rate` | `ok` / `info` / `warn` / `crit` | `"warn"` | **low rate.** |
| `severity.receiver_fault` | `ok` / `info` / `warn` / `crit` | `"warn"` | **receiver fault.** |
| `severity.watch` | `ok` / `info` / `warn` / `crit` | `"info"` | **watch.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | Receiver position as 'lat,lon' or a grid square (locator) of 6 or 8 characters, such as JJ00aa (wins over the decoder's receiver.json and the FR24 box's GPS; it is converted to km on arrival and not sent anywhere, except with the input adsb_fi or adsb_lol, where a rounded position is sent to that third party) | `location_file: /path` or `location_env: VARIABLE` |
| `token` | adsb.lol API key (input adsb_lol only, optional: without one at most one request every 3 minutes) | `token_file: /path` or `token_env: VARIABLE` |
| `password` | Password for HTTP Digest authentication, or Basic over https (FR24 receiver box, or a decoder behind a login) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

Use `ca_file` or `fingerprint` for a decoder behind an internal certificate authority.

## What counts as a problem

| Condition | Item | Severity (key in `severity`) |
|---|---|---|
| Healthy | `receiver/feed` "N aircraft, M msg/s" | ok |
| Message rate below `min_message_rate` (off by default) | `receiver/feed` | warn (`low_rate`) |
| No aircraft for `quiet_after` seconds (off by default: an empty sky at night is normal) | `receiver/feed` | warn (`low_rate`) |
| Squawk 7500, 7600 or 7700, or the decoder's `emergency` field set (general, minfuel, nordo, unlawful, downed), within `alert_range` if set | `emergency/<hex>`; disappears (and so resolves) with the aircraft | warn (`emergency`) |
| An aircraft in view matching a `watch` entry (hex, callsign or registration pattern with `*`/`?`, type code, `military`, `interesting`; `hex:`/`flight:`/`reg:`/`type:` limit an entry to one field) | `watch/<hex>`; disappears (and so resolves) with the aircraft | info (`watch`) |
| FR24 feeder reachable but `feed_status` is not `connected`, or `monitor.json` not readable | `feeder/fr24` | warn (`feeder_down`) |
| `aircraft.json` whose own `now` has not advanced for `stale_after` seconds (a stopped decoder) | the source fails: the usual `unknown` problem; the last data stays on screen with its age | unknown |
| Decoder not reachable, HTTP error, not JSON, no `now` | the source is `failed` | unknown |

An emergency squawk is a **warning by default**: critical would flash the whole screen until acknowledged for
something nobody in the house can act on. Set `severity: {emergency: crit}` if you want that.

## Widgets

| Widget | Shows |
|---|---|
| `list` | A table, nearest first: FLIGHT, ALT (flight level from 18000 ft, `GND` on the ground, `^` or `v` while climbing or descending), DIST, BRG, SPD, TYPE (from the decoder or the aircraft database), SQWK; low-priority columns drop when narrow, `+N more` at the end. Positions older than 15 s are dim, emergencies red, aircraft on the `watch` list in the accent colour (magenta; the text radar's labels too). Options: `sort` (`distance`, `altitude`, `callsign`, `speed`), `max`, `hide_ground`, `max_range`, `min_altitude`, `max_altitude` (display units), `only` (`watch`: only aircraft on the watch list, `military`: only those the decoder's database flags as military) |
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

### Graphics radar (optional, D26)

On a display whose mode is `graphics` (Displays > Settings; text is the default) and whose client has a framebuffer,
a page with a `graphics` option shows the same scope as pixels: a square scope with the map, aircraft symbols, history
dots and speed vectors, data blocks that stay readable, a narrow flight list panel, and an alert border and counts in
the header. Three looks (`look`, below) change how it is drawn: `atc` (the default, like an air traffic controller's
screen), `tracker` (coloured by altitude, like the hobby trackers) and `phosphor` (the green PPI scope with a rotating
beam and afterglow). Every other viewer (browser view, text mirror, a display in text mode) shows the page's text layout, so the
page keeps its boxes.

```yaml
pages:
  radar-full:
    grid: {cols: 12, rows: 12}
    boxes:
      - {widget: sky.radar, at: [0, 0, 12, 12], options: {range: auto, rings: 4, labels: full, list: right}}
    graphics: {scene: radar, source: sky, look: atc}     # atc (default) | tracker | phosphor
```

Options of `graphics`: `scene` (`radar`), `source` (the adsb source id; default the first `adsb` source), `look` (`atc`,
`tracker`, `phosphor`; below), `colour_by` (`altitude` or `none`), `period`
(seconds per sweep, 5 to 12; default 10; phosphor only), `range` (`auto` or kilometres), `phosphor` (the tint of the
phosphor look: `p7`, `green`, `amber`),
`clutter` (faint ground clutter, default off), `labels` (default on), `ground` (show aircraft on the ground, default
on), `icon` (`plane`: a small aircraft pointing along its track, the default; `dot`: a dot with a heading line; the atc look
always draws its square) and
`map`, `map_style`, `map_airports`, `map_brightness`, `map_tiles`, `map_attribution` (below) and `data` (second line of a label; without the option each look has its own block, see Looks; `plain`: `11,000 ft ↑ 320 kt A320` or
`FL350 ↓ 450 kt` on every look; `atc`: the controller's block `110↓32 A320`, altitude in hundreds, trend, speed in tens, on the phosphor look the older `110^32`). Traffic is drawn above the map: the map is held at the
dimmest levels of the ramp (never brighter than about a quarter of it) and the aircraft icons, vectors and labels at the brightest.
Each aircraft shows up to six history dots behind it, newest brightest, picked evenly from the source's trail (its length is
`trail_points` x `trail_step`, default 6 x 10 s = 1 min; without trail points the beam's older hits are shown), and a speed
vector: the line to where it will be in one minute on its track at its speed (at most about a third of the scope's radius, so
a zoomed-in view is not crossed by long lines; not drawn under 30 kt, on the ground, or when it would be too short to read). Data-block text has a dark halo so the map does not cut into it; a data block avoids history dots and speed vectors where
it can and crosses them rather than being dropped. The selected flight keeps its
history line. An emergency squawk (7500, 7600, 7700) draws a ring that flashes once a second between bright and dim; the
text never flashes. The row of such an aircraft is pinned to the top of the list, also while the list scrolls. Emergency
squawks are red (cyan on the amber phosphor). When the source is stale or failed the scope dims, the
sweep slows (phosphor) and `NO DATA since HH:MM` is shown. Cost with the phosphor look's sweep: about 450 kB/s at 15 fps while the page shows
(docs/display-device.md, "Graphics mode"); the atc and tracker looks have no sweep and cost like `sweep: false` (table at the end of this section). The square scope is larger than the circle, so a sweeping picture costs more (measured on a desktop CPU
at 1920 x 1080: about 12 ms to render and encode a frame and 1.2 MB/s with the sweep on, 1.3 ms and about 10 kB/s with `sweep: false`,
which is what a Raspberry Pi display should use; the round scope is about 8 ms and 0.75 MB/s).

#### Looks (`look`)

`look: atc | tracker | phosphor` (default `atc`). Every look is one 256-colour palette of the same indexed picture, so the
display client and the wire format are unchanged and the picture costs what `sweep: false` costs. The map keeps one tint per
look (the map layers differ in brightness, not in hue).

| | `atc` (default) | `tracker` | `phosphor` |
| --- | --- | --- | --- |
| Scope | dark blue-black, map in blue-grey, rings and ticks dim | dark grey, map in warm grey | black with green (or `p7`, `amber`) glow |
| Aircraft | open white square with a centre dot; a grey diamond on the ground; grey while coasting | plane icon with a dark outline, coloured by altitude band; grey diamond on the ground, grey while coasting | plane icon, bright with the sweep flare |
| Colour by altitude | optional (`colour_by: altitude`: symbol, history dots and callsign) | default (`colour_by: none` turns it off) | not available |
| History dots | small, grey, fading | in the altitude colour, fading | green, fading |
| Data block | `TTW123` / `340↓45 A320` (level in hundreds, trend, speed in tens, type) | `FL350↑ 480kt` (`11000↑ 450kt` below the transition altitude 18 000 ft; metric: `9800m 890km/h`; no trend arrow on the ground) | plain: `FL350 ↑ 480 kt A320` |
| Selected flight | cyan ring, block, leader, speed vector and list row | white | amber |
| Emergency (7500, 7600, 7700) | ring flashes at 1 Hz; callsign and code in inverse video (dark, anti-aliased text on a red bar), line 2 red; row pinned on top | the same | red ring and text |
| Colour key, list chips | with `colour_by: altitude` | yes (a chip in front of every list row; the key at the bottom left of a square scope, clear of the bearing labels, or under the list of the round scope; no key on a scope too narrow for it, such as 800 x 480) | no |
| Sweep | never (the `s` key says so) | never | yes, optional (`sweep: false`) |

Altitude bands (feet, the same in metric units): under 1 000 orange, 5 000 amber, 10 000 yellow, FL180 green, FL260
green-teal, FL340 cyan, FL400 blue, above purple; aircraft on the ground or without an altitude are grey.

The `atc` look is the picture at the top of this page; the `tracker` and `phosphor` looks:

![tracker look](../images/radar-tracker.webp)
![phosphor look](../images/radar-phosphor.webp)

More options of `graphics` for the radar:

| Option | Default | Meaning |
| --- | --- | --- |
| `sweep` | `true` | Phosphor look only (atc and tracker never sweep, whatever this says). `false`: no beam and no afterglow. Blips are drawn steady at their latest reported position and the picture changes only when the source's data, the alert state, the minute or an emergency ring (1 Hz) change, so the display gets nothing in between. The key `s` switches this for one display (see below; on atc and tracker it answers `sweep: phosphor look only`) |
| `scope` | `square` | `square`: the map fills the whole area left of a narrow panel (1657 x 1080 of a 1920 x 1080 picture); the range rings continue to the corners and are clipped, the bearing ticks and labels run along the edges and aircraft show everywhere in the rectangle (the range is what the ring touching the top and bottom stands for; the map and tile area are fetched out to the corners). `round`: the earlier circular scope with the wide panel beside it |
| `list_size` | `small` | The flight list of the `round` scope: `small`: smaller type and tighter rows, so about 40 % more flights fit; `normal`: the larger list. The list header shows `N of M` (rows shown of flights on the scope). The narrow panel of the square scope has one size |

The **narrow panel** of the square scope is 263 px wide at 1920 (206 px at 1280 and below), full height. Two header lines:
`ADS-B` with the clock (`HH:MM:SSZ` with the sweep, `HH:MMZ` without), `TRK` (aircraft on the scope), `RNG`, `FAR`
(the farthest aircraft) and `MSG/S`, then the `CRIT` / `WARN` counts (and `MUTED`, `UNKN`, `SWEEP 10s`; `VIEW offset ...`
while the view is not the page's). The list has five columns, FLIGHT, TYPE, FL (hundreds of feet with a climb or descent
arrow, `GND` on the ground; `ALT` in hundreds of metres in metric units), GS and distance (NM or KM): the bearing is
left out, the scope shows it. Type is 14 px at 1080p (about 34 rows with the header) and 11 px at 720p. The selected flight
is a bar in the highlight colour; an emergency flight is a red bar with white text, its TYPE column shows the squawk, and
the row stays pinned to the top while the list scrolls. The foot of the panel says `N of M` and, with a map, the credit.
The list stays down to 400 px of panel height (720p with a key bar, 800x480), below that only the header and the credit
remain. With under 640 px of width there is no panel: the counts are a small block over the scope's top left corner and
the map credit sits at its bottom left. The text mirror (`/view`, the web mirror) shows the same text version as before.

Keys on a radar picture (display with a keyboard, docs/display-device.md "Keyboard"): the arrows change the page as
everywhere until **Enter** takes radar control (the key bar shows `RADAR CONTROL`; Esc steps back, ending control last;
2 idle minutes end it). `+` / `=` zoom in, `-` zoom out, `0` and `s` work with or without control. In control the focus starts on the **map**; **Tab** switches it to the **flight list** and back (Shift+Tab too), and a thin frame in the look's highlight colour round the scope or round the flight panel shows where it is. Map focus: all four arrows pan by a quarter of the range (Shift+arrows and PgUp / PgDn pan too); list focus: Up / Down select a flight and PgUp / PgDn page through the list (Left / Right still pan). `0` resets the view (centred on the receiver, at the
page's range, sweep as the page has it; **Esc** does the same outside radar control), `s` toggles the sweep, `<` `>` change page, `?` lists the keys. **F2-F4 and F6-F11** follow flight 1-9 of the list as shown (with or without radar control; the same key again or Esc releases it; a custom key on the F-key wins). Zoom, pan and sweep are the display's own and **remembered per display and per radar page** until you reset them: they survive the 2-minute idle time, the rotation leaving the page and coming back, reconnects and server restarts (runtime state, dropped with the display or the page). Radar control, the selection and a follow still end after 2 minutes without a key and on page change (a follow's own zoom is not remembered: the view from before it is). The panel shows the range and `VIEW centred` or `VIEW offset 12 NM NE` (without a panel, at
1024x768 or under 720 px of height, a line under the counts shows `RANGE 50 NM  offset 12 NM NE` while the view is
not the page's). The ring labels, the map (`vector` is redrawn at once; `tiles` are fetched in the background once the
view has stayed for a second, so a run of zoom or pan keys does not fetch the views passed through, and a fetch for a
view that was left stops; after a zoom the scope has no tiles until they arrive, after a pan the last picture is shown moved until then) and the blips follow the view. A full-width key bar at the bottom of the picture lists the keys (colours: key bright, label
grey) under the display's keyboard `hints` setting; the scope is planned above that strip, so it never lies under the
bar (checked at 1920x1080, 1280x720 and 1024x768). Without a keyboard, or with `hints: off`, there is no strip.

Selecting a flight (in radar control, Tab to the list): Up / Down move a selection through the flight list (the first press selects the top row; the list
scrolls to keep the row visible and its header then reads `12-31 of 80`). The selected flight gets a bright ring, a full
label (callsign; altitude, speed and type; squawk, distance and bearing from the receiver), a brighter history trail and
its list row in reverse; the key bar then reads `Tab map  up/down select  Enter follow  Esc clear` (in map focus it reads `Tab list  arrows pan  +/- zoom  0 reset ...`) (arrows drawn as glyphs).
The selection is keyed by the aircraft's hex, so it stays on the flight when the list re-sorts, and it is view state of
the display like the zoom: never saved, gone on page change. Enter follows the selected flight: the view zooms to 10 NM
(25 km in metric units), or keeps the current range if that is closer, and the scope's centre moves with the aircraft
(a dead-reckoned position with the sweep on; its latest report with the sweep off, so a moving aircraft updates the
picture at the data rate). The centre moves only once the aircraft has drifted 2 % of the range from it, so the map is
not rebuilt every frame (a `tiles` map is fetched again by the usual settle rule; meanwhile the last tile picture is
shown moved to the new centre, so the map does not blink off on each step, and the same holds for a pan); the view row reads
`following TTW5082`. Esc steps back one level per press: the follow (back to the view before it; the selection stays), then the selection, then radar control. Enter again
stops the follow too, a pan key leaves it (the selection stays), moving the selection ends it. Following and the
selection also end after 2 minutes without a key, and when the aircraft is no longer in the data: the key bar shows
`lost <callsign>` for a few seconds and the view returns to the one before the follow (the remembered view, #339).

Cost of the sweep, server side at 1920x1080 with 60 synthetic aircraft, 15 ticks a second, rgb565 with dither
(render, diff and encode on one core; measured on the development machine, `time.process_time`):

| Scene | CPU per tick | Bytes sent |
| --- | --- | --- |
| sweep on | 11.3 ms (about 17 % of a core) | 440 kB/s, 15 pictures/s |
| sweep off, data changing every second | 1.2 ms on average (one full render and encode per second) | 48 kB/s, 1 picture/s |
| sweep off, data unchanged | 0.1 ms (the same image object comes back; no diff, no frame) | about 1 kB/s (a picture only when an aircraft goes stale or the minute changes) |

Per look, the same machine, 60 synthetic aircraft, one data update a second (render + encode of the picture; rgb565):

| Look, size | Render + encode per update | Bytes per update | Key picture |
| --- | --- | --- | --- |
| atc 1920x1080 | 7.9 + 3.7 ms | 24 kB | 123 kB |
| tracker 1920x1080 | 11.3 + 4.4 ms | 24 kB | 119 kB |
| phosphor, sweep off, 1920x1080 | 9.0 + 4.6 ms | 28.5 kB | 124 kB |
| phosphor, sweep on, 1920x1080 | 5.7 + 8.3 ms per frame, 15 frames/s | 839 kB/s | 147 kB |
| atc 1280x720 | 7.5 + 2.2 ms | 14 kB | 67 kB |
| tracker 1280x720 | 10.0 + 2.6 ms | 16.5 kB | 67 kB |

#### Map under the scope (`map`)

`graphics.map` draws a real map under the scope, centred on the receiver, in the same azimuthal projection as the
blips (distances and bearings are true, north is up). The map is part of the static layer: it is computed when the
range, the picture size or the receiver position changes (range `auto` re-draws it at the next range step), never per
frame, so frame time and bandwidth do not change.

```yaml
    graphics: {scene: radar, source: sky, range: auto, map: vector, map_airports: true, map_brightness: 0.7}
```

| Option | Default | Meaning |
| --- | --- | --- |
| `map` | `none` | `none`: the plain scope. `vector`: built-in lines, no network. `tiles`: raster tiles from a tile server. `detailed`: a local OpenStreetMap extract of your area drawn as lines and fills (roads, rail, water and built-up areas as fills, runways, place names) |
| `map_style` | `phosphor` | `phosphor`: the map is drawn at low phosphor levels under rings, labels and blips. `color` is accepted but draws phosphor until the true-colour picture encoding (#149) exists |
| `map_airports` | `true` | `vector` only: airports as runway strokes (large airports at ranges up to 250 km, medium ones up to 100 km) with their ICAO code at close range (large up to 95 km, so still on a 50 NM scope; medium up to 50 km) |
| `map_brightness` | `0.7` | 0 to 1: scales the map's levels |
| `map_tiles` | OpenStreetMap | `tiles` only: an XYZ URL with `{z}`, `{x}` and `{y}`, e.g. a self-hosted tile server. Put a key-protected URL in the page only if you accept it in the configuration (it is not a secret store) |
| `map_detail` | `normal` | `detailed` only: `low` (half the ranges at which each layer appears), `normal`, `high` (1.5 times; larger area downloaded, a bigger cache) |
| `map_labels` | `true` | `detailed` only: place names (about 22 a picture: cities to 400 km, in capitals, towns to 60 km, villages and suburbs to 12 km) |
| `map_refresh_days` | `30` | `detailed` only: the extract is downloaded again in the background after this many days (the old one is drawn meanwhile) |
| `overpass_url` | public Overpass instances (overpass-api.de, then the openstreetmap.fr, kumi.systems and private.coffee instances when it is busy) | `detailed` only: another Overpass API endpoint, e.g. your own |
| `map_file` | | `detailed` only: a file you made instead of the download: Overpass JSON or plain `.osm` XML (see below) |
| `map_attribution` | | Text drawn at the lower left of the scope. Default for the OpenStreetMap URL: `© OpenStreetMap contributors`. Set it when you use another provider that requires one |

**`vector`** uses files shipped in the package (`src/ttywall/render/gfx/mapdata/`, about 2.6 MB, generated by
`scripts/build-mapdata.py`): Natural Earth 1:10m coastline, lakes, rivers, land borders and admin-1 lines of large
countries, and large and medium airports with runways from OurAirports, all public domain (see the README next to the
files). Lines are simplified to about 200 m. Nothing is fetched at run time, so nothing about the receiver's position
leaves the server.

**`tiles`** fetches only the tiles the scope needs, once per (range, size, centre), in a background thread: the scope
shows without a map until they have arrived, and stays without one if the tile server cannot be reached (one warning in
the log, which never names the position or a tile); a failed or incomplete set is asked for again after 15 minutes.
At most two tiles are downloaded at a time in the whole server. Tiles are cached in `<data dir>/cache/tiles` (not in the database,
so not in backups) and the server's `Cache-Control` and `ETag` are honoured (7 days when it sends none, as the
OpenStreetMap tile usage policy asks); requests carry the User-Agent `ttywall/<version> (+https://github.com/mzac/ttywall)`
and nothing else about you. Tile colours are inverted and stretched into dim phosphor: the lightest ground stays dark, water, roads and labels light up a little.
**Privacy:** tile requests tell the tile server the approximate area of the receiver (and your IP address); `vector`
does not. Use a self-hosted tile server if that matters. The public OpenStreetMap servers are for light use: a scope
needs a few dozen tiles per range, then none until the cache expires.

**`detailed`** is the vector map with the detail of OpenStreetMap. The first time (and every `map_refresh_days`) the
server downloads the area around the receiver from an Overpass server. OpenStreetMap is dense (the motorways, trunk and
primary roads of a 50 x 50 km box around a large city are about 30 MB of Overpass JSON), so each layer is asked for only as
far as it is drawn, and the larger areas in tiles: about 50 bounded queries (each with a server timeout and a size limit),
one at a time with a pause between them, gzip-compressed, with the User-Agent `ttywall/<version> (+https://github.com/mzac/ttywall)`.
A busy server (429, 502, 503, 504) is tried again after 30 s, 90 s and 240 s (or the `Retry-After` it sends); a tile it
cannot answer in time is asked again in four parts. All of this runs in a background thread; until the extract is built
the scope shows the `vector` map, and it stays on `vector` if the download fails (one warning in the log, without any
position; the next try waits 15 minutes, doubling per failure up to 6 hours, and goes on from the tile it stopped at).
Zooming and panning never ask the server anything.

A long build logs `detailed map: tile 6/24` at INFO every few tiles (never a position) and saves each finished tile in
`<hash>.partial` next to the `.bin`; after a restart the build goes on from there (the file is removed when the map is
ready and ignored after two days).

The result is simplified at three levels of detail and kept as one compact file in `<data dir>/cache/osm/<hash>.bin` (not in
the database, so never in a backup or export; delete it to force a download; files no page has used for two refresh
periods and files of an older format are removed; after an upgrade that changes the format the extract is downloaded once more). It takes about 6 bytes per point: 1 MB for the main roads of 50 x 50 km plus the streets of 500 km² of a
dense city; for a whole area around a big city we estimate 10 to 15 MB, well below 30 MB.

The scope picks the level of detail from its range and draws a layer only up to its reach (the radius it is downloaded to
as well, times the `map_detail` factor; past it, coast, lakes and rivers come from the bundled `vector` data):

| Layer | Reach | Look |
| --- | --- | --- |
| motorways | 400 km | brightest roads, 2 px |
| trunk roads, city names | 250 / 400 km | bright |
| primary roads | 80 km | medium |
| railways (dashed) | 60 km | medium |
| rivers, coastline | 150 km | medium |
| secondary and tertiary roads | 30 km | dim |
| canals | 15 km | dim |
| lakes and reservoirs (fill only, their islands left out) | 60 km | faint fill |
| sea (fill only, from the coastline) | 150 km | faint fill, as the lakes |
| runways (2 px) | 60 km | brightest |
| taxiways, aprons | 15 km | medium |
| built-up areas (faint fill only) | 25 km | very dim |
| residential and unclassified streets | 8 km | dim |
| town names / village and suburb names | 60 / 12 km | dim |

The map is cleaned so that nothing too small to read is drawn. Water and built-up areas are only ever fills, never
outlines, and open pieces of them are not drawn. Water needs at least 60 square pixels and a thickness (twice the area over
the perimeter) of 2 px at the zoom drawn, so ponds, ditches and reservoir slivers disappear when you zoom out and come back
when you zoom in; a closed shape smaller than 9 px, a line shorter than 14 px that touches no other road, and a runway
shorter than 7 px are dropped. The ways of one road are joined end to end before they are simplified, so these cuts apply to
the road and not to a fragment of it. Helipads are never drawn. Cities are written in capitals.

*Smooth lines and filled water:* the static map layer is drawn at twice the size and averaged down, so lines and
fill edges are anti-aliased (no stair steps); the in-between levels are ordinary steps of the look's ramp, so the
256-colour palette, the display client and the wire format are unchanged, and since this is the static layer it costs
nothing per frame (a picture too large for that, over 16 million pixels at twice the size, is drawn at the real size as
before). The sea is a filled area, like lakes: the coastline has the land on its left and the water on its right, so
the coastline ways are laid end to end, cut at the edge of the downloaded box and closed along that edge, and the
water side is filled. Islands (and the islands of a lake, the inner members of a lake's relation) stay land. This is
only done when it adds up: a coastline that ends inside the area (a way missing from the extract, a file that
covers a smaller area than the coast reach), ends in the wrong order along the edge or is very large (over three
million points) gives no sea fill, and the coastline stays the line it was; land is never filled on a guess. A map
file (`map_file`) of a small area therefore shows the coastline only. Past the 150 km reach the bundled coast line
is drawn, without a fill. After an upgrade the extract is downloaded once more (format 4).

Place names are dim, avoid each other (at most 22, larger places first) and are drawn under the flight labels. The map is
part of the static layer, so frame cost and bandwidth do not change (rebuilding the static layer at 1920x1080 with real city
density takes about 10 to 90 ms). Names are shown in ASCII (the bundled font has no more). The lower left corner shows
`© OpenStreetMap contributors` (the data is ODbL).

*Using a file:* set `map_file` to a path and nothing is downloaded. Make the file with Overpass turbo (Export > raw OSM data,
`out geom;` JSON) or, from a `.osm.pbf` extract, with osmium:
`osmium extract -b W,S,E,N region.osm.pbf -o area.osm` (plain XML; a `.pbf` itself is not read; filter it first with
`osmium tags-filter` to keep it small, the whole file is read into memory). Only highways, railways, rivers, canals, water,
coastline, residential land use, runways, taxiways, aprons and `place` nodes are used. The file is read again when it
changes.

**Privacy of `detailed`:** the area queries tell the Overpass server bounding boxes around the receiver (centre
rounded to 0.05 degrees, about 5 km, radius up to 400 km) and your IP address, like tiles tell a tile server the tile
numbers; use `overpass_url` with your own server or `map_file` to avoid that. The cache file holds metres relative to
that rounded centre, no coordinates, and the position is never logged. The public Overpass instance is shared and often
busy, and asks heavy automated users to run their own: the refresh period is a month on purpose, and a download is one set of
queries per area (all pages and displays share it). If it keeps failing, use `overpass_url` with another instance or
`map_file`.

The map needs the receiver's position: the `location` secret, or the decoder's `receiver.json`, or the Flightradar24
box's GPS. A decoder that reports only distances and bearings and has no `receiver.json` gives no position, so no map.
The position stays in the plugin's memory and the scene; it is not a fact, not in the API, state, metrics, exports or
backups, and not in any log.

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
Public feeds: one `GET` per `interval`, never below the floors in [Public feeds](#public-feeds-opt-in).
