# PromQL plugin (`promql`)

Runs **instant queries** against Prometheus or VictoriaMetrics (Thanos and Mimir speak the same API) and turns the
answers into rows, meters, KPI tiles and facts, with warn/crit thresholds per query. **Range queries** become time series
for the [`graph` widget](../graph.md). Read-only: only `GET /api/v1/query` and `GET /api/v1/query_range`. For Mimir give
the URL with its prefix (`http://mimir.example.net/prometheus`).

## The account to create

Usually none (the query API is open in a cluster). Behind an authenticating proxy use a read-only credential:
the secret `token` (bearer) or `username` plus the secret `password` (basic). The credential should be allowed to
query only; the plugin never writes.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **URL.** Base URL of Prometheus or VictoriaMetrics, e.g. http://prometheus.example.net:9090 |
| `username` | string |  | **Username.** For basic authentication (the password is the secret) |
| `queries` | list of text |  | **Queries.** One per line: name / options / PromQL. Options (all optional, space separated): title="CPU" unit=% warn=70 crit=90 dir=above/below rows=instance,mountpoint group=instance min=0 max=100 empty=ok/info/warn/crit limit=100 |
| `graphs` | list of text |  | **Graphs (range queries).** One per line: name / options / PromQL, each giving exactly one series for the graph widget, e.g. wan.rx / unit=bit/s / rate(ifHCInOctets{ifName="eth0"}[5m])*8. Options: title unit scale warn crit dir=above/below empty=ok/info/warn/crit |
| `range_hours` | number | `24` | **Graph range (hours).** (h) |
| `step` | integer | `300` | **Graph step.** seconds between two points; range / step is at most 1999 (s) |
| `graph_refresh` | integer | `60` | **Graph refresh.** seconds between two range queries (s) *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token, when the endpoint needs one (optional) | `token_file: /path` or `token_env: VARIABLE` |
| `password` | Password for basic authentication, when a username is set (optional) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

Use `ca_file` or `fingerprint` for an internal certificate authority; avoid `verify: false`.

## Queries

`queries` has one line per query: `name | options | PromQL`. The name is lowercase letters, digits and `_`. The query is
the rest of the line, so it may contain `|`. Options are optional and space separated (`key="two words"` to quote):
`title`, `unit`, `warn`, `crit`, `dir` (`above` default, or `below`), `rows` (labels naming a row, comma separated),
`group` (label to group rows by), `min`, `max` (meter scale), `empty` (`ok` default, `info`, `warn`, `crit`), `limit`
(most rows, 1 to 500, default 100). A line that does not parse fails the source with a message naming the line (never
a value).

```yaml
queries:
  - 'cpu | title=CPU unit=% warn=70 crit=90 rows=instance | 100 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100'
  - 'disk_free | title="Disk free" unit=% warn=20 crit=10 dir=below rows=instance,mountpoint group=instance | node_filesystem_avail_bytes / node_filesystem_size_bytes * 100'
  - 'nodes_up | | count(up == 1)'
```

An instant vector gives one row per series, named by the `rows` labels (all labels when empty, the title for a
series without labels). A scalar gives one row. Rows are items `q/<name>/<row>`; two series with the same row name get
`#2`, `#3`. At most `limit` rows (default 100) are kept and the fact `<name>_truncated` says how many were left out.

## Graphs (range queries)

`graphs` has one line per series: `name | options | PromQL`. The name may have one dot (`wan.rx`, `wan.tx` are what the
`graph` widget draws by default). Each query must give exactly one series (use `sum()` or a label filter). Options:
`title`, `unit`, `scale` (multiplies every value), `warn`, `crit`, `dir`, `empty`. At most 16 lines. The range is
`range_hours` (default 24) in steps of `step` seconds (default 300), at most 1999 steps; it is asked again every
`graph_refresh` seconds (default 60).

```yaml
graphs:
  - 'wan.rx | unit=bit/s | sum(rate(ifHCInOctets{instance="192.0.2.1", ifName="eth0"}[5m])) * 8'
  - 'wan.tx | unit=bit/s | sum(rate(ifHCOutOctets{instance="192.0.2.1", ifName="eth0"}[5m])) * 8'
```

The newest value of a series is the fact `<name>`. A line with `warn` or `crit` is also a row `g/<name>`, judged by the
newest value. A series without points, or whose newest point is older than 15 minutes and than three times its usual
spacing, has no current value: no fact, and `empty` decides the severity. A rejected query or one with several series is unknown. A graph may not share a name with a query or one of its facts (`<name>_max`, ...).
`queries` may be left out when there are graphs.

## What counts as a problem

| Object | Condition | Severity |
|---|---|---|
| Row | `direction: above` (default): value >= `crit`, or >= `warn`. `below`: value <= `crit`, or <= `warn` | crit, warn |
| Row | Value is `NaN` (0/0, an idle rate) | `empty`, shown as `no value`, never a fact |
| Row | Value is `+Inf` / `-Inf` | compared with the thresholds, shown, never a fact |
| Query | Returns no series | `empty` (default ok: `up == 0` is legitimately empty; set warn for a metric that must exist) |
| Query | The server rejects it (HTTP 400/422, for example a syntax error) | unknown, other queries still work |

Any other failure (unreachable, HTTP 5xx, answer not understood) fails the whole source, and wrong credentials are
`auth failed`. Facts per query: `<name>` (the value of a single series, else the worst: the maximum, or the minimum with
`dir=below`), `<name>_max`, `<name>_min`,
`<name>_avg` (several series), `<name>_count`; and `queries`, `queries_failed`. Only finite numbers become facts.
So that facts cannot collide, a query may not be named `queries` or `queries_failed`, nor `<other query>_max` (`_min`,
`_avg`, `_count`, `_truncated`).

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `table` | Rows by query (and `group` group), value, state. | `query`, `max` |
| `meters` | One meter row per series; scale from `min`/`max`, 0-100 for `%`, else from the thresholds. | `query`, `max` |
| `tiles` | KPI blocks: label, value coloured by threshold, query name. | `query`, `max` |
| `kpi` | One value, large (the worst series when there are several). | `query` |
| `problems` | This source's problem list. | `max` |
| `graph` | The `graphs` series ([graph.md](../graph.md)). | see graph.md |

## Request rate

One `GET /api/v1/query` per query per poll, sequentially, every 30 seconds by default, and one
`GET /api/v1/query_range` per graph line every `graph_refresh` seconds. Keep queries cheap (recording
rules, short ranges). `Test` asks `1` and runs each graph query.
