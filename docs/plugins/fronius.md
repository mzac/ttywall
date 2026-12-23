# Fronius plugin (`fronius`)

![Energy page](../images/energy.webp)

Solar, battery and grid power straight from a Fronius inverter (Symo, Primo, GEN24, Tauro) through its local Solar API
v1. The source publishes the same facts as the [energy](energy.md) source (`pv_w`, `load_w`, `grid_w` positive =
import, `battery_w` positive = charging, `battery_pct`, `pv_today_kwh`, the self-sufficiency and self-consumption
shares) and the widgets `flow`, `today` and `power` (sparklines of solar, house, grid and battery power). No Home
Assistant is needed.

Read-only: one `GET /solar_api/v1/GetPowerFlowRealtimeData.fcgi` per poll; nothing is written to the inverter.

## The account to create

None. The Solar API is open on the local network (turn it on in the inverter's web interface under Communication,
Solar API). There are no secrets. Do not expose the inverter to the internet.

```yaml
sources:
  - id: roof
    type: fronius
    url: http://inverter.example.net
```

## Notes

- The Fronius API reports consumption as a negative `P_Load` and a discharging battery as a positive `P_Akku`; both are
  turned to the signs above. A null value (the inverter is asleep at night, no battery fitted) leaves that fact out.
- When the house consumption is missing it is computed as solar + grid - battery.
- The sparkline series are kept in memory (one sample per 30 s, 120 samples, about an hour) and start empty after a
  restart. Daily energy exists for solar only (`E_Day`); there are no daily import/export values in this call.
- The battery charge level comes from the inverter's `SOC` field (hybrid inverters).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Inverter URL.** Base URL of the inverter or Datamanager, e.g. http://inverter.example.net |
| `battery_low_pct` | integer | `20` | **Battery low at.** Percent; 0 = never a problem (%) |
| `battery_critical_pct` | integer | `10` | **Battery critical at.** Percent; 0 = never a problem (%) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.battery_low` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Battery below the low level.** |
| `severity.battery_critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Battery below the critical level.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## Graphics page

This source can also fill a full-screen [energy page](energy.md#graphics-page) on graphics displays, and its `flow`
box is drawn as a picture there. It keeps 5-minute means of its power values for today and yesterday.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Battery at or below `battery_low_pct` (default 20) | warn (`battery_low`) |
| Battery at or below `battery_critical_pct` (default 10) | crit (`battery_critical`) |
| Inverter unreachable, HTTP error, no power values | the source fails (grey) |

## Widgets

`flow` (solar on top, grid, house and battery below, arrows with the power), `today` (solar energy bar) and `power`
(sparklines). They work the same as those of [energy](energy.md#widgets).
