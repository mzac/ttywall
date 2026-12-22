# Status pages plugin (`statuspage`)

Shows the status of the SaaS you depend on (a code host, a CDN, your ISP, a DNS provider) from their public status
pages: **Atlassian Statuspage** (the format most vendors publish), **instatus**, **Better Stack**, **status.io** and
**RSS/Atom** feeds. One instance lists several pages. Read-only; the pages are public, so there are no credentials.

Polling is polite: one request per page and poll, never more often than once a minute (a shorter `interval` is
raised to 60 seconds), and the plugin revalidates with the page's `ETag` (`If-None-Match`), so an unchanged page
costs a `304` without a body.

## Which address to give

| Page | Address | What is read |
|---|---|---|
| Atlassian Statuspage | `https://status.example.com` | `<page>/api/v2/summary.json` |
| instatus | `https://status.example.com` (or `.../summary.json`) | `<page>/summary.json` |
| Better Stack | `https://status.example.com` (or `.../index.json`) | `<page>/index.json` |
| status.io | `https://api.status.io/1.0/status/<status page id>` (the public status API of the page) | that address |
| Anything with a feed | the feed address, e.g. `https://status.example.com/history.rss` | that address |

For a plain page address the Atlassian summary is asked first. If it is not there (`404`/`410`, or an answer that is
none of these formats), `summary.json` (instatus), `index.json` (Better Stack) and, when the address has a path, the
address itself (a feed such as `<page>/feed`) are tried once; the one that answers is kept until it stops answering.
A server error (`5xx`) is not a reason to look elsewhere. A status.io page's own address does not work, only its API
address (the id is in the page's source).

The formats follow the vendors' public documentation; vendors change them without notice, and an answer the plugin does
not know is reported as an error of the source, never as "all fine".

| Format | Notes |
|---|---|
| instatus | No component list: each active incident is an item `page/incident title` (impact major = `major`, partial or minor = `partial`, degraded = `degraded`), and `components` matches incident titles. A page that says it has issues and lists none shows one `has issues` item |
| Better Stack | Resources are components (`downtime` = `major`, `not_monitored` left out; an open report can mark a resource its monitor still calls operational); unresolved reports give the incident titles; maintenance reports give maintenance |
| status.io | Components and their status codes (partial disruption and security event = `partial`, service disruption = `major`), incidents, active and upcoming maintenance |

## The account to create

None. Use `ca_file` or `fingerprint` only for a page behind an internal certificate authority.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `pages` * | list of rows |  | **Status pages.** A name and the address of a status page (Atlassian Statuspage, instatus, Better Stack), of status.io's API (https://api.status.io/1.0/status/<id>) or of an RSS/Atom status feed; the name is optional (default: the host). In a file, 'Name / https://status.example.com' also works |
| `components` | list of text |  | **Components.** Only components with these names (patterns with * allowed, any page); empty: all |
| `severity` | group |  | **Severity mapping.** What each component state means here *Advanced.* |
| `severity.degraded` | `ok` / `info` / `warn` / `crit` | `"warn"` | **degraded performance.** |
| `severity.partial` | `ok` / `info` / `warn` / `crit` | `"warn"` | **partial outage.** |
| `severity.major` | `ok` / `info` / `warn` / `crit` | `"crit"` | **major outage.** |
| `severity.maintenance` | `ok` / `info` / `warn` / `crit` | `"info"` | **maintenance in progress.** |
| `upcoming_hours` | number | `24` | **Upcoming maintenance (hours).** Show scheduled maintenance that starts within this many hours as info items; 0 = off |
| `feed_days` | number | `3` | **Feed entries (days).** RSS/Atom pages: entries older than this many days are ignored *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

Each entry of `pages` is a name and an address (a row in the web form; in a file either `{name: Name, url: https://status.example.com}`
or the text `Name | https://status.example.com`); the name is optional and defaults to the host. The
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
| A scheduled maintenance (status `scheduled`) that starts within `upcoming_hours` (default 24, 0 = off) | info item `page/upcoming: name` (key `page/upcoming/<maintenance id>`, detail `maintenance starts in 3h`, at most 5 per page; with a `components` filter only windows that name a matching component); not a problem, the page stays `ok`; the list widget shows `maint in 3h: name` when the row has no incident |
| Component with a status this plugin does not know | unknown (detail `unknown status`) |
| One page not readable (or its answer malformed) while others are | that page is an `unknown` item; the others stay current |
| No page readable | the source is `failed`: an unknown problem, the last data stays on screen with its age |

Items are named `page/component`. The detail of a failing component is the title of the unresolved incident that
lists it (else the state), and `since` is the incident's start.

## RSS and Atom feeds

An address ending in `.rss`, `.atom` or `.xml` (for example `https://status.example.com/history.rss`) is read as a
feed, for pages that offer no Atlassian JSON. Every entry younger than `feed_days` (default 3) whose newest update is
not resolved (the first status word in the text decides: Resolved/Completed against Investigating/Identified/
Monitoring/Update; no word counts as unresolved) becomes a warn item; the page is `degraded` while one exists.
The title decides only when the text has no status word; an entry without a date counts as recent. Feeds carry no
components, so the `components` filter matches the entry title. A feed with a DOCTYPE or entity
declaration is refused.

## Widgets

| Widget | Shows |
|---|---|
| `list` | One row per page, worst first: status, service, incident title, since when. Box options `max` and `only_problems`. Renders from 40x8 |
| `tiles` | One block per page: name, status word, incident or component count |
| `problems` | The problems of this source |

Text from the status pages is untrusted: it is shortened and only printable characters are drawn.

## Request rate

One `GET` per page and poll, every 120 seconds by default (minimum 60), `304` when nothing changed. Looking for the
format of a page costs up to three more requests, once (at every poll while none of the addresses can be read).
