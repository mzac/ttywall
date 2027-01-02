# News feeds plugin (`rss`)

Headlines from RSS 2.0, Atom and JSON feeds: a news page for the wall, and boxes with the newest stories, one story
large or a one-line ticker. Blogs, project release notes, a club's or a school's news, a public broadcaster.

![The news page](../images/news.webp)

Read-only: only `GET` requests to the addresses you give.

## The account to create

None. You need the address of the feed itself, not of the web page. Sites link it as "RSS" or "Feed", often in the
footer; many put it at `/feed`, `/rss.xml` or `/atom.xml`, and the page's source may name it in a
`<link rel="alternate" type="application/rss+xml">` line.

**A feed address with a token in it** (a members' or private feed) grants access and is stored as a secret: leave the
row's address empty and give it in the row's secret field. An address with a user name, password or `token=`/`key=`
parameter is refused as a plain option. Links of stories that repeat a part of a secret address are not kept.

## Terms and copyright

Feeds belong to their publishers. ttywall keeps and shows only the title, a summary cut to 280 characters, the
feed's short name and the link: never a full article and no pictures. Check the terms of each feed you add; some
allow personal use only, which a screen in a public room may not be. No feed is set up by default.

## Setting it up

In the web interface add a source "News feeds (RSS, Atom)", add one row per feed (short name, address, colour), then
New page, "News page". In the bootstrap file:

```yaml
plugins:
  - id: news
    type: rss
    feeds:
      - {name: City news, url: "https://example.com/feed.xml", colour: teal}
      - {name: Members}                      # its address is the secret url2
    url2_env: MEMBERS_FEED_URL
    exclude: [sponsored]
```

Up to 8 feeds. Filters apply to the title and summary: `include` keeps only stories with one of the words or
phrases, `exclude` drops them (whole words, any case). Stories older than `max_age_hours` are left out and at most
`per_feed` of each feed are kept. The same story in two feeds (same title or same link) is shown once, under the feed
listed first. A story without a date, or with one in the future, counts from the
moment ttywall first saw it.

## How often it asks

Every 20 minutes by default (`interval`, 5 minutes at least). `ETag` and `Last-Modified` are sent back, so an
unchanged feed costs an empty answer; `Cache-Control: max-age`, the feed's `ttl` and `Retry-After` are respected, and
after an error the wait grows up to an hour. A document over 2 MB, or with a DOCTYPE or entity declaration, is refused.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `feeds` | list of rows |  | **Feeds.** One row each. A public address goes in `url`; one with a token in it is the write-only secret of its row (`url1` for the 1st row, `url2` for the 2nd ...) |
| `include` | list of text |  | **Only with these words.** Only stories with one of these words or phrases in title or summary (all when empty) |
| `exclude` | list of text |  | **Not with these words.** |
| `max_age_hours` | integer | `48` | **Oldest story.** (h) |
| `per_feed` | integer | `12` | **Most per feed.** |
| `watch` | list of text |  | **Watched words.** A story with one of these raises an item (none: headlines are never a problem) *Advanced.* |
| `watch_severity` | `info` / `warn` | `"info"` | **Watched words raise.** *Advanced.* |
| `watch_hours` | integer | `6` | **Watched story stays.** (h) *Advanced.* |
| `timezone` | string |  | **Time zone.** Times on the news page (default: the server's) *Advanced.* |
| `time_format` | `inherit` / `24h` / `12h` | `"inherit"` | **Time format.** *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `url1` | Address of feed 1 (the 1. entry of `feeds`) when it holds a token or password; leave its `url` empty then | `url1_file: /path` or `url1_env: VARIABLE` |
| `url2` | Address of feed 2 (the 2. entry of `feeds`) when it holds a token or password; leave its `url` empty then | `url2_file: /path` or `url2_env: VARIABLE` |
| `url3` | Address of feed 3 (the 3. entry of `feeds`) when it holds a token or password; leave its `url` empty then | `url3_file: /path` or `url3_env: VARIABLE` |
| `url4` | Address of feed 4 (the 4. entry of `feeds`) when it holds a token or password; leave its `url` empty then | `url4_file: /path` or `url4_env: VARIABLE` |
| `url5` | Address of feed 5 (the 5. entry of `feeds`) when it holds a token or password; leave its `url` empty then | `url5_file: /path` or `url5_env: VARIABLE` |
| `url6` | Address of feed 6 (the 6. entry of `feeds`) when it holds a token or password; leave its `url` empty then | `url6_file: /path` or `url6_env: VARIABLE` |
| `url7` | Address of feed 7 (the 7. entry of `feeds`) when it holds a token or password; leave its `url` empty then | `url7_file: /path` or `url7_env: VARIABLE` |
| `url8` | Address of feed 8 (the 8. entry of `feeds`) when it holds a token or password; leave its `url` empty then | `url8_file: /path` or `url8_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

Nothing: headlines are information. With `watch` words (none by default) a story that has one of them raises an
`info` item (or `warn`, with `watch_severity: warn`) for `watch_hours` hours.

A feed that cannot be read keeps its last stories until they are too old, is marked "not read", and the others are
shown as usual. The source fails only when no feed at all can be read.

## Widgets

All render from 40x8 (the ticker from one line). Each takes `feed` (a short name) to show one feed only.

| Widget | Shows | Options |
|---|---|---|
| `headlines` | Newest first: age, feed, title (two lines per story in a narrow box) | `feed` |
| `feature` | One story with its summary; another one of the newest eight every `seconds` (15) | `feed`, `seconds`, `pixels` |
| `ticker` | One line, one headline at a time, changing every `seconds` (10). It does not scroll | `feed`, `seconds` |

On a graphics display `feature` is drawn as a picture (`pixels: off` keeps the text).

## The page

`graphics: {scene: news, source: <id>}` (options `title`, `turn`, `tz`, `hour_format`, `alerts`), or "News page"
under New page. One story leads with its summary and changes every `turn` seconds (20; the bar counts down), among the
newest eight. The next seven headlines stand beside it, and below it each feed has a line with a mark for every story
of the last 12 hours. Text displays show the `feature` and `headlines` boxes.

With a [keyboard](../display-device.md) on the display (`keyboard` mode `navigate` or `operate`):

| Key | Does |
|---|---|
| Up, Down | the previous or next story (the lead stops changing) |
| Enter | opens the story: title, summary and a QR code of its link |
| Esc | closes it; again, back to the front page |

The front page returns by itself after the keyboard's idle time. Left and Right change pages as usual.

![A story opened](../images/news-open.webp)

## Facts

For value widgets and rules: `total`, `read`, `feeds` (`name`, `colour`, `ok`, `error`, `marks`) and `stories`
(`key`, `feed`, `title`, `summary`, `link`, `at`).
