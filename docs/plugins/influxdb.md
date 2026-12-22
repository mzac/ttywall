# InfluxDB plugin (`influxdb`)

Reads **time series** from InfluxDB 1.x (InfluxQL), 2.x (Flux) or 3.x (SQL or InfluxQL) for the
[`graph` widget](../graph.md); the newest value of each series is also a fact and a row. Read-only.

## The account to create

A credential that can **only read** the bucket or database:

- 2.x: an API token with *read* permission on the one bucket (`influx auth create --org example --read-bucket <id>`).
  Secret `token`.
- 1.x: a user with `GRANT READ ON "telegraf" TO "ttywall"`. Option `username`, secret `password`.
- 3.x: a token for the database (with 3 Core there are only admin tokens; use a proxy if that is too much). Secret `token`.

ttywall also refuses writing statements itself (see below), but the read-only credential is what protects the data.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **URL.** Base URL of InfluxDB, e.g. http://influxdb.example.net:8086 |
| `version` | `1` / `2` / `3` | `"2"` | **Version.** 1: InfluxQL, 2: Flux, 3: SQL or InfluxQL |
| `database` | string |  | **Database.** 1.x and 3.x |
| `org` | string |  | **Organization.** 2.x |
| `username` | string |  | **Username.** 1.x with authentication (the password is the secret) |
| `language` | `sql` / `influxql` | `"sql"` | **3.x query language.** |
| `graphs` * | list of text |  | **Graphs.** One per line: name / options / query. Each query gives one series with its own time range; only reading statements are accepted. Options: title unit scale warn crit dir=above/below empty=ok/info/warn/crit |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | API token with read access (2.x and 3.x) | `token_file: /path` or `token_env: VARIABLE` |
| `password` | Password of the read-only user (1.x, when a username is set) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

Use `ca_file` or `fingerprint` for an internal certificate authority; avoid `verify: false`.

## Graphs

One line per series: `name | options | query`. The name is lowercase letters, digits and `_`, with at most one dot
(`wan.rx`); the query is the rest of the line. A query gives exactly **one** series (filter, aggregate or `group()`)
and sets its own time range. At most 16 lines; at most 2000 points per series (the newest are kept), so choose the
window to match (24 hours in 5 minute steps is 288 points). Answers over 4 MiB are refused.

Options: `title`, `unit` (`bit/s`, `ms`, `%`), `scale` (multiplies every value, `8` turns bytes into bits), `warn`,
`crit`, `dir` (`above` default, or `below`), `empty` (severity when there are no points: `ok` default, `info`, `warn`,
`crit`).

| Version | The query must return |
|---|---|
| 1.x, 2.x | 1.x: `time` and one value column. 2.x: one table with `_time` and `_value`. |
| 3.x | a `time` column and a numeric column `value` (or a single numeric column) |

## Read-only rule

Checked when the settings are saved and again before each request:

- InfluxQL and SQL: one statement starting with `SELECT` or `SHOW`; `into`, `insert`, `update`, `delete`, `drop`,
  `create`, `alter`, `grant`, `revoke`, `copy`, `truncate`, `kill`, `set`, `merge`, `upsert` are refused outside
  strings and comments. A column with such a name must be quoted (`"set"`). `WITH` queries are not accepted.
- Flux: `to`, `wideTo` and `delete` may not be named, only the packages `array`, `date`, `dict`, `interpolate`, `join`,
  `math`, `regexp`, `strings`, `timezone` and `types` may be imported, and `${...}` in strings is refused.
- When it is not clear whether a `/` divides or starts a regular expression, the query is refused: put the division in
  parentheses. `\\` inside a regular expression is refused too.

1.x and 3.x are asked with `GET`. 2.x has no `GET` query API, so Flux is sent as `POST /api/v2/query`, which runs the
script and nothing else.

## WAN traffic with Telegraf

Telegraf reads the interface counters of the router by SNMP and writes them to InfluxDB (or shows them to Prometheus).
ttywall needs no source of its own for Telegraf. Addresses below are documentation addresses.

