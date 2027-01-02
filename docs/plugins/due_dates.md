# Due dates plugin (`due_dates`)

A list of dates that turns amber and red as they come near: calibration, service, eyewash and shower checks, training
and licences in a laboratory or workshop; filters, the car and documents at home.

![The dates of an invented laboratory as a box on a graphics display](../images/due-dates-box.webp)

**It is a reminder, not a record.** "Done" says nothing about who did what, when or with which result, and it can be
undone. It is not a calibration certificate, a maintenance log or evidence for an audit, and not a safety system: keep
those where they belong.

## The account to create

None. Nothing is fetched and nothing is written anywhere else.

## Terms and credit

Your own dates.

## Setting it up

In the web interface add a source "Due dates (calibration, service, documents)" and add a box `list` or `next` to a
page. In the bootstrap file:

```yaml
plugins:
  - id: checks
    type: due_dates
    title: Lab checks
    timezone: Europe/London
    warn_days: 30
    crit_days: 7
    items:
      - {name: Eyewash and shower test, date: "2027-03-08", repeat: weekly, warn: "2", crit: "off"}
      - {name: Balance 3 calibration, date: "2027-03-15", repeat: 6m}
      - {name: Pipette set to the workshop, date: "2027-09-01"}
```

Each row has a `name`, a `date` (`YYYY-MM-DD`) and may have:

| | Values |
|---|---|
| `repeat` | empty (once), `daily`, `weekly`, `monthly`, `quarterly`, `yearly`, or a number with `d`, `w`, `m`, `y`: `90d`, `2w`, `6m`, `2y` |
| `warn` | days before the date from which the row is amber; empty: the source's `warn_days` (30); `off` |
| `crit` | days before the date from which the row is red; empty: the source's `crit_days` (7); `off` |

`warn` and `crit` are text: in a YAML file write `warn: "14"` and `crit: "off"`, with the quotes.

An overdue row is always red: `off` switches off the early level only. With `crit: off` a row is red from the day
after its date.

### Repeats

Every date of a series is counted from the row's `date`. A row on the 31st is on the last day of a shorter month and on
the 31st again after it; 29 February is 28 February in the years without one. Days are counted in the source's
`timezone`: a new day starts at its midnight.

### A list as CSV

The board `<source>/dates` on the Boards page has a list "Dates" with the columns `Name`, `Date`, `Repeat`, `Warn` and
`Critical`. Paste or upload lines or CSV there (also over MQTT or the API); they are shown with the rows of the source.
At most 200 rows there, and 100 in the source.

```text
Name,Date,Repeat,Warn,Critical
Fume hood inspection,2027-03-31,yearly,30,7
"Car, inspection",2027-08-01,2y
```

## Done

"Done" moves a repeating row to its next date: the first one after both today and the date it was due. Done early
counts for the coming date; done very late skips the dates that were missed. A row without a repeat is marked done and
goes to the end of the list; "done" again takes that back. Every "done" can be undone.

| Where | How |
|---|---|
| Keyboard (`operate` mode) | open the `list` or `next` box (`Tab` to it, `Enter`), `Up`/`Down` pick a row, `d`; `u` undoes. `next` always means the row that is due first. A second `d` within a second is ignored |
| Web (Boards page, administrators) | the button "Done" at the row, "Undo" |
| MQTT (device per board) | the text "Mark done" (the row's name), the button "Undo" |
| API (scope `control`) | `POST /api/v1/boards/<source>/dates/done` with `{"value": "<name>"}`, `.../undo` |

With several rows of one name, the one that is due first is meant.

The marks are ttywall's runtime state. **If that state is lost, every row shows its own date again**, so a repeating
row that was done reads as overdue rather than as done; the imported list is lost with it and has to be pasted again.
A changed name, date or repeat makes it a new row, which is not done. "Reset" on the Boards page takes every mark off.
So after a while it is worth moving the `date` of a row forward; nothing writes it for you.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `title` | string |  | **Name of the list.** Such as Lab checks |
| `items` | list of rows |  | **Dates.** More can be pasted as CSV on the Boards page |
| `warn_days` | integer | `30` | **Amber within (days).** |
| `crit_days` | integer | `7` | **Red within (days).** An overdue row is always red |
| `timezone` | string | `"UTC"` | **Time zone.** Whose midnight starts a new day |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

Each open row is an item: `warn` when amber, `crit` when red or overdue. The item's key holds the date, so the next
date of a repeating row is a new problem that an earlier acknowledgement does not cover. Alert rules apply as for any
source.

## Widgets

| Widget | Shows |
|---|---|
| `list` | Every date, the nearest first, done rows last; a picture on graphics displays (option `pixels: off` keeps the text) |
| `next` | The row that is due first, with the days in large digits |

Both render from 40x8. There is no full-screen page.

## Facts

For `value` boxes: `total` (open rows), `overdue`, `critical` (red, the overdue ones included), `warning`,
`next_name`, `next_date`, `next_days` (negative: overdue). Also `title`, `tz` and `rows`.
