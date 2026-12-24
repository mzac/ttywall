# Weather station, Davis WeatherLink Live local API (`weatherlink`)

![Weather page](../images/weather.webp)

A [Davis](https://www.davisinstruments.com/) station through a **WeatherLink Live**, read on your own network: no cloud
account. It fills the weather data contract ([weather-contract.md](../weather-contract.md)). Read-only: one
`GET /v1/current_conditions` per poll. The fields and units follow Davis'
[WeatherLink Live Local API](https://weatherlink.github.io/weatherlink-live-local-api/); Davis asks for no more than a
request every 10 seconds. The older WeatherLinkIP logger and the WeatherLink Console are not this API. Not yet tried
against a real device.

## The account to create: none

The local API has no sign-in: give the device's address.

```yaml
sources:
  - id: davis
    type: weatherlink
    url: http://192.0.2.21
```

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Device address.** The device on your network, e.g. http://192.0.2.21 |
| `name` | string |  | **Station name.** Shown on the current widget. Empty: Weather |
| `units` | `metric` / `imperial` | `"metric"` | **Units.** metric: C, km/h, mm, hPa. imperial: F, mph, inch, inHg. Whatever unit the device reports in is converted |
| `wind_unit` | `kmh` / `ms` / `mph` / `kn` |  | **Wind speed unit.** Empty: km/h (metric) or mph (imperial) |
| `txid` | integer |  | **Transmitter ID.** Only this transmitter's outdoor values. Empty: each value from the first transmitter that has it (a station with a separate anemometer transmitter works as is) |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

Nothing: the source publishes one `ok` item with the outdoor temperature. A device that cannot be read, or a failed or
stale source, becomes the usual `unknown` problem. A sensor that drops out leaves its fields blank (`---`).

## Facts and widgets

Contract fields filled: temperature, feels like (the THW index), dew point, humidity, sea-level and station pressure
with the 3 hour trend, wind (2 minute average, `wind_period` 120), gust (2 minute high) and direction, rain rate and
today's, month's and year's rain, UV index and solar radiation. The indoor temperature and humidity are the facts
`indoor_temperature` and `indoor_humidity`. Leaf and soil sensors are not read. No forecast, WMO tendency code,
lightning, history or daily high and low: name another source as the page's `forecast` or `fallback` for those.
Widgets: `current`, `problems` and the professional panels the fields can feed.
