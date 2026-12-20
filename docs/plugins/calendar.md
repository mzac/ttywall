# Calendar plugin (`calendar`)

Shows the upcoming events of an **ICS calendar feed**: an agenda by day, the next event with a countdown, or just
today. Works with anything that publishes an `.ics` address: Google Calendar ("Secret address in iCal format"),
Outlook / Microsoft 365 ("Publish calendar"), Nextcloud and Radicale public links, iCloud public calendars,
Fastmail. Recurring events (RRULE, RDATE, EXDATE, moved single occurrences), all-day events and time zones
(VTIMEZONE) are handled; events cancelled in the feed are left out.

Read-only: one `GET` of the feed address per poll. Nothing is ever written to the calendar.

## The account to create

None. Use the feed's read-only address:

- **Google**: Calendar settings > the calendar > "Integrate calendar" > "Secret address in iCal format".
- **Outlook / Microsoft 365**: Calendar settings > Shared calendars > Publish a calendar > ICS link.
- **Nextcloud**: calendar > share > "Copy private link" or a public link with `?export`.

The address is a credential: anyone who has it can read the calendar. ttywall stores it as the encrypted secret
`url` (write-only in the web interface; `url_file:` / `url_env:` in a bootstrap file) and never logs it, puts it in a
message, an item, a fact, an export or a backup without a passphrase. `webcal://` addresses are accepted. If the
calendar owner resets the secret address, the feed answers 404 and the source fails until you paste the new one.

## Several calendars in one agenda

A source can merge several feeds into one `agenda`, `next` and `today`. The first feed is the source's own `url`,
`name`, `color` and `busy_only`; every further feed is an entry of `calendars` with its own `name`, `color` and
`busy_only`, and reads its address from the secret `url2` (1st entry), `url3` (2nd), up to `url6` (5 entries). Events
of all feeds are merged by start time; `days`, `keywords` and `max_events` apply to the merged list. A configuration
with only `url` works as before (same item keys). Use a separate source when you want separate boxes.

```yaml
sources:
  - id: cal
    type: calendar
    name: Work
    color: blue
    url_env: CAL_WORK_URL
    calendars:
      - {name: Home, color: green, busy_only: true}
    url2_env: CAL_HOME_URL
```

### When a feed fails

A feed that cannot be read keeps showing its **last good events** (kept in memory only, never saved). After
`stale_after` failed polls in a row (default 3) they are marked stale: dim and prefixed `~`, and the fact
`feeds_stale` counts them. The other feeds are not affected. When every feed is down and nothing fresh is left (none
was ever read, or all kept ones are stale) the source fails as usual (`auth failed` for a rejected address). A feed
that works again replaces its stale events at once. Kept events are tied to the address they came from: after the
address changes, the old events are dropped. Facts `feeds`, `feeds_failing`, `feeds_stale`. **Test** in the web
interface reads every feed and fails on the first one that cannot be read, naming it (`calendar 2: ...`).

### Work per poll

