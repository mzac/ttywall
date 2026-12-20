# Calendar plugin (`calendar`)

Shows the upcoming events of an **ICS calendar feed**, a **CalDAV** calendar or **Home Assistant** calendar entities (see Kinds below): an agenda by day, the next event with a countdown, or just
today. Works with anything that publishes an `.ics` address: Google Calendar ("Secret address in iCal format"),
Outlook / Microsoft 365 ("Publish calendar"), Nextcloud and Radicale public links, iCloud public calendars,
Fastmail. Recurring events (RRULE, RDATE, EXDATE, moved single occurrences), all-day events and time zones
(VTIMEZONE) are handled; events cancelled in the feed are left out.

Read-only: one `GET` of the feed address per poll (CalDAV: one `REPORT` query; Home Assistant: one `GET` per entity). Nothing is ever written to the calendar.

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
with only `url` works as before (same item keys). In the web form each row of `calendars` has its own write-only address field (shown as stored or not set), and when you move a row up or down or remove it, its stored address moves along (the form sends `secret_moves` with the save), so a row and its address stay together. Use a separate source when you want separate boxes.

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
| `kind` | `ics` / `caldav` / `homeassistant` | `"ics"` | **Kind.** ics: a feed address; caldav: a CalDAV calendar (user name and password); homeassistant: calendar.* entities read through Home Assistant's API |
| `name` | string |  | **Calendar name.** Shown under the next event in the `next` widget (optional) |
| `timezone` | string | `"UTC"` | **Time zone.** Where the wall is: events are shown in it, and events without a time zone and all-day events are read in it |
| `days` | integer | `7` | **Days ahead.** (days) |
| `color` | `blue` / `green` / `cyan` / `red` / `yellow` / `magenta` / `grey` / `white` | `"cyan"` | **Colour.** Colour of this calendar's events (16-colour console) |
| `busy_only` | boolean | `false` | **Show "Busy" only.** Replace every event title with 'Busy': the wall is visible to anyone in the room |
| `calendars` | list of rows |  | **More calendars.** Further calendars merged into the same agenda (of the same kind). The 1st entry reads the secret `url2`, the 2nd `url3`, and so on (kind homeassistant: each has an `entity` instead); each has its own name, colour and "Busy only". In the web form each row holds its own write-only address, and moving or removing a row takes it along |
| `keywords` | list of text |  | **Highlight keywords.** Events whose title contains one of these (maintenance, deadline) become info; nothing is a problem by default *Advanced.* |
| `stale_after` | integer | `3` | **Stale after.** A feed that cannot be read keeps showing its last good events; after this many failed polls in a row they are marked stale (dim, `~`) (polls) *Advanced.* |
| `max_events` | integer | `40` | **Most events kept.** *Advanced.* |
| `ha_url` | string (uri) |  | **Home Assistant URL.** kind homeassistant: http(s)://host:8123 |
| `supervisor` | boolean | `false` | **Use the Supervisor's proxy.** kind homeassistant, Home Assistant app only, and only when the app option 'homeassistant_via_supervisor' is on: read through the Supervisor with no token of your own. ha_url is then ignored *Advanced.* |
| `entity` | string |  | **Calendar entity.** kind homeassistant: the entity id, e.g. calendar.family |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `url` | Calendar feed address (ICS URL, or webcal://) or, for CalDAV, the calendar's address; it grants read access, keep it secret | `url_file: /path` or `url_env: VARIABLE` |
| `url2` | Address of the extra calendar 1 (the 1. entry of `calendars`); keep it secret | `url2_file: /path` or `url2_env: VARIABLE` |
| `url3` | Address of the extra calendar 2 (the 2. entry of `calendars`); keep it secret | `url3_file: /path` or `url3_env: VARIABLE` |
| `url4` | Address of the extra calendar 3 (the 3. entry of `calendars`); keep it secret | `url4_file: /path` or `url4_env: VARIABLE` |
| `url5` | Address of the extra calendar 4 (the 4. entry of `calendars`); keep it secret | `url5_file: /path` or `url5_env: VARIABLE` |
| `url6` | Address of the extra calendar 5 (the 5. entry of `calendars`); keep it secret | `url6_file: /path` or `url6_env: VARIABLE` |
| `username` | CalDAV user name | `username_file: /path` or `username_env: VARIABLE` |
| `password` | CalDAV password or app password (use an app password, never the main one) | `password_file: /path` or `password_env: VARIABLE` |
| `token` | Home Assistant long-lived access token (kind `homeassistant`) | `token_file: /path` or `token_env: VARIABLE` |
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

## Kinds: ICS, CalDAV, Home Assistant

The option `kind` chooses where the events come from; the widgets, options (`days`, `busy_only`, `keywords`, several
calendars, stale handling) and privacy rules are the same for all of them. All calendars of one source are of one
kind (use two sources to mix).

### `kind: caldav` (Nextcloud, Radicale, Baikal, Fastmail, iCloud...)

The secret `url` is the address of one calendar collection (for example
`https://cloud.example.com/remote.php/dav/calendars/alice/personal/`), `username` and `password` its login. Use an
**app password** (Nextcloud: Settings > Security; Fastmail, iCloud: app-specific password), never the main one,
and a user that can only read that calendar if the server allows it. Further calendars of the same account:
`calendars` entries reading `url2`...; the user name and password are shared.

Read-only: ttywall sends one `REPORT` (`calendar-query` with a time range, which only reads) per calendar and poll,
with HTTP basic auth. The set of methods the code can use is closed: `PROPFIND`, `REPORT`, `GET`; never `PUT`,
`DELETE`, `MKCALENDAR` or `PROPPATCH`. Recurring events are expanded by ttywall, as for ICS. Redirects are not
followed (the password would travel with them): give the final address. At most 400 calendar objects are read per
poll and calendar; an object that is not iCalendar counts in `skipped`. Use HTTPS: basic auth is sent in clear on
plain HTTP.

```yaml
sources:
  - id: cal
    type: calendar
    kind: caldav
    name: Home
    url_env: CAL_URL
    username_env: CAL_USER
    password_env: CAL_APP_PASSWORD
```

### `kind: homeassistant` (calendar.* entities)

`ha_url` is Home Assistant's address, the secret `token` a long-lived access token (a dedicated user is best), and
`entity` the calendar entity id (`calendar.family`). Every further calendar is a `calendars` entry with its own
`entity`, `name`, `color`, `busy_only`. The plugin sends `GET /api/calendars/<entity>?start=...&end=...` (a read;
Home Assistant expands recurring events itself) and never calls a service. Redirects are not followed.

In the Home Assistant app no token of your own is needed: with the app option `homeassistant_via_supervisor` on,
set `supervisor: true` (and leave `ha_url` and `token` out); the request then goes to the Supervisor's proxy
(`http://supervisor/core/api/calendars/...`) with the app's Supervisor token, as for the `homeassistant` source.

```yaml
sources:
  - id: family
    type: calendar
    kind: homeassistant
    ha_url: http://homeassistant.example.net:8123
    token_env: HA_TOKEN
    entity: calendar.family
    calendars:
      - {entity: calendar.birthdays, name: Birthdays, color: green}
```

## Not built

The Google Calendar API (OAuth) is deliberately left out: Google's "secret address in iCal format" with
`kind: ics` gives the same events without OAuth, a client registration or a refresh token to protect. CalDAV
discovery (finding calendars from the account's home address) is not built: give the calendar's own address.
