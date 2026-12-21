# Internet outages plugin (`internet_outages`)

Is it us or the internet? For the countries and AS numbers you name (your ISP's, for example), shows whether a regional
internet outage is going on, from two outage observatories:

- **IODA** (Internet Outage Detection and Analysis, Georgia Tech): public, no account.
- **Cloudflare Radar** outage annotations: needs a free API token.

One row per region. A region with an outage under way is a problem (`warn` by default); one whose outage ended within
the look-back is an `ok` row saying so.

Read-only: only `GET` requests. Nothing about you is sent: the requests carry the country codes and AS numbers you
configured, never your address or position.

## The account to create

- `ioda`: none. The ttywall host must reach `https://api.ioda.inetintel.cc.gatech.edu` (or `ioda_url`). A 401/403 is `auth failed`.
- `cloudflare`: a Cloudflare API token with **Account > Radar > Read** (nothing else), stored in the write-only secret
  `api_token`. A rejected token is `auth failed`; a missing one is a configuration error. The ttywall host must reach
  `https://api.cloudflare.com` (or `cloudflare_url`).

## Request rate

Polite: the default interval is **10 minutes**. A poll sends one IODA request per region, and with Cloudflare two
requests (all countries, all AS numbers), each with a `User-Agent` of `ttywall`. Both services publish slowly: a shorter
interval gains nothing. If one data source is down, regions it cannot confirm show `unknown` (never a false `ok`) unless
the other source reports an outage; if all are down the source fails with back-off.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `countries` | list of text |  | **Countries.** ISO 3166 two-letter codes, e.g. DE, US |
| `asns` | list of text |  | **AS numbers.** Autonomous systems, for example your ISP's (AS64500 or 64500) |
| `providers` | list of text | `["ioda"]` | **Data sources.** ioda and/or cloudflare, one per line. ioda needs no account; cloudflare needs the api_token secret |
| `lookback_hours` | integer | `24` | **Look back.** How far back outages are asked for (hours) |
| `ioda_min_score` | number | `0` | **IODA minimum score.** Ignore IODA events scoring below this (0 = all) *Advanced.* |
| `ioda_url` | string (uri) | `"https://api.ioda.inetintel.cc.gatech.edu"` | **IODA URL.** *Advanced.* |
| `cloudflare_url` | string (uri) | `"https://api.cloudflare.com"` | **Cloudflare URL.** *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.outage` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Outage under way in a region.** |
| `severity.ended` | `ok` / `info` / `warn` / `crit` | `"ok"` | **Outage ended within the look-back.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_token` | Cloudflare API token with Account > Radar > Read (only for provider cloudflare) | `api_token_file: /path` or `api_token_env: VARIABLE` |
<!-- END GENERATED:options -->

Name at least one country or AS number. IODA scores events (`ioda_min_score` drops weak ones; 0 keeps all). An IODA event
counts as under way while its end is within 15 minutes of now. Text from the services (the cause of a Radar outage) is
cleaned to printable ASCII and shortened.

## Widgets

- `internet_outages.list`: region, state, how long, source; outages first. Option `max` (rows).
- `internet_outages.tile`: one small status tile per region (`ok` / `OUTAGE` / `?`).
- `internet_outages.problems`: the standard problem list.

## What counts as a problem

A region with an outage under way: `warn` by default (`severity.outage`). An ended outage (`severity.ended`, default `ok`)
and a region without outages are `ok`; a region a failing source cannot confirm is `unknown`.

## Facts and items

Item key `country/<CC>` or `asn/<number>`; labels `state` (`outage|ended|ok|unknown`), `sources`, `since_ts`. Facts:
`regions`, `outages` (regions with an outage), `provider_errors`.

## Not built

Region (state/province) level for IODA, traffic-anomaly series from Radar and a map.