Recurrences are expanded lazily in start order and stop at the end of the window or after 3000 occurrences per
feed. A rule whose occurrences from its start up to the end of the window would exceed 500,000 (a `FREQ=SECONDLY` or
`MINUTELY` rule that began long ago: the expansion walks from the rule's start) is left out before expanding and
counted in `skipped`. So a runaway rule costs a bounded amount of work; the fact `truncated` counts the feeds that
were cut either way.

## Request rate

Default interval **10 minutes**, minimum 1 minute. One request per poll, with a size limit of 8 MB.
The feed is parsed in a worker thread, off the event loop; a very large feed (many years of events) still costs some
CPU per poll, so keep the interval long for those.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `name` | string |  | **Calendar name.** Shown under the next event in the `next` widget (optional) |
| `timezone` | string | `"UTC"` | **Time zone.** Where the wall is: events are shown in it, and events without a time zone and all-day events are read in it |
| `days` | integer | `7` | **Days ahead.** (days) |
| `color` | `blue` / `green` / `cyan` / `red` / `yellow` / `magenta` / `grey` / `white` | `"cyan"` | **Colour.** Colour of this calendar's events (16-colour console) |
| `busy_only` | boolean | `false` | **Show "Busy" only.** Replace every event title with 'Busy': the wall is visible to anyone in the room |
| `calendars` | list of rows |  | **More calendars.** Further feeds merged into the same agenda. The 1st entry reads the secret `url2`, the 2nd `url3`, and so on; each has its own name, colour and "Busy only" |
| `keywords` | list of text |  | **Highlight keywords.** Events whose title contains one of these (maintenance, deadline) become info; nothing is a problem by default *Advanced.* |
| `stale_after` | integer | `3` | **Stale after.** A feed that cannot be read keeps showing its last good events; after this many failed polls in a row they are marked stale (dim, `~`) (polls) *Advanced.* |
| `max_events` | integer | `40` | **Most events kept.** *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `url` | Calendar feed address (ICS URL, or webcal://); it grants read access, keep it secret | `url_file: /path` or `url_env: VARIABLE` |
| `url2` | Address of the extra calendar 1 (the 1. entry of `calendars`); keep it secret | `url2_file: /path` or `url2_env: VARIABLE` |
| `url3` | Address of the extra calendar 2 (the 2. entry of `calendars`); keep it secret | `url3_file: /path` or `url3_env: VARIABLE` |
| `url4` | Address of the extra calendar 3 (the 3. entry of `calendars`); keep it secret | `url4_file: /path` or `url4_env: VARIABLE` |
| `url5` | Address of the extra calendar 4 (the 4. entry of `calendars`); keep it secret | `url5_file: /path` or `url5_env: VARIABLE` |
| `url6` | Address of the extra calendar 5 (the 5. entry of `calendars`); keep it secret | `url6_file: /path` or `url6_env: VARIABLE` |
<!-- END GENERATED:options -->

Events are shown in `timezone`; floating times (no zone in the feed) and all-day events are read in it as well.
Set it to where the wall hangs.

## Privacy

Event titles are visible to anyone who sees the wall. `busy_only` replaces every title with `Busy` before it
leaves the plugin: the real title is in no item, fact, widget, API answer or MQTT entity of this source. (A
keyword is matched against the real title, so a keyword still turns a busy event into `info`; the title stays
hidden.) Item keys use a hash of the event UID, never the UID itself. Text from a feed is untrusted: only
printable characters reach the screen.

## What counts as a problem

Nothing, by default: every event is `ok`. With `keywords` set, an event whose title contains one of the words
(case-insensitive) is `info` (shown with `!`, bold). An `info` item is not a problem, it does not flash or raise an
alert. A feed that cannot be read makes the source `failed` (rejected address: `auth failed`, 401/403), like any
other source.

## Widgets

| Widget | Shows |
|---|---|
| `agenda` | Day headings (Today, Tomorrow, then the date) with time range and title per event; all-day events say `all day`; a running event is bold. Option `max` limits the events. Renders from 34x7; the last line says `+N more` when the box is full |
| `next` | `Next in 2h 05m` / `Now ends in 20 min` with the title, then the date and the calendar's `name`. For a KPI block |
| `today` | Compact: start time (or `now`, `all day`) and title for what is left of today. Renders from 24x3. Option `max` |

The widgets count from the clock at drawing time, so the countdown and the list stay right between polls; finished
events disappear without waiting for the next poll. The colour of an event is the source's `color`.

Facts: `events` (count kept), `skipped` (events that could not be read), `next_title` (`Busy` with `busy_only`), `next_start` (epoch seconds), `feeds`, `feeds_failing`, `feeds_stale`, `truncated`.

## Not yet

CalDAV accounts, the Google Calendar API (OAuth) and Home Assistant `calendar.*` entities are separate sources that
are not built; the ICS feed covers the common case.
