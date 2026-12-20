# Loki plugin (`logql`)

Reads Grafana Loki: **counts** from LogQL instant metric queries (rows and facts with warn/crit thresholds), the
**last lines** of a log selector, and optionally the **alerts of Loki's ruler**. Read-only: only `GET` requests.

## The account to create

Usually none (Loki in a cluster is open). Behind a gateway use a read-only credential: the secret `token` (bearer) or
`username` plus the secret `password` (basic). A multi-tenant Loki needs `tenant`, sent as `X-Scope-OrgID`. The
credential only needs to query; the plugin never pushes logs and never changes rules.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **URL.** Base URL of Loki (or its gateway), e.g. http://loki.example.net:3100 |
| `username` | string |  | **Username.** For basic authentication (the password is the secret) |
| `tenant` | string |  | **Tenant (X-Scope-OrgID).** Sent as the X-Scope-OrgID header, for a multi-tenant Loki |
| `queries` | list of text |  | **Metric queries.** One per line: name / options / LogQL metric query, e.g. errors / title=Errors warn=5 crit=20 rows=app / sum by (app) (count_over_time({level="error"}[5m])). Options: title unit warn crit dir=above/below rows group min max empty=ok/info/warn/crit limit |
| `tails` | list of text |  | **Log tails.** One per line: name / options / selector, e.g. app / lines=8 label=app / {namespace="prod"} /= "error". Options: title, lines (1-50, default 10), since (minutes, default 60), label (stream label shown before each line) |
| `alerts` | boolean | `false` | **Ruler alerts.** Also read the alerts of Loki's ruler (firing and pending) |
| `alerts_path` | string | `"/prometheus/api/v1/alerts"` | **Ruler alerts path.** Path of the ruler's alerts API (it depends on the ruler's prefix) *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token, when the endpoint needs one (optional) | `token_file: /path` or `token_env: VARIABLE` |
| `password` | Password for basic authentication, when a username is set (optional) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

Use `ca_file` or `fingerprint` for an internal certificate authority; avoid `verify: false`.

## Metric queries

`queries` has one line per query: `name | options | LogQL`, in the same form as the [PromQL source](promql.md) (same
options: `title`, `unit`, `warn`, `crit`, `dir`, `rows`, `group`, `min`, `max`, `empty`, `limit`; same rows, facts and
widgets). The query must be a metric query (an instant vector or a scalar); a log selector here is
`unknown` ("not a metric query") and the other queries still work; use `tails` for log lines.

```yaml
queries:
  - 'errors | title=Errors warn=5 crit=20 rows=app | sum by (app) (count_over_time({level="error"}[5m]))'
  - 'rate | unit=/s | sum(rate({job=~".+"}[1m]))'
```

Rows are items `q/<name>/<row>`; facts are `<name>`, `<name>_max`, `<name>_min`, `<name>_avg`, `<name>_count`,
`queries`, `queries_failed`. A query Loki rejects (HTTP 400, for example a syntax error) is `unknown` and the others
still work; Loki's error text is never shown.

## Log tails

`tails` has one line per tail: `name | options | selector`. The selector is the rest of the line, so it may contain `|`
(`{namespace="prod"} |= "error"`). Options: `title`, `lines` (1 to 50, default 10), `since` (look back this many
minutes, 1 to 1440, default 60), `label` (a stream label shown before each line). The newest `lines` lines are kept,
shown oldest first. Lines are items `log/<name>/<nn>` with severity ok (a log line is never a problem by itself); use a
metric query with thresholds for that. The text is untrusted: terminal escape sequences (colours) are dropped, only printable characters are kept, whitespace is
collapsed and a line is cut at 400 characters. Lines live in memory only (the snapshot), never on disk. Fact
`log_<name>` is the number of lines. Query and tail names must differ.

Tails are off until you add one. Log lines can hold secrets (tokens, addresses, personal data): everyone who can see
the display, the text mirror or `/view` sees them, so pick a selector (and a line filter) that leaves such lines out.

## Ruler alerts

With `alerts: true` the plugin also reads the ruler's alert list (`alerts_path`, default
`/prometheus/api/v1/alerts`; set it when the ruler has another prefix).

| Object | Condition | Severity |
|---|---|---|
| Alert | `firing`, label `severity` is `critical` | crit |
| Alert | `firing`, `warning`, or any other or no severity | warn |
| Alert | `firing`, `info` or `none` | info |
| Alert | `pending` | info |

Facts `alerts_crit` and `alerts_warn` count the firing ones. Alerts are items `alert/<name>/<labels>`.

## What counts as a problem

Rows over their thresholds, rejected queries (unknown) and firing ruler alerts as above. Unreachable, HTTP 5xx or an
answer that is not understood fails the whole source; wrong credentials are `auth failed`.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `table` | Rows by query, value, state. | `query`, `max` |
| `meters` | One meter row per series. | `query`, `max` |
| `tiles` | KPI blocks coloured by threshold. | `query`, `max` |
| `kpi` | One value, large (the worst series). | `query` |
| `lines` | The latest log lines, oldest at the top, newest at the bottom. | `tail`, `max` |
| `alerts` | Ruler alerts, worst first (`CRIT`, `WARN`, `INFO` firing; `PEND` pending). | `max` |
| `problems` | This source's problem list. | `max` |

## Request rate

Per poll (every 30 seconds by default): one `GET /loki/api/v1/query` per metric query, one
`GET /loki/api/v1/query_range` per tail (with `limit`, bounded window) and one alerts `GET`, sequentially. Keep metric
queries short-ranged; `Test` asks `vector(1)`.
