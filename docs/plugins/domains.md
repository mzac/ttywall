# Domain registration plugin (`domains`)

Watches when your domain names expire. It asks the registry's RDAP server (the JSON successor of WHOIS) for each
domain you list, finds the right server through IANA's RDAP bootstrap file, and shows the expiry date, the registrar
and the days left. It complements a certificate source (TLS expiry): a lapsed domain takes the certificate and
everything else with it. Read-only, no account and no credentials, no WHOIS scraping.

## The account to create

None. RDAP is public and needs no account, key or permission; nothing secret is configured or sent.

## How it asks

1. `GET https://data.iana.org/rdap/dns.json` once a day (cached): which RDAP server serves which top-level domain.
2. `GET <registry RDAP server>/domain/<name>` for each domain, one request at a time per registry server with a
   pause between two (registries rate-limit RDAP). The default interval is one day; each next poll starts up to
   10 % of the interval (at most an hour) later, at random, so several servers do not ask at the same moment.

If the daily refresh of the bootstrap file fails, the copy already fetched keeps being used.

Top-level domains without an RDAP server in the bootstrap file (some country-code domains) are shown as `unknown`
with that reason. Registries that do not publish an expiry date (some ccTLDs) are `unknown`: "no expiry date
published". A domain the registry does not know (expired and deleted, or a typo) is critical.

If a registry fails for one domain (rate limit, outage), the earlier answer of that domain is shown for up to three
days, marked "earlier answer"; after that the domain is `unknown`. When no domain can be looked up at all the source
is `failed`, not "all fine".

## Checked against real registries

On 2026-12-20 the lookups were run against the live IANA bootstrap file and the public RDAP servers of `.com`,
`.net`, `.org`, `.fr`, `.uk`, `.nl`, `.cz`, `.pl`, `.no` and `.ca`, asking only for the registries' own and reserved
names. `.ch`, `.de`, `.io`, `.it`, `.at`, `.se`, `.jp`, `.us`, `.eu` and `.dk` had no RDAP server in the bootstrap file
(the domain is `unknown`, "no RDAP server for this top-level domain"). What differs between registries, and what the
source does:

- Expiry: the `.com`, `.net`, `.org`, `.fr`, `.cz` and `.pl` registries publish an `expiration` event; the `.uk`, `.nl`
  and `.no` registries do not, and such a domain is `unknown` ("the registry publishes no expiry date"). The event
  name is read in any letter case.
- Dates come as `Z`, as `+00:00`, with milliseconds or with nanoseconds; all are read.
- Status words come as `client transfer prohibited`, `serverDeleteProhibited` or `locked` (`.nl`); they are
  normalised, and a registry may send none.
- A registry may send an empty or no nameserver list; the nameserver check then compares empty sets.
- Name restrictions: a 404 can carry an RFC 9083 error object (for example `.ca` for a restricted name); its
  description is shown after "not found at the registry".
- HTTP 429 is shown with the `Retry-After` value when sent; the earlier answer stays on screen for up to three days.
  A 429 could not be provoked against the live servers (one request each), it is covered by the fake server only.
- Redirects are followed.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `domains` * | list of text |  | **Domains.** Registered domain names to watch, e.g. example.com (not sub-domains) |
| `warn_days` | integer | `30` | **Warn within.** Expiry within this many days is a warning (days) |
| `crit_days` | integer | `7` | **Critical within.** Expiry within this many days (or already expired) is critical (days) |
| `warn_on_hold` | boolean | `true` | **Warn on hold status.** clientHold or serverHold at the registry (the domain does not resolve), or redemptionPeriod, pendingDelete, pendingRestore (expired, about to be deleted) |
| `warn_on_ns_change` | boolean | `true` | **Warn when nameservers change.** Compared with the previous lookup since ttywall started |
| `ns_change_days` | integer | `7` | **Keep the change visible.** How long a nameserver change stays a warning (days) *Advanced.* |
| `bootstrap_url` | string (uri) | `"https://data.iana.org/rdap/dns.json"` | **RDAP bootstrap file.** IANA's list of the RDAP server of each top-level domain *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| Expires within `crit_days` (default 7), or already expired | crit |
| Expires within `warn_days` (default 30) | warn |
| `clientHold` or `serverHold` at the registry, or `redemptionPeriod`, `pendingDelete`, `pendingRestore` (option `warn_on_hold`) | warn |
| Nameservers differ from the previous lookup (option `warn_on_ns_change`), for `ns_change_days` (default 7) | warn |
| Domain not found at the registry | crit |
| No RDAP server for the top-level domain, no expiry published, lookup failed for days | unknown |
| IANA not reachable at the first lookup, every registry not reachable, malformed answer | the source is `failed`; the last data stays on screen with its age |

The nameserver comparison needs a baseline: the first lookup is the baseline only when no saved one exists. The baseline (nameservers and change time per domain) is kept in the runtime state in the database and survives restarts.
A change is a warning for `ns_change_days` and then becomes the new normal. The last nameserver set of each domain
is kept in the runtime state, so a change made while ttywall was down is reported after it starts. Requests to the
registries send the User-Agent `ttywall/<version>` and nothing else that identifies you.

## Widgets

| Widget | Shows |
|---|---|
| `list` | Table: domain, registrar, expiry date, days left (`HOLD` when on hold), soonest expiry first. Box options `max` and `only_problems`. Renders from 40x8 |
| `problems` | The problems of this source |

## Request rate

One bootstrap file a day and one RDAP request per domain per poll (default once a day, plus jitter). Do not set a
short interval.
