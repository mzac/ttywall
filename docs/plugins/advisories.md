# Security advisories plugin (`advisories`)

Shows new security advisories for the software you run, from two public sources: the CISA catalog of **known
exploited vulnerabilities** (KEV, one JSON file) and the **GitHub security advisories** list (reviewed advisories
for packages in the ecosystems you name). Each advisory that matches your list and is new (added or published within
`days`, default 14) is one row; it goes away on its own when it gets older. A KEV entry is `crit` by default, a
critical GitHub advisory (severity critical or CVSS 9.0 and up) `warn`, any other advisory `info`. Acknowledge a row in
ttywall to quiet it.

Read-only: only `GET` of the KEV file and of `<github_url>/advisories`. Nothing about your systems is sent except the
vendor/product words you list being matched locally, and the package names you list (as the `affects` filter of the
GitHub request).

## The account to create

None for KEV. GitHub's advisory list is public; without a token it allows 60 requests per hour per address: enough
for the hourly poll of up to 20 packages, but a shorter `interval` or other GitHub clients on the same address can
exceed it. An optional `token` (secret) raises that limit: create a fine-grained
or classic token with **no scopes and no repository access** (public data only). A rejected token is `auth failed`.

## Request rate

Polite by design. The default interval is **one hour**. Every feed is fetched with a conditional request
(`If-None-Match` / `If-Modified-Since`), so an unchanged feed costs an empty `304` answer (GitHub does not count
those against the limit when a token is used). The answers (only the matching rows, trimmed) are kept in the source's
saved state, so a restart does not refetch everything. If a feed cannot be fetched, the cached rows are used (`stale`
in the facts) instead of blanking the wall; with nothing cached the source fails (`failed_feeds` counts feeds that
failed while another worked). The GitHub requests go one after the other with a half-second pause. The KEV file is
about 1 MB when changed.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `products` | list of text |  | **Vendors / products.** One per line: a word of the vendor or product name as in the CISA KEV catalog (fortinet, exchange, openssh), matched case-insensitively |
| `packages` | list of text |  | **Packages.** One per line: 'ecosystem:package' (pip:django, npm:lodash, go:github.com/example/lib) for GitHub security advisories; ecosystems: actions, composer, erlang, go, maven, npm, nuget, other, pip, pub, rubygems, rust, swift |
| `days` | integer | `14` | **Show new for.** An advisory is shown for this long after it was added to KEV or published (days) |
| `min_severity` | `low` / `medium` / `high` / `critical` | `"high"` | **Lowest GitHub severity.** GitHub advisories below this level are left out |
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
<!-- END GENERATED:options -->

Vendors / products are matched case-insensitively at the start of a word of `vendorProject product` of a KEV entry
(`fortinet`, `exchange`, `sample corp`; `forti` matches FortiOS, `ssh` does not match OpenSSH); a short word can
match more than you mean. Saving checks the lists: at least one vendor/product (with the KEV catalog on) or one
package is needed. Packages are
`ecosystem:package`, for example `pip:django`, `npm:lodash`, `go:github.com/example/lib`. Changing the vendor list
discards the cached KEV rows. An advisory that is in KEV and in GitHub with the same CVE shows once, as KEV.
Text from the feeds is untrusted: only printable characters are kept and it is truncated.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| A matching CVE was added to KEV within `days` | crit (`kev`) |
| A GitHub advisory for a listed package, published within `days`, severity critical or CVSS 9+ | warn (`critical`) |
| Another GitHub advisory at or above `min_severity` | info (`advisory`) |
| A feed cannot be fetched and nothing is cached (the other feed could) | the source stays fresh; if all fail it is `failed` |

Withdrawn advisories are ignored.

## Widgets

| Widget | Shows |
|---|---|
| `list` | CVE (or GHSA id), product, score (or level), KEV flag and date; known exploited first, then by severity, then newest. Renders from 32x5; narrow widths drop the date. Option `max` limits the rows |
| `problems` | The warn/crit rows only, worst first |

Facts: `advisories`, `kev` (rows from KEV), `stale`, `failed_feeds`.

## Not built yet

NVD (CVE API 2.0 with CVSS and CPE matching; strict rate limits) and matching versions from other sources' facts.
