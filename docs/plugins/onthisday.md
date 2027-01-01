# On this day plugin (`onthisday`)

What happened on today's date, from Wikipedia. For schools, libraries, museums or a family kitchen. One request per
type and day, no key, and it works on text displays.

![The On this day page](../images/onthisday.webp)

Read-only: only `GET` requests to the feed below. No account needed.

## The account to create

None: no account and no permission anywhere. The ttywall host must reach `<language>.wikipedia.org` (path
`/api/rest_v1/feed/onthisday/<type>/<MM>/<DD>`) and, only when that path answers 404 or 410,
`api.wikimedia.org` (`/feed/v1/wikipedia/<language>/onthisday/<type>/<MM>/<DD>`).

## Terms and credit

The text is by Wikipedia contributors under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/); use of
the service falls under the [Wikimedia Terms of Use](https://foundation.wikimedia.org/wiki/Policy:Terms_of_Use). The
wall prints "Wikipedia contributors, CC BY-SA 4.0" on the page and on the boxes, and says on the page that texts are
shortened to fit.

Wikimedia's [User-Agent policy](https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy)
asks for a client name with a way to reach its authors. ttywall sends
`ttywall (+https://github.com/mzac/ttywall)`: the project, never anything about your installation.

Wikimedia has announced that this feed (Wikifeeds) is to be retired step by step from July 2026, with the replacement
[not yet named](https://www.mediawiki.org/wiki/Wikifeeds_API). It answered on 2026-12-31. If it goes away the source
fails and says so.

## Languages

`language` is a Wikipedia language code (default `en`). The feed exists for some languages only, among them `en`,
`de`, `fr`, `es`, `pt`, `ru`, `sv`, `ar`, `bs`, `it`, `tr` and `uk`; another one fails with "no 'on this day'
feed". The wall's own words stay English. Chinese (`zh`) is refused: the wall's fonts have no Chinese characters.
Arabic is drawn letter by letter from left to right on text displays, which is hard to read.

## What is left out

The feed has no categories and much of it is about wars, disasters and deaths.

* `calm` is **on by default when `language` is English**. It leaves out entries whose text has one of a list of English
  words for war, violence, sexual violence, killing, disaster and death, and never asks for `deaths` (with only
  `deaths` chosen, `selected` is shown instead). It is a word list: it misses cases and drops some harmless ones.
  `calm: false` shows everything again.
* Other languages are not filtered: the word list is English and does not apply, and `calm: true` is refused there.
* `exclude` leaves out entries with one of your words or phrases (whole words, any case). Use it for other languages.

When the filter leaves fewer than four entries, the page and the boxes say so and show what there is; nothing that
was left out is used to fill up. When it leaves none, the page says that no entries pass the filter.

## The new day and failures

The date is that of `timezone` (empty: the server's). The set is fetched once when the date changes and kept, so a
restart asks again only for a new day. When a new day cannot be fetched, the old set stays **under its own date**,
marked "old set"; it is never shown as today's. After 403, 429 or a server error ttywall waits longer before each new
try (`Retry-After` is honoured), and it sends at most 30 requests an hour.

## Text from the feed

It is untrusted: markup and unprintable characters are removed and each entry is cut to `max_chars`, after a sentence
where one ends. No picture is fetched (their licences are mixed), and "(pictured)" remarks are removed.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `language` | string | `"en"` | **Language.** Wikipedia language code. The feed exists for some only: en, de, fr, es, pt, ru, sv, ar, bs, it, tr, uk |
| `types` | list of text | `["selected"]` | **What to show.** selected (the editors' pick), events, births, deaths, holidays |
| `calm` | boolean | `true` | **Calm.** Leaves out wars, violence, disasters and deaths by a list of words (not every case is caught). On unless you say no, when the language is English; other languages are not filtered: use Leave out |
| `exclude` | list of text |  | **Leave out.** Entries with one of these words or phrases are not shown |
| `max_items` | integer | `8` | **Entries per type.** Picked evenly over the centuries |
| `max_chars` | integer | `220` | **Longest text.** Characters per entry |
| `rotate_seconds` | integer | `120` | **Change every.** (seconds) |
| `timezone` | string |  | **Time zone.** Whose midnight starts the new day. Empty: the server's |
| `url` | string (uri) |  | **Service URL.** Only for a mirror or a test server: <url>/<type>/<MM>/<DD> *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

Nothing. Only the usual problem of a source that cannot be read.

## Widgets

Both render from 40x8 and have no options.

| Widget | Shows |
|---|---|
| `today` | The date, then year and text of each entry; the one that is up is highlighted and written out |
| `one` | One entry in the whole box with the year large; the next one every `rotate_seconds` |

## The page

`graphics: {scene: onthisday, source: <id>}` (options `title`, `tz`, `hour_format`, `alerts`), or "On this day" under
New page. One entry large with its year and how long ago, three others beside it, and all of the day's years on a line
from 1500 (earlier ones sit at its left end). Holidays and births appear under "Also today" when `types` asks for
them. Text displays show the `one` and `today` widgets.

## Facts

For value widgets and rules: `onthisday_date`, `tz`, `language`, `entries` (`year`, `kind` = `event`, `birth`,
`death` or `holiday`, `text`), `count`, `filtered`, `few` (the
filter left only a few), `fetched`, `rotate_seconds`, `credit`, `licence`,
`credit_required`.
