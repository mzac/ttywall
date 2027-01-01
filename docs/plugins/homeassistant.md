# Home Assistant plugin (`homeassistant`)

![Weather page](../images/weather.webp)

Shows what Home Assistant already knows on a ttywall screen, and turns problems in it into flashing boxes. One
WebSocket connection, two roles, read-only.

- **Problems**: entities you mark with an alert label that stay unavailable, problem-class binary sensors that
  are on, values past thresholds, low batteries.
- **Display**: entities you mark with a display label (or list by id or glob) shown by the widgets: values,
  sparklines, climate per area, weather and forecast, energy, presence (off by default), pending updates.

You choose entities in Home Assistant's own interface, not in ttywall: add the label `ttywall` to what should be
shown and `ttywall-alert` to what should count as a problem (an entity can have both). Area and name come from
Home Assistant.

## The account to create

Create a dedicated user in Home Assistant (Settings, People, Users) and a **long-lived access token** for it
(Profile, Security). Enter the token in ttywall as the `token` secret.

- The plugin only reads: it sends `subscribe_entities` (limited to the selected entity ids), `subscribe_events` for
  the four registry-updated events (and `timer.finished` when `timer_bell` is set; to our knowledge Home Assistant allows
  that one only to administrators, so for the recommended non-administrator user it is refused and timers ring on their active ->
  idle change at the end, which needs the clocks of both hosts within 5 s), the registry list commands, the `history/history_during_period` reads at start
  (selected numeric sensors, last few hours, no attributes) and `weather.get_forecasts`, which changes nothing.
  It never calls any other service.
- Home Assistant has no practical per-entity read limits: the token can read **every** state. Treat it as sensitive;
  it lives encrypted in ttywall's settings (or in a mounted file) and is never logged or shown.
- Use a **non-administrator** user (design 1.1). The registry list commands (`config/*_registry/list`, which carry
  labels and areas) are, to our knowledge, readable by any authenticated user; the write commands next to them
  are admin-only, and the plugin never sends those. This has not been checked against every Home Assistant
  version (VERIFY on yours with the "Test" button: it reports "registries not readable by this user" when they
  are refused). If they are refused, the plugin logs a warning and falls back to the ids listed in the `entities`
  option (no globs, no labels, no areas). Do not make the account an administrator to work around it: the token
  would then be an administrator's token.
- Connection: `url` is the same address you open in a browser (`http://homeassistant.example.com:8123`); `ws://` is
  derived. Behind TLS with a private CA give `ca_file`; avoid `verify: false`.
- As a Home Assistant app the plugin can later default to the Supervisor's token and URL; that wiring is the
  responsibility of the app mode, not of this plugin.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Home Assistant URL.** http(s)://host:8123 (the WebSocket address is derived from it) |
