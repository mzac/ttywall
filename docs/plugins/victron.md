# Victron GX plugin (`victron`)

![Energy page](../images/energy.webp)

Solar, battery, house and grid power of a Victron system, read from its GX device (Cerbo GX, Venus OS) over Modbus
TCP. The facts are those of the [energy](energy.md) source (`pv_w`, `load_w`, `grid_w` with positive = import,
`battery_w` with positive = charging, `battery_pct`, sparkline series), so the widgets `flow`, `today` and `power`
and the energy page work unchanged.

Read-only: every poll (every 5 s by default) makes two "read holding registers" requests (Modbus function code 3).
The client cannot build any other request, so it cannot switch a relay or change a setting.

## The account to create

No account: Modbus TCP has no users. Turn on **Modbus TCP** at the GX device (Settings > Services; where your firmware
offers a read-only mode, choose it). It has no login and no encryption: anyone on that network can reach it, so keep
the GX device on your own network.

```yaml
sources:
  - id: victron
    type: victron
    host: gx.example.net
```

## Notes

The registers are those of `com.victronenergy.system` (unit id 100) in Victron's public Modbus register list:

| Value | Registers |
|---|---|
| Solar | PV on AC output, grid and genset (808-816) plus DC-coupled PV (850) |
| House | AC consumption L1-L3 (817-819) |
| Grid | grid power L1-L3 (820-822), positive = import |
| Battery | voltage (840), power (842, positive = charging), state of charge (843) |
| Active AC input | 826 (grid, generator, shore power, not connected) |

- A system without a battery reads 0 V, and then no battery values are shown.
- The GX device reads 0 for many values it does not have: a system without solar shows `SOLAR 0W`.
  A battery whose monitor gives no state of charge reads 0 % and is a problem: set both battery levels to 0 there.
- The 16-bit grid registers are used (all firmware versions have them): a phase beyond 32.7 kW is not shown right.
- There are no daily energy counters in this register set, so `today` stays empty.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `host` * | string |  | **GX device.** Host name or address of the GX device, e.g. gx.example.net (turn on Modbus TCP there under Settings > Services) |
| `port` | integer | `502` | **Port.** |
| `unit` | integer | `100` | **Unit id.** Unit id of the system service (100 on a GX device) *Advanced.* |
| `grid_alarm` | boolean | `true` | **Grid loss is a problem.** Turn off for an off-grid system, which never has an AC input |
| `battery_low_pct` | integer | `20` | **Battery low at.** Percent; 0 = never a problem (%) |
| `battery_critical_pct` | integer | `10` | **Battery critical at.** Percent; 0 = never a problem (%) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.grid_outage` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Grid lost.** |
| `severity.battery_low` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Battery below the low level.** |
| `severity.battery_critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Battery below the critical level.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## Graphics page

This source can also fill a full-screen [energy page](energy.md#graphics-page) on graphics displays, and its `flow`
box is drawn as a picture there. It keeps 5-minute means of its power values for today and yesterday.

## What counts as a problem

| Condition | Default |
|---|---|
| Grid lost: the system has no active AC input (turn `grid_alarm` off for an off-grid system) | crit |
| Battery at or below `battery_low_pct` | warn |
| Battery at or below `battery_critical_pct` | crit |

A GX device that cannot be reached or answers with a Modbus exception (for example a wrong unit id) fails the source
(grey).

## Widgets

`flow`, `today` and `power`: as in the [energy](energy.md) source.
