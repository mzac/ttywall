# Birds heard today plugin (`birds`)

Which birds your own microphone heard today, from a [BirdNET-Go](https://github.com/tphakala/birdnet-go) that
publishes its detections to your MQTT broker. For a garden, a school, a nature centre, a bird club's hut.

![The Birds heard today page](../images/birds.webp)

Read-only: ttywall subscribes to one topic and listens. It never publishes, and BirdNET-Go is not changed.

## The account to create

None. In BirdNET-Go turn on MQTT (it is off by default; default topic `birdnet`, messages not retained) and point it
at a broker. With no `host` ttywall reads the broker it uses itself (Settings > MQTT); else give `host`, and a
`username` and `password` that may only subscribe, if the broker asks for a login.

Detections are BirdNET's: the Cornell Lab of Ornithology and Chemnitz University of Technology. BirdNET-Go is licensed
CC BY-NC-SA 4.0; ttywall only reads its messages. The page says "detected by BirdNET-Go".

## What is read and what is dropped

Of a message only `CommonName`, `ScientificName`, `Confidence`, the time (`BeginTime`, else `Date` and `Time`) and
`detectionId` (to count a detection once) are read. **`Latitude` and `Longitude` are dropped at once** with the rest of
the message: never stored, shown or logged. `BirdImage` (a link to a picture at a third party) is ignored and nothing
is fetched. No audio reaches ttywall.

What is kept are counts per species and 10 minutes for today, the totals of yesterday and the names heard this year and
last year with the day they were first heard. No single events are kept.

## What you see

* Only detections at or above `min_confidence` (default 0.7) count; the page shows the floor. A message without a
  confidence counts only with a floor of 0.
* Recognition is a machine's guess and wrong now and then. `ignore` takes a species out (also `Human vocal` or `Dog`).
* The day starts at midnight in `timezone`.
* "New this year" and "species so far" count from the day ttywall began to listen, and say so. Nothing is "new" on
  the first day. "Last year by now" appears once ttywall has listened to a whole year.
* With a `location` (the secret) the page draws dawn, sunrise, sunset and dusk and names the two hours around sunrise
  the dawn chorus; without one it names the busiest two hours. Only the times leave the server.
* Only messages sent while ttywall is connected are counted (they are not retained by default).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `topic` | string | `"birdnet"` | **Topic.** The MQTT topic BirdNET-Go publishes to |
| `min_confidence` | number | `0.7` | **Confidence floor.** Detections below it are not counted (0.7 = 70 % sure) |
| `ignore` | list of text |  | **Species to ignore.** Common or scientific names, whole name, any case |
| `new_species_item` | boolean | `false` | **Note a new species.** An info item for a species not heard before this year |
| `host` | string |  | **Broker.** Host name of another MQTT broker, e.g. mqtt.example.net. Empty: the broker ttywall uses (Settings > MQTT), with its port, TLS and login |
| `port` | integer |  | **Port.** Default 1883, or 8883 with TLS |
| `tls` | boolean |  | **TLS.** Connect with TLS (verified like every source: the common options ca_file and verify apply) |
| `username` | string |  | **User name.** Only when the broker needs a login to read |
| `timezone` | string |  | **Time zone.** When the day starts and how times are shown. Empty: the server's |
| `hour_format` | `24h` / `12h` | `"24h"` | **Hours.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password of the MQTT user (optional; leave empty to use the server's own MQTT password when no broker is named) | `password_file: /path` or `password_env: VARIABLE` |
| `location` | Where the microphone is, as 'lat,lon' in decimal degrees, only for the sunrise and sunset lines (write-only; only the times are shown) | `location_file: /path` or `location_env: VARIABLE` |
<!-- END GENERATED:options -->

## Secrets

`password` (optional) is the MQTT password. `location` (optional) is where the microphone is, as `lat,lon`.

## What counts as a problem

Nothing by default. With `new_species_item`, one `info` item for each species first heard this year today (at most 5).

## Widgets

All render from 40x8 and have no options.

| Widget | Shows |
|---|---|
| `today` | Every species of today with count, first and last time heard, the one heard last on top |
| `latest` | The species heard last: names, time, how sure (with a bar), how often today |
| `chorus` | A grid of species by hour in characters, with a mark at sunrise |

## The page

`graphics: {scene: birds, source: <id>}` (options `title`, `hour_format`, `alerts`), or "Birds page" under New page.
The latest species large, today's counts, what is new this year, the day as a band of colour (detections per 10
minutes, yesterday as a dashed outline for what is still to come) and species by hour. Nine species have a colour of
their own by today's rank; the rest are grey. The bird is a plain drawing, the same for every species: no photographs.
Text displays show the `latest`, `today` and `chorus` widgets.

## Facts

For value widgets and rules: `species_count`, `detections`, `day`, `tz`, `hour_format`, `min_confidence_pct`, `birds`
(the 40 most heard, per species `name`, `sci`, `count`, `first`, `last`, `conf`, `bins` = pairs of 10-minute number and
count), `rest` (the bins of the other species), `sun` (`dawn`, `rise`, `set`, `dusk`, only with a location),
`yesterday` (`bins`, `firsts`), `new`, `last_new`, `year`, `year_count`, `year_since`, `last_year_by_now`.
