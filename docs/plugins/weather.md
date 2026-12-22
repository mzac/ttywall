# Weather plugin (`weather`)

Shows the weather at one place: current conditions, the next hours and the next days, from
[Open-Meteo](https://open-meteo.com/) (public, **no account and no key**). With `alerts: nws` it also shows the
active weather alerts of the US National Weather Service (United States only). Read-only: it only issues `GET` requests.

Open-Meteo's free service is for non-commercial use with fair-use limits; one poll every 15 minutes (the default)
is far below them, and its "current" values update at that rate anyway. Use `url` for your own Open-Meteo server.

## The account to create: none

Only the place, as the **secret** `location` (`lat,lon` in decimal degrees, e.g. `48.8584,2.2945`, or a Maidenhead grid square
(locator) of 4, 6 or 8 characters such as `JJ00aa`, which means its centre). It is required. 4 characters cover about
2 by 1 degrees: accepted, but 6 or more are better for local weather.

```yaml
sources:
  - id: weather
    type: weather
    name: Home
    location_env: TTYWALL_WEATHER_LOCATION   # or location_file: /run/secrets/weather-location
```

## Privacy: the location

Where you live is private, so the place is a write-only secret like a password: encrypted in the settings store,
never shown back in the web interface, and not in exports or unencrypted backups. ttywall sends it, rounded to four
decimals, only to Open-Meteo (the forecast and, with `air_quality: true`, the air quality service) and (with `alerts: nws`) to NWS, which need it to answer. It is not put in facts, items,
the screen, logs or error texts: without `name` the place shows as "Weather", never as coordinates. An invalid value
fails the source with a message that does not quote it. Nothing else is sent but the units, the time zone and the
number of hours and days.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `name` | string |  | **Place name.** Shown on the current widget. Empty: Weather (never the coordinates) |
| `units` | `metric` / `imperial` | `"metric"` | **Units.** metric: C, km/h, mm. imperial: F, mph, inch |
| `wind_unit` | `kmh` / `ms` / `mph` / `kn` |  | **Wind speed unit.** Empty: km/h (metric) or mph (imperial) |
| `timezone` | string | `"auto"` | **Time zone.** IANA name such as Europe/Paris, or auto (the place's own zone) |
| `days` | integer | `7` | **Forecast days.** |
| `hours` | integer | `24` | **Forecast hours.** |
| `air_quality` | boolean | `false` | **Air quality and pollen.** Also ask the Open-Meteo air quality service (one more request per poll, the same place) for the air quality index, particles and gases and, in Europe, pollen |
| `alerts` | `none` / `nws` | `"none"` | **Weather alerts.** nws: active alerts of the US National Weather Service for the place (United States only). Each becomes an item (a problem from warn up) |
| `aqi_scale` | `eu` / `us` | `"eu"` | **Air quality index.** eu: the European index (0-100 and above). us: the US AQI (0-500) |
| `alert_severity` | group |  | **NWS severity mapping.** What each NWS severity means here; ok hides that alert *Advanced.* |
| `alert_severity.extreme` | `ok` / `info` / `warn` / `crit` | `"crit"` | **extreme.** |
| `alert_severity.severe` | `ok` / `info` / `warn` / `crit` | `"warn"` | **severe.** |
| `alert_severity.moderate` | `ok` / `info` / `warn` / `crit` | `"info"` | **moderate.** |
| `alert_severity.minor` | `ok` / `info` / `warn` / `crit` | `"info"` | **minor.** |
| `url` | string (uri) | `"https://api.open-meteo.com"` | **Open-Meteo URL.** Only for your own Open-Meteo server *Advanced.* |
| `nws_url` | string (uri) | `"https://api.weather.gov"` | **NWS URL.** *Advanced.* |
| `air_url` | string (uri) | `"https://air-quality-api.open-meteo.com"` | **Air quality URL.** Only for your own Open-Meteo server *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | The place as 'lat,lon' in decimal degrees, e.g. 48.8584,2.2945, or a grid square (locator, such as JJ00aa; 6 or more characters are better for local weather) (required; write-only, sent only to Open-Meteo and, with alerts: nws, to NWS) | `location_file: /path` or `location_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| The weather itself | never a problem: item `current` is always `ok` (it carries the text) |
| An NWS alert (`alerts: nws`) | by the alert's severity, mapped by `alert_severity`: Extreme crit, Severe warn, Moderate info, Minor info by default; `ok` hides that severity. Only actual alerts (not tests/exercises), at most 20; an item per alert, key `alert/<hash>`, cleared when NWS stops listing it |
| NWS unreachable or unreadable | item `alerts` is `unknown` ("NWS answered HTTP 503"); the weather stays fresh |
| Open-Meteo unreachable, HTTP error, malformed answer | the source is `failed`: the last data stays on screen with its age, nothing is invented |

For a weather threshold (frost, heat, wind) use a `rules:` entry or a `value` widget with thresholds on the facts below.

## Facts (for the `value` widget and rules)

`temperature`, `apparent`, `humidity` (%), `wind`, `wind_gust`, `wind_dir` (degrees), `precipitation`, `pressure`
(hPa), `condition` (text), `weather_code` (WMO), `is_day`, `high`, `low`, `rain_chance` (today, %), `temp_unit`,
`wind_unit`, `rain_unit`, `place`, `observed` (local time of the reading), `alerts` (count, with `alerts: nws`),
and `hourly` / `daily` (lists for the widgets). The `strip` text is such as `21C Partly cloudy`.
There are no `latitude`/`longitude` facts: the place stays private.

With `air_quality: true` one more request per poll asks `air-quality-api.open-meteo.com` for the same place and adds
`aqi` and `aqi_scale` (`eu`, the default, or `us`, option `aqi_scale`), `pm2_5`, `pm10`, `ozone`, `no2`, `so2` (ug/m3) and the
pollen sums `pollen_tree` (alder, birch, olive), `pollen_grass`, `pollen_weed` (mugwort, ragweed) in grains/m3. Pollen is
only modelled for Europe; elsewhere those facts are left out. If the air quality service fails the weather stays fresh and
the fact `air_error` says why. The `air_quality` widget shows them.

## Widgets

| Widget | Shows |
|---|---|
| `current` | Place, temperature (in big digits when the box is at least 10 rows high) and condition, feels-like, humidity, wind with compass direction and gust, rain now, today's amount and chance, today's high/low, the number of alerts. From 30x6 |
| `hourly` | The next hours as columns: hour, temperature, condition tag, rain chance and a temperature sparkline. Option `step` (hours per column, default 3) |
| `daily` | The next days as columns: weekday and date, high, low, condition tag, rain chance and amount, and high/low bars on one shared scale ([temperature colours](../weather-widgets.md#temperature-colours-and-bars)) |
| `problems` | The alerts (and a failed alert check) of this source |
| `station_plot`, `metar_line`, `wind_components` | the professional panels of the weather data contract (pixel boxes on graphics displays, text elsewhere): [docs/weather-pro.md](../weather-pro.md). Without a history or a wind limit here, the meteogram, observation table and wind limit panels are not offered; Open-Meteo values are model values, not an observation |

Conditions are drawn as plain ASCII tags (`CLR`, `PCLD`, `CLD`, `FOG`, `DRZL`, `RAIN`, `SHWR`, `SNOW`, `ICE`, `TSTM`),
so every glyph profile shows them; only the sparklines use the profile's glyphs. The number of columns follows the
width of the box.

## Request rate

One `GET /v1/forecast` per poll (default every 15 minutes), plus one `GET /alerts/active?point=...` with
`alerts: nws`. The NWS requests carry the User-Agent `ttywall (+https://github.com/mzac/ttywall)`, which NWS asks
for; no personal data is sent. MeteoAlarm (Europe) alerts are not built.

## Weather data contract

This source fills the shared weather facts described in [weather-contract.md](../weather-contract.md) (the fields it fills are its `weather_fields`), so the core `wind`, `trend` and `forecast` widgets and the weather pages work with it.
