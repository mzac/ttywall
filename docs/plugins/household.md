# Household plugin (`household`)

The board in the hallway of a home: which bin goes out tonight, what is for dinner, whose turn it is, what is coming
up and how many days to the next marked date. On the full-screen page also when to leave for the bus and a word about
the weather.

![The household board of an invented family](../images/household.webp)

Read-only: the only requests it ever makes are `GET`s of the calendar feeds you give. Nothing is written back to a
calendar or to Home Assistant; "done" and "swap" are ttywall's own state.

## The account to create

None. Each feed is an address (ICS URL or `webcal://`) that you copy from your council's or calendar's site. Whoever
has the address can read the calendar, so it is stored as a secret and never shown again.

## Terms and credit

Your own calendars; a council's or publisher's feed has that site's terms. Whether your council offers a feed varies:
there are no built-in council lookups.

## Setting it up

In the web interface add a source "Household (bins, turns and dinner)", then New page, "Household page", or "Add from
template", "Household" (the page plus text boxes, with the weather, transit and timer sources you pick). In the
bootstrap file:

```yaml
plugins:
  - id: home
    type: household
    title: Our week
    timezone: Europe/London
    bins_url_env: BINS_URL           # secrets: bins_url, events_url, dinner_url (all optional)
    events_url_env: FAMILY_URL
    bins:
      - {keyword: recycling, name: Blue bin, colour: blue, icon: recycling, contents: Paper and card}
      - {keyword: garden, name: Green bin, colour: green, icon: garden}
    turns:
      - {task: Dishwasher, people: "Leo, Nora, Sam", start: "2027-01-04"}
      - {task: Bins out, people: "Sam, Leo", every: week, start: "2027-01-04"}
    people: [Grandma]
    dates:
      - {date: "2027-03-29", name: Seaside}
```

### Bins

An event of the bin calendar whose title holds a bin's `keyword` is a collection of that bin; one event can name
several, and two bins of one day stand side by side. From the day before it reads "Put out the ..."; on the collection
day it stays until `collected_by` (09:00). Colours are grey, blue, green, brown, black, purple and white (no red or
amber: those mean a state on ttywall). Icons are general, recycling, paper, organic, glass and garden. Events are read
for the next 60 days.

### Turns

Each task has its people in order; the turn moves on every day or every week, counted from `start` (a week begins on
the weekday of `start`). "Done" marks this day's or week's turn; "swap" lets this person change places with the next
one, also on successive days. Both can be pressed again to take them back, and are part of the board's undo.

### Dinner

The board `<source>/home` has a list "Dinners" with the columns `Day` (`mon` .. `sun`, or a date such as
`2027-01-15`), `Dish`, `Cook` and `Time`; a dated row wins over a weekday row. Fill it on the Boards page (paste CSV),
over MQTT or through the API. A day the list does not name takes its dish from the `dinner_url` feed, when you give one.

```text
mon,Vegetable lasagne,Maya,18:30
2027-01-15,Fish and chips,,19:00
```

## Names are personal data

| Level | What is shown |
|---|---|
| `initials` (default) | Initials, in a circle of the person's colour; known names inside event titles, dishes and dates become initials |
| `names` | First names |
| `hidden` | No names and no colours; events read "Busy", a marked date reads "Marked date", known names elsewhere read "someone" |

The level is applied before anything leaves the server: at `hidden` no name is in the source's data, the API (`/api/v1`
including boards), MQTT, the text mirror, the text widgets or the picture. It does not change the source's options
themselves, which administrators see under Sources and in a configuration export, nor the board's and page's titles:
put no name in those.

- `privacy` in the source is the starting level.
- The board's field `privacy` overrides it until cleared: the Boards page, a select in Home Assistant (MQTT), the API
  (`POST /api/v1/boards/<source>/home/set` with `{"field": "privacy", "value": "hidden"}`) or the key `v` on the page.
  It applies to every display of that source, and "undo" never brings names back.
- One display or box can show less than the source: `privacy: initials` or `hidden` in the page's `graphics` option or
  in a widget's options. This changes only that picture, not the API or MQTT.

