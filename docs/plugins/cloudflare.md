# Cloudflare plugin (`cloudflare`)

Shows the state of a Cloudflare account through the Cloudflare API v4: the status and plan of the zones, the health
of Cloudflare Tunnels (`cloudflared`), optionally the expiry of the zones' edge certificates, each zone's SSL/TLS mode
and DNS record count, the requests, bandwidth and threats of the last 24 hours (with sparklines) and, if you list
them, DNS records that must exist. It polls every 120 seconds.

Read-only: it sends `GET` requests and, only with `traffic: true`, `POST /client/v4/graphql` with one fixed GraphQL
*query* (GraphQL takes a query as a POST body; the text is a constant in the plugin, never a mutation). It never
purges a cache, pauses a zone, or changes a record, a firewall rule or a tunnel.

## The account to create

Create an **API token** (My Profile, API Tokens, Create Token, custom token) with read permissions only and enter it
as the `api_token` secret:

| Permission | Needed for |
|---|---|
| Zone, Zone, Read | zone status and finding the zone of a DNS record |
| Zone, DNS, Read | the `records` checks and `dns_count: true` |
| Zone, SSL and Certificates, Read | only with `certificates: true` |
| Zone, Zone Settings, Read | only with `ssl_mode: true` |
| Zone, Analytics, Read | only with `traffic: true` |
| Account, Cloudflare Tunnel, Read | tunnel health (also lists the accounts) |
| Account, Account Settings, Read | only if you do not set `account_id`, to list the accounts |

Give the token only the zones and accounts you want shown. Leave out the permissions of features you turn off
(`zones: false`, `tunnels: false`). A token that lacks a permission makes the source `auth failed`; the message
names the permission (or the option that turns the feature off).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` | string (uri) | `"https://api.cloudflare.com"` | **API URL.** The Cloudflare API; change only for a test double *Advanced.* |
| `zones` | boolean | `true` | **Zones.** Show the status of the zones the token can read |
| `tunnels` | boolean | `true` | **Tunnels.** Show the health of Cloudflare Tunnels (needs Cloudflare Tunnel Read) |
| `account_id` | string |  | **Account ID.** Only this account for tunnels; empty: every account the token can read |
| `zone_names` | list of text |  | **Zone filter.** Only these zones (names, e.g. example.com); empty: all readable zones |
| `records` | list of rows |  | **DNS records to check.** Records that must exist (and, with content, match); a missing one is a problem |
| `certificates` | boolean | `false` | **Edge certificates.** Check the expiry of each active zone's edge certificates (needs SSL and Certificates Read) |
| `cert_warn_days` | integer | `14` | **Certificate warning (days).** An edge certificate expiring within this many days is a problem *Advanced.* |
| `ssl_mode` | boolean | `false` | **SSL mode.** Show each zone's SSL/TLS encryption mode (off, flexible, full, strict) (needs Zone Settings Read) |
| `dns_count` | boolean | `false` | **DNS record count.** Show how many DNS records each zone has (needs DNS Read) |
| `traffic` | boolean | `false` | **Traffic.** Requests, bandwidth and threats of the last 24 hours per zone, for the traffic widget (needs Analytics Read) |
| `traffic_interval` | integer | `300` | **Traffic refresh (seconds).** How often the traffic numbers are fetched again (hourly totals) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each state means here *Advanced.* |
| `severity.down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **state down.** |
| `severity.grace` | `ok` / `info` / `warn` / `crit` | `"warn"` | **state grace.** |
| `severity.pending` | `ok` / `info` / `warn` / `crit` | `"warn"` | **state pending.** |
| `severity.paused` | `ok` / `info` / `warn` / `crit` | `"warn"` | **state paused.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_token` | API token with read-only permissions (Zone: Zone Read, DNS Read, SSL and Certificates Read, Zone Settings Read, Analytics Read; Account: Cloudflare Tunnel Read) | `api_token_file: /path` or `api_token_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Zone `moved` or `deleted`; a zone in `zone_names` not found; tunnel `down`; edge certificate expired; DNS record missing or its zone not readable | crit (`down`) |
| Tunnel `degraded` (fewer connections than expected); edge certificate expiring within `cert_warn_days` (14); DNS record without the expected content | warn (`grace`) |
| Zone `pending` or `initializing` (name servers not switched yet); active zone without an active edge certificate; a zone or tunnel status this plugin does not know | warn (`pending`) |
| Zone paused; tunnel `inactive` (never connected) | warn (`paused`) |
| Cloudflare not reachable or rate limited | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Wrong or too weak token | `auth failed`, not retried quickly |

Items are named `zone example.com`, `cert example.com`, `tunnel node1` and `dns www.example.com A`. A fine zone
shows its plan as detail, followed by `SSL full` with `ssl_mode` and `12 records` with `dns_count` (the SSL mode and
record count are shown, not judged). The fact `zones` lists `{name, status, plan, ssl, records}` per zone. The certificate check takes the earliest expiry among the active certificates of the
zone's active certificate packs; paused and not yet active zones are not checked. Expected record content is
compared as an address for `A`/`AAAA` (`2001:db8::1` matches its long form) and without case or trailing dot for
`CNAME`/`NS`/`PTR`.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: items, up, down, other. Renders from 40x8 |
| `monitors` | Table of zones, tunnels and records, worst first. Box options `max` and `only_problems` |
| `problems` | The problems of this source |
| `traffic` | With `traffic: true`: per active zone the requests, bandwidth and threats of the last 24 hours, totals and an hourly sparkline each (sparklines from about 60 columns; at 40 columns the totals). Busiest zone first; box option `max` |

## Traffic

With `traffic: true` the plugin asks the GraphQL Analytics API for the hourly totals (`httpRequests1hGroups`:
requests, bytes, threats) of the last 24 hours, the current hour so far as the last point. Only active, not paused
zones are queried, at most 20. The numbers change once an hour, so each zone is fetched again only after
`traffic_interval` seconds (default 300), not on every poll. The fact `traffic` is a list of
`{zone, requests, bytes, threats}` with 24 hourly values each. A zone whose plan cannot run the query shows
Cloudflare's reason in the widget and the rest of the source keeps working; a token without Analytics Read makes
the source `auth failed`.

## Request rate

Per poll: one `GET /zones` page per 50 zones, one `GET /accounts` (without `account_id`) and one
`GET /accounts/<id>/cfd_tunnel` page per account and 50 tunnels, with `certificates` one
`GET /zones/<id>/ssl/certificate_packs` per active zone, with `ssl_mode` one `GET /zones/<id>/settings/ssl` and with
`dns_count` one `GET /zones/<id>/dns_records?per_page=1` per zone, one `GET /zones/<id>/dns_records` per configured
record, and with `traffic` one GraphQL query per active zone (at most 20) every `traffic_interval` seconds. Default every 120 seconds, well below the API limit of 1200 requests per 5 minutes.
