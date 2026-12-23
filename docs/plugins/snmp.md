# SNMP plugin (`snmp`)

Reads switches, routers, printers, UPSes and other appliances that have no Prometheus exporter, over SNMP v2c or v3.
Profiles cover the common standard MIBs: interfaces (IF-MIB), CPU and disks (HOST-RESOURCES-MIB), UPS (UPS-MIB, RFC 1628),
printers (Printer-MIB, RFC 3805: toner, paper trays, jams and alerts), temperatures (ENTITY-SENSOR-MIB), and any number of
custom OIDs with thresholds. No `net-snmp` binary and no extra library are needed: the client is built in (BER, v2c and v3,
`src/ttywall/plugins/_snmp.py`).

**Read-only.** Only GET and GETBULK requests are ever sent. The client cannot build a SetRequest, a trap or an inform, and
the tests assert that the fake agent saw nothing else. Use a read-only community or a read-only v3 user (a view that
covers the subtrees you read) at the device anyway.

## The account to create

- **v2c**: a read-only community string (many devices call it `ro`), allowed from the ttywall host's address. Store it as the
  secret `community`. v2c sends the community in clear text: keep it to a trusted segment, or use v3.
- **v3**: a user with the `authPriv` level and a read-only view. Store the user name as the secret `user`, the
  authentication key as `auth_key` and the privacy key as `priv_key`. Supported: authentication MD5, SHA-1, SHA-224,
  SHA-256, SHA-384, SHA-512 (`auth_protocol`, default `sha`; prefer SHA-256 or better where the device offers it) and
  privacy AES-128-CFB. DES is not supported (set the user up with AES). `security_level: authNoPriv` allows a user without
  privacy. Engine discovery and time synchronisation are automatic, also after the device reboots.

The ttywall host must be allowed to send UDP to the device's port 161 (`port`) and receive the answers.

## Request rate