Only names ttywall knows are recognised in free text: the people of the turns, the cooks of the dinner list and
`people`. Put everybody else who might be in an event or dish title there (Grandma). At `hidden` event titles are
dropped altogether.

An event marked as somebody's, such as `Swimming (Nora)`, `Football, Leo` or `Nora: dentist`, gets that person's
circle.

A `calendar` source beside this one has its own titles and is not covered by these levels; use `events_url` here.

## Operating it

| | Done | Swap | Hide names | Undo |
|---|---|---|---|---|
| Keyboard (`operate` mode, on the household page) | `1`-`9` | `w`, then `1`-`9` | `v` | `u` |
| Web (Boards page, administrators) | button | button | choice "Names shown as" | button |
| MQTT (device per board) | button per turn | button per turn | select | button |
| API (scope `control`) | `.../done` `{"value": 1}` | `.../swap` `{"value": 1}` | `.../set` | `.../undo` |

The value of `done` and `swap` is the task's number (1 first) or name.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `title` | string |  | **Name of the board.** Such as Our week |
| `bins` | list of rows |  | **Bins.** An event of the bin calendar whose title holds the keyword is a collection of that bin |
| `turns` | list of rows |  | **Turns.** Who does what; the turn moves on to the next person by itself |
| `people` | list of text |  | **Other names.** Names that are in no turn but may stand in an event, a dish or a date (Grandma): they are reduced to initials or hidden too |
| `privacy` | `names` / `initials` / `hidden` | `"initials"` | **Names shown as.** initials (default), names, or hidden (no name at all, events read Busy). The board, a key and MQTT change it for the moment |
| `dates` | list of rows |  | **Marked dates.** Days to count down to: a holiday, a trip |
| `evening` | string | `"17:00"` | **Evening from.** From this time on the day before, the reminder is on |
| `collected_by` | string | `"09:00"` | **Collected by.** On the collection day the bin is shown until this time |
| `remind` | boolean | `false` | **Remind the evening before.** An info entry from the evening before a collection |
| `timezone` | string | `"UTC"` | **Time zone.** |
| `time_format` | `inherit` / `24h` / `12h` | `"inherit"` | **Time format.** inherit: 24 h in the text boxes; the page follows the server setting *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `bins_url` | Calendar feed (ICS URL or webcal://) with the collection days, such as a council's (optional); keep it secret | `bins_url_file: /path` or `bins_url_env: VARIABLE` |
| `events_url` | Calendar feed of the family's events, shown as coming up (optional); keep it secret | `events_url_file: /path` or `events_url_env: VARIABLE` |
| `dinner_url` | Calendar feed of dinners, one event a day (optional; the typed list wins); keep it secret | `dinner_url_file: /path` or `dinner_url_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

Nothing by default. With `remind: true` there is one `info` entry from `evening` (17:00) on the day before a
collection. A calendar that cannot be read does not fail the source: the board says so on the card it feeds and keeps
what it read last.

## Widgets

| Widget | Shows |
|---|---|
| `bins` | Tonight's or the next collection and the two after it |
| `turns` | Who does what today, done tasks dimmed |
| `dinner` | Today's dinner with cook and time, and tomorrow's |
| `events` | Days to the next marked date and what is coming up |

All render from 40x8 and take the option `privacy`.

## The page

`graphics: {scene: household, source: <id>}` with the optional `weather` and `transit` sources, `walk` (minutes to the
stop, default 5), `privacy`, `title`, `hour_format` and `alerts`. Top: the bin, dinner, whose turn. Bottom: coming up,
the next marked date, and "Leave by" for the first departure of the transit source that can still be walked to (the
transit source's look-ahead decides how far that reaches) with today's or, after noon, tomorrow's weather. Text
displays show the widgets. Not run on real hardware.

## Facts

At the source's level: `privacy`, `tz`, `title`, `bins`, `collections` (`[date, bin numbers]`), `evening`,
`collected_by`, `turns` (`task`, `who`, `i`, `done`, `swapped`, `every`), `dinner` (today and tomorrow: `dish`,
`cooks`, `time`), `events` (`start`, `end`, `allday`, `title`, `people`), `mark`, `feeds`, `failed`, `unread`, and
`people` only at level `names`.
