# Sky forecast (`skycast`)

![Tonight page](../images/tonight.webp)

The sky an astronomer plans by, hour by hour for the coming nights: cloud in three layers, wind, humidity, the dew
margin (temperature minus dew point), the jet stream and aerosols, and, if you turn a provider on, seeing and
transparency. The general [`weather`](weather.md) source stays as it is; [`sky`](sky.md) says when it is dark and
what is up.

**It is a model forecast: a guide, not a promise.** A sky quality meter or an all-sky camera on site is better than
any model; those come in through `mqtt_topic`, `homeassistant`, `camera` or the Alpaca devices of
[`observatory`](observatory.md). Nothing here is a safety system for an observatory.

Read-only: `GET` requests only, to the hosts below and to no others.

## Providers, terms and credit

| Provider | When | Gives | Terms |
|---|---|---|---|
| [Open-Meteo](https://open-meteo.com/en/docs) forecast and [air quality](https://open-meteo.com/en/docs/air-quality-api) | always | cloud (total, low, middle, high), temperature, dew point, humidity, wind, gusts, jet stream (wind at 250 hPa), aerosol optical depth (from CAMS) | The free service is for **non-commercial use only**, under 10,000 calls a day, data CC BY 4.0: **show the credit** ([terms](https://open-meteo.com/en/terms)). For commercial use (a public venue, for example) take a plan and set the secret `api_key` |
| [7Timer!](https://www.7timer.info/doc.php?lang=en) ASTRO | `seeing: 7timer` | seeing and transparency, scales 1 (best) to 8, every 3 hours for 72 hours, worldwide | "Entirely free ... as long as you are not using them for commercial purpose". Its **developers ask program developers to tell them** when they use the data, so they can follow the server load: if you turn it on, telling them is a friendly thing to do. A one-person service: best effort |
| [GeoMet](https://eccc-msc.github.io/open-data/en/licence/) (Environment Canada) | `seeing: geomet` | seeing and sky transparency index, 0 to 5 (5 best; 0 = cloudy), from the 10 km regional model, **North America only** | Environment and Climate Change Canada Data Services End-use Licence: commercial use allowed, **"Data Source: Environment and Climate Change Canada"** must be acknowledged |

The widgets show a short credit on their last row; the full line is the fact `attribution`.

Seeing is off by default: Open-Meteo has no seeing value, and ttywall **does not make one up** from the jet stream or
anything else. With `seeing: off` there is no seeing and no transparency anywhere. An hour or a value a provider does
not give is shown as `unknown` (`?` in the columns).

7Timer's seeing index and what it stands for (shown as a range, never as one number):

| 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|
| under 0.5" | 0.5-0.75" | 0.75-1" | 1-1.25" | 1.25-1.5" | 1.5-2" | 2-2.5" | over 2.5" |

Its transparency index is 1 (best, under 0.3 magnitudes per air mass) to 8 (over 1).

## The account to create: none

Only the place, as the **secret** `location`: `lat,lon` in decimal degrees or a Maidenhead grid square such as
`JJ00aa`.

```yaml
sources:
  - id: skycast
    type: skycast
    name: Backyard
    timezone: Europe/Oslo
    location_env: TTYWALL_SKYCAST_LOCATION
    # seeing: 7timer        # or geomet; off unless you ask
    # dew_warn: 6           # a warning when dew is near within 6 hours
```

## Privacy: the location

The place is write-only. It is rounded to two decimals (about a kilometre) and sent only to the providers that are
turned on: Open-Meteo, and 7Timer or GeoMet. It is never put in facts, items, the saved forecast, logs, error texts,
exports or the screen. Your address is known to those services, as with any request.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `name` | string | `"Sky"` | **Site name.** Shown on the boxes; do not put the place's coordinates here |
| `timezone` | string |  | **Time zone of the site.** Times are shown in this zone; empty: the server's |
| `hour_format` | `24h` / `12h` | `"24h"` | **Hours.** |
| `units` | `metric` / `imperial` | `"metric"` | **Units.** metric: C, km/h. imperial: F, mph |
| `wind_unit` | `kmh` / `ms` / `mph` / `kn` |  | **Wind speed unit.** Empty: km/h (metric) or mph (imperial) |
| `nights` | integer | `3` | **Nights ahead.** |
| `seeing` | `off` / `7timer` / `geomet` | `"off"` | **Seeing and transparency.** off: none (Open-Meteo has none). 7timer: 7Timer!, worldwide, a one-person service, non-commercial use only. geomet: Environment Canada, North America |
| `max_cloud` | number | `30` | **Good hour: most cloud.** (%) |
| `max_wind` | number |  | **Good hour: most wind.** In the wind unit; empty: 20 km/h |
| `min_dew_margin` | number |  | **Good hour: least dew margin.** Temperature minus dew point, in degrees of the units; empty: 1.0 C |
| `max_seeing` | number |  | **Good hour: worst seeing.** Arc seconds; only with 7timer (the upper end of its range must be within) (arcsec) |
| `dew_warn` | integer |  | **Warn about dew, hours ahead.** A warning while the dew margin in the next hours is under the limit; empty: none (h) |
| `cloud_info` | integer |  | **Announce cloud, hours ahead.** An info item while more cloud than the limit comes in the next hours; empty: none (h) |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | The place as 'lat,lon' or a grid square (locator, such as JJ00aa) (required; write-only, rounded to two decimals and sent only to the providers turned on) | `location_file: /path` or `location_env: VARIABLE` |
| `api_key` | Open-Meteo customer API key, only for commercial use (optional; write-only) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## Good hours

An hour is **good** when the cloud is at most `max_cloud` (30 %), the wind at most `max_wind` (20 km/h), the dew
margin at least `min_dew_margin` (1.0 C) and, if you set `max_seeing` (7timer only), the upper end of the seeing
range is within it. An hour with a value missing is not counted as good. This source knows nothing of twilight:
combine the windows with darkness ([`sky`](sky.md)).

## What counts as a problem

Nothing flashes unless you ask.

| Item | When | Severity |
|---|---|---|
| `dew` | only with `dew_warn: N`: the dew margin within the next N hours is under `min_dew_margin` (ok otherwise) | warn |
| `cloud` | only with `cloud_info: N`: more cloud than `max_cloud` within the next N hours (ok otherwise) | info |
| `provider/7timer`, `provider/geomet` | a provider you turned on could not be read; cloud and dew are still shown. Its earlier values are kept for at most 12 hours | unknown |

If Open-Meteo cannot be read the source fails (the usual stale/failed problem). The last forecast stays on the screen
and is kept across a restart of ttywall (for at most 72 hours); after 12 hours it is marked `OLD`.

## Requests

One poll an hour by default (at least every 15 minutes is refused): one request to Open-Meteo forecast, one to its
air quality service and one to 7Timer. GeoMet answers one hour and one value per request, so it is asked only for
the hours from 15:00 to 09:00 (local solar time) of the `nights` to come, and only every 6 hours (its model runs
that often; in between only an hour that is new or failed): about 100 requests for three nights, one after the other.

## Widgets

All render as text from 40x8. On a graphics display `now`, `hours` and `outlook` are pictures (below); each takes
`hour_format` (`inherit`, `24h`, `12h`) and `pixels` (`auto`, `off`).

| Widget | Shows |
|---|---|
| `now` | the current hour: cloud (and its layers), seeing, transparency, wind, dew margin, jet stream, age of the forecast |
| `hours` | the next hours (up to 24) as columns: cloud, seeing, transparency, wind, dew margin; a shade block before each number (more = better), yellow past a limit. The dew margin is cut to whole degrees (`.8` under one degree) unless the box is very wide; in narrow columns 100 % cloud reads 99 |
| `outlook` | a line per night (18:00 to 06:00): "Wed night: clear until 03, then cloud; seeing 1.5-2.0"; dew after 03" |
| `problems` | the source's warnings |

### As pictures

`hours`: the running hour and the 23 after it as columns, with the cells of the Tonight page (brighter = better,
amber past your limit, `?` unknown):

![Hours box](../images/skycast-hours-box.webp)

A low box keeps fewer rows (cloud, wind, dew margin first; then seeing, transparency, jet stream) and a narrow one
fewer hours, instead of smaller text.

`outlook`: the coming nights side by side (as rows in a box high for its width), 18:00 to 06:00 with the good hours
in green and the start of the text version's line:

![Outlook box](../images/skycast-outlook-box.webp)

`now`: the running hour as tiles:

![Now box](../images/skycast-now-box.webp)

Every picture shows the credit and the age of the forecast; a forecast older than 12 hours, or of a source that is not
fresh, is marked `OLD`. A box smaller inside its border than 48x5 characters (`hours`), 52x5 (`outlook`) or 40x5
(`now`) keeps the text, as do text displays, the mirror and `/view`.

```yaml
pages:
  - id: sky
    widgets:
      - {widget: skycast.now, x: 0, y: 0, w: 80, h: 12}
      - {widget: skycast.hours, x: 80, y: 0, w: 160, h: 12}
      - {widget: skycast.outlook, x: 0, y: 12, w: 80, h: 12}
```

## Facts

For value widgets: `cloud`, `wind`, `temp`, `dew_margin`, `jet` (the current hour) with `temp_unit` and `wind_unit`.

`hourly` holds lists of equal length, one entry per hour, `t` in epoch seconds, from the noon before the running night
(96 hours): `cloud`, `cloud_low`, `cloud_mid`, `cloud_high` (%), `temp`, `dew`, `margin`, `rh`, `wind`, `gust`,
`jet`, `aod`, `ok` (good hour: true, false or unknown) and, with a seeing provider, `seeing_index`, `transparency`
(on the scale in `seeing_scale`) and, with 7timer, `seeing_arcsec` (`[low, high]`, an open end is null). Missing is
null. Also `good` (`[{start, end}]`), `now`, `limits`, `updated`, `seeing_from`, `seeing_updated`, `attribution`,
`credit`.
