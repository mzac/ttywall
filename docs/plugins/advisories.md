# Security advisories plugin (`advisories`)

Shows new security advisories for the software you run, from three public sources: the CISA catalog of **known
exploited vulnerabilities** (KEV, one JSON file), the **GitHub security advisories** list (reviewed advisories
for packages in the ecosystems you name) and the **NVD** (National Vulnerability Database) CVE API 2.0, for products
named as in NVD's CPE names, optionally with the version you run. Each advisory that matches your list and is new (added or published within
`days`, default 14) is one row; it goes away on its own when it gets older. A KEV entry is `crit` by default, a
critical GitHub advisory (severity critical or CVSS 9.0 and up) `warn`, any other advisory `info`. Acknowledge a row in
ttywall to quiet it.

This product uses the NVD API but is not endorsed or certified by the NVD.

Read-only: only `GET` of the KEV file, of `<github_url>/advisories` and of
`https://services.nvd.nist.gov/rest/json/cves/2.0` (that host is fixed). Sent out: the package names you list (the
`affects` filter of the GitHub request) and the `vendor:product` of each NVD product. Your vendor/product words for
KEV are matched locally, and **your versions are never sent**: which versions a CVE affects is worked out here.

## The account to create

None for KEV. GitHub's advisory list is public; without a token it allows 60 requests per hour per address: enough
for the hourly poll of up to 20 packages, but a shorter `interval` or other GitHub clients on the same address can
exceed it. An optional `token` (secret) raises that limit: create a fine-grained
or classic token with **no scopes and no repository access** (public data only). A rejected token is `auth failed`.

**NVD API key** (optional, secret `nvd_api_key`): without one NVD allows 5 requests in a rolling 30 seconds per
address, with one 50. Ask for a key at <https://nvd.nist.gov/developers/request-an-api-key> (you accept NVD's terms
of use). It is sent in the `apiKey` header, only to that host (redirects are not followed). A rejected key is
`auth failed`.

## Request rate

Polite by design. The default interval is **one hour**. Every feed is fetched with a conditional request
(`If-None-Match` / `If-Modified-Since`), so an unchanged feed costs an empty `304` answer (GitHub does not count
those against the limit when a token is used). The answers (only the matching rows, trimmed) are kept in the source's
saved state, so a restart does not refetch everything. If a feed cannot be fetched, the cached rows are used (`stale`
in the facts) instead of blanking the wall; with nothing cached the source fails (`failed_feeds` counts feeds that
failed while another worked). The GitHub requests go one after the other with a half-second pause. The KEV file is
about 1 MB when changed.

