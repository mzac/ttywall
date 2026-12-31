# Energy plugin (`energy`)

![Energy page](../images/energy.webp)

Solar, battery and grid power flow on the wall: a flow diagram (solar on top, grid, house and battery below, arrows
with the power between them), bars of today's energy, and problems for a battery that runs low or a grid outage.

The first version has **no connection of its own**. It reads the values a `homeassistant` source of yours already
publishes (plugin API 1.10, `ctx.fact`) and sends nothing to Home Assistant, so it is read-only by construction. Direct
local sources publish the same facts without Home Assistant: [Fronius](fronius.md), [Shelly energy meter](shelly_em.md),
[Enphase](enphase.md), [P1 smart meter](p1.md), [SolarEdge](solaredge.md) and [Victron GX](victron.md).

The `power` widget draws sparklines of solar, house, grid and battery power. With a Home Assistant source they come from
the series that source keeps for the mapped sensors (`entity/<id>/spark`; kW are converted, `grid_invert` and
`battery_invert` apply), so the entities need history there.

## Setup

1. Have a `homeassistant` source running (see [Home Assistant](homeassistant.md)).
2. Make that source fetch the energy entities: add them to its `entities` (or `aux_entities`) option. A source only
   publishes the entities it selected.
3. Add an `energy` source, name the HA source in `source` (the web form's
   **Choose a configured source...** button lists your `homeassistant` sources; you can also type the id of one you
   add later) and map the entities. Name only what you have: the diagram
   leaves out what is not configured. When `load` is empty the house consumption is computed as solar + grid - battery.

Units are converted by the unit Home Assistant reports (`W`, `kW`, `MW`; `Wh`, `kWh`, `MWh`; `V`, `%`); an unknown unit is
not guessed, the value is left out. An unavailable entity is left out too, and so is anything computed from it: with
separate import and export sensors the grid power needs both, and the computed house load needs the battery power when
`battery_power` is set.

Signs: the single grid sensor is positive when importing (`grid_invert` turns it); import and export can be two sensors.
The battery power sensor is positive when charging (`battery_invert` turns it).

```yaml
sources:
  - id: energy1
    type: energy
    source: ha1
    pv: sensor.example_solar_power
    grid: sensor.example_grid_power
    battery_power: sensor.example_battery_power
    battery_soc: sensor.example_battery_level
    pv_today: sensor.example_solar_energy_today
    load_today: sensor.example_home_energy_today
    import_today: sensor.example_grid_import_today
    export_today: sensor.example_grid_export_today
```

## Graphics page

