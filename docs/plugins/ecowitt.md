# Weather station, Ecowitt local API (`ecowitt`)

![Weather page](../images/weather.webp)

An [Ecowitt](https://www.ecowitt.com/) gateway or console (GW1000, GW1100, GW2000, GW3000 and others with the local
web API), read on your own network: no cloud account. It fills the weather data contract
([weather-contract.md](../weather-contract.md)). Read-only: one `GET /get_livedata_info` per poll; the device's `set_*`
calls are never made. The fields follow Ecowitt's "HTTP API interface Protocol (Generic)" document. Not yet tried
against a real gateway.

## The account to create: none

The local API has no sign-in: give the device's address. Anyone on that network can reach the device's settings, so
keep it on a network you trust.

```yaml
sources:
  - id: roof
    type: ecowitt
    url: http://192.0.2.20
    timezone: Europe/Oslo
```

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Device address.** The device on your network, e.g. http://192.0.2.20 |
| `name` | string |  | **Station name.** Shown on the current widget. Empty: Weather |
| `units` | `metric` / `imperial` | `"metric"` | **Units.** metric: C, km/h, mm, hPa. imperial: F, mph, inch, inHg. Whatever unit the device reports in is converted |
| `wind_unit` | `kmh` / `ms` / `mph` / `kn` |  | **Wind speed unit.** Empty: km/h (metric) or mph (imperial) |
| `rain_gauge` | `auto` / `tipping` / `piezo` | `"auto"` | **Rain gauge.** auto: the tipping bucket gauge when there is one, else the piezoelectric one |
| `timezone` | string |  | **Gateway time zone.** IANA name such as Europe/Oslo, the zone the gateway's clock is set to. Needed for the last lightning strike; empty: no lightning fields |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

Nothing: the source publishes one `ok` item with the outdoor temperature. A device that cannot be read, or a failed or
stale source, becomes the usual `unknown` problem. A sensor that drops out leaves its fields blank (`---`).

## Facts and widgets

Contract fields filled: temperature, feels like, dew point, humidity, sea-level (the gateway's "relative") and station
("absolute") pressure, wind, gust and direction, rain rate and today's, month's and year's rain, UV index, solar
radiation or illuminance (whichever unit the gateway reports light in), and with `timezone` set the last lightning
strike's distance and time. Every value is converted from the gateway's own units; wind set to Beaufort is left out
(it cannot be converted). The indoor temperature and humidity are the facts `indoor_temperature` and
`indoor_humidity` (a `value` widget shows them). The extra channel sensors (more thermometers, soil, air quality, leak)
are not read. No forecast, pressure trend, history or daily high and low: name another source as the page's `forecast`
or `fallback` for those. Widgets: `current`, `problems` and the professional panels the fields can feed.
