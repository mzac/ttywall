# Weather (pro): the panels a forecaster reads

Six widgets of weather sources (#568) for a page that looks like an operational weather display: plotted
observations, a time series on one axis, coded text, a table. Each one is a **pixel box** on a graphics display and the
**same view as text** on every other display, in the web mirror and in `/view`; the text version is a first-class page,
not a fallback. The design is `docs/design/weather-graphics.md` section 10 (mockups `weather-mockup-pro.png`). The
example page `example-weather-pro` ("Weather (pro)") in `examples/dashboards/weather.yaml` uses all six.

| Widget | Shows |
|---|---|
| `meteogram` | stacked panels on one time axis, now at the right, hour labels every 3 h: temperature and dew point (the dew point thinner, axis in steps of 5, the day's high and low with their times), pressure (steps of 5 hPa) with the WMO tendency code 0-8, its glyph, the 3 h change and the shipping word, wind barbs every hour, the 2-minute mean as a line and the hourly gust as bars (a fixed 1-2-5 scale, the wind limit levels as dashed lines), hourly rain bars with the total. The span is the source's `history_hours`: **set it to 24** |
| `station_plot` | the surface station model: temperature upper left, dew point lower left, sea-level pressure in three digits (1013.2 hPa is `132`) upper right with the 3 h change in tenths and the tendency glyph, present weather left (rain, hail, thunder, derived from the precipitation type and the lightning count), a wind barb from the from-direction (2-minute mean, rounded to 5 kt) and the automatic-station triangle in place of the cloud circle (the Tempest has no cloud sensor); a double circle when calm |
| `metar_line` | `OBS GARD 150800Z 23014G19KT 200V260 21/10 Q1016 RMK 57021`: made-up ident from the place name, UTC time, the 2-minute wind in knots with a gust group when the 10-minute maximum is at least 10 kt above the mean (`00000KT` calm, `VRB` under 3 kt), `T/Td` in whole degrees C, QNH in hPa, and the remark `5appp` (tendency code and the 3 h change in tenths). It starts with `OBS` and is **not a real METAR** |
| `obs_table` | hourly observations, newest first (the hour in progress is starred): time, wind as `ddd/ffGgg` in the source's unit, T, Td, RH, QNH, the 3 h change, rain. Colour only on the wind column and only against the source's `wind_limit`. Option `rows` (default 12) |
| `wind_limits` | the limit band of the source's `wind_limit` option on a fixed scale: warn and alarm levels, a marker for the value, the statistic named in the title and the state with the time it started (`WARN 38 km/h since 07:40`) |
| `wind_components` | head or tail wind and crosswind (left or right) for one orientation, for the 2-minute mean and the 10-minute maximum gust, drawn runway-relative. Options: `axis` (degrees **true**; runway headings are magnetic, convert them), `label`, `cross_limit`, `tail_limit` (amber when reached), all in the source's wind unit |

All six take the option `pixels: auto|off` (`off`: always text).

They also take the [display units](weather-widgets.md#display-units) that apply to them. The coded values keep their
codes: `station_plot` converts only the temperatures (pressure stays coded in hPa, the barb in knots), and `metar_line`
keeps deg C, knots and `Q` in hPa, except that `wind_unit: ms` gives the `MPS` group and `pressure_unit: inhg` the `A`
group, as on the weather page. `wind_components` limits stay in the source's wind unit.

For a whole screen drawn like the mockup instead of separate boxes use the weather scene, style `pro` (`docs/weather.md`).

## Which source offers which panel

The panels read the weather data contract ([weather-contract.md](weather-contract.md)), so they are not tied to one
plugin; a source offers the panels its declared `weather_fields` can feed:

| Source | Panels |
|---|---|
| `weatherflow` | all six (it keeps the 2-minute and 10-minute wind statistics, the WMO tendency code, the hourly history and the `wind_limit` option) |
| `weather` (Open-Meteo), `homeassistant` (`weather_entity`), `rtl433` (a station marked `weather`), `mqtt_topic` (option `weather`) | `station_plot`, `metar_line`, `wind_components` |

Without the Tempest's wind statistics the main wind number is the contract `wind` over the source's own
`wind_period` (labelled `mean`, or `10-min mean` when the source says so) and the gust is `wind_gust` (labelled
`gust`); a field a source does not have is `---`. A wind of unknown direction is `---`, never `CALM`, and a wind in a
unit the panels do not know is not taken as knots (`/////KT`).

## Wind limits and the problem model

`wind_limits` only shows a limit; the limit is an option of the source, so that crossing it is an ordinary problem:

```yaml
- id: wf
  type: weatherflow
  history_hours: 24
  wind_limit: {statistic: gust_10m, warn: 40, alarm: 60, hold: 10}   # km/h, the source's wind unit
```

`statistic` is `mean_2m`, `mean_10m`, `gust_10m` (the 10-minute maximum) or `rapid_3s`. The item `wind_limit` is `ok`,
`warn` or `crit` (mapping `severity.wind_warn` and `wind_alarm`), flashes, can be acknowledged and goes through alert
rules like any other. A level rises at once; it falls after the value stayed under it for `hold` minutes.

## The rules the panels follow

- Every number has its unit and its statistic (`2m` mean, `G10m` gust). The observation time and its age are on the
  page (`obs 14:52:10, 10 s`, in steps of ten seconds so a picture is not redrawn every second).
- Stale data is **blanked to `---`**, never shown as if live: a stale or offline station shows `---` in the pictures and
  in the text (the hourly history rows keep their own times).
- Colour means a threshold state only: neutral for normal values, amber at warn, red at alarm, grey for unknown.
  The temperature, dew point, pressure and rain lines have a fixed identity colour that is not a state.
- Scales are fixed (steps of 5, 1-2-5 for wind and rain); nothing stretches to the data.
- Derived values are marked (`derived` next to the tendency code, the station plot's present weather, the components).
- The pictures use the display's text colours (`PixelEnv`), so a theme applies.

Everything is computed from the facts of the source (`wx.get` of the weather data contract, plus the wind statistics and
`obs_history` of `weatherflow`); nothing is requested from anywhere. Not built: cloud cover, visibility and a skew-T (a
surface station has none), a day/night mode, a meteogram and observation table for sources without a history, and
the `wind_limit` option on sources other than `weatherflow`.