NVD: one query per product (more pages only above 500 CVEs, at most 4), at most **once every two hours** per product
whatever the `interval`, the answers kept over a restart (in what fits beside the other feeds in 64 KiB). Requests are
6.5 seconds apart without a key and 1 second apart with one, counted across all advisories sources of one ttywall (not
across other programs behind the same address). Ten products without a key take about a minute. After HTTP 403, 429 or
503 no further NVD request is made for 10 minutes, doubling up to 6 hours (or `Retry-After` if longer), also after a
restart; the cached rows stay. The connection test asks NVD for at most two products.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `products` | list of text |  | **Vendors / products.** One per line: a word of the vendor or product name as in the CISA KEV catalog (fortinet, exchange, openssh), matched case-insensitively |
| `cpes` | list of text |  | **NVD products.** One per line, as in NVD's CPE names: 'vendor:product' (any version), 'vendor:product:version' or 'vendor:product:fact:<source id>.<fact key>' (the running version from another source's fact); 'cpe:2.3:o:vendor:product' for an operating system. NVD looks back at most 120 days |
| `packages` | list of text |  | **Packages.** One per line: 'ecosystem:package' (pip:django, npm:lodash, go:github.com/example/lib) for GitHub security advisories; ecosystems: actions, composer, erlang, go, maven, npm, nuget, other, pip, pub, rubygems, rust, swift |
| `days` | integer | `14` | **Show new for.** An advisory is shown for this long after it was added to KEV or published (days) |
| `min_severity` | `low` / `medium` / `high` / `critical` | `"high"` | **Lowest severity.** GitHub advisories and NVD CVEs below this level are left out (not those known to be exploited) |
| `kev` | boolean | `true` | **CISA KEV catalog.** Watch the CISA catalog of known exploited vulnerabilities (needs vendors / products) |
| `kev_url` | string (uri) | `"https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json"` | **KEV feed URL.** Change it only for a mirror or a test server *Advanced.* |
| `github_url` | string (uri) | `"https://api.github.com"` | **GitHub API URL.** Change it only for GitHub Enterprise or a test server *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each kind of advisory means here *Advanced.* |
| `severity.kev` | `ok` / `info` / `warn` / `crit` | `"crit"` | **Known exploited (CISA KEV).** |
| `severity.critical` | `ok` / `info` / `warn` / `crit` | `"warn"` | **Critical advisory (GitHub).** |
| `severity.advisory` | `ok` / `info` / `warn` / `crit` | `"info"` | **Other new advisory.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Optional GitHub token (no scopes needed): only raises the rate limit of the advisories list | `token_file: /path` or `token_env: VARIABLE` |
| `nvd_api_key` | Optional NVD API key: raises the NVD rate limit from 5 to 50 requests in 30 seconds | `nvd_api_key_file: /path` or `nvd_api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

Vendors / products are matched case-insensitively at the start of a word of `vendorProject product` of a KEV entry
(`fortinet`, `exchange`, `sample corp`; `forti` matches FortiOS, `ssh` does not match OpenSSH); a short word can
match more than you mean. Saving checks the lists: at least one vendor/product (with the KEV catalog on) or one
package is needed. Packages are
`ecosystem:package`, for example `pip:django`, `npm:lodash`, `go:github.com/example/lib`. Changing the vendor list
discards the cached KEV rows. An advisory that is in KEV and in GitHub or NVD with the same CVE shows once, as KEV;
one in GitHub and NVD shows as the GitHub row, unless NVD marks it as known exploited.
Text from the feeds is untrusted: only printable characters are kept and it is truncated.

## NVD products and versions

Each line of `cpes` is the vendor and product of a CPE name (search <https://nvd.nist.gov/products/cpe/search> for the
spelling), at most 10:

| Line | Meaning |
|---|---|
| `example:server` | Every new CVE of the product, whatever version |
| `example:server:2.4.1` | Only CVEs that affect 2.4.1 |
| `example:server:fact:app1.version` | The version is the fact `version` of the source `app1` |
| `cpe:2.3:o:example:os:7.2` | The same for an operating system (`o`) or hardware (`h`); without the prefix it is an application (`a`) |

Versions are compared by their dotted numbers (`1.10` is after `1.9`, a leading `v` and `+build` metadata are
ignored). **A version that cannot be told is never counted as safe or as affected:**

- A fact that is missing, is not a version (a number such as 1.3 is refused: it may have been 1.30; text is needed), or comes from a source that is not fresh: one `unknown` row for the product
  ("version not known", with the number of recent CVEs not checked) instead of CVE rows. The fact is looked at again
  every minute, without a request. Which sources publish a version fact is listed on their own docs pages.
- A CVE that cannot be decided (equal numbers with a different suffix such as `2.0.0-rc1` against `2.0.0`, a patch level
  in the CPE, version `-`): an `unknown` row, "may affect ..., cannot tell"; the product column ends in `?`.

`unknown` rows count as problems, like every "cannot tell" in ttywall; acknowledge or mute them as usual.

Limits to know:

- A CVE is found only once NVD has given it CPE names. NVD can take days or weeks (some are never analysed), and the
  window is by **publication** date: a CVE analysed after `days` have passed is never shown. Use a larger `days` for
  NVD products (NVD looks back at most 120 days whatever `days` says), and keep the KEV catalog on for what is
  exploited now.
- Only vulnerabilities published within `days` are listed, not every old one your version still has.
- CPE applicability that depends on a platform ("this application on that operating system") is judged by the
  product alone.
- More than 100 CVEs of one product in the window at or above `min_severity`: the newest 100 are checked and an
  `unknown` row says so (a browser can reach that in a month: use a shorter `days` or a higher `min_severity`).

The data comes from the NVD, so the wall says "This product uses the NVD API but is not endorsed or certified by the
NVD." on the bottom border of an advisories box where it fits, and always in its details view (`i`).

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| A matching CVE was added to KEV within `days` | crit (`kev`) |
| A GitHub advisory for a listed package, published within `days`, severity critical or CVSS 9+ | warn (`critical`) |
| Another GitHub advisory at or above `min_severity` | info (`advisory`) |
| An NVD CVE that affects your product (version), at or above `min_severity` (or without a score yet, or known exploited) | warn (`critical`) if CRITICAL or CVSS 9+, else info (`advisory`); crit (`kev`) if NVD marks it as known exploited |
| NVD cannot be decided for your version, or the version is not known | unknown (not configurable) |
| A feed cannot be fetched and nothing is cached (the other feed could) | the source stays fresh; if all fail it is `failed` |

Withdrawn advisories and rejected CVEs are ignored. CVSS is the newest version NVD gives (4.0, 3.1, 3.0, 2), the
primary (NVD) score when there are several.

## Widgets

| Widget | Shows |
|---|---|
| `list` | CVE (or GHSA id), product, score (or level), KEV flag and date; known exploited first, then by severity, then newest. Renders from 32x5; narrow widths drop the date. Option `max` limits the rows |
| `problems` | The warn/crit rows only, worst first |

Facts: `advisories` (CVE and advisory rows), `kev` (rows from KEV), `stale`, `failed_feeds`; with NVD products also
`nvd`, `credit` and `credit_required`.