```toml
[[inputs.snmp]]
  agents = ["udp://192.0.2.1:161"]
  version = 2
  community = "public"
  interval = "30s"

  [[inputs.snmp.table]]
    name = "interface"
    oid = "IF-MIB::ifXTable"
    [[inputs.snmp.table.field]]
      name = "ifName"
      oid = "IF-MIB::ifName"
      is_tag = true

# InfluxDB 2.x / 3.x (use [[outputs.influxdb]] for 1.x)
[[outputs.influxdb_v2]]
  urls = ["http://influxdb.example.net:8086"]
  token = "$INFLUX_WRITE_TOKEN"   # Telegraf's own write token, not the one ttywall gets
  organization = "example"
  bucket = "telegraf"

# or, for the promql source
[[outputs.prometheus_client]]
  listen = ":9273"
```

The `IF-MIB` names need the MIB files on the Telegraf host. The download is `ifHCInOctets`, the upload `ifHCOutOctets`
(change the field for `wan.tx`), in bytes, hence `scale=8`.

InfluxDB 2.x:

```yaml
sources:
  - id: wan
    type: influxdb
    url: http://influxdb.example.net:8086
    version: "2"
    org: example
    token_env: INFLUX_TOKEN
    graphs:
      - 'wan.rx | unit=bit/s scale=8 | from(bucket: "telegraf") |> range(start: -24h) |> filter(fn: (r) => r._measurement == "interface" and r._field == "ifHCInOctets" and r.ifName == "eth0") |> aggregateWindow(every: 5m, fn: last, createEmpty: false) |> derivative(unit: 1s, nonNegative: true)'
      - 'wan.tx | unit=bit/s scale=8 | from(bucket: "telegraf") |> range(start: -24h) |> filter(fn: (r) => r._measurement == "interface" and r._field == "ifHCOutOctets" and r.ifName == "eth0") |> aggregateWindow(every: 5m, fn: last, createEmpty: false) |> derivative(unit: 1s, nonNegative: true)'
```

InfluxDB 1.x (`version: "1"`, `database: telegraf`):

```sql
SELECT non_negative_derivative(last("ifHCInOctets"), 1s) FROM "interface" WHERE "ifName" = 'eth0' AND time > now() - 24h GROUP BY time(5m) fill(none)
```

InfluxDB 3.x (`version: "3"`, `database: telegraf`), on one line in the settings:

```sql
SELECT t AS time, CASE WHEN v >= lag(v) OVER (ORDER BY t) THEN (v - lag(v) OVER (ORDER BY t)) / 300 END AS value
FROM (SELECT date_bin(INTERVAL '5 minutes', time) AS t, max("ifHCInOctets") AS v FROM interface
      WHERE "ifName" = 'eth0' AND time >= now() - INTERVAL '24 hours' GROUP BY 1) ORDER BY 1
```

With Prometheus instead, the [`promql`](promql.md) source takes
`wan.rx | unit=bit/s | rate(interface_ifHCInOctets{ifName="eth0"}[5m]) * 8`.

Then add a `graph` box of the source to a page ([docs/graph.md](../graph.md)). The series names `wan.rx` and `wan.tx`
are what the widget draws by default.

## What counts as a problem

| Object | Condition | Severity |
|---|---|---|
| Series | newest value >= `crit` or >= `warn` (`dir=below`: <=) | crit, warn |
| Series | no points, or none lately (older than 15 minutes and than three times the usual spacing): no fact, "no recent data" | `empty` (default ok) |
| Query | rejected by the server (HTTP 400/422), more than one series, values that are not numbers, or refused as not read-only | unknown, the others still work |

Unreachable, any other HTTP status or an answer that is not understood fails the source; wrong credentials are
`auth failed`. Server error texts are never shown. Facts: `<name>` (newest value), `queries`, `queries_failed`.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `graph` | The series ([graph.md](../graph.md)). | see graph.md |
| `table` | One row per series: newest value, state. | `query`, `max` |
| `meters` | One meter row per series. | `query`, `max` |
| `tiles` | Value blocks. | `query`, `max` |
| `kpi` | One value, large. | `query` |
| `problems` | This source's problem list. | `max` |

## Request rate

One request per graph line per poll, sequentially, every 60 seconds by default (10 seconds at least). `Test` runs every
query once and says how many points each gave.