Optional, per display: on a display in graphics mode ([display device](../display-device.md)) a full-screen page with
the power flow (a ribbon's width is its power, chevrons and a pointed end give the direction), today's energy and the
day's curve with yesterday's solar as a dashed line. It works for `energy`, [`enphase`](enphase.md),
[`fronius`](fronius.md), [`p1`](p1.md), [`shelly_em`](shelly_em.md), [`solaredge`](solaredge.md) and [`victron`](victron.md) sources. Text displays, the web mirror and `/view` show the
`flow`, `today` and `power` widgets instead.

In the web interface: **Pages > New page > Energy page**. In YAML:

```yaml
pages:
  power:
    graphics:
      scene: energy
      source: energy1          # an energy, enphase, fronius, p1, shelly_em, solaredge or victron source
      title: Energy            # optional heading
      # px_per_kw: 20          # optional: ribbon width per kW (default auto: fitted to the installation)
```

Further options: `tz`, `hour_format` (`inherit`, `24h`, `12h`) and `alerts: false` (no coloured border while there is a
problem). What a source does not have (no solar, no battery, no grid, no daily counters) is left out. A source that is
not current says so instead of showing old values; the curve keeps what was recorded.

The curve is made of 5-minute means for today and yesterday. The source keeps them in ttywall's runtime state, so a
restart does not empty it; a new source starts with an empty curve, and yesterday's line appears the next day.

The `energy.flow` box on a mixed page is also drawn as a picture on graphics displays (`pixels: off` keeps the text).

![Energy flow box](../images/energy-box.webp)

## The account to create

None: there is no login at the source. The Home Assistant source's own token (read-only use) is the only credential involved,
and this plugin never sees it. There are no secrets in this plugin.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `source` * | string |  | **Home Assistant source.** Id of a homeassistant source of yours; the entities below must be selected there (its entities or aux_entities option) so that it publishes them |
| `pv` | string |  | **Solar production (power).** Home Assistant entity id, e.g. sensor.example_pv |
| `load` | string |  | **House consumption (power; computed from the other flows when empty).** Home Assistant entity id, e.g. sensor.example_load |
| `grid` | string |  | **Grid power, one signed sensor (positive = import).** Home Assistant entity id, e.g. sensor.example_grid |
| `grid_import` | string |  | **Grid import power (when import and export are separate sensors).** Home Assistant entity id, e.g. sensor.example_grid_import |
| `grid_export` | string |  | **Grid export power (when import and export are separate sensors).** Home Assistant entity id, e.g. sensor.example_grid_export |
| `battery_power` | string |  | **Battery power, one signed sensor (positive = charging).** Home Assistant entity id, e.g. sensor.example_battery_power |
| `pv_today` | string |  | **Solar produced today (energy).** Home Assistant entity id, e.g. sensor.example_pv_today |
| `load_today` | string |  | **House consumption today (energy).** Home Assistant entity id, e.g. sensor.example_load_today |
| `import_today` | string |  | **Grid import today (energy).** Home Assistant entity id, e.g. sensor.example_import_today |
| `export_today` | string |  | **Grid export today (energy).** Home Assistant entity id, e.g. sensor.example_export_today |
| `battery_soc` | string |  | **Battery charge level (%).** Home Assistant entity id, e.g. sensor.example_battery_soc |
| `grid_voltage` | string |  | **Grid voltage (V): below outage_below_v is an outage.** Home Assistant entity id, e.g. sensor.example_grid_voltage |
| `grid_online` | string |  | **Grid on/off sensor (off, lost, outage = an outage).** Home Assistant entity id, e.g. sensor.example_grid_online |
| `grid_invert` | boolean | `false` | **Grid sensor: positive = export.** Turn the sign of the single grid sensor |
| `battery_invert` | boolean | `false` | **Battery sensor: positive = discharging.** Turn the sign of the battery power sensor |
| `battery_low_pct` | integer | `20` | **Battery low at.** Percent; 0 = never a problem (%) |
| `battery_critical_pct` | integer | `10` | **Battery critical at.** Percent; 0 = never a problem (%) |
| `outage_below_v` | number | `80` | **Outage below.** Grid voltage at or under which the grid counts as down (V) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.grid_outage` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Grid outage.** |
| `severity.battery_low` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Battery below the low level.** |
| `severity.battery_critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Battery below the critical level.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## Problems

| Condition | Default severity | Clears |
|---|---|---|
| Grid outage: `grid_online` is off/lost/outage, or `grid_voltage` at or under `outage_below_v` | crit | when the grid is back |
| Battery at or under `battery_critical_pct` | crit | above the level |
| Battery at or under `battery_low_pct` | warn | above the level |
| No value from the Home Assistant source 60 s after the start | unknown (grey) | when values arrive |

The severities can be changed with `severity`; a level of `0` disables that battery check.

The values are the ones the Home Assistant source published last. While that source is stale, failed or
signed out (plugin API 1.13, `ctx.source_state`), the old values are not shown as current: this source publishes
one grey (unknown) item saying which source is down and how long ago it last updated, and no values, until the
Home Assistant source is fresh again.

## Widgets

- `energy.flow`: the flow diagram, from 40x8. Arrows point the way the power goes and turn into dots when idle; the
  battery turns yellow/red with the severity of the `battery` item, and the grid red on an outage. Arrows are ASCII (`->`, `v`) on a console font without arrows.
- `energy.today`: bars for solar produced, house consumption, grid import and export today, and the share of the house
  consumption not taken from the grid.
- `energy.power`: sparklines of solar, house, grid and battery power with the current value (signed like the facts:
  grid below 0 = export, battery below 0 = discharging).

## Facts

For `value` boxes and templates: `pv_w`, `load_w`, `grid_w` (positive = import), `battery_w` (positive = charging) and their
`_kw` twins, `battery_pct`, `pv_today_kwh`, `load_today_kwh`, `import_today_kwh`, `export_today_kwh`, `self_sufficiency_pct`,
`self_consumption_pct`, `grid_ok` (1/0), `strip`.

## Request rate

None: it reads ttywall's own state every 10 seconds (the default interval) and asks nothing of Home Assistant.
