# Weather widgets and the history graph (text versions)

Five core widgets for weather facts and for any time series. They work with every source that publishes the facts
(the [`weatherflow`](plugins/weatherflow.md) and [`weather`](plugins/weather.md) sources do) or the series (plugin API
1.8, see [graph.md](graph.md)); the box says which source with `source`. They draw in text (block elements, from 40x8).
The eight pixel widgets further down (#564) are pictures on graphics displays and text everywhere else. `history` is a
picture on graphics displays too (the same rows, header line and time axis, drawn in pixels: area or line, the scale's
end values, the limits as dashed lines, points past a limit in amber or red); `pixels: off` keeps it text.

| Widget | Shows | Minimum size |
|---|---|---|
| `wind` | A ring of 16 compass points with the from-direction marked `@`, the speed in the middle; `avg`, `gust`, `lull` with unit, Beaufort force, the 10 minute spread of directions | 24x9 (below that, lines of text) |
| `trend` | Pressure with its 3 hour change and a word (`steady`, `rising`, `falling rapidly`), or rain; a 24 h graph | 24x5 |
| `suntimes` | Sunrise, sunset, daylight length and a day bar with the sun at its time | 24x3 |
| `forecast` | A strip of days (or hours): condition, high/low with unit, chance and amount of rain; days also get high/low bars on one shared scale when the box has a spare row. `mode: chart`: bar graphs of the hourly forecast, one row each for temperature, feels like, rain chance, rain amount and wind (a row the source does not give is left out) | 36x5 |
| `history` | Up to six rows on one shared time axis, 24 h by default | 30x6 |

## Temperature colours and bars

The text weather widgets (`forecast`, the `current`, `hourly` and `daily` widgets of `weather`, `metno` and `nws`, the
`weatherflow` `now` widget, the Home Assistant `weather` widget and the text version of `thermometer`) colour
temperatures by fixed bands. The number is always there; the colour is only a second cue. Red and amber are left out on
purpose, since they mean critical and warning.

| Temperature | Colour |
|---|---|
| up to 0 °C (32 °F) | blue |
| up to 10 °C (50 °F) | cyan |
| up to 18 °C (64 °F) | normal text |
| up to 26 °C (79 °F) | green |
| above | magenta |

A theme changes what these colours look like; in a one-colour theme they are brightness steps only. The day bars run
from each day's low to its high on one scale (the lowest low to the highest high shown). A box with five or more spare
rows draws them upright; a lower one draws one row per day, low at the left and high at the right. The `forecast` widget
names the scale in its bottom line (`bars 2..14`) when there is room.

## Display units

A weather box on any page can show its values in other units than its source gives: `units: metric` or
`units: imperial`, or one quantity at a time (which wins over `units`) with `temperature_unit` (`c`, `f`), `wind_unit`
(`kmh`, `mph`, `kn`, `ms`), `pressure_unit` (`hpa`, `inhg`, `mmhg`), `rain_unit` (`mm`, `in`) and `distance_unit`
(`km`, `mi`). These are the names and values of the [weather pages](weather.md). The page editor offers the ones a box
can use. It works on the core widgets (`wind`, `trend`, `forecast`, `history`), the pixel widgets below, the
[professional panels](weather-pro.md), the `current`, `hourly` and `daily` widgets of the weather sources, the
`weatherflow` widgets and the Home Assistant `weather` widget, in text and in pixels. Without the option nothing changes.

```yaml
- {widget: thermometer, options: {source: outdoor, temperature_unit: f}}
- {widget: outdoor.current, options: {units: imperial}}
```

Only the display changes. The source, its problems and its thresholds keep their own units, and so do the limits in a
box's options (`thresholds`, `min`, `max`, `cross_limit`, `tail_limit`): they are converted together with the values. A
value in a unit the box does not know stays as it is. On `history` the option applies to every row whose unit is a
weather unit (the row's `unit` or `unit_fact`, else the unit of the contract fact it reads).
Texts that often mean something else (`ms`, `MB`, `m`, `K`) count as a weather unit only on a row that reads a contract
fact or a weather `unit_fact`, so a latency row in `ms` stays as it is. Boxes that show no such
quantity (`uv_meter`, `suntimes`, `sun_arc`, `light_gauge`, `air_quality`) have no unit option, and neither have the
`value` and `template` widgets. There is no page or server default: set it per box.

## The rules they follow

- Every number carries its unit and statistic (`avg 14.2 km/h`, `gust 19.1 km/h`, `Δ3h +2.1 hPa/3h`).
- The data age is on the widget (`obs 14:52, 6 s`). When the source is stale, or older than `stale` seconds (default 600,
  forecast 3 h), the numbers become `---` in dim and the line says `STALE`. Very small boxes may leave the age line out.
- Colour means a threshold (temperatures use their own bands, above): amber or red from a configured `thresholds: {warn, crit}`, or for wind from Beaufort 8
  (gale) and 10. Everything else is neutral; unknown or missing is grey. Structure (the spread of wind directions) is cyan.
- Fixed scales: give `min` and `max` on a row and the graph never moves. Without them the range snaps to round
  numbers (pressure in hPa snaps to 5). Time runs left to right and the right edge is now (`now`), so data that
  stopped coming moves left; hour labels every 3 h (local time).
- Min and max come with their times: `max 18.4 @13:12  min 6.1 @05:47`. Derived values are marked (`Δ3h`).
- Colour is never the only carrier: the words (`CALM`, `Gentle breeze`, `rising`) are always there.

## Options

All widgets: `source`, `stale`. The page editor shows a form generated from the options.

- `wind`: `speed`, `gust`, `lull`, `dir`, `spread` (fact keys; defaults `wind`, `wind_gust`, `wind_lull`, `wind_dir`,
  `wind_dir_hist`), `unit` (default fact `wind_unit`), `average` (the name of the statistic, default `avg`),
  `thresholds`. Under 1 kt the widget says `CALM` and hides the direction.
- `trend`: `kind` (`pressure` | `rain`), `value`, `fact`, `series`, `unit`, `unit_fact`, `delta`, `hours` (as for `history`), `min`, `max`,
  `digits` (default 1, 2 for `inHg` and `in`), `label`.
- `suntimes`: `sunrise`, `sunset` (fact keys; epoch seconds, ISO time or `HH:MM`), or `latitude` and `longitude` to
  compute them here (about a minute accurate, polar day and night are said so).
- `forecast`: `mode` (`daily` | `hourly` | `chart`), `count` (columns, or hours of the chart), `step` (hourly: hours between
  columns). Reads the `daily` / `hourly` facts of a weather source.
- `history`: `hours` (1 to 168; default 24, or the source's `history_hours` when every row reads a list fact), `rows`, each with `label`, `series` (name of a published series) or `fact` (a list fact
  of evenly spaced values ending now, as the `*_history` facts of `weatherflow`, with `step` seconds between points),
  `value` (fact with the current value), `unit` / `unit_fact`, `min`, `max`, `digits`, `style` (`area` | `line`),
  `thresholds`, `source` (per row); `pixels` (`auto` | `off`, the picture on graphics displays).

```yaml
pages:
  weather:
    grid: {cols: 12, rows: 12}
    boxes:
      - {widget: wind, at: [0, 0, 5, 6], options: {source: station}}
      - {widget: trend, at: [5, 0, 7, 3], options: {source: station}}
      - {widget: history, at: [0, 6, 12, 6], options: {source: station, rows: [
          {label: Temperature, fact: temp_history, value: temperature, unit_fact: temp_unit},
          {label: Pressure, fact: pressure_history, value: pressure, unit_fact: pressure_unit, min: 990, max: 1030}]}}
```

The box border follows the problems of the sources read, like a `value` box.

## Pixel weather widgets (graphics displays)

Nineteen widgets (eight, plus five of set 2, four of set 3 and two of set 4 below) that are pictures on a graphics display whose client shows pixel boxes (like the `clock` and `qr` boxes)
and text on text displays, the web mirror and `/view`. They read the [weather data contract](weather-contract.md), so
any weather source works (`weatherflow`, `weather`, a Home Assistant weather entity); the box says which with
`source`. Values are in the source's units unless the box asks for [others](#display-units): wind labels use its `wind_unit`, the windsock's "fully out at 15 kt" and
the Beaufort force are converted from it. Past `stale` seconds (default 600) the values show `---`.

| Widget | Picture | Text version (down to 40x8 it keeps the number and the word) | Pixel size (best) |
|---|---|---|---|
| `wind_compass` | 16-point rose, arrow on the rim at the direction the wind comes from pointing inward, big speed, Beaufort speed ring with gust and lull ticks, 10 minute spread arc (from `wind_dir_hist`), `VRB`, `CALM` | the 16-point ellipse of `wind` | 64x30 cells |
| `thermometer` | tube in the fixed temperature colours (-20..40 C, 0..100 F, shifted in steps of 10 only when a value leaves it), feels-like marker, high/low marks, big temperature, dew point | tube in eighths and `big_number` | 44x30 |
| `wind_sock` | five orange and white stripes, fully out at 15 kt, each stripe about 3 kt, droop by speed, heading downwind on a ground ellipse with N/E/S/W; sways (more when gusty) | stripe row and `14 km/h SW -> NE` | 48x15 |
| `barometer` | 270 degree dial (950-1050 hPa, 28-31 inHg), ghost marker at the value 3 h ago, tendency colour, trend words (`Falling quickly`) | `1013.2 hPa`, trend word, linear scale with now and 3 h marks | 40x24 |
| `humidity` | the same dial 0-100 %, comfort band 30-60, dew point with its word (Dry, Comfortable, Humid, Oppressive, Damp) | `58 %  dew 12.0 Comfortable` and a bar | 36x24 |
| `rain_gauge` | graduated tube with today's rain (scale 5, 10, 25 ... by the amount), rate with its band word and colour, hourly bars from `rain_history`, drops falling only while it rains | `12.4 mm today`, `rate 9.8 mm/h HEAVY`, a sparkline | 36x24 |
| `uv_meter` | the index on a chip in the WHO colour, risk word, 11 segments, solar radiation | `UV 7 HIGH` and 11 coloured cells | 36x15 |
| `anemometer` | three cups, rotation follows the speed, translucent blur from Beaufort 8, force and name | `Bft 5 Fresh breeze` and a 13-cell bar | 48x15 |

Set 2 (#565) shares the look of the weather scene (the scene's icons, moon and rain drop, the Beaufort and temperature colours):

| Widget | Picture | Text version | Pixel size (best) |
|---|---|---|---|
| `wind_rose` | 16 petals (8 when the source only has `wind_dir_hist`) as long as their share of the last 10 minutes' samples, stacked by speed band in the Beaufort colours (`wind_dir_bands`; one colour without bands), share rings, the dominant direction in the middle, an arrow on the rim at the wind now. Option `span`: `10m` (default), `1h`, `6h` or `24h`; the longer spans count the points of the direction history (`wind_dir_history_long`, 48 h, else `wind_dir_history`; the speed list of the same time gives the bands). A source whose history is shorter shows what it has and says `last 12.0 h (of 24 h)` | `SE 31% of 71 samples`, a row of bars per petal, N/E/S/W | 40x20 cells |
| `wind_trace` | direction dots over time (north at both ends of the axis) in the Beaufort colour of the speed, the speed as bars under it; reads `wind_dir_history` (the contract's direction list) and `wind_history` | head line, cardinal letters per step, a speed sparkline | 64x18 |
| `lightning` | distance rings (the source's band edges, else 5/10/20/40 km or 3/6/12/25 mi), each zone shaded by its strikes in the last 3 h, the newest strike's zone outlined in a colour that follows its distance (no bearing is known, so nothing is placed on a side), the count in the last hour, last distance and age | `* 14 strikes/1 h, last 8 km 3 min ago` and a bar per zone | 36x22 |
| `sun_arc` | horizon, the day's path with the sun disc at its time (dim on the horizon at night), sunrise, sunset, day length and change against yesterday, daylight left, the moon with its phase | the `suntimes` text plus the moon | 50x16 |
| `forecast_strip` | columns of weekday (or hour), icon, high, low and chance of rain from the `daily` (or `hourly`) fact; as many columns as fit the box | the `forecast` text | 80x12 |

Set 3 (#565) adds four more:

| Widget | Picture | Text version | Pixel size (best) |
|---|---|---|---|
| `light_gauge` | daylight on a log bar (1 lux to 100 000 lux) with its word (Night, Twilight, Dim, Overcast day, Daylight, Bright sun), the lux value and solar radiation on a linear bar (0-1200 W/m2). Reads `illuminance`; a source with only `solar` shows an estimate (`~`, 115 lux per W/m2) | `Daylight  48000 lux`, a bar, `solar 812 W/m2` | 40x14 |
| `sky_strip` | cloud cover as eight segments (oktas) with its word (Clear, Few clouds, Scattered, Broken, Overcast) and visibility on a log bar with its word (Fog, Poor, Moderate, Good, Excellent), the value in the source's `dist_unit` | the same words and bars | 40x14 |
| `precip` | the kind of precipitation (rain, drizzle, snow, sleet, hail, rain and hail: the observed `precip_type` fact, such as the Tempest's, else `condition_code`; rain when only the rate or `raining` says so) as a cloud with its particles, the rate with its band; when dry, the next rain of the `hourly` forecast (chance 50 % or more). Rain that starts while the source is shown (a rate above 0 or the Tempest's rain-start event after a dry look) flashes the border and says `RAIN STARTING` for 8 s (two frames a second; off with `motion: off`); a source that is already wet when first shown does not flash | `Rain  9.8 mm/h Heavy`, the next rain | 40x14 |
| `today` | today at a glance: condition icon, temperature now, high and low (the facts, else the first `daily` entry), chance and amount of rain, sunrise and sunset (facts, else the options `latitude`/`longitude` like `sun_arc`) | four lines | 40x14 |

Set 4 (#565) adds two more and the wind rose's `span` (above):

| Widget | Picture | Text version | Pixel size (best) |
|---|---|---|---|
| `comfort` | temperature against humidity: the comfortable box (18-26 degrees C, 30-60 % humidity), dew point curves (10, 16, 21 degrees C) and a dot for now, with the word (Cold, Dry, Comfortable, Fine, Humid, Oppressive, Damp, Hot), temperature, humidity, dew point and feels like. The dew point is worked out when the source has none. The axis follows the source's temperature unit | `Comfortable  21°C 58%`, dew and feels like, a humidity bar | 40x14 |
| `air_quality` | the air quality index (`aqi`, scale `aqi_scale`: `eu` or `us`) with its word on a banded bar, the particles and gases (`pm2_5`, `pm10`, `ozone`, `no2`, `so2`, ug/m3, bars against the WHO 2021 guideline values 15, 45, 100, 25, 40) and, when the source has them, the three pollen groups (`pollen_tree`, `pollen_grass`, `pollen_weed`, grains/m3) as four dots each (lit from 1, 10, 50 and 200 grains/m3, a generic scale) | `AQI 34 Fair`, the gases, the pollen dots | 40x14 |

`air_quality` needs a source that fills the air facts: the `weather` source with `air_quality: true` (Open-Meteo's air quality
service; pollen only in Europe). A weather page keeps no Problems box: put these boxes on it like the others.

`sun_arc` takes its times from `sunrise_ts`/`sunset_ts` (or `sunrise`/`sunset`) facts, else from the options `latitude` and
`longitude`. The moon's rise and set times under the phase come from `moonrise_ts`/`moonset_ts` facts, else are worked out
from the same place (to about 15 minutes); without either they are left out. In the text version a narrow box drops the
phase's name to keep the times. `forecast_strip` takes `mode` (`daily` |
`hourly`), `count` and `step` like `forecast`. Only `lightning` moves: a strike that falls while it is shown pulses the
outline of its ring for 8 seconds (two frames a second; a strike already older than 30 s when first seen does not pulse;
off with the display's `motion: off`). The others redraw when the data changes (the sun once a minute).

Options: `source`, `stale`, `pixels` (`auto` | `off`: `off` always draws text), `wind_compass` `max` (end of the speed
ring in the source's wind unit, default 40 kt), `thermometer` and `barometer` `min`/`max` (a fixed scale), `rain_gauge`
`max` (the top of the tube).

Motion: the windsock sways (6 frames a second), the anemometer spins (8), the rain gauge drops fall (4, only while it
rains); nothing else moves. The anemometer's step is capped at 40 degrees a frame (three cups would look like
turning backwards from 60) and its phase is integrated, so a change of speed never makes the rotor jump. Motion is on by
default on graphics displays; a display setting `motion: off`, or an overloaded link (the pump stops motion first),
shows the still pictures, which are complete. Colour is never the only carrier: the words and numbers are always drawn.
The scales (temperature, UV, Beaufort, rain rate) are fixed and not theme colours; the structure follows the display's
text colours.

The example page `example-weather-wall` (`examples/dashboards/weather.yaml`, 192x54 cells = 1920x1080) uses all of them
with the `weatherflow` source `wf` and the Open-Meteo forecast strip from `wx`.

For a whole screen drawn like the design mockup (one picture instead of boxes) use the weather scene (`docs/weather.md`).
