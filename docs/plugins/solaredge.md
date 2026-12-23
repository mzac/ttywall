# SolarEdge plugin (`solaredge`)

![Energy page](../images/energy.webp)

Solar, house and grid power of a SolarEdge installation, read from the inverter itself over local Modbus TCP
(SunSpec registers). The facts are those of the [energy](energy.md) source (`pv_w`, `load_w`, `grid_w` with positive =
import, `*_today_kwh`, sparkline series), so the widgets `flow`, `today` and `power` and the energy page work
unchanged.

Read-only: every poll (every 10 s by default) opens a connection, sends a few "read holding registers" requests
(Modbus function code 3) and closes it. The client cannot build any other request, so it cannot limit production or
change a setting. The SolarEdge cloud (monitoring) API is not used: nothing leaves your network.

## The account to create

No account: Modbus TCP has no users. Turn on **Modbus TCP** at the inverter (SolarEdge Go / SetApp: Site
Communication > Modbus TCP > Enable, port 1502; inverters with a display: Communication > LAN Conf > Modbus TCP,
port 502). It only works over the wired network. It has no login and no encryption, and anyone who reaches it may be
able to send control commands too, so keep the inverter on your own network.

The inverter accepts **one** Modbus TCP client at a time. If something else (Home Assistant, an energy manager) reads
it over Modbus, only one of them can: use the [energy](energy.md) source with Home Assistant's sensors instead.

```yaml
sources:
  - id: solaredge
    type: solaredge
    host: inverter.example.net
```

## Notes

The registers are those of SolarEdge's "SunSpec Implementation Technical Note" (version 3.3):

| Value | Registers (base 0) |
|---|---|
| Solar | inverter AC power (40083, scale factor 40084); lifetime energy (40093-40095) |
| Inverter state | 40107, vendor code 40108 |
| Grid | power of the export/import meter, its export and import counters (positive power at the meter = export) |
| House | computed: the inverter's AC power + grid |

- **Meter:** the grid values need a SolarEdge meter set up as export/import (up to three meters are looked at;
  production and consumption meters are passed over). Without one only the solar values are shown.
- **Night:** a sleeping or switched-off inverter shows solar 0 W and is not a problem. An inverter that stops
  answering fails the source.
- **Today:** the inverter and meter have lifetime counters only, so today's energy is counted from the last reading
  before midnight (server time). A new source shows nothing for today until the next midnight.
- **Battery:** not read, its registers are not in the published note. With a battery on the inverter's DC side, "solar"
  is the inverter's AC output: it includes what the battery gives and leaves out what the battery takes.
- **Several inverters:** one source reads one inverter. Solar and the computed house power are wrong when other
  inverters feed the same meter.
- There is no grid-outage detection.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `host` * | string |  | **Inverter.** Host name or address of the inverter on the wired network, e.g. inverter.example.net (turn on Modbus TCP there first) |
| `port` | integer | `1502` | **Port.** 1502 where Modbus TCP is set up with SetApp, 502 on inverters with a display |
| `unit` | integer | `1` | **Device id.** Modbus id of the inverter *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.inverter_fault` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Inverter fault.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## Graphics page

This source can also fill a full-screen [energy page](energy.md#graphics-page) on graphics displays, and its `flow`
box is drawn as a picture there. It keeps 5-minute means of its power values for today and yesterday.

## What counts as a problem

| Condition | Default |
|---|---|
| The inverter reports the state "fault" | warn |

An inverter that cannot be reached or answers with a Modbus exception (for example a wrong device id) fails the source
(grey).

## Widgets

`flow`, `today` and `power`: as in the [energy](energy.md) source.
