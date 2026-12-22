# Satellites plugin (`satellites`)

Satellites on the wall, computed from orbital element sets: when the ISS (or a weather, amateur-radio or any other
satellite) passes over you, a sky plot of what is above the horizon now, and where each one is. The element sets come
from [CelesTrak](https://celestrak.org/NORAD/elements/) GP data (no account) and/or a TLE list you paste; the
positions are computed in the ttywall process with SGP4 (the [`sgp4`](https://pypi.org/project/sgp4/) package, MIT
licence; extra `ttywall[satellites]`, already in the container image and the Home Assistant app). Between refreshes
nothing leaves your network.

Read-only: only `GET` requests to CelesTrak, and only rarely (see "Request rate").

## The account to create

None. The ttywall host must reach `https://celestrak.org` (or the mirror in `celestrak_url`) unless you only use the
pasted `tle` list.

## Your location (secret)

Passes need to know where you are. The write-only secret `location` holds your position as `lat,lon` or
`lat,lon,altitude_m` in decimal degrees and metres (for example `47.5,8.2,430`). It is used for the look angles only and
is **never published, logged, returned by the API, exported or shown**: facts, rows and widgets carry azimuth, elevation
and range of a satellite as seen from you, and the sub-satellite point (latitude/longitude of the satellite itself,
public information, rounded to 0.1 degree), nothing else. A malformed value makes the source fail with a message that
does not quote it. Without the secret there are no passes and no sky plot, only the positions (`tiles`).

Keep in mind what the look angles say: element sets are public, so anyone who can read this source's facts (every
signed-in user and API token with read scope) could work out roughly where you are from the azimuth, elevation, range
and pass times. The secret itself stays hidden; the area it is in does not. If that matters, give a position rounded to
a nearby town (a few kilometres change pass times by seconds).

## What is tracked

- `groups`: CelesTrak groups, for example `stations`, `visual` (the 100 brightest), `weather`, `noaa`, `amateur`,
  `cubesat`. The default is `stations` (the ISS, the Chinese space station, ...).
- `catnr`: single satellites by NORAD catalogue number (the ISS is `25544`), one request each.
- `track`: keep only satellites whose name contains one of these words (not case sensitive). Use it on big groups.
- `tle`: a pasted list of three-line element sets, added to the others, usable with no network at all.
- `max_objects` (default 100): a group with more satellites (after `track`) is **refused** with a message rather than
  silently cut. Starlink has thousands: use `track` to pick what you want.

Not built: a Space-Track.org account (objects that are not in a CelesTrak group: paste their TLE instead).

## How predictions work, and when they are stale

Element sets are fetched every `refresh_hours` (default 12, at least 2: CelesTrak asks clients not to download a group
more often than its data changes, about every 2 hours) and kept in the instance state, so a restart does not fetch
again. A failed refresh is retried after an hour (after 10 minutes while nothing is on hand). While element sets are on hand a failing refresh does **not** fail the
source (SGP4 stays good for days): the facts carry `refresh_error`, and once the newest element set is older than
`stale_days` (default 7) the row `elements/stale` turns **warn**, because the predictions drift. When nothing is on hand
a failed fetch fails the source in the usual way (grey `unknown`, back-off). Passes are computed over `hours` (default
24) ahead for every satellite with a peak of at least `min_elevation` (default 10 degrees) and refreshed every 15
minutes (off the event loop); positions every poll (10 s). A pass in progress is listed from its real rise, also a
long one of a satellite in a higher orbit; a satellite that stays above the horizon (geostationary) has no passes.

A pass is **visible** when the Sun is more than 6 degrees below your horizon and the satellite is in sunlight at its
peak (cylindrical Earth shadow). Brightness (magnitude) is not computed.

Accuracy: SGP4 with the Sun and sidereal time from low-precision formulas, polar motion and UT1-UTC ignored: rise and
set times are good to a few seconds with fresh elements, more as they age.

## Request rate

One request per group and per `catnr` every `refresh_hours` (default two a day for the default group), nothing in
between. The poll interval (default 10 s) only recomputes positions locally.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `groups` | list of text | `["stations"]` | **CelesTrak groups.** For example stations, visual, weather, amateur, noaa, cubesat. Big groups (starlink) need 'track' |
| `catnr` | list of text |  | **NORAD catalogue numbers.** Single satellites, one request each (the ISS is 25544) |
| `track` | list of text |  | **Only these names.** Keep only satellites whose name contains one of these (not case sensitive); empty keeps all |
| `tle` | list of text |  | **Pasted TLE list.** Three-line element sets (name, line 1, line 2), one line per entry, added to the groups; works without network |
| `min_elevation` | number | `10` | **Smallest peak elevation.** Passes that stay lower are not listed (deg) |
| `hours` | integer | `24` | **Look ahead.** (hours) |
| `max_passes` | integer | `12` | **Most passes listed.** |
| `per_satellite` | integer | `3` | **Passes per satellite.** |
| `alert_minutes` | integer |  | **Announce a pass this many minutes ahead.** Unset: passes are facts only and never an item with a severity (min) |
| `alert_visible_only` | boolean | `true` | **Only visible passes.** Dark sky and a sunlit satellite |
| `alert_severity` | `info` / `warn` | `"info"` | **Severity of an announced pass.** |
| `refresh_hours` | number | `12` | **Fetch element sets every.** (hours) *Advanced.* |
| `stale_days` | number | `7` | **Element sets are stale after.** Older sets give a warning (the predictions drift) (days) *Advanced.* |
| `max_objects` | integer | `100` | **Most satellites tracked.** A group with more (after 'track') is refused rather than cut *Advanced.* |
| `celestrak_url` | string (uri) | `"https://celestrak.org"` | **CelesTrak URL.** Change only for a mirror or a test server *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | Your position as 'lat,lon' or 'lat,lon,altitude_m', used only to compute passes and look angles (never published, logged or shown). Without it there are no passes, only positions | `location_file: /path` or `location_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| Nothing, by default: passes and positions are facts, satellites are `ok` rows | `ok` |
| The newest element set is older than `stale_days` | warn |
| A satellite's element set no longer propagates (decayed) | warn |
| `alert_minutes` set: a pass starts within that many minutes (only visible ones unless `alert_visible_only` is off) | `alert_severity` (`info` default, or `warn`) |
| The element sets cannot be fetched and none are on hand | source `failed` |

## Widgets

| Widget | Shows |
|---|---|
| `passes` | Table of the next passes, soonest first: satellite, rise time (local), countdown, peak elevation (degrees), duration, where it rises (compass) and `vis` for a visible pass; a pass in progress is highlighted and says `NOW`. Options `max` (rows), `visible_only`. Renders from 32x4 |
| `tiles` | One tile per satellite: position now (latitude, longitude rounded to a degree) and a note: overhead with its elevation, else the countdown to the next pass, else altitude and speed. Options `max`, `name` (one satellite). Renders from 24x4 |
| `sky` | Polar sky plot, north up: horizon, rings at 30 and 60 degrees, N/E/S/W, the satellites above the horizon with their names (a grey mark: in Earth's shadow), and the path of the pass in progress or of the next one. Drawn with half blocks where the font has them, dotted on the stock console font; below 24x11 it lists the satellites above the horizon instead. Option `labels` |
| `problems` | The warn/crit rows only, worst first |

Facts (for value widgets and rules): `tracked`, `above` (satellites above your horizon), `sats` (per satellite: `name`,
`lat`, `lon`, `alt`, `speed`, `sunlit`, and with a location `az`, `el`, `range`, `above`), `passes` (per pass: `name`,
`rise`, `peak`, `set` as epoch seconds, `max_el`, `rise_az`, `peak_az`, `set_az`, `visible`, `arc`),
`elements_age_days`, `elements_fetched`, `no_location`.

Not built yet: the world ground-track map (needs a bundled low-resolution coastline and a map helper), magnitudes and
Space-Track.
