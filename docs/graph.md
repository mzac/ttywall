# Graphs (the `graph` widget)

![Internet page in graphics mode](images/internet-graph.webp)

A source can publish **time series** (plugin API 1.8, [docs/plugins.md](plugins.md)); the core `graph` widget draws them.
It is built for network traffic: the download above a centre axis, the upload below it with its own scale, the 5-minute
average bright and the peak faint (5-minute points from UniFi), hourly gridlines with a time label every 3 hours, four big numbers on top
(download now, upload now, latency, volume of the range) and a latency strip with red ticks for packet loss.

## Showing your internet connection (UniFi)

The [`unifi`](plugins/unifi.md) source reads the gateway's 24 hour WAN history (a read-only `GET`, every 5 minutes, with the
API key it already has) and publishes it as series `wan.rx`, `wan.tx` (average) and `wan.rx_max`, `wan.tx_max` (peak) in
bit/s, `wan.latency`, `wan.latency_max` in ms and `wan.loss` in percent. The header shows the WAN address the source
already has (facts `wan/ip`, and `wan2/ip` with a second WAN). Add a page with one `graph` box:

```yaml
pages:
  internet:
    grid: {cols: 12, rows: 12}
    boxes:
      - {widget: gateway.graph, at: [0, 0, 12, 12], options: {title: INTERNET}}   # "gateway" = your unifi source id
```

`deploy/dev/demo.yaml` has the same page fed by made-up traffic (`selftest` with `wan_series: true`).

## From Prometheus or InfluxDB

The [`promql`](plugins/promql.md) source (range queries; also VictoriaMetrics, Thanos, Mimir) and the
[`influxdb`](plugins/influxdb.md) source (1.x, 2.x, 3.x, with a Telegraf recipe for WAN counters) publish the series you
name in their `graphs` lines; name them `wan.rx` and `wan.tx` and the widget needs no series options.

## From SNMP or MikroTik (no time-series database)

The [`snmp`](plugins/snmp.md) and [`mikrotik`](plugins/mikrotik.md) sources can keep the history themselves: name the
interfaces in `graphs` lines (`name=pattern`). Each line publishes `<name>.rx`, `<name>.tx` (average over `graph_step`
seconds, default 60) and `<name>.rx_max`, `<name>.tx_max` (highest sample), in bit/s. Call the WAN line `wan` and the
widget needs no series options. A router at `192.0.2.1` whose WAN port is `ether1`:

```yaml
sources:
  - id: edge
    type: snmp
    host: 192.0.2.1
    profiles: [if_mib]
    graphs: ["wan=ether1"]
    sample_interval: 10          # optional: read these counters every 10 s, not only at each poll
pages:
  internet:
    grid: {cols: 12, rows: 12}
    boxes:
      - {widget: edge.graph, at: [0, 0, 12, 12], options: {title: INTERNET, strip: false}}
```

There is no latency or packet loss in interface counters: `strip: false` leaves that panel out (the LATENCY number shows
`--`, "not measured"). `rx` is what the device receives on that port, which on a WAN port is the download. For a port that faces your own
network it is the other way round: set `down: lan.tx, up: lan.rx` (and `down_peak: lan.tx_max, up_peak: lan.rx_max`).

- The history is in memory only: a restart, or a change to the source's settings, starts it again. 2000 points are kept
  per series: 33 hours at 60 s, a week at 300 s (`graph_step`).
- A stretch without a trustworthy rate is left empty, not bridged: a counter that went down (reset, reboot), a failed
  poll or sample, another interface behind the same pattern, or a 32-bit counter on a link fast enough to run through it
  more than once between two readings (a single wrap is corrected when the device reports the link speed).
- `sample_interval` (5 to 300 s) reads only the counters of the graphed interfaces between polls: one SNMP GET per two
  interfaces, or one `GET /rest/interface` on a MikroTik. Many switches refresh their counters only every few seconds;
  sampling faster than that makes the peaks too high, so use 10 seconds or more there.

## Options

| option | default | meaning |
|---|---|---|
| `title` | `INTERNET` | the heading |
| `hours` | 24 | range shown (0.5 to 168; at most what the source holds) |
| `stats` | true | the row of big numbers |
| `strip` | true | the latency strip |
| `pixels` | `auto` | `off` = always the text version |
| `link` | `WAN` | the name before the address in the subtitle ("Fibre", "Backup line"); empty = none |
| `subtitle` | empty | free text that replaces the whole subtitle ("Backup line via node1", also hides "N min averages"); empty = built as `<link>  <address>  ·  last <range>  ·  <N> min averages` |
| `ip` | `wan/ip,wan2/ip` | fact keys of the source shown as the WAN address(es) in the header, comma separated; empty = none |
| `down`, `up`, `down_peak`, `up_peak`, `latency`, `latency_max`, `loss` | `wan.rx`, `wan.tx`, `wan.rx_max`, `wan.tx_max`, `wan.latency`, `wan.latency_max`, `wan.loss` | names of the series to draw; empty = leave out |

Rates are shown as kbit/s, Mbit/s or Gbit/s by the peak; the axes use round maxima (1, 2, 2.5, 5, 10, ...).

The page editor shows these options as a form when a graph box is selected (series names under "Series names"); a value
equal to its default is not written, other keys in the box options are kept.

## Where it looks how

- **Graphics displays** (pixel box, like the clock): the smooth anti-aliased picture above, scaled to the box (the design is
  1920x1080). It is redrawn only when the data changes or the minute ticks. Colours are theme roles `graph_down`,
  `graph_up`, `graph_latency` and `graph_loss` (defaults cyan, amber, green, red; a theme sets one to a palette entry).
- **Text displays, the web mirror and `/view`**: the same structure in characters: big digits (from 26 rows and 56 columns,
  else one line of numbers), a half-block mirrored graph with a time label (HH:MM, local time) every 3 hours under it (from 8 graph rows), a latency
  line over the whole range (the highest value per column) with a red `!` where packets were lost ("! = loss"). It renders from 40x8 up.
