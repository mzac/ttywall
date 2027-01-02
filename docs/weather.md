# Weather scene: a whole page of weather as one picture

The scene `weather` (#599) draws a full-screen weather page on a **graphics display** (true-colour framebuffer, the same
requirement as the camera pages and the studio clock): a header with the place, a `LIVE` dot, the condition, the date and the
clock, then rounded cards with big numbers and instruments, exactly as in the design mockups
(`docs/design/weather-mockup.png` and `weather-mockup-pro.png`, with the `-storm` variants). Every other display (text
displays, the web mirror, `/view`, a client without a true-colour encoding) shows the page's **text version**: the page's
`boxes`, the usual weather widgets, or, when the page has no boxes, a few lines with the main numbers.

```yaml
pages:
  weather:
    grid: {cols: 48, rows: 27}
    graphics: {scene: weather, style: dashboard, source: wf, forecast: wx, title: Home}
    boxes:                      # the text version (and the page of a text display)
      - {widget: wind_compass, at: [0, 0, 16, 15], options: {source: wf}}
```

`examples/dashboards/weather.yaml` has two pages like this: `example-weather-wall` (style `dashboard`) and
`example-weather-pro` (style `pro`). The built-in template **Weather (graphics)** ([examples.md](examples.md)) creates such
pages for your own sources.

The two styles (synthetic data; the mockups named above are the designs, these are real renders):

![Weather page, style dashboard](images/weather.webp)
![Weather page, style pro](images/weather-pro.webp)

## Options (`graphics:` of the page)

