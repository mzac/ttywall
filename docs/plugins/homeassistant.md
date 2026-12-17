# Home Assistant plugin (`homeassistant`)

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
  the four registry-updated events, the registry list commands, one `history/history_during_period` read at start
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
| `unavailable_after` | number | `120` | **Unavailable after.** Seconds an alert entity may be unavailable before it is a problem (s) |
| `thresholds` | list of text |  | **Thresholds.** One per line: 'sensor.rack_temp > 35 crit', 'sensor.*_humidity < 20 warn' |
| `battery_low` | number | `15` | **Battery low.** Percent below which a labelled battery is an info item (%) |
| `updates` | boolean | `true` | **Show pending updates.** update.* entities that are on become info items |
| `presence` | boolean | `false` | **Collect presence.** person.* states for the presence widget (visitors can see the monitor) |
| `weather_entity` | string |  | **Weather entity.** weather.* entity id |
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

Item keys are `entity/<entity_id>` and `update/<entity_id>`, stable across restarts.

## Widgets

Name them `<instance id>.<widget>` in a page. All render from 40x8.

| Widget | Shows | Options |
|---|---|---|
| `entities` | Name, value, unit, sparkline, grouped by area. `--` and the age for unavailable ones. | `group` (`area`/`none`), `label`, `area`, `entities`, `spark`, `max` |
| `tiles` | Big-value tiles with a sparkline. | `entities`, `label`, `area`, `max` |
| `climate` | Per area: temperature, humidity, setpoint, HVAC action (from `climate.*` and temperature/humidity sensors in that area). | `area` |
| `weather` | Now, next hours, next days of `weather_entity`. | `entity` |
| `energy` | Power now, energy today, solar, grid, battery from the `energy` sensors. | none |
| `presence` | `person.*` and occupancy sensors. **Off** unless `presence: true` (a monitor is visible to visitors). | none |
| `updates` | Pending updates. | none |
| `problems` | This source's problem list. | `max` |

Numbers use the display precision from the entity registry when set. Binary sensors show the word that fits their
device class (`door` on = `open`, `moisture` on = `wet`), never just `on`.

## Privacy and rate

Only state, unit, name, area, device class and the attributes you list in `attributes` are kept; location,
cameras and media artwork are never fetched. Updates arrive by push (under a second); the plugin publishes at most
four snapshots a second. It sends a ping when the connection is quiet and treats three silent intervals-thirds as a
hung connection (it then fails and reconnects with back-off). The forecast is read every `weather_interval`
(30 min), the history once at start.
