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

One source is one calendar; add a source per calendar. Several calendars on one page are several boxes.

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
| `keywords` | list of text |  | **Highlight keywords.** Events whose title contains one of these (maintenance, deadline) become info; nothing is a problem by default *Advanced.* |
| `max_events` | integer | `40` | **Most events kept.** *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `url` | Calendar feed address (ICS URL, or webcal://); it grants read access, keep it secret | `url_file: /path` or `url_env: VARIABLE` |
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

Facts: `events` (count kept), `skipped` (events that could not be read), `next_title` (`Busy` with `busy_only`), `next_start` (epoch seconds).

## Not yet

CalDAV accounts, the Google Calendar API (OAuth) and Home Assistant `calendar.*` entities are separate sources that
are not built; the ICS feed covers the common case. Merging several calendars into one agenda box is not
possible yet.
