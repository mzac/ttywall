# Transit plugin (`transit`)

A departure board for the stops you choose, from your transit agency's **GTFS-realtime** feeds: the next departures
with their delay, cancelled departures, and the service alerts that touch your stops and routes. Read-only: only `GET`
requests to the feed URLs you configure.

Built from the agency's own feeds. Aggregators (Transitland and similar) and agency-specific APIs that are not
GTFS-realtime are not built; a plugin or the `http_snapshot` source can cover them.

## What you need

- The agency's **TripUpdates** feed URL (protobuf). Most agencies publish it on their open-data page.
- The **stop_id**s you want, as in the agency's `stops.txt` (the static GTFS zip).
- Optional: the **ServiceAlerts** feed URL (the same URL as TripUpdates when the agency publishes one combined feed),
  and the **static GTFS zip** URL for readable route, stop and destination names (without it the board shows
  `route_id`s and stop ids and no destination).
- Optional: an API key, if the agency requires one. It is a write-only secret, sent as a request header (default
  `x-api-key`, change it with `api_key_header`). Agencies that take the key as a URL parameter are not supported:
  secrets are never put into URLs. The key goes to every URL you configure here (feeds and static zip); a request that carries it
  does not follow redirects, so give the final URL (a redirect is reported as an error, and for the static zip the board
  falls back to ids). Without a key, redirects are followed.

## The account to create

None beyond the agency's free API key where one is needed. Nothing is written to the feed.

## Request rate

Default interval 30 seconds: one request per feed per poll (TripUpdates, ServiceAlerts if it is another URL). The static zip
is downloaded at most once a day (and kept in memory only, not saved; only the names of your stops, and with `routes`
only the trips of those routes, are kept); if a refresh fails the older names are kept,
and after a first failure it is retried after ten minutes. A feed is limited to 8 MiB, the zip to 128 MiB. Many
agencies ask for no more than one request a minute: set `interval` to 60 s then.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `trip_updates_url` * | string (uri) |  | **TripUpdates feed URL.** The agency's GTFS-realtime TripUpdates feed (protobuf), e.g. https://transit.example.com/gtfs-rt/trip-updates |
| `stops` * | list of text |  | **Stops.** One stop_id per line, as in the agency's stops.txt (the departures at each are shown) |
| `routes` | list of text |  | **Routes.** Only these route_ids (empty: every route at the stops) |
| `alerts_url` | string (uri) |  | **ServiceAlerts feed URL.** The GTFS-realtime ServiceAlerts feed; may be the same URL as the TripUpdates feed when the agency publishes one combined feed |
| `static_url` | string (uri) |  | **Static GTFS zip URL.** Optional: the agency's GTFS zip, read once a day for route, stop and destination names |
| `departures` | integer | `5` | **Departures per stop.** |
| `look_ahead_minutes` | integer | `60` | **Look ahead.** (minutes) |
| `delay_warn_minutes` | integer | `10` | **Delay that counts as a problem.** The next departure at a stop delayed by this much or more (minutes) |
| `api_key_header` | string | `"x-api-key"` | **API key header name.** Header the API key is sent in (when a key is set) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.alert` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Service alert on your stops or routes.** |
| `severity.cancelled` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Next departure or a route trip cancelled.** |
| `severity.delayed` | `ok` / `info` / `warn` / `crit` | `"info"` | **Next departure delayed.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | API key of the agency's feed (optional; sent in the header named by api_key_header) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| A service alert active now that names one of your routes or stops (`SEVERE` level: crit; `INFO` level or an effect that does not change the service, such as accessibility: info) | warn (`alert`) |
| The **next** departure at a stop is cancelled (trip cancelled or the stop skipped) | warn (`cancelled`) |
| A cancelled trip of one of your `routes` that has no stop times in the feed | warn (`cancelled`) |
| The **next** departure at a stop is delayed by `delay_warn_minutes` or more | info (`delayed`) |
| Other departures, even late or cancelled | ok (cancelled: info) |

Agency-wide alerts (no route or stop named) are info. A problem clears when the feed no longer reports it. A departure
is keyed by its stop and trip and an alert by the feed's entity id, so an acknowledgement holds while the predicted
time or the alert's wording changes. If the feed
cannot be read, answers something that is not GTFS-realtime, or its own timestamp is more than ten minutes old, the
source fails (grey) instead of showing old departures.

Departures are taken from the **predicted times** in TripUpdates (`departure.time`, else `arrival.time`) within `look_ahead_minutes`.
Updates that only carry a delay and no time (they need the static `stop_times.txt`) and scheduled trips that the feed does
not mention are not listed: the board is what the agency predicts, not the timetable.

## Widgets

| Widget | Shows |
|---|---|
| `board` | Stop (when more than one), route, destination, minutes (`now`, `CANC`) and delay, in the order of your stops then time. Renders from 32x5; narrow widths drop the delay and stop columns. Options `max` (rows), `stop` (one stop_id) |
| `alerts` | The service alerts, worst first, with their routes. Option `max` |

The `board` box also takes `stops` (several stop_ids), `pixels` and `hour_format` (of the picture).

Facts: `departures`, `alerts`, `cancelled`, `feed_age` (seconds), `static_names`, `stops` (the configured stops with
their names), `look_ahead_minutes` and `stop/<stop_id>/next_minutes`. A departure item delayed by `delay_warn_minutes`
or more has the label `late`.
Rows come from the items (kind `departure`, `cancellation`, `alert`); the core `problems` widget lists the warn rows.

## Graphics page and picture box

Optional, per display: on a display in graphics mode ([display device](../display-device.md)) a departure board that
can be read from across a room. Text displays stay as they are.

![Departure board](../design/transit-page.png)

In the web interface: **Displays > Pages > New departure board**. In YAML:

```yaml
pages:
  departures:
    graphics:
      scene: transit
      source: bus              # the id of a transit source
      title: Departures        # optional heading
      stops: ["1042", "2210"]  # optional: only these stop_ids, in this order (default: all)
```

Further options: `hour_format` (`inherit`, `24h`, `12h`), `tz`, and `alerts: false` (no coloured border while there is a
problem). One card per stop (up to six), the minutes to the next departure as the main number, and a band with the two
worst service alerts. **LATE** follows `delay_warn_minutes`; the colour and mark of **CANCELLED** follow the severity of
the item (`severity.cancelled`: a stop's next departure warn, later ones info, by default). When the feed cannot be read
or is stale, no departures are shown and the page says why. A page without `boxes` shows the `board` and `alerts`
widgets as its text version (text displays, the mirror, `/view`); a page with `boxes` shows those.

A `transit.board` box on a mixed page is drawn as a picture too (option `pixels: off` keeps the text). With several
stops and no `stop` option, the box lists all their departures by time and names the stop on each.

![Departure box](../design/transit-box.png)