One GET of the system group (name, description, uptime) per poll, plus the profiles you choose. Tables are read with GETBULK
(20 rows per request), one column at a time: a 48-port switch with `if_mib` takes about 40 requests per poll, names,
descriptions, aliases, types and speeds only every 10 minutes (those six walks are skipped in between). The default interval is 60
seconds and never below 10 seconds; at most 200 interfaces and 4000 rows per column are read. Custom OIDs go ten to a request.
With `graphs`, each poll adds one GET per two graphed interfaces for their counters; `sample_interval` repeats those every that many seconds.
Each poll opens one socket and closes it; a request is sent twice before the device counts as silent (`timeout`, default 2 s).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `host` * | string |  | **Host.** Name or address of the device, e.g. sw1.example.net or 192.0.2.10 |
| `port` | integer | `161` | **UDP port.** *Advanced.* |
| `version` | `2c` / `3` | `"2c"` | **SNMP version.** 2c needs the community secret; 3 needs user and auth_key (and priv_key for authPriv) |
| `security_level` | `authPriv` / `authNoPriv` | `"authPriv"` | **v3 security level.** authPriv: authenticated and encrypted (AES-128). authNoPriv: authenticated only |
| `auth_protocol` | `md5` / `sha` / `sha224` / `sha256` / `sha384` / `sha512` | `"sha"` | **v3 authentication protocol.** |
| `context` | string | `""` | **v3 context name.** Only for agents that use contexts (VLAN-aware bridges); usually empty *Advanced.* |
| `profiles` | list of text | `["if_mib"]` | **Profiles.** One per line, from: if_mib (interfaces), host_resources (CPU, disks), ups (UPS-MIB), printer (toner, paper, jams), entity_sensor (temperatures) |
| `interfaces` | list of text |  | **Shown interfaces.** One pattern per line, matched against the name, description and alias (Gi1/0/*, uplink*). Empty: all except loopbacks |
| `ignore` | list of text |  | **Ignored interfaces.** Patterns that are never shown (Vlan*, Null*) |
| `watch` | list of text |  | **Interfaces that must be up.** Patterns: an administratively enabled interface that is not up is a problem. Empty: no interface is judged down (unused switch ports are down) |
| `errors_per_min` | number | `10` | **Errors per minute that warn.** Input/output errors plus discards rising faster than this on an interface. 0 turns it off *Advanced.* |
| `storage_ignore` | list of text |  | **Ignored storage.** Patterns for HOST-RESOURCES storage descriptions (/run*, /snap/*) |
| `cpu_warn` | number | `85` | **CPU warning at.** (%) *Advanced.* |
| `cpu_crit` | number | `95` | **CPU critical at.** (%) *Advanced.* |
| `storage_warn` | number | `85` | **Disk warning at.** (%) *Advanced.* |
| `storage_crit` | number | `95` | **Disk critical at.** (%) *Advanced.* |
| `temp_warn` | number | `65` | **Temperature warning at.** (C) *Advanced.* |
| `temp_crit` | number | `80` | **Temperature critical at.** (C) *Advanced.* |
| `battery_warn` | number | `50` | **UPS charge warning below.** (%) *Advanced.* |
| `battery_crit` | number | `20` | **UPS charge critical below.** (%) *Advanced.* |
| `load_warn` | number | `80` | **UPS load warning at.** (%) *Advanced.* |
| `load_crit` | number | `95` | **UPS load critical at.** (%) *Advanced.* |
| `supply_warn` | number | `15` | **Toner/paper warning below.** (%) *Advanced.* |
| `supply_crit` | number | `5` | **Toner/paper critical below.** (%) *Advanced.* |
| `oids` | list of text |  | **Custom OIDs.** One per line: name=OID, then optional key=value pairs: scale=0.1 unit=C warn=70 crit=85 warn_below=10 crit_below=5 rate=yes map=1:up:ok,2:down:crit. Example: temp=1.3.6.1.4.1.99999.1.1.0 scale=0.1 unit=C warn=60 crit=75 |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.interface_down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **interface down.** |
| `severity.interface_errors` | `ok` / `info` / `warn` / `crit` | `"warn"` | **interface errors.** |
| `severity.on_battery` | `ok` / `info` / `warn` / `crit` | `"warn"` | **on battery.** |
| `severity.battery_low` | `ok` / `info` / `warn` / `crit` | `"crit"` | **battery low.** |
| `severity.printer_jam` | `ok` / `info` / `warn` / `crit` | `"crit"` | **printer jam.** |
| `graphs` | list of text |  | **Traffic graphs.** Interfaces to keep a traffic history of for the graph box, one name=pattern per line (wan=ether1). The first matching interface is used; wan is what the graph box shows without options |
| `graph_step` | integer | `60` | **Graph resolution.** Seconds one point of the graph averages; 2000 points are kept (s) *Advanced.* |
| `sample_interval` | integer |  | **Sampling interval.** Read the counters of the graphed interfaces this often, between polls (at least 5 s). Empty: once per poll (s) *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `community` | SNMP v2c community string (a read-only one) | `community_file: /path` or `community_env: VARIABLE` |
| `user` | SNMPv3 user name (USM) | `user_file: /path` or `user_env: VARIABLE` |
| `auth_key` | SNMPv3 authentication key | `auth_key_file: /path` or `auth_key_env: VARIABLE` |
| `priv_key` | SNMPv3 privacy (encryption) key | `priv_key_file: /path` or `priv_key_env: VARIABLE` |
<!-- END GENERATED:options -->

Common to every plugin: `interval`, `timeout`.

### Profiles

| Profile | Reads | Items |
|---|---|---|
| `if_mib` | ifName, ifDescr, ifAlias, ifType, speed, admin/oper status, 64-bit octet counters (32-bit when the device has no 64-bit ones), errors and discards | one per shown interface (`if/<index>`): up/down, rates in `rx_bps`/`tx_bps` labels |
| `host_resources` | hrProcessorLoad, hrStorageTable | `cpu`, `storage/<index>`: fixed disks and RAM (RAM is shown but never judged: operating systems count caches as used) |
| `ups` | upsBattery*, upsOutputSource, upsOutputPercentLoad, upsAlarmsPresent | `ups/power`, `ups/battery`, `ups/load`, `ups/alarms` |
| `printer` | prtMarkerSupplies, prtInput, prtAlert | `supply/<n>` (toner, waste receptacles), `tray/<n>`, `alert/<n>` (jams, critical and warning alerts) |
| `entity_sensor` | entPhySensor temperatures (type celsius, any scale and precision), entPhysicalName | `sensor/<n>` |

Interfaces: `interfaces` limits the list (patterns on name, description or alias: `Gi1/0/*`, `uplink*`; empty: all except
loopbacks), `ignore` removes some (`Vlan*`). **`watch`** lists the interfaces that must be up: an administratively enabled one that
is not up becomes a problem (`interface_down`, crit). With `watch` empty no interface is judged down, because most
switch ports are unused. Administratively disabled interfaces are never a problem. Errors and discards (in and out, summed) rising
faster than `errors_per_min` (default 10 per minute, 0 turns it off) make the interface a warning (`interface_errors`);
the warning clears when the counters stop rising.

### Traffic graphs

`graphs` keeps a traffic history of chosen interfaces for the core `graph` box (needs the `if_mib` profile; at most 8
lines). A line is `name=pattern`; the pattern is matched like `interfaces` and the first interface that matches is used.

```yaml
graphs: ["wan=ether1"]     # series wan.rx, wan.tx, wan.rx_max, wan.tx_max in bit/s
sample_interval: 10        # optional, at least 5 s; empty: once per poll
graph_step: 60             # seconds per point of the graph (60 to 900)
```

The 64-bit octet counters are read (32-bit ones when there are no others), with one GET per two interfaces and sample. Details, gaps and a
page example: [Graphs](../graph.md).

### Custom OIDs

`oids` takes one line per value: `name=OID`, then optional pairs:

```
temp=1.3.6.1.4.1.99999.1.1.0 scale=0.1 unit=C warn=60 crit=75
fan=1.3.6.1.4.1.99999.1.2.0 map="1:ok,2:fan failed:crit"
pkts=1.3.6.1.4.1.99999.1.4.0 rate=yes unit=/s
free=1.3.6.1.4.1.99999.1.5.0 warn_below=20 crit_below=5 unit=%
```

`scale` multiplies the value; `warn`/`crit` are upper limits, `warn_below`/`crit_below` lower limits; `rate=yes` turns a
counter into a per-second rate (32-bit wraps are handled, a reset gives no value for one poll); `map` turns integer
values into `value:label:severity` (label optional). A text value that is a number (`"23.5"`, as many vendor MIBs send
it) counts as that number; other text values are shown as they are. An object the device does not have is
`unknown`. Names must be unique.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| A watched interface is not up | crit (`interface_down`) |
| Errors/discards above `errors_per_min` | warn (`interface_errors`) |
| CPU above `cpu_warn` / `cpu_crit` (average over cores, 85 / 95) | warn / crit |
| Disk above `storage_warn` / `storage_crit` (85 / 95) | warn / crit |
| Temperature above `temp_warn` / `temp_crit` (65 / 80 C); a sensor that is not operational | warn / crit; warn |
| UPS on battery | warn (`on_battery`) |
| UPS battery low or depleted | crit (`battery_low`) |
| UPS charge below `battery_warn` / `battery_crit` (50 / 20 %); load above `load_warn` / `load_crit` (80 / 95 %) | warn / crit |
| Toner or paper below `supply_warn` / `supply_crit` (15 / 5 %), empty | warn / crit / crit |
| Waste receptacle above 80 / 95 % | warn / crit |
| A paper jam (alert code 8) | crit (`printer_jam`) |
| Another printer alert of severity critical / warning | crit / warn |
| Custom OIDs | by your thresholds and `map` |
| The device does not answer | the source is `failed` (stale), not an item; wrong v3 credentials are `auth_failed` |

A wrong v2c community makes the device stay silent (that is how SNMP works), so it shows as "no reply".

## Facts

`name`, `descr`, `uptime` (seconds), `if_up`, `if_down`, `if_total`, `cpu`, `ram_percent`, `ups_charge`, `ups_load`,
`ups_runtime_min`, `ups_temperature`, `on_battery`, `temperature` (hottest), `printer_low`, `printer_alerts`, `printer_jams`,
`oid_<name>` for each custom OID with a number, and `rows` (what the widgets draw: `group`, `name`, `text`, `value`, `unit`,
`sev`, `history`; interfaces add `in_bps`, `out_bps`, `speed_bps`, `err_per_min`, `oper`, `admin`, `alias`). The core `value`
widget can show any of the numeric facts.

## Widgets

| Widget | Shows |
|---|---|
| `interfaces` | Interfaces, worst first: state, in and out rate (bits per second), and an activity sparkline from 72 columns. Option `max` |
| `table` | The non-interface rows (CPU, disks, UPS, toner, trays, alerts, sensors, custom OIDs), worst first. Options `group` (`host`, `ups`, `supplies`, `trays`, `alerts`, `sensors`, `custom`; `interfaces` too), `max` |
| `value` | One number in big digits. Option `metric` (the row's name, e.g. `Battery` or a custom OID's name) |
| `graph` | Traffic of the interfaces named in `graphs`, download above and upload below ([Graphs](../graph.md)) |

All render from 40x8; text from the device is cleaned of control characters and shortened. Traps are not received (a
listener is a separate feature).

## Example

```yaml
sources:
  - id: sw1
    type: snmp
    host: sw1.example.net
    interval: 60
    profiles: [if_mib, host_resources, entity_sensor]
    watch: ["Gi1/0/48", "uplink*"]
  - id: ups-rack
    type: snmp
    host: 192.0.2.30
    version: "3"
    auth_protocol: sha256
    profiles: [ups]
```

The secrets (`community`, or `user`, `auth_key`, `priv_key`) are entered in the web interface (write-only) or given as
`community_env` / `user_file` and so on in the bootstrap file; they are never logged or shown.
