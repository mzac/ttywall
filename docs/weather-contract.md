# Weather data contract

Every weather source publishes the same fact names, so a weather page works with any of them (`weatherflow`,
`weather`, `metno`, `nws`, `ecowitt`, `weatherlink`, a Home Assistant `weather.*` entity and others). The core weather widgets (`wind`, `trend`, `forecast`,
`suntimes`, `history`) and the weather pages read these names; the code is `src/ttywall/plugins/_weather.py`.

Rules:

- A source declares `provides = ("weather",)` and `weather_fields` (a set of the fields below that it fills).
  `scripts/plugin-check <name>` rejects unknown field names. The page editor can use `weather_fields` to grey out
  widgets a source cannot feed.
- Every field is optional. A widget shows what exists and `---` for the rest; it never guesses.
- Values are in the source's own units with the unit in a companion fact: `temp_unit`, `wind_unit`, `pressure_unit`,
  `rain_unit`, `dist_unit`. Converting for display happens in the widgets (a page or display option), never in a source.
- Names used before the contract stay published (aliases, below). `ttywall.plugins._weather.get(facts, name)` reads
  the contract name and falls back to the older ones, so a source that only has the old names still works.
- `condition_code` is one of: `clear`, `partly_cloudy`, `cloudy`, `fog`, `drizzle`, `rain`, `heavy_rain`, `snow`,
  `sleet`, `hail`, `thunderstorm`, `windy`, `unknown` (from WMO codes by `condition_from_wmo`, from Home Assistant
  states by `condition_from_ha`). `condition` is the text for display.

