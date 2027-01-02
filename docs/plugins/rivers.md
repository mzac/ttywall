# Rivers plugin (`rivers`)

How high your river is, whether it is rising or falling, and how fast, from public gauges: for households by a river,
paddlers, anglers, rowing clubs, campsites and mills.

**It is information, not a flood warning.** Gauges report late, fail and send unchecked values, and official flood
warnings are not read or shown. Do not take safety decisions from the wall: use your flood warning service.

Read-only: only `GET` requests. Text widgets and the full-screen [River levels page](#river-levels-page).

![The River levels page, synthetic data](../images/rivers.webp)

## River levels page

For the hall, the clubhouse or the kitchen (`graphics: {scene: rivers}`; in the web interface **Pages > New page >
River levels page**):

- one gauge as a staff gauge with the water line, the level as the large number, rising or falling and by how much an
  hour, the typical range, the flow where the gauge has one and the lowest level of the week;
- the last days of that gauge as a curve, with the typical range as a band and marks as thin lines;
- the other gauges as small cards in the order of your list (three at most; the footer says how many are left out).

```yaml
pages:
  river:
    graphics: {scene: rivers, source: river}
displays:
  hall: {pages: [river], mode: graphics}
```

| Page option | Default | Description |
|---|---|---|
| `source` | | A `rivers` source |
| `title` | `River levels` | Heading, at most 40 characters |
| `gauge` | the first | Name or station of the gauge shown large |
| `days` | `5` | Days of the curve: `3`, `5` or `7` |
| `tz` | the source's, else the server's | Time zone of the clock and of the reading times |
| `hour_format` | `inherit` | `24h`, `12h` or the server's setting |
| `alerts` | `true` | The coloured border while there is a problem |

A reading older than its limit is drawn grey with its time ("as of 00:30, not the level now"), without a trend or a
flow; so is everything while the source is stale or failed. Text displays get the `levels` and `gauge` widgets instead.

## Providers

| `provider` | Where | Station | Data licence | Credit on the wall |
|---|---|---|---|---|
| `ea` (default) | England | station reference | [Open Government Licence v3](http://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/) | this uses Environment Agency flood and river level data from the real-time data API (Beta) |
| `pegelonline` | German federal waterways | station name or number | [DL-DE Zero 2.0](https://www.govdata.de/dl-de/zero-2-0) | PEGELONLINE, WSV |
| `wsc` | Canada | station number | [ECCC Data Services End-use Licence](https://eccc-msc.github.io/open-data/licence/readme_en/) | Data Source: Environment and Climate Change Canada |
| `usgs` | USA | monitoring location number (8 to 15 digits; `USGS-` in front is accepted) | [U.S. Government data, public domain](https://www.usgs.gov/information-policies-and-instructions/copyrights-and-credits) | U.S. Geological Survey (provisional data, subject to revision) |

No key and no account is needed (`usgs` takes an optional key, see below). The credit is printed on the page, on the
boxes where it is asked for (`ea`, `wsc`, `usgs`) and in the details view; no option hides it. Terms:
[Environment Agency flood-monitoring API](https://environment.data.gov.uk/flood-monitoring/doc/reference) ("should not
be relied upon for safety critical applications"), [PEGELONLINE](https://www.pegelonline.wsv.de/gast/nutzungsbedingungen)
(raw data, no warranty). The ttywall host must reach `environment.data.gov.uk`, `www.pegelonline.wsv.de`,
`api.weather.gc.ca` or `api.waterdata.usgs.gov`.

## The USA (`usgs`)

Read from the [USGS Water Data API](https://api.waterdata.usgs.gov/docs/ogcapi/) (collections `monitoring-locations`,
`latest-continuous` and `continuous`; the older `waterservices.usgs.gov` is not used): gage height (parameter `00065`,
feet) and, where the station has it, discharge (`00060`, cubic feet per second). The height is shown in your `unit`
(set `unit: ft` for feet); the flow is shown in m³/s like everywhere else. USGS marks recent readings as provisional:
they can be corrected later, and the credit says so. A station without a gage height cannot be used. A few
stations have two sensors for the height (above and below a weir, for example): ttywall always reads the same one of
them, and it cannot be chosen; compare the level with the station's page at USGS once.

```yaml
plugins:
  - id: river
    type: rivers
    provider: usgs
    unit: ft
    stations:
      - {id: "00000000", name: Below the weir}
```

Put the number in quotes: it starts with zeros.

## The account to create

None: all four services are open and read without a sign-in, and no permission is needed.

For `usgs` only, a key is **optional**: it raises the number of requests allowed in an hour, which helps when other
programs on your address use the same service. Get one at
[api.waterdata.usgs.gov/signup](https://api.waterdata.usgs.gov/signup/) (it comes by e-mail) and enter it as the
secret `api_key` (write-only in the web interface; `api_key_env` or `api_key_file` in the bootstrap file). It is sent
only in the `X-Api-Key` header. A key that the service refuses makes the source `auth_failed`.

## Finding your station

Fill **Find a station** (`search`) with a river or town name and press **Test**: it lists the matching stations with
the word to put in the `Station` column. With `usgs` the search covers USGS streams and lakes that gave a gage height
in the last 30 days, and a station number may be typed instead of a name. The providers' own sites have maps too.

## Configuration

```yaml
plugins:
  - id: river
    type: rivers
    provider: ea
    stations:
      - {id: 0000TH, name: Greyholm Bridge, mark: 1.6, mark_name: towpath wet, warn_above: 2.4}
      - {id: 0001TH, name: Upper Weir}
```

Every gauge can have, all optional and all in the source's `unit`:

| Key | |
|---|---|
| `name` | Your own name for the gauge |
| `typical_low`, `typical_high` | Your typical range (both or neither); it replaces the provider's |
| `mark`, `mark_name` | A level of your own, drawn as a thin line with its word |
| `warn_above`, `crit_above`, `warn_below` | A problem above or below this level, from your own knowledge |
| `stale_after` | Minutes: older readings are shown as old from here, and are a warning |

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `provider` | `ea` / `pegelonline` / `wsc` / `usgs` | `"ea"` | **Provider.** ea: Environment Agency (England). pegelonline: German federal waterways. wsc: Water Survey of Canada. usgs: U.S. Geological Survey (USA) |
| `stations` | list of rows |  | **Gauges.** One row each, in river order. Every column but the station is optional; levels are in the unit below. To find a station, fill 'Find a station' and press Test |
| `search` | string |  | **Find a station.** A river or town name (usgs: or a station number): Test lists the matching stations and their numbers |
| `unit` | `m` / `cm` / `ft` | `"m"` | **Level unit.** |
| `old_after` | integer | `180` | **Reading is old after.** An older reading is shown grey with its time, never as the level now (minutes) |
| `timezone` | string |  | **Time zone.** For the times shown. Empty: the server's |
| `url` | string (uri) |  | **Service URL.** Only for a mirror of your own or a test server *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Only for provider usgs, optional: an API key for a higher hourly limit (api.waterdata.usgs.gov/signup) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What the numbers mean

- **Level** is what the gauge reports, in `unit`. For `ea` and `pegelonline` it is normally the height above the
  gauge's own zero, not the depth of the river; for `wsc` (and a few stations of `ea` and `pegelonline`) it is above a
  survey datum, and the page says so.
- **Rising, falling, steady** compares the newest reading with the one about an hour before; less than 5 mm an hour is
  steady. No trend is shown when there is no reading to compare with, or when the reading is old.
- **Typical range** is the Environment Agency's own for the gauge, or yours. The other providers give none.
- **Provider marks** are shown with the provider's name: "WSV flood mark I" and "II" are the marks the German
  waterway administration publishes for a gauge. They are drawn as lines; they are not a warning of ttywall and make
  no problem.
- **Highest on record** is what the provider states (`ea`, `pegelonline`).
- **Flow** is shown where the gauge measures it, in m³/s.

## Age and request rate

Gauges read every 5 or 15 minutes, but some send their readings only once or twice a day. A reading older than
`old_after` (180 minutes; per gauge `stale_after`) is shown as old. Every `interval` (default 15 minutes) ttywall asks
for the new readings of each station (one request for level and one for flow; one for both from `wsc`), and once a day
for the station's description (`usgs`: one request for level and flow together, and two once a day). The first request
brings seven days of history. After 403, 429 or a server error ttywall waits (`Retry-After` is honoured), longer each
time, up to an hour.

## What counts as a problem

Nothing, unless you set a level: `warn_above`, `crit_above`, `warn_below` or `stale_after` of a gauge. The problem
says that your mark was passed, not that there is a flood. A source that cannot be read is the usual problem. Which
stations you chose is not put into metrics or logs.

## Widgets

All render from 40x8.

| Widget | Shows |
|---|---|
| `levels` | One row per gauge: name, level, arrow and change per hour, age of the reading, place in the typical range |
| `gauge` | One gauge large (option `gauge`: its name or station): level, trend, flow and the last three days |
| `problems` | The gauges past your levels |

## Facts

For value widgets and rules: `level_<gauge>`, `rate_<gauge>` (per hour), `flow_<gauge>` (the gauge's name in small
letters, `level_greyholm_bridge`; only while the reading is current), `count`, `provider`, `unit`, `gauges` (the rows
the widgets use), `credit`, `licence`, `credit_required`.

Series (for the graph widget): `level.<gauge>`, seven days.
