# Field and garden plugin (`garden`)

The weather as a grower reads it, for gardeners, allotment clubs, small farms, vineyards and garden centres: frost
tonight, how warm and wet the soil is, how much rain stands against what evaporated, the dry and calm hours and how
far the season has come.

**These are model values for a grid cell of about 11 km, not for your bed.** A soil probe of your own can replace
them per layer. The page states numbers; it does not tell anyone what to do.

Read-only: only `GET` requests to Open-Meteo. Text widgets and the full-screen
[Field and garden page](#field-and-garden-page).

![The Field and garden page, synthetic data](../images/garden.webp)

## Field and garden page

`graphics: {scene: garden}`; in the web interface **Pages > New page > Field and garden page**.

- the soil under the grass: four layers coloured by their moisture, each with temperature and percent of water, and
  the air temperature above;
- the water balance: rain minus evapotranspiration of the last days, with a bar per day (today as forecast);
- frost tonight (18:00 to 09:00): the lowest air temperature and when, the same at the ground, both as curves;
- the dry and calm hours of the next 36 hours, with rain and wind hour by hour;
- the growing degree days since your start date, against last year, with your own marks.

```yaml
pages:
  plot:
    graphics: {scene: garden, source: garden}
displays:
  shed: {pages: [plot], mode: graphics}
```

| Page option | Default | Description |
|---|---|---|
| `source` | | A `garden` source |
| `title` | `Field and garden` | Heading, at most 40 characters |
| `hour_format` | `inherit` | `24h`, `12h` or the server's setting |
| `alerts` | `true` | The coloured border while there is a problem |

The time zone is the source's. While the source is stale or failed the page shows no current value (soil, air, frost,
hours); the water balance and the degree days stay and say they are old. Text displays get the `today`, `week` and
`windows` widgets instead.

## The account to create

None for the free service. The place is the secret `location`.

## Data, terms and credit

