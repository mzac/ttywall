# Weather plugin, US National Weather Service (`nws`)

![Weather page](../images/weather.webp)

The hourly and daily forecast of the US [National Weather Service](https://www.weather.gov/documentation/services-web-api)
(`api.weather.gov`): **United States and its territories only**, no account and no key. It fills the weather data
contract ([weather-contract.md](../weather-contract.md)), so the weather widgets and the weather scene take it like any
other weather source, as the `source`, the `forecast` source or a `fallback`. Read-only: `GET` only.

The "current" values are the **forecast for the present hour**, not an observation: for measured values use a station
as the page's source and this one as its `forecast` source. Official NWS warnings are a different thing: they are the
`alerts: nws` option of the [`weather`](weather.md) source.

NWS asks every client for an identifying User-Agent (ttywall sends its name and project address, nothing about you).
Its API terms: open data, free for any purpose, with a rate limit that is not published. The default poll is every 30
minutes (two forecast requests, and one to find the forecast grid every 6 hours); an `interval` under 5 minutes is
refused.

## The account to create: none

Only the place, as the **secret** `location` (`lat,lon` in decimal degrees, e.g. `38.8894,-77.0352`, or a Maidenhead
grid square). It is write-only, sent only to NWS (rounded to four decimals), and neither it nor the forecast grid it
falls in is put in facts, items, logs, error texts or the screen.

```yaml
sources:
  - id: nws
    type: nws
    name: Home
    location_env: TTYWALL_NWS_LOCATION
```

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `name` | string |  | **Place name.** Shown on the current widget. Empty: Weather (never the coordinates) |
| `units` | `metric` / `imperial` | `"imperial"` | **Units.** metric: C, km/h. imperial: F, mph |
| `wind_unit` | `kmh` / `ms` / `mph` / `kn` |  | **Wind speed unit.** Empty: km/h (metric) or mph (imperial) |
| `days` | integer | `7` | **Forecast days.** |
| `hours` | integer | `24` | **Forecast hours.** |
| `url` | string (uri) | `"https://api.weather.gov"` | **NWS URL.** Only for a proxy or mirror *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | The place as 'lat,lon' in decimal degrees, e.g. 38.8894,-77.0352, or a grid square (locator, 6 or more characters are better for local weather) (required; write-only, sent only to the US National Weather Service, rounded to four decimals) | `location_file: /path` or `location_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

Nothing: the source publishes one `ok` item with the temperature and condition. A failed or stale source becomes the
usual `unknown` problem; a place outside NWS coverage fails with that reason.

## Facts and widgets

Contract fields filled: temperature, dew point, humidity, wind and direction, condition and condition code (read from
NWS's forecast text), observation time (the hour forecast), today's high and low, `hourly` and `daily`. A wind range
such as "5 to 10 mph" is shown as its middle. There is no pressure, rain amount, UV or sunrise: those stay blank
(`---`); the chance of rain is filled. Days and hours are in the place's own time. In the evening, when NWS has only
"Tonight" left for today, today's high is blank. Widgets: `current`, `hourly`, `daily`, `problems` and the
professional panels the fields can feed.
