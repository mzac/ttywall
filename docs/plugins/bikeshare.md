# Bike share plugin (`bikeshare`)

Bikes and free docks at your stations of a docked bike share system, from the system's public
[GBFS](https://gbfs.org/documentation/reference/) feed (versions 2.x and 3.x). "Are there bikes downstairs, and is there
a dock where I am going?"

![The Bike share page](../images/bikeshare.webp)

Read-only: `GET` requests for the feed's files, nothing else. Docked systems only: free-floating vehicles would need a
map and are not shown.

## The account to create

None for almost every system: GBFS feeds are public. For the few that want a key, put it in the `headers` secret.

## The feed and your stations

1. `feed` is the system's `gbfs.json` address. Operators publish it; the project's list of public feeds is
   `systems.csv` in <https://github.com/MobilityData/gbfs>.
2. Fill "Find a station" with a part of a station's name and press **Test**: it lists the matching ids.
3. Add up to 8 stations, each with a name of your own if you like, and "Warn when" (`empty`, `full`, `both`) for a
   station you depend on.

## Terms and credit

The feed states its licence in `system_information` (`license_id` or `license_url`); a feed with neither is CC0 by the
specification. The page's footer names who the feed asks to be named (else the operator or the system) and the
licence. A `license_url` that ttywall does not know is shown as "operator's terms apply", and **Test** and
the details view of a box (`i`) show the link: read it. Each operator can have terms of its own.

## How often it asks

Each file is asked for again only when its `ttl` has passed: the station status at most every 30 seconds (the source's
`interval` is 60 by default), the other files at most once an hour. At most 180 requests an hour, and the source waits
after a `429` or a server error. The client is named `ttywall` with the project's address, nothing about you.

## Your place (`location`)

Optional and write-only: `lat,lon` or a grid square, as for [weather](weather.md). With it the stations are ordered
nearest first and show the walking time (80 m a minute) and the distance in a straight line, rounded to 10 m. The
position itself is never shown, logged, published or sent. Note that somebody who sees those distances and knows where
the stations are can work out roughly where the screen is: leave the secret out if that matters.

The `headers` secret is lines of `Name: value`. It is sent only to the host of `feed`, and a redirect is not followed.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `feed` * | string (uri) |  | **Feed address.** The system's gbfs.json. The operator's own terms of use apply |
| `stations` | list of rows |  | **Stations.** To find a station id, fill 'Find a station' and press Test. With the location secret they are shown nearest first, else in this order |
| `search` | string |  | **Find a station.** A part of a name: Test lists the matching stations and their ids |
| `low` | integer | `0` | **Mark at or below.** Marks a station with this many bikes or docks or fewer. 0: only empty and full |
| `language` | string |  | **Language.** For names, when the feed has more than one |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `headers` | For the few feeds that need a key: lines of 'Name: value', sent only to the feed's own host | `headers_file: /path` or `headers_env: VARIABLE` |
| `location` | Where the screen is, as 'lat,lon' in decimal degrees, for walking distances (write-only; only rounded distances are shown) | `location_file: /path` or `location_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

Nothing by default. With "Warn when" on a station, `warn` while it has no bike (`empty`), no free dock (`full`) or
either (`both`). A closed station and one that has not reported for two hours give no problem.

The page and the widget mark "No bikes", "Full", "Closed", "No rentals", "No returns" and, with `low`, "Few bikes" and
"Few docks". "since 08:21" is said only when ttywall saw the station become empty or full.

A feed whose status is more than 15 minutes old is a failed source: its counts are not shown as current.

## Widgets

| Widget | Shows |
|---|---|
| `stations` | One row per station: name, bikes, e-bikes, free docks, a bar, what is wrong, walking time |

Renders from 40x8 (the narrow form drops the bar and the walking time). A count the feed does not give is `-`, never 0.

## The page

`graphics: {scene: bikeshare, source: <id>}` (options `title`, `tz`, `hour_format`, `alerts`), or "Bike share page"
under New page. The first station (the nearest, with `location`) is large; the others follow. Each has its docks as a
row of dots: e-bike (disc with a bolt), bike (disc), free dock (ring), out of order (ring with a cross). The feed does
not say which dock holds what, so the dots are ordered by kind; a very large station has two rows or one dot for
several docks. For the nearest station the page also says how many bikes more or fewer there are than at the last full
hour. Text displays show the `stations` widget.

## Facts

For value widgets: `bikes_<station>`, `ebikes_<station>` and `docks_<station>`, where `<station>` is the station's name
in small letters (`bikes_market_square`). Also `stations` (the rows), `updated`, `system`, `credit`, `licence` and
`licence_url`.
