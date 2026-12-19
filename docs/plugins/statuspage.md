# Status pages plugin (`statuspage`)

Shows the status of the SaaS you depend on (a code host, a CDN, your ISP, a DNS provider) from their public
**Atlassian Statuspage** (`GET <page>/api/v2/summary.json`), the format most vendors publish. One instance lists
several pages. Read-only; the pages are public, so there are no credentials.

Polling is polite: one request per page and poll, never more often than once a minute (a shorter `interval` is
raised to 60 seconds), and the plugin revalidates with the page's `ETag` (`If-None-Match`), so an unchanged page
costs a `304` without a body.

Not built (the format differs): instatus, Better Stack, status.io and RSS/Atom feeds. Pages that are not an
Atlassian Statuspage are reported as "not an Atlassian Statuspage".

## The account to create

None. Use `ca_file` or `fingerprint` only for a page behind an internal certificate authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `pages` * | list of text |  | **Status pages.** One per line: 'Name / https://status.example.com' (Atlassian Statuspage); the name is optional (default: the host) |
| `components` | list of text |  | **Components.** Only components with these names (patterns with * allowed, any page); empty: all |
| `severity` | group |  | **Severity mapping.** What each component state means here *Advanced.* |
| `severity.degraded` | `ok` / `info` / `warn` / `crit` | `"warn"` | **degraded performance.** |
| `severity.partial` | `ok` / `info` / `warn` / `crit` | `"warn"` | **partial outage.** |
| `severity.major` | `ok` / `info` / `warn` / `crit` | `"crit"` | **major outage.** |
| `severity.maintenance` | `ok` / `info` / `warn` / `crit` | `"info"` | **maintenance in progress.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

Each entry of `pages` is `Name | https://status.example.com`; the name is optional and defaults to the host. The
address may also be the full `.../api/v2/summary.json` URL. `components` limits the components (names, `*`
patterns allowed, not case-sensitive, on every page); with a filter, incidents that name no component are not shown.

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Component `degraded_performance` | warn (`degraded`) |
| Component `partial_outage` | warn (`partial`) |
| Component `major_outage` | crit (`major`) |
| Component `under_maintenance`, or a scheduled maintenance in progress that names no component | info (`maintenance`) |
| An unresolved incident that names no component | by its impact: minor warn, major/critical crit, none info |
| Component with a status this plugin does not know | unknown (detail `unknown status`) |
| One page not readable (or its answer malformed) while others are | that page is an `unknown` item; the others stay current |
| No page readable | the source is `failed`: an unknown problem, the last data stays on screen with its age |

Items are named `page/component`. The detail of a failing component is the title of the unresolved incident that
lists it (else the state), and `since` is the incident's start.

## Widgets

| Widget | Shows |
|---|---|
| `list` | One row per page, worst first: status, service, incident title, since when. Box options `max` and `only_problems`. Renders from 40x8 |
| `tiles` | One block per page: name, status word, incident or component count |
| `problems` | The problems of this source |

Text from the status pages is untrusted: it is shortened and only printable characters are drawn.

## Request rate

One `GET` per page and poll, every 120 seconds by default (minimum 60), `304` when nothing changed.