| `supervisor` | boolean | `false` | **Use the Supervisor's proxy.** Home Assistant app only, and only when the app option 'homeassistant_via_supervisor' is on: connect through the Supervisor with no token of your own (broad access; the plugin stays read-only). The URL is then ignored *Advanced.* |
| `display_label` | string | `"ttywall"` | **Display label.** Entities with this label are shown by the widgets |
| `alert_label` | string | `"ttywall-alert"` | **Alert label.** Entities with this label count as problems when they fail |
| `entities` | list of text |  | **Extra entities.** Entity ids or globs (sensor.*_temperature) to show, besides the label |
| `strip_entities` | list of text |  | **Strip entities.** Up to 4 sensor entity ids for the core strip widget, such as the battery level and the runtime of a UPS: shown as '100% 1h'. A glob (sensor.ups_*) expands in sorted order; 4 in all |
| `unavailable_after` | number | `120` | **Unavailable after.** Seconds an alert entity may be unavailable before it is a problem (s) |
| `thresholds` | list of text |  | **Thresholds.** One per line: 'sensor.rack_temp > 35 crit', 'sensor.*_humidity < 20 warn' |
| `battery_low` | number | `15` | **Battery low.** Percent below which a labelled battery is an info item (%) |
| `updates` | boolean | `true` | **Show pending updates.** update.* entities that are on become info items |
| `presence` | boolean | `false` | **Collect presence.** person.* states for the presence widget (visitors can see the monitor) |
| `timer_bell` | boolean | `false` | **Ring the bell when a timer finishes.** timer.* entities shown through the timer widgets (from: this source) ring the console bell of displays that have a bell setting when they run out (not when cancelled; quiet hours and mute apply). Uses Home Assistant's timer.finished event when this user may subscribe to it (administrators only); a timer seen going from active to idle at its end rings too |
| `timer_bell_entities` | list of text |  | **Only these timers ring.** timer.* entity ids; empty: every timer of this source (with Ring the bell when a timer finishes) *Advanced.* |
| `weather_entity` | string |  | **Weather entity.** weather.* entity id |
| `weather_sensors` | group |  | **Weather sensors.** Optional sensor entities (a station integrated in Home Assistant: Ecowitt, Davis, Netatmo, Ambient ...) for fields of the weather data contract; a sensor wins over the weather entity's attribute. Units come from the sensor's unit_of_measurement *Advanced.* |
| `weather_sensors.temperature` | string |  | **Temperature.** |
| `weather_sensors.feels_like` | string |  | **Feels like.** |
| `weather_sensors.dew_point` | string |  | **Dew point.** |
| `weather_sensors.humidity` | string |  | **Humidity.** |
| `weather_sensors.pressure` | string |  | **Pressure (sea level).** |
| `weather_sensors.pressure_station` | string |  | **Pressure (station).** |
| `weather_sensors.wind` | string |  | **Wind speed.** |
| `weather_sensors.wind_gust` | string |  | **Wind gust.** |
| `weather_sensors.wind_lull` | string |  | **Wind lull.** |
| `weather_sensors.wind_dir` | string |  | **Wind direction.** |
| `weather_sensors.rain_rate` | string |  | **Rain rate.** |
| `weather_sensors.rain_today` | string |  | **Rain today.** |
| `weather_sensors.rain_yesterday` | string |  | **Rain yesterday.** |
| `weather_sensors.rain_month` | string |  | **Rain this month.** |
| `weather_sensors.rain_year` | string |  | **Rain this year.** |
| `weather_sensors.uv` | string |  | **UV index.** |
| `weather_sensors.solar` | string |  | **Solar radiation.** |
| `weather_sensors.illuminance` | string |  | **Illuminance.** |
| `weather_sensors.lightning_count` | string |  | **Lightning strikes (last hour).** |
| `weather_sensors.lightning_dist` | string |  | **Lightning distance.** |
| `weather_sensors.visibility` | string |  | **Visibility.** |
| `weather_sensors.cloud_cover` | string |  | **Cloud cover.** |
| `weather_interval` | integer | `1800` | **Forecast interval.** (s) *Advanced.* |
| `energy` | group |  | **Energy sensors.** |
| `energy.power` | string |  | **Power now.** |
| `energy.today` | string |  | **Energy today.** |
| `energy.solar` | string |  | **Solar power.** |
| `energy.battery` | string |  | **Battery level.** |
| `energy.grid` | string |  | **Grid power.** |
| `history_hours` | number | `3` | **Sparkline history.** Hours read once at start to fill sparklines (0 = off) (h) *Advanced.* |
| `attributes` | list of text |  | **Extra attributes.** Attribute names to keep as facts; all others are dropped *Advanced.* |
| `severity` | group |  | **Severity overrides.** *Advanced.* |
| `severity.unavailable` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Unavailable too long.** |
| `severity.binary_problem` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Problem-class sensor on.** |
| `severity.battery` | `ok` / `info` / `warn` / `crit` | `"info"` | **Battery low.** |
| `severity.update` | `ok` / `info` / `warn` / `crit` | `"info"` | **Update available.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Long-lived access token of a dedicated user | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

Thresholds are one line each: `<entity or glob> <|<=|>|>= <number> warn|crit`. Example:
`sensor.rack_temperature > 35 crit`, `sensor.*_humidity < 20 warn`. When several lines match, the worst applies.
A bad line makes the source `failed` with the line named. Globs match entities in Home Assistant's entity
registry (entities without a unique id must be listed by id).