[Open-Meteo](https://open-meteo.com/en/terms): the free API is for **non-commercial** use, under 10 000 calls a day,
data under CC BY 4.0. "Weather data by Open-Meteo.com" is printed on the page and on the boxes; no option hides it.
Whether a screen in a shop or a garden centre is commercial use is for you to judge. The ways out are a paid plan
(secret `api_key`, requests then go to the `customer-` hosts) or an Open-Meteo server of your own (`url`).

Each `interval` (default 30 minutes) is one forecast request. The degree days read the archive
(`archive-api.open-meteo.com`) with two requests at most twice a day.

The place is private: it is sent to Open-Meteo only and appears in no fact, item, log line or error text.

## Configuration

```yaml
plugins:
  - id: garden
    type: garden
    location_env: GARDEN_LOCATION      # "lat,lon" or a grid square
    name: Example Allotments
    frost_severity: warn
    dry_below: 16
    wet_above: 30
    sensors:
      - {layer: 3-9, value: moisture, source: soilprobe, fact: value}
```

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `name` | string |  | **Place name.** Shown on the page. Empty: none (never the coordinates) |
| `timezone` | string | `"auto"` | **Time zone.** IANA name such as Europe/Paris, or auto (the place's own zone) |
| `frost_below` | number | `0` | **Frost at or below.** Air temperature (2 m) tonight, in °C, from which the page says frost (°C) |
| `ground_frost_below` | number | `0` | **Ground frost at or below.** The same at the ground, in °C (°C) |
| `frost_severity` | `off` / `info` / `warn` | `"off"` | **Frost tonight as a problem.** off: the page says it, nothing else. info or warn: an item (warn is a problem) |
| `water_balance_days` | integer | `7` | **Water balance over.** (days) |
| `water_deficit` | number |  | **Your deficit mark.** Millimetres short from which the balance is pointed out. Empty: no mark (mm) |
| `dry_below` | number |  | **Soil is dry below.** Percent water by volume; depends on your soil. Empty: no word (%) |
| `wet_above` | number |  | **Soil is wet above.** (%) |
| `max_wind` | number | `10` | **Calm: wind up to.** (km/h) |
| `max_rain` | number | `0` | **Dry: rain up to.** Millimetres in an hour that still count as dry (mm) |
| `dry_after` | integer | `3` | **Calm hours: then dry for.** Hours after a dry and calm hour that must stay dry (hours) |
| `gdd_start` | string | `"03-01"` | **Degree days start on.** Month and day of every year, MM-DD |
| `gdd_base` | number | `5` | **Base temperature.** (°C) |
| `gdd_cap` | number | `30` | **Upper temperature.** Warmer than this counts as this (°C) |
| `gdd_marks` | list of rows |  | **Your degree day marks.** Lines on the degree day curve, such as the sum at which a crop flowers |
| `sensors` | list of rows |  | **Your own soil probes.** A fact of another source replaces the model's value of one layer while that source is fresh. Temperatures in °C (°F is converted when the source states it), moisture in percent |
| `url` | string (uri) |  | **Open-Meteo URL.** Only for your own Open-Meteo server (forecast and archive) *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | The place as 'lat,lon' in decimal degrees, e.g. 48.8584,2.2945, or a grid square (required; write-only, sent only to Open-Meteo) | `location_file: /path` or `location_env: VARIABLE` |
| `api_key` | An Open-Meteo customer API key (needed for commercial use); requests then go to the customer hosts | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

## What the numbers mean

- **Layers** are the depths of Open-Meteo's model: 0-3, 3-9, 9-27 and 27-81 cm. The temperatures are the model's at
  0, 6, 18 and 54 cm. Moisture is water by volume.
- **Soil** in the summary line is the 3-9 cm layer (temperature at 6 cm).
- **Frost tonight** is the lowest air temperature (2 m) from 18:00 to 09:00, against `frost_below`; **ground frost**
  the temperature at the ground against `ground_frost_below`. A night with holes in the forecast is "not known".
- **Water balance** is rain minus the reference evapotranspiration (FAO, ET0) of the last `water_balance_days` days,
  today included as forecast. Your crop may use more or less than the reference.
- **Dry and calm** hours: daylight, wind up to `max_wind`, rain up to `max_rain`, and dry for `dry_after` hours after.
  **Dry** hours: daylight, and no rain in the hour and the two before.
- **Growing degree days**: per day `(max + min) / 2 - gdd_base`, with both temperatures held between `gdd_base` and
  `gdd_cap`, summed from `gdd_start`. A start from July on (the southern hemisphere) runs over the new
  year; an earlier one begins each year on its date. "9 days ahead" means last year reached today's sum 9 days later.
  Today counts with its forecast. Before the start date there is no sum.

## Your own soil probes

`sensors` names a fact of another source (`homeassistant`, `mqtt_topic`, `rtl433` or any other) for one layer and one
value. The fact's number replaces the model's while that source is fresh; otherwise the model value is shown and the
page says which probe is silent. Temperatures are °C (a fact `.../value` whose `.../unit` is `°F` is converted),
moisture is percent. Their values are read again every minute.

For a Home Assistant sensor the fact is `entity/sensor.example_soil/value`.

## What counts as a problem

Nothing, unless you set `frost_severity`: `info` or `warn` makes an item for frost tonight (`warn` is a problem).
A source that cannot be read is the usual problem. The marks (`water_deficit`, `dry_below`, `wet_above`) only add
words.

## Widgets

All render from 40x8.

| Widget | Shows |
|---|---|
| `today` | Frost tonight, soil temperature and moisture, water balance, degree days; the layers where there is room |
| `week` | Rain against evapotranspiration, two bars per day |
| `windows` | The dry and calm hours and the dry hours |
| `problems` | The frost item |

## Facts

For value widgets and rules: `air_temp`, `soil_temp`, `soil_moisture`, `frost_low`, `ground_low`, `water_balance`,
`rain_total`, `et0_total`, `gdd_total` (each only while there is a value). The other facts (`layers`, `night`, `water`,
`hours`, `gdd`, `window`) are the rows the widgets and the page use.

## Not built

Taking the place from a `weather` source (a plugin cannot read another source's secrets), imperial units, and a pixel
box of the page.
