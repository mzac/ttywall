# Marine plugin (`marine`)

Waves, swell and water temperature for one place, with optional US coastal alerts. For a surf shop, a sailing club or
a beach house. Wind is not part of it: use [`weather`](weather.md) or [`weatherflow`](weatherflow.md), and
[`tides`](tides.md) for the tide.

**Not for navigation or for any safety decision.** The forecast values come from a wave model **for open water**. The
model does not know the sandbar, the reef or the shore, so this is not a surf report and it does not say how big the
surf is at the beach.

Read-only: only `GET` requests to the paths listed below.

## The account to create

None for non-commercial use. A shop or other business needs an Open-Meteo customer key (see below). The ttywall host
must reach `marine-api.open-meteo.com` (`customer-marine-api.open-meteo.com` with a key) and, when used,
`www.ndbc.noaa.gov` and `api.weather.gov`. The paths used are `/v1/marine` (Open-Meteo),
`/data/realtime2/<buoy>.txt` and `.spec` (NDBC) and `/alerts/active?point=` (NWS).

## Data sources, terms and credit

| What | From | Terms |
|---|---|---|
| Forecast (always) | [Open-Meteo Marine](https://open-meteo.com/en/docs/marine-weather-api) | Data CC BY 4.0, credit required. The free service is for **non-commercial use only** ([terms](https://open-meteo.com/en/terms)); a shop needs a [paid plan](https://open-meteo.com/en/pricing) and its key in the secret `api_key` |
| Observation (option `buoy`) | [NOAA NDBC](https://www.ndbc.noaa.gov/faq/rt_data_access.shtml) buoys | US government data |
| Alerts (option `alerts: nws`) | [US National Weather Service](https://www.weather.gov/documentation/services-web-api) | Open data; United States only |

The wall shows the credit of the sources in use ("Open-Meteo.com (CC BY 4.0), NOAA NDBC, NWS").

## Location (secret)

`location` is `lat,lon` in decimal degrees or a Maidenhead grid square. It is required, sent only to Open-Meteo and,
with `alerts: nws`, to NWS, and is never published, logged, exported in clear or shown. For a beach, a point a little
offshore gives better model values. A place inland or outside the model's coverage shows "no marine data for this
place", not zeros.

NWS answers with the alerts of the zone that contains the point. A point on the water gets the marine zone's alerts
(small craft, gale); the beach alerts (high surf, rip current, beach hazards, coastal flood) are issued for zones on
land. If those matter most, choose a point on the shore.

## Buoy

Set `buoy` to the station id on [ndbc.noaa.gov](https://www.ndbc.noaa.gov/) (such as `46026`). A buoy is an
observation where the buoy is, often far offshore. Its values replace the model's "now" values while they are less
than 3 hours old, and are labelled "buoy"; the forecast columns stay the model's. Many buoys lack some sensors: what
is missing comes from the model. A buoy that cannot be read is an `unknown` item and the forecast still shows.

## Beach direction

`beach_facing` is the compass direction looking from the beach out to sea (0 north, 90 east). With it the wall says how
the swell comes in ("straight in", "from the left", "from the right", "from behind") and names the buoy's wind
`onshore`, `cross-onshore`, `cross-shore`, `cross-offshore` or `offshore` (offshore: blowing from the land, within 30
degrees; onshore: from the sea, within 30 degrees). Without it none of these words appear.

## Request rate

The forecast is fetched every 30 minutes at most (the models update a few times a day); the buoy and the alerts at
every poll (`interval`, default 15 minutes).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `name` | string |  | **Place name.** Empty: Marine (never the coordinates) |
| `units` | `metric` / `imperial` | `"metric"` | **Units.** metric: metres and C. imperial: feet and F |
| `height_unit` | `m` / `ft` |  | **Wave height unit.** Empty: m (metric) or ft (imperial) |
| `wind_unit` | `kn` / `kmh` / `mph` / `ms` | `"kn"` | **Wind speed unit.** For the buoy's wind |
| `beach_facing` | integer |  | **Beach looks out to.** Compass degrees looking from the beach out to sea (90: east). Empty: no onshore, offshore or left and right wording |
| `buoy` | string |  | **NDBC buoy.** Station id from ndbc.noaa.gov; its fresh values replace the model's |
| `alerts` | `none` / `nws` | `"none"` | **Coastal alerts.** nws: US National Weather Service coastal alerts for the place, each one an item |
| `alert_severity` | group |  | **Alert severity mapping.** What each NWS alert severity means here; ok hides that alert *Advanced.* |
| `alert_severity.extreme` | `ok` / `info` / `warn` / `crit` | `"crit"` | **extreme.** |
| `alert_severity.severe` | `ok` / `info` / `warn` / `crit` | `"warn"` | **severe.** |
| `alert_severity.moderate` | `ok` / `info` / `warn` / `crit` | `"info"` | **moderate.** |
| `alert_severity.minor` | `ok` / `info` / `warn` / `crit` | `"info"` | **minor.** |
| `wave_warn` | number |  | **Warn: wave height.** Problem for waves at or above this, in the wave height unit. Unset: off *Advanced.* |
| `wave_crit` | number |  | **Critical: wave height.** As above. Unset: off *Advanced.* |
| `timezone` | string | `"auto"` | **Time zone.** IANA name such as America/Halifax, or auto (the place's) |
| `hour_format` | `inherit` / `24h` / `12h` | `"inherit"` | **Hours.** inherit: 24h |
| `hours` | integer | `48` | **Forecast hours.** *Advanced.* |
| `days` | integer | `7` | **Forecast days.** *Advanced.* |
| `url` | string (uri) |  | **Open-Meteo URL.** Only for your own Open-Meteo server or a test server *Advanced.* |
| `buoy_url` | string (uri) | `"https://www.ndbc.noaa.gov"` | **NDBC URL.** *Advanced.* |
| `nws_url` | string (uri) | `"https://api.weather.gov"` | **NWS URL.** *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | The place as 'lat,lon' or a grid square (locator, such as JJ00aa); required. For a beach, a point a little offshore gives better model values. Write-only, sent only to Open-Meteo and, with alerts: nws, to NWS | `location_file: /path` or `location_env: VARIABLE` |
| `api_key` | An Open-Meteo customer API key (needed for commercial use) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

**Nothing by default.** Only with a threshold or alerts:

| Condition | Item | Severity |
|---|---|---|
| Wave height now at or above `wave_warn` / `wave_crit` (in the wave height unit) | `waves` | warn / crit |
| With `alerts: nws`: an active coastal alert | `alert/<id>` | by `alert_severity` (default: extreme crit, severe warn, moderate and minor info) |
| The buoy or the alerts cannot be read | `buoy`, `alerts` | unknown |

The coastal event types are High Surf Advisory and Warning, Rip Current Statement, Beach Hazards Statement, Coastal
Flood Advisory, Watch and Warning, Small Craft Advisory, Gale Watch and Warning, Storm Surge Watch and Warning, and
Tsunami Advisory, Watch and Warning. Other NWS alerts are ignored (the `weather` source shows them).

## Widgets

All render from 40x8.

| Widget | Shows |
|---|---|
| `now` | Wave height in big digits, period and direction; swell, water temperature, second swell, wind wave, the buoy's wind, the number of coastal alerts; "buoy 12m ago" or "model" |
| `swell` | The next 48 hours as columns (hour, swell height, period, direction with an arrow) and a sparkline of the height |
| `outlook` | Up to 7 days, one column a day: highest waves, longest period, main direction, mean water temperature |
| `problems` | The alerts and the items above |

`hour_format` (`inherit`, `24h`, `12h`) is an option of the source and of each widget.

## Facts

For value widgets and rules. **Numbers are in SI units** (m, s, m/s, C, degrees the direction comes from); the widgets
convert. `wave_height`, `wave_period`, `wave_peak_period`, `wave_direction`, `swell_height`, `swell_period`,
`swell_peak_period`, `swell_direction`, `swell2_height`, `swell2_period`, `swell2_direction`, `wind_wave_height`,
`wind_wave_period`, `wind_wave_direction`, `water_temp`, `water_temp_from` (`model` or `buoy`), `wave_from`,
`swell_from`, `wind_wave_from` (`buoy` when replaced), `beach_facing`, `hourly` (parallel lists for 48 hours: `time`,
`wave_height`, `wave_period`, `wave_direction`, `swell_height`, `swell_period`, `swell_direction`, `water_temp`),
`daily` (parallel lists for 7 days: `date`, `wave_height`, `direction`, `period`, `swell_height`,
`swell_direction`, `swell_period`, `water_temp`), `buoy_name`,
`buoy_time`, `buoy_obs_age`, `buoy_wind`, `buoy_wind_direction`, `buoy_wind_gust`, `updated`, `alerts`, `no_data`,
`attribution`, and the display settings `place`, `tz`, `hour_format`, `height_unit`, `temp_unit`, `wind_unit`. Times are
epoch seconds; `buoy_time` is that of the buoy's waves when it reports any. A buoy's `wave_period` is its dominant period, the model's is the mean period. No position is in any
fact.