## What counts as a problem

Only entities with the alert label (or matched by a threshold) are checked.

| Condition | Severity | Notes |
|---|---|---|
| Entity `unavailable` or `unknown` for longer than `unavailable_after` (default 120 s) | warn | The item exists (as `ok`) until then. Overridable with `severity.unavailable`. |
| `binary_sensor` with device class `problem`, `moisture`, `smoke`, `gas`, `safety`, `tamper` or `carbon_monoxide` that is `on` | crit | `severity.binary_problem`. Shown as `wet`, `smoke`, ... |
| A numeric entity past a threshold line | warn or crit as written | Crit wins over warn. |
| Battery sensor below `battery_low` (default 15 %), or a battery binary sensor `on` | info | Not a problem; `severity.battery`. |
| `update.*` entity that is `on` | info | When `updates` is true; `severity.update`. Not a problem. |
| Websocket down | the source becomes `failed`/`stale` | Old values stay, marked with their age. |

Item keys are `entity/<entity_id>` and `update/<entity_id>`, stable across restarts. A threshold item has no time from Home Assistant, so its "since" is when ttywall first saw that severity; that time is kept in the runtime state and survives a ttywall restart.

## Widgets

Name them `<instance id>.<widget>` in a page. All render from 40x8. A box's title tag (`1 warn`) counts only the
problems of the entities that box shows (`entities`, `tiles`, `climate`, `updates`); `weather` and `energy` have no
problem items, so they show `ok` unless the source itself is stale or failed. Sparklines never stretch noise: a
series that moves less than its unit's floor (5 W, 1 °C, 5 %, ...) or 5 % of its size is drawn flat (`min_span`
sets the floor), and one with fewer than 5 samples is not drawn.

