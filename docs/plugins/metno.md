# Weather plugin, MET Norway (`metno`)

![Weather page](../images/weather.webp)

Current conditions, the next hours and the next days from the [MET Norway](https://api.met.no/) Locationforecast 2.0
(public, **no account and no key**). It fills the weather data contract ([weather-contract.md](../weather-contract.md)),
so the weather widgets and the weather scene take it like any other weather source, and it can be a `fallback` for
fields another source lacks. Read-only: one `GET` per poll, nothing else.

MET Norway's terms ask for an identifying User-Agent (ttywall sends one without personal data), at most four decimals
in the coordinates and not more than a few requests per hour: the default poll is every 30 minutes, and the data
changes hourly anyway; an `interval` under 5 minutes is refused. Data is licensed CC BY 4.0 and NLOD: credit "MET Norway" when you show it publicly. ttywall prints this credit on the bottom line of the boxes when it fits, and in the details view (`i`).

## The account to create: none

Only the place, as the **secret** `location` (`lat,lon` in decimal degrees, e.g. `59.9139,10.7522`, or a Maidenhead grid square
(locator) of 4, 6 or 8 characters such as `JJ00aa`, which means its centre). It is required. 4 characters cover about
2 by 1 degrees: accepted, but 6 or more are better for local weather.

```yaml
sources:
  - id: metno
    type: metno
    name: Home
    timezone: Europe/Oslo
    location_env: TTYWALL_METNO_LOCATION
```

## Privacy: the location

As for the `weather` plugin: the place is write-only, sent only to MET Norway (rounded to four decimals) and never put
in facts, items, logs, error texts or the screen. Without `name` the place shows as "Weather".

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `name` | string |  | **Place name.** Shown on the current widget. Empty: Weather (never the coordinates) |
| `units` | `metric` / `imperial` | `"metric"` | **Units.** metric: C, km/h, mm. imperial: F, mph, inch |
| `wind_unit` | `kmh` / `ms` / `mph` / `kn` |  | **Wind speed unit.** Empty: km/h (metric) or mph (imperial) |
| `timezone` | string | `"UTC"` | **Time zone.** IANA name such as Europe/Oslo; forecast hours and days are cut in it |
| `days` | integer | `7` | **Forecast days.** |
| `hours` | integer | `24` | **Forecast hours.** |
| `url` | string (uri) | `"https://api.met.no"` | **MET Norway URL.** Only for a proxy or mirror *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | The place as 'lat,lon' in decimal degrees, e.g. 59.9139,10.7522, or a grid square (locator, such as JJ00aa; 6 or more characters are better for local weather) (required; write-only, sent only to MET Norway, rounded to four decimals) | `location_file: /path` or `location_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

Nothing: the source publishes one `ok` item with the temperature and condition. A failed or stale source becomes the
usual `unknown` problem.

## Facts and widgets

Contract fields filled: temperature, dew point, humidity, sea-level pressure, wind and direction (the compact feed has
no gust), cloud cover, condition and condition code (from MET Norway's symbol code), observation time, today's high,
low and rain, `hourly` and `daily`. Feels like, pressure trend and tendency, UV and the rest stay blank (`---`).
Widgets: `current`, `hourly`, `daily`, `problems` and the professional panels the fields can feed.

The days are cut in `timezone`. Today's high, low and rain count from the current hour on (a forecast, not what has
already fallen). Past about 60 hours the feed is 6-hourly: a day's high and low then include each period's forecast
maximum and minimum. The feed's last day, when it ends before the evening, is left out rather than shown with a
partial high and low. The compact feed has no precipitation probability, so the chance-of-rain row stays `-`.
