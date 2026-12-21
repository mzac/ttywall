# CrowdSec plugin (`crowdsec`)

Shows what a CrowdSec Local API (LAPI) knows: the active decisions (bans and other remediations) counted by origin,
type and scenario, and, when a machine is configured, the recent alerts. Read-only towards CrowdSec: it never adds,
extends or deletes a decision and never changes an alert.

## The accounts to create

On the machine that runs the LAPI:

- **Decisions**: `cscli bouncers add ttywall`. The key it prints is the `bouncer_key` secret. A bouncer can only
  read decisions.
- **Alerts** (optional): `cscli machines add ttywall --password '<password>'`. Set its name as `machine_id` and the password as the `machine_password` secret. Without
  `machine_id` the alerts widget says so and the rest works.

How it talks to the LAPI: `GET /v1/decisions` with `X-Api-Key`; `GET /v1/alerts?since=...&limit=...` with the
machine's token. The token comes from `POST /v1/watchers/login`, the only request that is not a `GET` (it is the
machine signing in, it changes nothing in CrowdSec); the token is kept and the login repeated once when the LAPI
answers 401. Decisions marked `simulated` are not counted. The LAPI notes when a bouncer last pulled decisions, so `cscli bouncers list` shows
ttywall's last poll; that is the only trace the reads leave.

## Stale bouncers

Optional. Set `metrics_url` to CrowdSec's Prometheus endpoint (`:6060/metrics`, enabled in `config.yaml` under
`prometheus`). ttywall reads `cs_lapi_bouncer_requests_total` per bouncer (a plain `GET`). A bouncer whose counter did
not move for `bouncer_stale_after` seconds (default 900) becomes an `unknown` problem, because a bouncer that stopped
pulling keeps enforcing old decisions. The clock starts when ttywall first sees the bouncer (a ttywall restart does not
raise it), and a counter reset counts as a pull. Set the stale time above the slowest bouncer's pull interval. When
the metrics cannot be read, one `unknown` item says so; the decisions still work. A deleted bouncer keeps its counter in the
metrics until CrowdSec restarts, so it shows as stale until then. At most 50 bouncers are listed.

## Source addresses

Addresses of attackers are untrusted text and personal data. `ip_display` is `masked` by default (IPv4: the last octet
hidden, `192.0.2.x`; IPv6: only the first 48 bits shown, `2001:db8:1:x`), `full`, or `hidden`. The masking happens in the plugin before the data is stored, so a masked
address does not appear in `/api/v1/state`, the text mirror, MQTT or a display. Control characters and over-long
values from CrowdSec are dropped.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Local API URL.** Base URL of the CrowdSec Local API, e.g. http://crowdsec.example.net:8080 |
| `machine_id` | string |  | **Machine id.** Machine that may read alerts. Empty: only the decisions are shown |
| `ip_display` | `masked` / `full` / `hidden` | `"masked"` | **Source addresses.** masked: last IPv4 octet hidden; full: shown as is; hidden: not shown |
| `alert_window` | integer | `3600` | **Alert window.** How far back alerts count and are listed (s) |
| `alert_warn` | integer | `0` | **Warn above alerts.** Warning when more alerts than this arrived within the window. 0: never |
| `alert_limit` | integer | `50` | **Alerts read.** Most alerts read per poll (more when Warn above alerts is higher); the count shows a + when reached *Advanced.* |
| `metrics_url` | string (uri) |  | **Metrics URL.** CrowdSec's Prometheus endpoint, e.g. http://crowdsec.example.net:6060/metrics. Set it to flag a bouncer that stopped asking for decisions. Empty: not checked |
| `bouncer_stale_after` | integer | `900` | **Bouncer stale after.** A bouncer whose request counter did not move for this long is unknown (s) *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `bouncer_key` | Bouncer API key (cscli bouncers add ttywall): reads the decisions | `bouncer_key_file: /path` or `bouncer_key_env: VARIABLE` |
| `machine_password` | Password of a machine (cscli machines add ttywall --password ...): reads the alerts; only with a machine id | `machine_password_file: /path` or `machine_password_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| More than `alert_warn` alerts within `alert_window` (only with a machine; 0 = never; at least `alert_warn` + 1 alerts are read then) | warn |
| The LAPI is not reachable or answers garbage | the source is `failed`: an unknown problem, last data stays with its age |
| Wrong bouncer key or machine password | `auth failed`, not retried quickly |

Decisions themselves are never a problem: a ban means CrowdSec is working. Whether a particular bouncer (firewall,
proxy) is still alive cannot be read with a bouncer key; that is not shown.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: active decisions, bans, alerts in the window, top origin, and the decisions per origin. Renders from 40x8 |
| `alerts` | Recent alerts, newest first: age, scenario, source (per `ip_display`), country, events. Option `max` |
| `scenarios` | Active decisions per scenario (top 10). Option `max` |
| `problems` | The problems of this source |

## Request rate

One `GET /v1/decisions` per poll (default every 60 seconds; with a large community blocklist the answer can be several
MiB, so raise `interval` if the LAPI is small) and one `GET /v1/alerts` with a machine. Answers over 32 MiB are refused.