In the page editor the options `entities`, `label`, `area`, `exclude_areas` and (weather) `entity` have a **Choose from the list...** button: it reads the entities, labels or areas from this source (read-only, the same lookup as the source form's pickers) and fills the option. It needs the source to be saved and reachable; a failure shows the redacted message and the option stays free text.

| Widget | Shows | Options |
|---|---|---|
| `entities` | Name, value, unit, sparkline, grouped by area (not grouped when `entities` is given: the configured order is kept). `--` and the age for unavailable ones, `+N more` when rows do not fit. Timestamp sensors (device class `timestamp`) show local time (`in 3h`, `5 min ago`, `Jan 16 07:31`). | `group` (`area`/`none`), `label`, `area`, `entities` (ids, in order), `names` (`{entity_id: label}`), `spark`, `min_span`, `max` |
| `tiles` | Value tiles that fill the box (the grid of columns, each at least `tile_width` wide, that gives the biggest tiles; rows grow and spread over the box); a tile five rows tall or more (`size: big`: four) draws the value in big digits, one size for every tile, with the history below; `size: small` never does. Names lose the words every tile starts with (a station serial) unless renamed with `names`. `+N more` when tiles do not fit. | `entities` (ids, in order), `names` (`{entity_id: label}`), `label`, `area`, `max`, `size` (`auto`/`small`/`big`), `min_span`, `tile_width` (default 22) |
| `climate` | Per area: temperature, humidity, setpoint, HVAC action. A `climate.*` entity wins; a temperature sensor counts when its device class is `temperature` and its id or name does not say disk, cpu, battery, fridge and the like. Areas Outside, Outdoor(s), Garden and Yard are left out unless `exclude_areas` says otherwise. Columns with nothing in any row are hidden. | `area`, `exclude_areas` (list; `[]` shows every area) |
| `weather` | Now, next hours, next days of `weather_entity`; times are in the displays' time zone (`general.timezone`). | `entity` |
| `station_plot`, `metar_line`, `wind_components` | from `weather_entity`: the professional panels of the weather data contract (pixel boxes on graphics displays, text elsewhere): [docs/weather-pro.md](../weather-pro.md). Without a history or a wind limit here, the meteogram, observation table and wind limit panels are not offered. | `wind_components`: `axis` (required), `label`, `cross_limit`, `tail_limit`; all: `pixels` |
| `energy` | Power now, energy today, solar, grid, battery from the `energy` sensors. With only `power` set: the power in big digits, its history and the recent peak. | `min_span` (sparkline floor) |
| `presence` | `person.*` and occupancy sensors. **Off** unless `presence: true` (a monitor is visible to visitors). | none |
| `updates` | Pending updates. | none |
| `problems` | This source's problem list. | `max` |

Numbers use the display precision from the entity registry when set. Binary sensors show the word that fits their
device class (`door` on = `open`, `moisture` on = `wet`), never just `on`.

## Camera pictures

`camera.*` entities can be shown on **camera pages** of displays in graphics mode (`graphics: {scene: cameras,
cameras: [{source: ha, camera: camera.driveway}]}`, see [camera.md](camera.md#a-camera-page)). The plugin reads
`GET /api/camera_proxy/<entity_id>` (read-only) with the same token (or the Supervisor's proxy in the app), one
picture every interval of the page (at least 1 s: a 4K camera needs about half a second per snapshot). Only the
entity ids `camera.<name>` are accepted. Pictures follow the rules of [camera.md](camera.md#privacy-in-one-place): in
memory only, fetched only while a display shows them, never in the web interface. The camera's name as Home Assistant shows it, built from the entity and device registries (the friendly name from the states when the registries cannot be read), is the
caption when the entity is selected by the label or `entities` (otherwise the id is used; the page's `label` overrides
both). A camera with no registry entry (for example one defined in YAML without a `unique_id`) that a page shows is captioned with its friendly name, read from that entity's own state (`GET /api/states/<entity_id>`, never a full dump; re-read every 10 minutes while a page shows it, so a rename follows); the id is used only if it has none. No new option. A camera can also be a **box** on an ordinary text page: widget `<source>.camera` with
option `camera: camera.driveway` ([camera.md](camera.md#a-camera-box-on-a-text-page)).

## Privacy and rate

Only state, unit, name, area, device class and the attributes you list in `attributes` are kept; location,
cameras and media artwork are never fetched. Updates arrive by push (under a second); the plugin publishes at most
four snapshots a second. It sends a ping when the connection is quiet and treats three silent intervals-thirds as a
hung connection (it then fails and reconnects with back-off). The forecast is read every `weather_interval`
(30 min), the history at start.

For a selected `media_player` entity the title, artist, album, duration and position are kept too, for the
[`nowplaying`](nowplaying.md) source; never its `entity_picture`.

## Weather data contract

This source fills the shared weather facts described in [weather-contract.md](../weather-contract.md) (the fields it fills are its `weather_fields`), so the core `wind`, `trend` and `forecast` widgets and the weather pages work with it.

Besides the `weather_entity`, `weather_sensors` maps sensor entities to contract fields, so a station that Home
Assistant integrates (Ecowitt, Davis, Netatmo, Ambient, ...) feeds the weather pages with its own readings:

```yaml
weather_entity: weather.home
weather_sensors:
  temperature: sensor.station_temperature
  humidity: sensor.station_humidity
  wind: sensor.station_wind_speed
  wind_gust: sensor.station_wind_gust
  wind_dir: sensor.station_wind_direction
  rain_rate: sensor.station_rain_rate
  rain_today: sensor.station_rain_today
```

A sensor's value wins over the weather entity's attribute; the unit is the sensor's `unit_of_measurement` (`mm/h`
counts as the rain unit `mm`). Values are never converted in the source: within one unit group (temperatures, wind
speeds, pressures, rain, distances) the first sensor sets the unit and a sensor in another unit is left out; when the
sensors' unit differs from the weather entity's, the entity's values of that group (and its forecast, for temperature
and rain) are left out. A sensor that is unavailable or not a number leaves its field empty (`---`).

With a `pressure` (or else `pressure_station`) sensor mapped, the source also fills `pressure_trend` (the change over
3 hours) and `pressure_tendency` (WMO code): it reads that sensor's last 3 hours from the recorder at start and follows
its states from then on. Both stay empty when the recorder does not reach back 3 hours.
