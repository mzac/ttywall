# DNS resolver probes plugin (`dns`)

Asks each of your DNS resolvers to resolve names you choose, and shows which resolvers answer, how fast, and whether
the answers are right. Typical setup: your two LAN resolvers, one internal name and one external name.

It polls every **60 seconds** and sends one UDP datagram per resolver and name: a standard recursive `A` question
(`AAAA` when the expected address is IPv6) from a small built-in DNS client. That is an ordinary lookup, so **every
probe lands in the resolvers' query logs**: keep the interval slow and the list of names short (at most 40 probes,
resolvers times names). Nothing else is ever sent: no other query types, no zone transfers, no updates, no TCP
fallback (a truncated answer that carries addresses counts as an answer).

## The account to create

None: DNS probes need no login. The ttywall host must be allowed to reach UDP port 53 of each resolver (on Kubernetes
check the NetworkPolicy, in the Home Assistant app the app's own network). The common runtime options `verify`,
`ca_file` and `fingerprint` do not apply; `timeout` (default 2 seconds) is how long a resolver may take to answer.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `resolvers` * | list of text |  | **Resolvers.** One per line: 'address' or 'address:port' (IPv6: '[2001:db8::53]:53'), e.g. 192.0.2.53 |
| `names` * | list of text | `["example.com"]` | **Names to resolve.** One per line. Add '=address' to require that address in the answer (nas.example.net=192.0.2.10). Use one internal and one external name. Every name is asked of every resolver each time |
| `fail_after` | integer | `3` | **Failures in a row.** How many times in a row a resolver may stay silent before it is a problem |
| `slow_ms` | integer | `200` | **Slow above.** An answer slower than this is reported (info by default) (ms) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.no_answer` | `ok` / `info` / `warn` / `crit` | `"crit"` | **no answer.** |
| `severity.error` | `ok` / `info` / `warn` / `crit` | `"warn"` | **error.** |
| `severity.slow` | `ok` / `info` / `warn` / `crit` | `"info"` | **slow.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

A name may carry the address it must resolve to: `nas.example.net=192.0.2.10`. The answer must contain that address,
otherwise it is a *wrong answer* (a hijacked or stale record, a split-horizon resolver that is not splitting). A name
without an address only has to produce at least one `A` record.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| No answer `fail_after` times in a row (default 3: timeout, port closed or unreachable) | crit (`no_answer`) |
| No answer, but fewer times in a row than that | info, not a problem yet ("no answer in 2s (1 of 3)") |
| An error code (SERVFAIL, NXDOMAIN, REFUSED...), a wrong address, a malformed or empty answer | warn (`error`) |
| Answer slower than `slow_ms` (default 200 ms) | info (`slow`) |
| Bad option (an address that is not valid, too many probes) | the source is `failed` with the reason |

Each problem is one item per resolver and name (`192.0.2.53 example.com`), and clears with the next good answer. A
silent resolver for one name is also silent for the others, so you get one crit per name: put a single name per
resolver if you prefer one line. The plugin has no secrets.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | One row per resolver: state (`UP`, `DEGRADED` when some probes fail, `DOWN` when none answers), probes OK, average answer time; a last line "all 2 resolvers answer" or what is wrong. Renders from 40x8 |
| `probes` | Every probe (resolver and name) with its result, worst first |
| `times` | One bar per resolver with its average answer time in the last poll, coloured by the worst probe; `DOWN` when none answered |
| `problems` | The problems of this source |

## Request rate

One datagram per resolver and name per poll: 2 resolvers and 2 names make 4 queries a minute.