| Field | Unit fact | Meaning |
|---|---|---|
| `temperature`, `feels_like`, `dew_point` | `temp_unit` | air, apparent and dew point temperature |
| `humidity` | | percent |
| `pressure`, `pressure_station` | `pressure_unit` | sea-level and station pressure |
| `pressure_trend` | `pressure_unit` | change over 3 hours |
| `pressure_tendency` | | WMO tendency code 0-8 |
| `wind`, `wind_gust`, `wind_lull` | `wind_unit` | mean, peak and minimum over `wind_period` |
| `wind_dir` | | degrees, the direction the wind comes from |
| `wind_period` | | averaging period of `wind` in seconds (the source's own: 60 for a Tempest report) |
| `wind_dir_hist`, `wind_dir_hist16` | | samples per direction sector over the last 10 minutes: 8 sectors of 45 or 16 of 22.5 degrees, N first (wind rose) |
| `wind_dir_bands` | | 16 sectors, each 4 counts by speed band (Beaufort 0-2, 3-4, 5-6, 7 and more), for the banded wind rose |
| `rain_rate`, `rain_today`, `rain_yesterday`, `rain_month`, `rain_year` | `rain_unit` | rain per hour now, and totals |
| `uv`, `solar` (W/m2), `illuminance` (lux) | | |
| `lightning_count` (last hour), `lightning_dist`, `lightning_time` (epoch) | `dist_unit` | |
| `lightning_3h`, `lightning_band_edges`, `lightning_bands`, `strikes` | `dist_unit` | strikes in 3 hours, the zone edges (ascending), the count per zone (one more than the edges), recent strikes as `[minutes ago, distance]` |
| `visibility` | `dist_unit` | |
| `cloud_cover` | | percent |
| `aqi`, `aqi_scale` | | air quality index and its scale (`eu`: 0-100 and above, `us`: 0-500) |
| `pm2_5`, `pm10`, `ozone`, `no2`, `so2` | | ug/m3 |
| `pollen_tree`, `pollen_grass`, `pollen_weed` | | grains/m3 |
| `condition`, `condition_code` | | text and the fixed set above |
| `observed_ts` | | epoch seconds of the observation |
| `sunrise_ts`, `sunset_ts`, `day_length_change` | | today's sunrise and sunset (epoch) and the day length against yesterday in minutes (`weather`: tomorrow's against today's) |
| `moonrise_ts`, `moonset_ts` | | today's moonrise and moonset (epoch); a widget with a place works them out when missing |
| `temp_high`, `temp_low`, `temp_high_time`, `temp_low_time` | `temp_unit` | today's extremes and their times |
| `hourly`, `daily` | | forecast lists: `{time, temp, pop, code}` (optionally `is_day`, this hour's own day or night, and `feels`, `rain`, `wind`, `gust`, for the forecast graphs; `weather`, `metno` (rain and wind) and Home Assistant fill them) and `{date, high, low, rain, pop, code}`; `time`/`date` are ISO text, local or with a zone (moved to the displays' zone), `code` a condition code (a WMO number is accepted) |
| `temp_history`, `pressure_history`, `wind_history`, `rain_history` | as above | evenly spaced lists ending now |
| `wind_dir_history` | | the same, wind directions in degrees (`null` where unknown), for the wind trace |
| `temp_history_long`, `pressure_history_long`, `wind_history_long`, `wind_dir_history_long`, `rain_history_long`, `history_long_hours` | as above | optional: the same lists over a longer time (`weatherflow`: 48 h, one point per 10 minutes), all ending now, equally long, covering `history_long_hours`. A graph that shows a span longer than `history_hours` (the display's `-` / `+` keys, `graphics.hours`) uses them; a source without them shows its `history_hours` and says "(all kept)" |

Day or night: `ttywall.plugins._weather.daylight(facts, t)` answers for a symbol that has a sun. It reads the fact
`is_day` (`weather`; `metno` from its symbol; `nws` from the current period; Home Assistant only for `sunny` and `clear-night`), then `sun_up`
(`weatherflow`), then `sunrise_ts`/`sunset_ts`. A source with none of them is unknown, and the day symbol stays. It is used for
every symbol of the current condition: the clock panel of the photo page (`layout: frame`), the `today` box and the header
of the weather page (there the source that gives the condition answers, else the sun at the page's `latitude`/`longitude`,
else the page's source). The hours of the `forecast_strip` box use `daylight_hour(facts, row, tz)`: the row's `is_day`
(`weather`, `metno`, `nws`, the Tempest forecast; Home Assistant only for `sunny` and `clear-night`), else the row's time
of day against `sunrise_ts`/`sunset_ts`. Daily forecast symbols are always the day ones.

Aliases (older name -> contract name): `apparent` -> `feels_like`, `high`/`low` -> `temp_high`/`temp_low`,
`lightning_1h` -> `lightning_count`, `lightning_last_ts` -> `lightning_time`, `tendency_code` -> `pressure_tendency`.

Which source fills what (first wave): `weatherflow` the observation, statistics and history fields (with `mode: both|api` also `hourly`, `daily`, `condition`, `condition_code` from the Tempest forecast, and the fact `forecast_credit`); `weather`
(Open-Meteo) temperature, feels like, humidity, pressure, wind, cloud cover, condition, today's high/low and rain,
`hourly` and `daily`, and with `air_quality: true` the air quality and pollen fields; `metno` (MET Norway) temperature, dew point, humidity, pressure, wind and direction, cloud cover, condition, today's high/low and rain, `hourly` and `daily` (no pressure history, so no tendency); `nws` (US National Weather Service, forecast only) temperature, dew point, humidity, wind and direction, condition, today's high/low, `hourly` and `daily`; `ecowitt` and `weatherlink` (local stations) the observation, pressure and rain fields their devices give (no forecast or history); `rtl433` the fields of the stations marked `weather` (rtl_433 sensors); `homeassistant` whatever the `weather_entity` has (temperature, humidity, pressure, wind,
gust, bearing, dew point, visibility, cloud cover, UV, condition, forecasts). The Home Assistant source uses the
units the entity reports, and with `weather_sensors` it fills fields from sensor entities (a station integrated in Home
Assistant: Ecowitt, Davis, Netatmo, Ambient, ...; docs/plugins/homeassistant.md). `mqtt_topic` fills the single-value
fields its `weather` option maps to topics (docs/plugins/mqtt_topic.md); lists, histories and the HH:MM times of the
high and low cannot be mapped.

## Several sources on one page

Each core weather widget has its own `source` option, so one page can mix sources by box (a Tempest for the wind, Open-Meteo
for the forecast strip). The weather scene (`graphics: {scene: weather}`, [weather.md](weather.md)) has one `source`, an
optional `forecast` source for the forecast days, and `fallback`: up to three sources that fill, in order, the contract
fields `source` lacks (`ttywall.plugins._weather.merge`). Values are not converted when they are merged: a field is
taken from a fallback only when its unit facts agree with what the page already has (`°C` = `C`, `mm/h` = `mm`); a unit
group the page does not have yet takes the fallback's unit with the first field. Only contract fields come from a
fallback, never a source's own facts.

The WMO tendency code (`pressure_tendency`) and the 3 hour change (`pressure_trend`) come from the source's own history
for the Tempest, for Open-Meteo from the hourly sea-level pressure of the last 3 hours, and for Home Assistant from the
3 hour history of the pressure sensor mapped in `weather_sensors` (`_weather.tendency_from_series`). A source without
pressure history leaves them blank (a `weather.*` entity alone, met.no; `mqtt_topic` only shows what a topic sends).

Not done yet: the page editor greying out widgets a source cannot feed (`weather_fields` is declared; only the
professional panels use it, through `widgets_for`; the weather scene has no editor form), adapters for the Ambient Weather
and Netatmo clouds (on request: they need an account there; both work today through Home Assistant).
