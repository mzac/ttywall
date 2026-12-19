# End of life plugin (`endoflife`)

Shows how long the software you run is still supported, from the public [endoflife.date](https://endoflife.date)
data: one row per product and release cycle (`debian 12`, `postgresql 16`, `kubernetes 1.33`) with the end-of-life
date and the days left. A cycle becomes a problem before it runs out, not after.

Read-only: only `GET <url>/api/<product>.json`. Nothing about your systems is sent: the request names the product
and nothing else. ttywall does not read the versions you run from other sources (yet): you name the cycles here.

## The account to create

None: endoflife.date is public and needs no login or key. The ttywall host must reach `https://endoflife.date`
(or the mirror in `url`). A 401/403 or other HTTP error is an ordinary failure, never `auth failed`.

## Request rate

Polite by design. The default interval is **one day**; a product's release table is cached in memory for 12 hours,
so even a shorter interval does not ask again sooner. A poll sends one small request per product that is not cached,
one after the other with a quarter-second pause, and identifies itself with a `User-Agent` of `ttywall`. If a fetch
fails while an older table is cached, the cached table is used (`stale` in the source facts) instead of blanking the
wall. The cache is lost on restart.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `products` * | list of text |  | **Products.** One per line: 'product:cycle' (debian:12, postgresql:16, kubernetes:1.33) or just 'product' for its newest cycle. Names as in endoflife.date/<product> |
| `warn_days` | integer | `90` | **Warn before EOL.** A cycle whose end of life is closer than this is a problem (days) |
| `url` | string (uri) | `"https://endoflife.date"` | **Service URL.** Base URL; change it only for a mirror or a test server *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.eol` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Past end of life.** |
| `severity.eol_soon` | `ok` / `info` / `warn` / `crit` | `"warn"` | **End of life within warn_days.** |
| `severity.support_ended` | `ok` / `info` / `warn` / `crit` | `"info"` | **Regular support ended (security fixes go on).** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

Entries are `product:cycle` or just `product` (the newest cycle). The product is the name in the endoflife.date URL
(`endoflife.date/debian`), the cycle as listed there (`12`, `1.33`, `22.04`). An unknown product or cycle makes the
source fail with a message saying which, so a typo is not mistaken for "all fine".

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| The end-of-life date is today or past (or the service says the cycle is over) | crit (`eol`) |
| The end of life is within `warn_days` (default 90) days | warn (`eol_soon`) |
| Regular support ended but security fixes continue until the end of life | info (`support_ended`) |
| No end of life announced, or still far away | ok |
| A product could not be fetched and nothing is cached (others could) | that row is `unknown`; if every fetch fails the source is `failed` |

The problem clears when the data changes (an extended end of life) or you move to a newer cycle in the options.

## Widgets

| Widget | Shows |
|---|---|
| `list` | Product, cycle, end-of-life date, days left (negative: past; `over` when the service marks a cycle as ended without a date) and state, soonest first. Renders from 32x5; narrow widths drop the state and date columns. Option `max` limits the rows |
| `problems` | The warn/crit rows only, worst first |

Facts: `products`, `stale`, `next_eol_days` and `next_eol` (the soonest end of life; negative days when a cycle is already past it), for value widgets and rules.
