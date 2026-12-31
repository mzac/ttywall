# WeatherFlow Tempest plugin (`weatherflow`)

![Weather page](../images/weather.webp)

Shows a WeatherFlow Tempest weather station (or an older AIR + SKY pair) without any cloud account and without Home
Assistant in between: the hub broadcasts every observation as JSON over UDP on the local network, and ttywall listens.
Temperature, humidity, pressure and its 3-hour trend, wind (live every 3 seconds, plus gust and lull), rain today, UV,
solar radiation, lightning, and the station's own health (battery, signal, failed sensors).

Read-only in the strictest sense: the source **only listens**. It never sends a packet, not to the hub and not to
anyone else, and it opens no connection. Only the latest values and a short history are kept in memory; the one thing
saved is the day's rain total (in the runtime state, so a restart keeps it).

## What it needs

No account, no token (in the default mode). The hub (the Tempest "Hub" or the older "Hub") broadcasts to the local network on **UDP port
50222**; the format is WeatherFlow's "Tempest UDP Reference" (firmware v171 and later). ttywall must be on the same
layer-2 network as the hub and able to receive broadcasts:

- **Docker**: a broadcast does not cross into the default bridge network, and publishing `50222/udp` does not help.
  Best: run the built-in relay next to ttywall, `deploy/docker/compose.weatherflow.yml` (a second container of the same
  image with host networking running `ttywall relay udp --listen 0.0.0.0:50222 --to 127.0.0.1:50223`; ttywall
  publishes `127.0.0.1:50223:50222/udp`; docs/docker.md). Or `network_mode: host` for ttywall itself (the web
  interface then listens on the host's ports 8080 and 8443), or a macvlan/ipvlan network.
- **Kubernetes**: the chart value `hostNetwork: true` (off by default; the namespace must allow it, Pod Security
  `restricted` forbids it), docs/kubernetes.md.
- **Home Assistant app**: apps cannot see LAN broadcasts. Run a relay on a host on the station's network and send the
  packets to the app's optional port 50222/udp (docs/home-assistant.md).
- **A relay anywhere**: `ttywall relay udp --listen 0.0.0.0:50222 --to <host>:<port>` (the same image or an installed
  ttywall; needs no configuration), or any UDP forwarder, for example
  `socat -u UDP4-RECV:50222,reuseaddr UDP4-SENDTO:ttywall.example.net:50222`. Set the source's `port` to the port the
  relay sends to (the relay's packets are unicast, the source accepts them the same way).

When nothing arrives, the source does not fail silently: after `stale_minutes` the station item says "no packets
received on UDP 50222; the hub broadcasts to the local network, so a container needs host networking", and the
source is marked stale. The **Test** button waits up to 8 seconds for one Tempest packet and says so.

Another program on the same host listening on 50222 (Home Assistant's WeatherFlow integration, for example) can run
at the same time: the socket is opened with `SO_REUSEADDR`, and every listener gets each broadcast.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `mode` | `udp` / `api` / `both` | `"udp"` | **Data from.** udp: the hub's local broadcasts (default). both: UDP live, plus the Tempest cloud for history after a restart and the forecast (needs the token). api: cloud only, no UDP (Kubernetes, another subnet, a remote site) |
| `station` | string |  | **Cloud station.** Name or id of the station when the token has several (modes api and both). Empty: the only one, or the one whose serial matches |
| `name` | string |  | **Station name.** Shown on the widgets. Empty: the serial number |
| `port` | integer | `50222` | **UDP port.** The hub broadcasts to 50222. Another port when a relay forwards the packets |
| `bind` | string | `"0.0.0.0"` | **Bind address.** Address to listen on; 0.0.0.0 for every interface |
| `serials` | list of text |  | **Serial numbers.** One per line (ST-..., AR-..., SK-... or the hub HB-...). Empty: the first hub heard is used |
| `units` | `metric` / `imperial` | `"metric"` | **Units.** metric: C, km/h, mm, hPa. imperial: F, mph, inch, inHg |
| `wind_unit` | `kmh` / `ms` / `mph` / `kn` |  | **Wind speed unit.** Empty: km/h (metric) or mph (imperial) |
| `elevation` | number |  | **Station elevation (m).** Metres above sea level; gives the sea-level pressure and its trend. Empty: the station pressure (m) |
| `timezone` | string |  | **Time zone.** Where the day's rain total restarts at midnight and the zone of the times shown. Empty: the cloud station's zone (modes api and both), else the server's zone |
| `latitude` | number |  | **Latitude.** Degrees, north positive. With the longitude: sunrise, sunset, day length and the sun's height, computed here (never shown or sent anywhere). Empty: no sun facts (deg) |
| `longitude` | number |  | **Longitude.** Degrees, east positive (deg) |
| `stale_minutes` | integer | `5` | **Offline after.** Minutes without a packet before the station is offline and the data stale (min) |
| `history_hours` | integer | `6` | **History shown.** Hours the history widget shows (kept in memory) (h) |
| `lightning_km` | number | `10` | **Lightning distance.** A strike closer than this is a problem (km) (km) |
| `lightning_minutes` | integer | `30` | **Lightning stays.** Minutes a close strike stays a problem (min) |
| `low_battery_v` | number | `2.4` | **Low battery.** Battery voltage below this is a problem (Tempest: 2.4 V) (V) *Advanced.* |
| `wind_limit` | group |  | **Wind limit.** A warn and an alarm level on one wind statistic (a crane, a gate, an awning). Crossing a level is a problem, so it flashes and can be acknowledged. Levels are in the wind speed unit above *Advanced.* |
| `wind_limit.statistic` | `mean_2m` / `mean_10m` / `gust_10m` / `rapid_3s` | `"gust_10m"` | **Statistic.** mean_2m, mean_10m, gust_10m (the 10-minute maximum) or rapid_3s |
| `wind_limit.warn` | number |  | **Warn at.** |
| `wind_limit.alarm` | number |  | **Alarm at.** |
| `wind_limit.hold` | integer | `0` | **Hold.** Minutes the wind must stay under a level before it clears (min) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.offline` | `ok` / `info` / `warn` / `crit` | `"warn"` | **offline.** |
| `severity.sensor` | `ok` / `info` / `warn` / `crit` | `"warn"` | **sensor.** |
| `severity.battery` | `ok` / `info` / `warn` / `crit` | `"warn"` | **battery.** |
| `severity.lightning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **lightning.** |
| `severity.wind_warn` | `ok` / `info` / `warn` / `crit` | `"warn"` | **wind warn.** |
| `severity.wind_alarm` | `ok` / `info` / `warn` / `crit` | `"crit"` | **wind alarm.** |
| `api_url` | string | `"https://swd.weatherflow.com/swd/rest"` | **Tempest REST URL.** Only for a relay or a test; the token is sent there *Advanced.* |
| `ws_url` | string | `"wss://ws.weatherflow.com/swd/data"` | **Tempest WebSocket URL.** Only for a relay or a test; the token is sent there *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Tempest personal access token (tempestwx.com > Settings > Data Authorizations). Only for mode api or both; write-only, sent only to WeatherFlow, never shown or logged | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

Several stations on one network: add one source per station and filter each with `serials` (the station's or the hub's
serial number, e.g. `ST-00000001` or `HB-00000001`). Without `serials` the source adopts the first hub it hears and
ignores the others (the fact `other_stations` counts them). An AIR and a SKY of one hub are one station: they share
the hub's serial, so they are read together.

Units: the wire data is metric. `units: imperial` shows F, mph, inch, inHg and miles; `wind_unit` picks m/s, km/h, mph
or knots independently. All facts and widgets use the chosen units; the unit names are facts too (`temp_unit`,
`wind_unit`, `rain_unit`, `pressure_unit`, `dist_unit`).

## What is parsed

| Message | Used for |
|---|---|
| `obs_st` (Tempest), `obs_air` + `obs_sky` (AIR, SKY) | temperature, humidity, station pressure, wind lull/average/gust/direction, illuminance, UV, solar radiation, rain in the interval, precipitation type, lightning count and average distance, battery, report interval |
| `rapid_wind` | instantaneous wind speed and direction (about every 3 seconds) |
| `evt_precip` | rain started |
| `evt_strike` | a lightning strike: distance and energy |
| `device_status` | signal strength, uptime, firmware, battery voltage, sensor status bits |
| `hub_status` | hub signal strength, uptime, firmware |

Datagrams are checked before use: more than 4 KiB, not JSON, an unknown type, a missing serial number, a missing or
short array, a time before the year 2000 or values outside plausible ranges are dropped and counted (fact `dropped`);
a null value (a failed sensor) stays empty and the widget shows `-`. Nothing in a packet reaches the screen except
numbers; serial numbers are limited to printable text.

## Derived values

- **Sea-level pressure** from the station pressure, the temperature and the `elevation` option (hypsometric formula).
  Without `elevation` the pressure is the station pressure (fact `sea_level` says which).
- **Pressure trend** over 3 hours from the in-memory history, with at least 90 minutes of it (scaled to 3 hours):
  `rising`, `falling` or `steady` (less than 1 hPa), with the change as `pressure_trend`. Nothing before there is
  enough history; a restart starts the history again.
- **Feels like**: heat index (NWS) from 26.7 C with 40 % humidity or more, wind chill (Environment Canada) at 10 C or
  less with wind above 4.8 km/h, the plain temperature in between. **Dew point**: Magnus formula.
- **Rain today**: the sum of the observations since local midnight (`timezone`, else the cloud station's zone, else the server's zone), a repeated
  observation is not counted twice, the total restarts at midnight even when no packet arrives, and it survives a
  restart of ttywall within the same day.
- **Lightning in the last hour** (and 3 hours): the count of the observations plus strike events newer than the last observation.
- **Wind statistics** from the rapid wind samples (every 3 s, 10 minutes kept): 2-minute and 10-minute mean, the
  10-minute minimum and maximum, the circular range of the direction and the variable flag by the ICAO METAR rule (a swing
  of 60 degrees or more in 10 minutes; calm, under 1 kt, is never variable, a steady light wind neither). The text is
  `VRB` under 3 kt or with a swing of 180 degrees or more, else the extremes clockwise (`200V260`). The 2-minute
  direction is left out when calm (under 1 kt).
- **Pressure tendency**: the 3 hour change in the shipping forecast's words (steady under 0.1 hPa, slowly to 1.5, plain
  to 3.5, quickly to 6, very rapidly above) and the WMO code 0-8 (code table 0200) from the pressure 3 h ago, 1.5 h
  ago and now. The code needs history around both moments (15 minutes either side).
- **Rain**: rate from the last observation (scaled to an hour; 0 when not raining), classed by the AMS bands (light to
  2.5 mm/h, moderate to 7.6, heavy to 50, violent above); hourly sums, today, yesterday, this month, this year.
- **High and low** of the temperature and the sea-level pressure since local midnight, with their times; temperature
  change over the last hour and over 24 hours.
- **Sun** with `latitude` and `longitude` (NOAA solar equations, computed here, the position is never put in a fact or
  sent anywhere): sunrise, sunset, day length and its change from yesterday, daylight left and the sun's height.
  In `api` and `both` mode, with `latitude` and `longitude` empty, the position of the cloud station (from the station
  list) is used the same way: kept in memory only, never shown, logged, saved or exported; the options win when set.
  **Peak sun hours** (`sun_hours`) integrate the solar radiation since midnight and need no position.
- **Kept across restarts**: the daily, monthly and yearly totals, the highs and lows, the hourly observation table
  (48 hours) and one temperature and pressure point every 10 minutes (26 hours) are saved in the plugin state, size
  capped (at most 56 KB, the oldest hours go first). The 10-minute wind samples and the strike list start empty again.
  Month and year totals count from the first day this source ran (or the state's), not from before.

## What counts as a problem

| Item | When | Default |
|---|---|---|
| `station` | no packet for `stale_minutes` (also when none ever arrived: with the host networking hint) | `warn` (`offline`) |
| `battery` | battery below `low_battery_v` (2.4 V) | `warn` |
| `sensor/<name>` | a failed sensor (lightning, pressure, temperature, humidity, wind, rain, light/UV): the station flags it in `sensor_status` AND the latest observation has no value for it (with AIR + SKY, the latest value from either device); or a depleted power booster. Flags with values present, and undocumented upper bits, are no problem (the station widget shows the bits raw, in hex: fact `sensor_raw`); lightning noise and disturbers are only notes (fact `sensor_notes`) | `warn` (`sensor`) |
| `lightning` | the last strike is closer than `lightning_km` and not older than `lightning_minutes` | `warn` |
| `wind_limit` | only with the `wind_limit` option: ok under `warn`, `warn` (`wind_warn`, default warn) at the warn level, `crit` (`wind_alarm`, default crit) at the alarm level, on the chosen statistic; a level falls after `hold` minutes below it. The widget `wind_limits` shows it | warn / crit |
| `rain` | rain started (`evt_precip`, 15 minutes) or the station reports precipitation | `info` |

`severity` maps `offline`, `sensor`, `battery`, `lightning`, `wind_warn` and `wind_alarm` to ok, info, warn or crit (ok hides the item). A healthy
station has one `ok` item. Packets from the station give the keep-alive; while no packet has arrived for
`stale_minutes` the source is stale and the last values stay on screen with their age.

## Facts

Named like the Open-Meteo `weather` source where the meaning is the same, so a page can use either: `temperature`,
`apparent`, `humidity`, `pressure`, `wind`, `wind_gust`, `wind_dir`, `precipitation`, `place`, `strip`, and the unit
facts (today's `high` and `low` of that source are `temp_high` and `temp_low` here, with their times). All are for the `value` widget (`{fact: temperature, source: wx}`).

| Fact | Meaning |
|---|---|
| `temperature`, `apparent`, `dew_point`, `humidity` | air temperature, feels like, dew point, relative humidity (%) |
| `pressure`, `pressure_station`, `pressure_trend`, `trend`, `sea_level` | pressure (sea level when `elevation` is set), the raw station pressure, change over 3 h, `rising`/`falling`/`steady`, whether `pressure` is reduced |
| `wind`, `wind_gust`, `wind_lull`, `wind_dir`, `wind_dir_text` | the last observation: average, gust, lull, direction in degrees and as a compass point |
| `wind_now`, `wind_now_dir`, `wind_now_text` | the latest `rapid_wind` sample |
| `wind_gust_history`, `wind_dir_hist` | 10 minutes of the fastest wind in 30-second steps; samples per compass point (N, NE, ... NW) |
| `precipitation`, `rain_today`, `precip_type`, `raining` | rain in the last interval, since midnight, `none`/`rain`/`hail`/`rain+hail`, raining now |
| `uv`, `illuminance`, `solar` | UV index, lux, W/m2 |
| `lightning_1h`, `lightning_dist`, `lightning_age` | strikes in the last hour, distance of the last one, minutes since |
| `battery`, `rssi`, `hub_rssi`, `uptime`, `hub_uptime`, `firmware`, `hub_firmware`, `sensors`, `sensor_notes`, `sensor_raw`, `station`, `hub` | station health (`sensors`: failed sensors or `ok`; `sensor_notes`: lightning noise/disturber; `sensor_raw`: undocumented `sensor_status` bits in hex, empty when none) |
| `wind_dir_history` | as `wind_history`, the direction per step (vector mean, `null` where it was calm or nothing was heard; memory only: empty after a restart until the hub has reported again, or refilled from the cloud history in `api`/`both` mode) |
| `temp_history`, `pressure_history`, `wind_history`, `rain_history` | up to 60 steps over `history_hours` (rain is the sum per step) |
| `temp_history_long`, `pressure_history_long`, `wind_history_long`, `wind_dir_history_long`, `rain_history_long`, `history_long_hours` | the same over up to 48 hours, one point per 10 minutes, all ending now and equally long (`history_long_hours` says how much they cover, less right after a start); the graphs of a weather page use them for the spans 12, 24 and 48 h ([weather.md](../weather.md)) |
| `wind_ms`, `wind_gust_ms`, `wind_lull_ms`, `wind_now_ms`, `beaufort` | the same speeds in m/s whatever `wind_unit` is, and the Beaufort number of the average (knot bands) |
| `wind_2min`, `wind_2min_dir`, `wind_2min_dir_text` | 2-minute mean speed and direction (direction absent when calm) |
| `wind_10min`, `wind_10min_max`, `wind_10min_min` | 10-minute mean, maximum and minimum of the rapid samples |
| `wind_dir_min`, `wind_dir_max`, `wind_dir_swing`, `wind_variable`, `wind_variable_text` | circular range of the 10-minute direction, its width, the METAR variable flag, `VRB` or `200V260` |
| `wind_dir_hist16`, `wind_dir_bands` | 16 compass sectors, samples in 10 minutes; and per sector four speed bands (Beaufort 0-2, 3-4, 5-6, 7+) |
| `trend_word`, `pressure_trend_hpa`, `pressure_3h_ago`, `pressure_change_3h`, `tendency_code` | `steady`, `rising slowly`, `falling`, `rising quickly`, ... ; the 3 h change always in hPa; the pressure 3 h ago and the change (display unit); WMO code 0-8 (absent without enough history) |
| `pressure_high`, `pressure_low` (+ `_time` `HH:MM`) | today's extremes of `pressure` |
| `temp_high`, `temp_low` (+ `_time` `HH:MM`) | today's extremes of the temperature (local midnight) |
| `temp_trend`, `temp_change_24h` | change over the last hour and against 24 hours ago (differences in the display unit) |
| `rain_rate`, `rain_rate_band`, `rain_1h` | rain per hour in `rain_unit`, `none`/`light`/`moderate`/`heavy`/`violent`, rain in the last hour |
| `rain_hourly_24h`, `rain_yesterday`, `rain_month`, `rain_year` | 24 hourly sums (oldest first, the last is the current hour); totals |
| `lightning_3h`, `lightning_today`, `lightning_month`, `lightning_last`, `lightning_last_ts` | strikes in 3 h, today, this month; time of the last strike (`YYYY-MM-DD HH:MM`, epoch) |
| `strikes`, `lightning_bands`, `lightning_band_edges` | strikes of the last 3 h as `[minutes ago, distance]`, newest first (at most 100); counts in the bands under 5, 5-10, 10-20, 20-40 km and beyond (edges in `dist_unit`) |
| `sunrise`, `sunset`, `solar_noon` (`HH:MM`), `sunrise_ts`, `sunset_ts`, `day_length`, `day_length_change`, `daylight_left`, `sun_altitude`, `sun_up`, `polar` | with `latitude` and `longitude`: times in the source's time zone, minutes, degrees; `polar` is `day` or `night` when the sun does not set or rise |
| `sun_hours` | peak sun hours so far today (kWh/m2) |
| `month`, `hemisphere` | month number and `north`/`south` (latitude sign; only with `latitude` and `longitude`): the inputs, with `pressure`, `pressure_trend_hpa` and `wind_dir`, for a Zambretti or Sager forecast word |
| `obs_history` | hourly rows of the last 48 hours, newest first (hours without an observation are left out; `partial` marks the hour in progress): `time`, `ts`, `temp`, `dew_point`, `humidity`, `pressure`, `wind`, `wind_gust`, `wind_dir`, `rain`, `uv`, `solar` |
| `wind_limit_level`, `wind_limit_stat`, `wind_limit_label`, `wind_limit_value`, `wind_limit_warn`, `wind_limit_alarm`, `wind_limit_hold`, `wind_limit_since` | with the `wind_limit` option: level 0 ok, 1 warn, 2 alarm of the chosen statistic, the statistic and its words, the value now, the levels, the hold in minutes, `HH:MM` the level started |
| `online`, `packets`, `dropped`, `other_stations`, `last_packet` | listener state |

## Widgets

| Widget | Shows |
|---|---|
| `<id>.now` | the temperature in big digits (from 56 columns and 7 rows, else one line), feels like, humidity, dew point, pressure and trend arrow, wind and gust, rain today and UV, lightning, a line when offline |
| `<id>.wind` | a compass with the marker on the side the wind comes from, speed, gust, lull and average, the 10-minute gust sparkline, a direction histogram |
| `<id>.history` | temperature, pressure, wind and rain over the last hours as sparklines |
| `<id>.station` | serial numbers, battery, signal, sensor status, uptime, firmware, age of the last packet |
| `<id>.meteogram`, `<id>.station_plot`, `<id>.metar_line`, `<id>.obs_table`, `<id>.wind_limits`, `<id>.wind_components` | the professional panels (pixel boxes on graphics displays, text everywhere): [docs/weather-pro.md](../weather-pro.md). Set `history_hours: 24` for the meteogram |

The first four render from 40x8 and are text on every display; the professional panels draw pixels on graphics displays and the same views as text elsewhere. A wind compass as pixels is not built.

## The Tempest cloud API (optional, `mode: both` or `api`)

The default, `mode: udp`, is everything above: no account, nothing leaves your network. With a personal access token the
source can also use WeatherFlow's cloud API (issue #608):

| Mode | Live data | The cloud adds |
|---|---|---|
| `udp` (default) | the hub's broadcasts | nothing, no request is ever made |
| `both` | the hub's broadcasts | history after a start or a gap, the station's forecast |
| `api` | the cloud's WebSocket (no UDP socket is opened) | the same: for Kubernetes, another subnet or a remote site where broadcasts cannot reach the server |

- **History backfill.** At the start (from the last observation saved in the runtime state, at most 48 hours back; the
  whole 48 hours while hour rows are missing in that window, e.g. a state saved before the hourly table existed: rows the
  saved state already counted then only fill the missing hour rows and the series, never the totals or the high and low
  again, and hours that have a row stay as they are) and
  after a gap of more than 10 minutes between observations, one request fetches the missing 1-minute observations and
  feeds them through the normal path as *historic* rows: the history graphs, the meteogram, today's high and low, hour
  rows, the 3-hour pressure trend and today's rain and lightning count are complete after a restart. Historic rows
  raise no event, no lightning item and no rain item, and never make a problem. Rain yesterday is taken from the rows
  of yesterday when the state has none. The cloud rounds its rows to the minute: a cloud row within 30 seconds of an
  observation already taken (from UDP) is the same one and is skipped, so its rain counts once.
- **Forecast.** Every 30 minutes `better_forecast` fills the contract fields `hourly` (48 hours), `daily` (10 days),
  `condition` and `condition_code` (icons mapped to the contract's codes), converted to the source's units, and the fact
  `forecast_credit: Tempest`. The weather scene's forecast cards fill from this source, used as the page's `forecast:`
  source or as its own source, with a small "Tempest" note when the page sets no `forecast_label`. No location secret
  is needed. A forecast that could not be renewed for 6 hours is dropped instead of shown. Not filled: the amount of
  rain of a forecast day.
- **WebSocket (`api` mode).** `listen_start` and `listen_rapid_start` for the station's Tempest device: observations
  about every minute, the 3-second wind, strikes and rain-start events, with a few seconds of cloud latency. It
  reconnects with back-off (5 s up to 5 min) and backfills a gap. Without internet or when the cloud is down the data
  goes stale like a silent hub does.
- **Station.** Found with `/stations` at the start and every 6 hours: the only station of the token, else the option
  `station` (name or id), else the one whose device serial number is in `serials` or was heard on UDP. Only the Tempest
  (`ST`) device is used; an AIR + SKY pair is UDP only. Ids stay in memory. With `timezone` empty, the station's own
  time zone from `/stations` is used (where the day starts, and the times shown). It is kept in the plugin state, so
  after a restart the day is read in the right zone before the cloud has answered. When no zone is saved yet, no day is
  rolled over and packets are kept back until the cloud answers or fails (at most a minute). If it fails, the server's
  zone is used; when the station's zone replaces it later the running day keeps its totals. Set `elevation`
  (sea-level pressure) yourself: it is not taken from the cloud.
- **Failures.** A rejected token (401/403) makes the source `auth_failed` (re-enter the token). 429, 5xx, timeouts: an
  item "Tempest cloud" (info) with the reason, retried with back-off up to 5 minutes; in `both` mode the UDP data keeps
  flowing and only the forecast goes stale. The facts `api_ok`, `api_error`, `forecast_ts` and `backfilled` show the state.

### Token, privacy, read-only

Create the token at tempestwx.com > Settings > Data Authorizations > Create Token and store it in the source's
`token` field (write-only; or `token_file`/`token_env`). The API takes it only as the query parameter `token=`, so
ttywall removes it from every error text, log line, Test result, fact and item. WeatherFlow does not say a token is
read-only, so ttywall limits itself: only GET of `/stations`, `/stations/{id}`, `/observations/station/{id}`,
`/observations/device/{id}` and `/better_forecast` (anything else is refused in code), and only `listen_*` messages on
the WebSocket. The token, station and device ids are sent only to WeatherFlow (`swd.weatherflow.com`,
`ws.weatherflow.com`); the advanced options `api_url` and `ws_url` exist for a relay or a test and receive the token
too. WeatherFlow allows personal use of your own station's data; rebroadcast needs a Tempest credit (the note on the
forecast cards). The full terms are WeatherFlow's (got.wf/terms).

## Request rate

`udp`: none, nothing is requested. About 20 datagrams a minute arrive (a wind sample every 3 seconds, an observation
every minute, status every 10 to 15 minutes); the source publishes at most once a second.

`both` and `api`: about 3 requests per hour (a forecast every 30 minutes, the stations every 6 hours) plus one
backfill request at the start and after each gap; `api` adds one WebSocket connection. WeatherFlow publishes no
numbers for its limits; this stays far below any personal-use limit.

## The account to create

`udp`: none, there is nothing to log in to. The only requirement is network reachability of the hub's broadcast (above); the
hub needs no configuration (UDP broadcast is on by default).

`both` and `api`: a free Tempest account that owns the station, and a personal access token (see above).

## Weather data contract

This source fills the shared weather facts described in [weather-contract.md](../weather-contract.md) (the fields it fills are its `weather_fields`), so the core `wind`, `trend` and `forecast` widgets and the weather pages work with it.