| Option | Values | Meaning |
|---|---|---|
| `scene` | `weather` | |
| `style` | `dashboard` (default), `pro` | `dashboard`: the cards of the first mockup (temperature, wind with compass and windsock, barometer, humidity, rainfall, UV, sun and moon, lightning, the next five days, the last hours). `pro`: the professional page of the second mockup (air temperature, wind instrument with limits, station plot, pressure with the WMO tendency, a meteogram, observation table, forecast, rain, sun/UV/moon, lightning, a METAR-style line and a quality line) |
| `source` | a source id | The weather source (any source that fills the data contract: `weatherflow`, `weather`, `homeassistant`, `metno`, `nws`, `ecowitt`, `weatherlink`, ...). Required |
| `forecast` | a source id | A second source for the forecast days and the condition, when `source` is a station without a forecast (a station and `weather` together) |
| `fallback` | a source id or a list of up to 3 | Sources that fill the fields `source` lacks, in order (for example a Tempest as `source` and `weather` or a Home Assistant source for cloud cover, UV or humidity). A field is only taken when its unit agrees with what the page already has from `source` (see [weather-contract.md](weather-contract.md)) |
| `title` | text, at most 40 characters | The place label in the header. It is **never taken from the source**: a source's location stays private. Empty shows `Weather` |
| `forecast_label` | text, at most 24 characters | The note at the right of the forecast card (for example the forecast's provider) |
| `tz` | an IANA zone | The zone of the clock and the hours (default: `general.timezone`) |
| `hour_format` | `inherit` (default), `24h`, `12h` | The clock of the header |
| `latitude`, `longitude` | degrees (both or none) | Only for **sunrise and sunset** (and the daylight arc). Without them the card shows the moon alone. A source that publishes `sunrise_ts`/`sunset_ts` (weatherflow with a location) needs no option |
| `wind_warn`, `wind_alarm` | km/h (whatever unit the page shows), `wind_alarm` > `wind_warn` | The limits on the gust in style `pro` (amber, red; defaults: the source's `wind_limit`, else 50 and 75) |
| `units` | `metric`, `imperial` | The units of the picture and the text version (see "Display units"). Without it: metric |
| `temperature_unit`, `wind_unit`, `pressure_unit`, `rain_unit`, `distance_unit` | `c`/`f`; `kmh`/`mph`/`kn`/`ms`; `hpa`/`inhg`/`mmhg`; `mm`/`in`; `km`/`mi` | One quantity in another unit; each wins over `units` |
| `alerts` | `true` (default) | The border in the alert colour while there is an unacknowledged problem |
| `hours` | `6`, `12`, `24` (default), `48` | The span of the history graphs the page starts with (see "The span of the graphs") |

The options are checked when the configuration is saved or imported.

## The form in the page editor

**Pages > New page > Weather page** (or Edit on a weather page made before) has a form for these options: the style, the
source, up to three fallbacks, the forecast source and note, the place name, hour format, graph span, the wind limits
(style `pro`), the display units, latitude and longitude, and the alert border. Only weather sources are offered. The list **What the picture
can show** names, for each card, the chosen sources that fill it; a card no chosen source can feed is greyed out with the
reason, and so are the graph span, wind limits and forecast note when they would have no effect. This follows what each
source declares (its `weather_fields`), narrowed by options that switch part of it off (a `weatherflow` source in mode
`udp` has no forecast; `homeassistant` fills what its weather entity and mapped sensors give, `mqtt_topic` and `rtl433`
only what is mapped or marked). It says what a
source can give, not what it has sent: a station without a lightning sensor still shows `---`.

Saving writes only what you changed: the other keys of a page written in YAML (such as `tz`) stay as they are. The boxes
under the form are the page's text version. Pages managed by the configuration file are shown locked.

## Where the values come from

Only the **weather data contract** (`docs/weather-contract.md`) of the two sources: any weather source works. Values are
read into one set of units (deg C, km/h, hPa, mm, km; a source in deg F, mph, inHg, in or mi is converted), where the
thresholds and colours are decided, and shown in the page's display units. A unit that is not known leaves the value out.
Nothing is guessed:

- A missing field shows `---`.
- A card that has no data at all (lightning on a source without a lightning sensor, the forecast without a `forecast`
  source, the last hours on a source without history) says `not available from this source` or `no forecast: set the forecast
  source` in a quiet line.
- A reading far outside what a sensor can give (a temperature of 1000 degrees, a pressure of 5 hPa) is taken as missing.
- An observation older than ten minutes turns the `LIVE` dot grey and says `Stale`; a source with no facts says `No data`.

Extra facts that a source may publish and the scene uses when they are there (all optional, none is part of the contract):
`wind_10min` (the third wind value), `wind_dir_min`/`wind_dir_max` (the 10-minute direction range), `wind_gust_history`,
`pressure_high`/`pressure_low` (with `_time`), `obs_history` (the hourly rows of style `pro`: meteogram barbs and bars, the
table), `wind_2min`, `wind_10min_max`, `wind_10min_min`, `wind_now`, `lightning_3h`, `outlook`, `sunrise_ts`, `sunset_ts`
(`weatherflow` publishes them). The contract has no list of strikes, so the lightning card marks the last strike only. The
time span of the history graphs is the `hours` option and the display's keys (below), as far as the source keeps history.

## Display units

Weather boxes on ordinary pages take the same names as box options, see
[weather-widgets.md](weather-widgets.md#display-units). A page's options do not apply to its boxes.

The picture and the text version are metric (°C, km/h, hPa, mm, km) unless the page says otherwise, whatever units the
source sends. `units: imperial` gives °F, mph, inHg, inches and miles; a single option changes one quantity, for example
a metric page with the wind in knots:

```yaml
graphics: {scene: weather, source: roof, wind_unit: kn}
```

| Quantity | Option | Scales and rounding |
|---|---|---|
| Temperature | `temperature_unit: c` or `f` | thermometers -10..40 °C or 10..110 °F; readings with one decimal |
| Wind | `wind_unit: kmh`, `mph`, `kn`, `ms` | dials 0..100 km/h, 0..60 mph or kn, 0..30 m/s; whole numbers, m/s with one decimal |
| Pressure | `pressure_unit: hpa`, `inhg`, `mmhg` | barometers 950..1050 hPa, 28..31 inHg, 710..790 mmHg; inHg with two decimals |
| Rain | `rain_unit: mm` or `in` | gauge 5 to 500 mm or 0.25 to 20 in; inches with two decimals |
| Distance (lightning) | `distance_unit: km` or `mi` | rings to 40 km or 25 mi |

- Thresholds do not change with the unit: a gale is 62 km/h (39 mph), close lightning is within 10 km (6 mi), heavy rain
  starts at the same amount, and the colours follow. `wind_warn` and `wind_alarm` are always given in km/h.
- Style `pro` keeps the codes of its professional panels: the METAR-style line has temperatures in °C and wind in KT
  (MPS with `wind_unit: ms`), pressure as `Q` in hPa (`A` in inHg with `pressure_unit: inhg`); the wind barbs are in
  knots; the pressure of the station plot is the coded hPa group. The plot's temperatures follow the temperature unit
  when the page names one (without one they are in the source's unit, as before).
- Weather boxes on ordinary pages (and the boxes of a weather page on a text display) show the source's own units: these
  options are for the full-screen picture and its built-in text version.

## The span of the graphs (6, 12, 24, 48 h)

The graphs show the last 24 hours by default (page option `graphics.hours`). On a display with the keyboard on, **`-`** makes the
span shorter and **`+`** (or `=`) longer, through 6, 12, 24 and 48 hours; the key bar shows `- +  span 12 h` and the `?` help
lists the keys. The choice belongs to that display only: it is not saved, ends after the keyboard's idle time and on a page
change, and changes nothing for other displays or the page itself. The text version of the page, the text mirror and `/view`
always use the page's `hours`.

What follows the span: style `dashboard` the "Last N hours" card (temperature, pressure, wind); style `pro` the meteogram (axis
labels, hourly barbs, gust bars, rain bars, "mm in N h") and the observation table, which shows five rows: hourly up to 24 h, every
2 hours at 48 h (the rain column is then the sum of the two hours the row stands for). The "24 h change" in the temperature
card does not follow the span.

A source that keeps less history than the span shows what it has, and the title says so (`Last 10 hours (all kept)`). Sources
with only the `history_hours` lists (the contract's `temp_history` and friends) can show up to `history_hours`; a source that
also gives the optional `*_history_long` lists (`weatherflow` keeps and publishes 48 hours, one point per 10 minutes;
[weather-contract.md](weather-contract.md)) shows every span. The 10-minute gust list (`wind_gust_history`) is not drawn under
an axis of hours any more: the wind card shows the mean wind bars.

## The storm look

As in the `-storm` mockups: a red pill in the header (`GALE GUSTS` for a gust of 62 km/h or more, `LIGHTNING n KM` for a
strike within 10 km in the last half hour), the wind card gets a red edge in a gale, the rain card an amber edge above 7.6 mm/h,
the lightning card a red one for a close recent strike; the numbers take their warning colours. In style `pro` the alarms at the
right of the METAR line (gust at or over the limits, lightning within 10 km, rain rate of 7.7 mm/h or more) do the same.

## Motion, cost and sizes

- The picture is drawn at 3x supersampling in a helper thread when the data changes and when the minute changes (style `pro`:
  every ten seconds, for the age of the observation); the frames in between are the same picture, so a quiet page sends
  nothing. Measured on a desktop CPU: the static picture takes 0.2 to 0.3 s at 1920x1080 and 0.1 s at 1280x720, a frame in
  between about 10 ms. A Raspberry Pi 4 was not measured (nothing here runs on real hardware yet).
- The **windsock** is seen from the side: it points left or right with the wind (the compass gives the exact direction), lifts
  from hanging to straight out at 15 kt and is shorter when limp, so it never reaches the text under it. It bobs gently up and
  down, more when gusty (6 frames per second, a small overlay of the wind card). It follows the display's `motion` setting and
  the link's motion scale (`docs/display-device.md`, metric `ttywall_gfx_motion`): with `motion: off`, or when the link is slow,
  the sock stands still.
- The picture keeps its 16:9 proportions at any size: it is centred with dark bars (1280x720, 3840x2160, 1280x1024, ...).
  While the key bar shows (display keyboard hints), the picture fits in the space above it instead of being covered.
  Below 480x270 pixels it says `display too small`.
