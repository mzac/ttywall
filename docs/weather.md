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
| `wind_warn`, `wind_alarm` | km/h, `wind_alarm` > `wind_warn` | The limits on the gust in style `pro` (amber, red; defaults: the source's `wind_limit`, else 50 and 75) |
| `alerts` | `true` (default) | The border in the alert colour while there is an unacknowledged problem |
| `hours` | `6`, `12`, `24` (default), `48` | The span of the history graphs the page starts with (see "The span of the graphs") |

The options are checked when the configuration is saved or imported.

## The form in the page editor

**Pages > New page > Weather page** (or Edit on a weather page made before) has a form for these options: the style, the
source, up to three fallbacks, the forecast source and note, the place name, hour format, graph span, the wind limits
(style `pro`), latitude and longitude, and the alert border. Only weather sources are offered. The list **What the picture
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
converted to the units of the design (deg C, km/h, hPa, mm, km); a source in other units (deg F, mph, inHg, in, mi) is converted,
a unit that is not known leaves the value out. Nothing is guessed:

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
- Units are metric only for now (`km/h`, `hPa`, `mm`, `deg C`).
