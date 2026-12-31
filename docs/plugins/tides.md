# Tides plugin (`tides`)

Predicted high and low water and the tide curve for one place, with the sun and the moon. For a surf shop, a marina
office or a kitchen near the sea. The predictions are fetched once a day and kept, so the wall keeps showing the right
tides while the network is down.

**Not for navigation or for any safety decision.** This is a wall display, not a tide table you may rely on.

Read-only: only `GET` requests to the paths listed below. No account needed.

## The account to create

None: no account and no permission at any service (a commercial customer key for `model` is the one exception, see
below). The ttywall host must reach the service of its provider: `api.tidesandcurrents.noaa.gov`,
`api-iwls.dfo-mpo.gc.ca`, or `marine-api.open-meteo.com` / `customer-marine-api.open-meteo.com`. The paths used are
`/api/prod/datagetter` and `/mdapi/prod/webapi/stations/<id>.json` (NOAA), `/api/v1/stations` and
`/api/v1/stations/<id>/data` (CHS) and `/v1/marine` (Open-Meteo).

## Providers

| `provider` | Coverage | Key | What you get |
|---|---|---|---|
| `noaa` (default) | US coasts, territories, Great Lakes where predictions exist | none | The official predictions of [NOAA CO-OPS](https://api.tidesandcurrents.noaa.gov/api/prod/) |
| `chs` | Canada | none | The official predictions of the [Canadian Hydrographic Service](https://api-iwls.dfo-mpo.gc.ca/swagger-ui/index.html) |
| `model` | Worldwide | none (free), or a customer key | A **model estimate** from [Open-Meteo Marine](https://open-meteo.com/en/docs/marine-weather-api). Not a tide table |

Set `station` for `noaa` (the 7 digit station id from [tidesandcurrents.noaa.gov](https://tidesandcurrents.noaa.gov/))
and for `chs` (the 5 digit station code from [tides.gc.ca](https://www.tides.gc.ca/)). For `model` set the secret
`location` instead.

### Terms and credit

* **NOAA**: the data is in the public domain; NOAA asks to be credited
  ([disclaimers](https://tidesandcurrents.noaa.gov/disclaimers.html)). The wall names NOAA CO-OPS in the details view.
* **CHS**: the [licence agreement](https://www.tides.gc.ca/en/licence-agreement) **does not allow derivative products
  for commercial purposes** and does not allow use for navigation. Whether a screen in your shop is such a product is
  yours to judge; if in doubt, do not use `chs` there. The wall prints "Canadian Hydrographic Service. Not to be used
  for navigation." under its boxes, and the `table` widget shows the full licence notice when it has the rows for it
  (put your name or organisation in `licensee`).
* **Model**: Open-Meteo's free service is for **non-commercial use only**
  ([terms](https://open-meteo.com/en/terms)); a shop or other business needs a
  [paid plan](https://open-meteo.com/en/pricing) and its key in the secret `api_key` (requests then go to
  `customer-marine-api.open-meteo.com`). The data is CC BY 4.0 and the wall credits "Open-Meteo.com".

### What the model estimate is not

Open-Meteo's sea level comes from a model with cells of about 8 km. Its own documentation says accuracy at the coast
is limited and that it does not replace a nautical almanac. Heights are relative to **mean sea level**, not to chart
datum, so they do not match a printed tide table (low water is usually negative). The plugin finds highs and lows on
the hourly curve. Every widget of such a source says "model estimate".

## Your location (secret, `model` only)

`location` is `lat,lon` in decimal degrees or a Maidenhead grid square (such as `JJ00aa`). It is sent only to
Open-Meteo and is never published, logged, saved with the predictions, exported in clear or shown. Sun and moon
times are computed from the position rounded to a tenth of a degree and published to the minute; somebody who reads
them can tell roughly where you are, to some tens of kilometres. `noaa` and `chs` use the station's public position
and ignore the secret.

## Time zone

`timezone: auto` is the station's. NOAA gives the hours from UTC and, for its main stations only, whether summer
time is kept; for the others that is chosen from the state and position. The CHS gives no zone at all, so it is chosen
from the province and position. Set `timezone` (such as `America/Halifax`) when the
guess is wrong. For `model`, `auto` is the zone Open-Meteo names for the place.

## Request rate and offline use

One fetch a day (from yesterday to about 9 days ahead; the model reaches 7) and one when ttywall starts: NOAA 3
requests, CHS 4, model 1. With `observations: true` another one or two requests every 10 minutes (`noaa`, `chs`).
The table is kept in the database. While it reaches 24 hours ahead the source stays fresh even if the service cannot
be reached, and the widgets say "predictions fetched 3d ago" once it is more than 36 hours old. When it runs shorter
and the fetch fails, the source reports the problem like any other.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `provider` | `noaa` / `chs` / `model` | `"noaa"` | **Provider.** noaa: US tide stations. chs: Canada (the licence forbids commercial derivative products). model: Open-Meteo estimate anywhere, not a tide table |
| `station` | string |  | **Station.** noaa: the station id (7 digits, from tidesandcurrents.noaa.gov). chs: the 5 digit station code (from tides.gc.ca) |
| `name` | string |  | **Place name.** Empty: the station's name, or Tides for a model (never the coordinates) |
| `datum` | `MLLW` / `MLW` / `MSL` / `MTL` / `MHW` / `MHHW` / `NAVD` / `STND` / `IGLD` / `LWD` / `CRD` | `"MLLW"` | **Datum (NOAA).** What heights are measured from. CHS uses chart datum, the model mean sea level |
| `units` | `metric` / `imperial` | `"metric"` | **Units.** metric: metres and C. imperial: feet and F |
| `timezone` | string | `"auto"` | **Time zone.** IANA name such as America/Halifax, or auto (the station's) |
| `hour_format` | `inherit` / `24h` / `12h` | `"inherit"` | **Hours.** inherit: 24h |
| `days` | integer | `7` | **Days listed.** Days the table widget lists |
| `observations` | boolean | `false` | **Observed water level.** noaa and chs: also the measured level (noaa: and water temperature); preliminary data |
| `high_above` | number |  | **Flag a high above.** In the source's unit. Unset: no high is ever a problem *Advanced.* |
| `low_below` | number |  | **Flag a low below.** In the source's unit. Unset: no low is ever a problem *Advanced.* |
| `alert_hours` | integer | `12` | **Flag ahead.** Highs and lows this far ahead are judged (hours) *Advanced.* |
| `alert_severity` | `info` / `warn` | `"info"` | **Severity of a flag.** *Advanced.* |
| `licensee` | string |  | **Name in the CHS notice.** chs: your name or organisation, as the licence notice asks *Advanced.* |
| `url` | string (uri) |  | **Service URL.** Only for a mirror or a test server *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | Only for provider model: the place as 'lat,lon' or a grid square (locator, such as JJ00aa); write-only, sent only to Open-Meteo | `location_file: /path` or `location_env: VARIABLE` |
| `api_key` | Only for provider model: an Open-Meteo customer API key (needed for commercial use) | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

**Nothing by default.** Only with a threshold:

| Condition | Item | Severity |
|---|---|---|
| A high within `alert_hours` above `high_above` | `high_water` | `alert_severity` (`info` or `warn`) |
| A low within `alert_hours` below `low_below` | `low_water` | `alert_severity` |

Thresholds are in the source's unit (m or ft). Plus the usual problem of a source that cannot be read.

## Widgets

All render from 40x8.

| Widget | Shows |
|---|---|
| `next` | Rising, falling or slack; the next high or low in big digits with its time and countdown; the one after; with room the datum and, with `observations`, the measured level (preliminary) and water temperature |
| `curve` | The curve of the next 24 or 48 hours (`hours`) with a "now" column, highs and lows labelled, night dim |
| `table` | Highs and lows per day, today marked, springs or neaps; `days` (1-8) |
| `sun_moon` | First light, sunrise, sunset, last light; moon phase, how much is lit, moonrise and moonset |
| `problems` | The flags above |
| `board` | `next` as text; on graphics displays a picture: tide now and next, the moon and 27 hours of the curve (options `units`, `pixels`) |

![Tide box](../images/tides-box.webp)

`hour_format` (`inherit`, `24h`, `12h`) is an option of the source and of each widget. `next` and `table` end with
"Not for navigation" when a row is free.

Springs and neaps come from the table's daily ranges over the coming week, and from the moon's phase when the ranges
hardly differ or the table is short.

## Full-screen page

![Tide and surf page](../images/tides.webp)

A page for a shop, club or harbour window, readable across the room: the tide now and next with a countdown, the
tide as a seascape under the day's sky, swell and wind against the beach, water temperature, daylight, the moon and
the week. Add it with **Pages > New page > Tide and surf page**, or:

```yaml
pages:
  surf:
    graphics:
      scene: tides
      source: tides-main        # a tides source (required)
      marine: surf-main         # optional: swell, water temperature, coastal alerts
      weather: wx-main          # optional: wind and air temperature (weather or weatherflow)
      title: Example Surf Shop
      subtitle: Open 9 to 6
      hours: 48                 # tide curve: 24, 36 or 48 hours
      hour_format: inherit      # 24h, 12h (AM/PM)
      units: inherit            # as the tide source, metric or imperial
      wind_unit: kn             # kn, kmh, mph, ms
      beach_facing: 270         # optional; overrides the marine source's
```

* The times are the station's (`tz` sets another zone).
* OFFSHORE, ONSHORE and CROSS-SHORE are said only when the beach's direction is known, here or from the marine source.
* Without `marine` and `weather` the daylight and moon cards are wide and the week strip shows each day's highest water.
* A card of a source that is not fresh is greyed with "as of"; after 6 hours its values are removed and the reason shown.
* Amber and red appear only with an item: a coastal alert or wave limit of `marine`, or a high or low water flag.
* A model source says "model estimate". The credits of the sources in use and "Predictions only. Not for navigation or
  safety decisions." are always shown; with `chs` the licence notice is printed in full.
* No position is shown or read by the page.

Displays without graphics show the text version: `next`, `curve`, `table`, `sun_moon` and, with `marine`,
`marine.now`. Not yet run on real hardware.

## Facts

For value widgets and rules: `station_name`, `provider`, `datum`, `unit`, `estimate` (true for `model`), `events`
(`t`, `type` H or L, `height`), `curve` (`t0`, `step`, `heights`), `now_height`, `state` (`rising`, `falling`,
`slack`), `next_high`, `next_low`, `range_today`, `springs_neaps`, `fetched`, `covers_until`, `sun` (per day, to 8 days ahead), `sunrise`,
`sunset`, `first_light`, `last_light`, `moonrise`, `moonset`, `moon_phase`, `moon_lit`, and with observations
`observed_height`, `water_temp`. Times are epoch seconds. No position is in any fact.
