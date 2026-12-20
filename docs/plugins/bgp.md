# BGP plugin (`bgp`)

Shows how your own prefixes look on the internet, from the public **RIPEstat Data API**
(`https://stat.ripe.net/data/<call>/data.json`, no key, no login): how many RIPE RIS route collectors see each prefix,
which AS originates it, whether RPKI validates that origin, which more-specifics exist, and what your ASes announce.
It is for people who run their own ASN and prefixes. Read-only; ttywall only issues `GET` requests.

Every request carries the `sourceapp` parameter RIPEstat asks clients to send. The default is the generic name
`ttywall`; set `sourceapp` to your own tag if you like, but keep personal data out of it (letters, digits, `.`, `_`, `-`).

RIPE Atlas measurements (the `bgp.atlas` widget of the idea) are not built.

## The account to create

None. Use `ca_file` or `fingerprint` only behind a mirror with an internal certificate authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `prefixes` * | list of rows |  | **Prefixes.** The prefixes you announce, with the AS that should originate them. In a file '192.0.2.0/24 AS64496 Name' also works |
| `asns` | list of text |  | **AS numbers.** Also list what these ASes announce; a prefix that is not in the list (and no more-specific of one) is reported |
| `min_visibility` | number | `80` | **Minimum visibility.** Below this share of route collectors seeing the prefix it is a problem (%) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.not_visible` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Seen by no route collector.** |
| `severity.low_visibility` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Visibility below the minimum.** |
| `severity.origin_mismatch` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Announced by an AS that is not the expected origin (possible hijack).** |
| `severity.rpki_invalid` | `ok` / `info` / `warn` / `crit` | `"crit"` | **RPKI invalid (wrong origin or too long).** |
| `severity.rpki_unknown` | `ok` / `info` / `warn` / `crit` | `"info"` | **No ROA covers it (RPKI not found).** |
| `severity.more_specific` | `ok` / `info` / `warn` / `crit` | `"warn"` | **A more-specific of the prefix that is not in the list.** |
| `severity.unlisted` | `ok` / `info` / `warn` / `crit` | `"warn"` | **An AS announces a prefix that is not in the list.** |
| `url` | string (uri) | `"https://stat.ripe.net"` | **Service URL.** Base URL; change it only for a mirror or a test server *Advanced.* |
| `sourceapp` | string | `"ttywall"` | **sourceapp.** Name RIPEstat sees as the client (letters, digits . _ -); no personal data *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

`prefixes` takes one entry per prefix: a row (prefix, origin AS, name) in the web form, in a file either
`{prefix: 192.0.2.0/24, origin: AS64496, name: Office}` or the text `192.0.2.0/24 AS64496 Office`. The origin is the AS
(or several, `AS64496,AS64497`) that should announce the prefix; leave it empty to accept any origin. `asns` lists
ASes whose announced prefixes are compared with your list.

## What counts as a problem

One item per prefix (the key is the prefix, the title its name); its severity is the worst of the conditions, the
detail names them. Severities can be changed in `severity`.

| Condition | Severity (key in `severity`) |
|---|---|
| No route collector sees the prefix | crit (`not_visible`) |
| Fewer than `min_visibility` percent (default 80) of the collectors see it | warn (`low_visibility`) |
| An origin AS other than the expected ones announces it (possible hijack) | crit (`origin_mismatch`) |
| RPKI `invalid_asn` or `invalid_length` for the expected (else the first seen) origin | crit (`rpki_invalid`) |
| RPKI `unknown` (or `not_found`): no ROA covers the prefix | info (`rpki_unknown`) |
| A more-specific of the prefix is announced that is not in your list | warn (`more_specific`), item `prefix/more-specific/<sub>`, at most 5 per prefix |
| An AS in `asns` announces a prefix that is neither in the list nor inside a listed one | warn (`unlisted`), item `AS<n>/<prefix>`; prefixes RIPEstat saw only earlier in its two-week window (withdrawn) do not count |
| One prefix (or AS) not readable while others are | that item is `unknown`; the others stay current |
| Nothing readable (HTTP error, rate limit, malformed answer) | the source fails: an unknown problem, the last data stays with its age |

Everything in the answers is untrusted: AS numbers and prefixes are parsed as numbers and networks, never shown as
received text.

## Widgets

| Widget | Shows |
|---|---|
| `prefixes` | One row per prefix, worst first: status, name, prefix, origin AS, visibility, RPKI state, note (narrow boxes drop the note, RPKI and name first). Box options `max` and `only_problems`. Renders from 40x8 |
| `problems` | The problems of this source |

## Request rate

Per poll: one `routing-status` and one `rpki-validation` per prefix, one `announced-prefixes` per AS, at most three
at a time. The default interval is 15 minutes and the plugin never polls faster than every 5 minutes (a shorter
`interval` is raised). With 10 prefixes that is about 20 small requests every 15 minutes. HTTP 429 fails the poll with
a message to raise the interval.
