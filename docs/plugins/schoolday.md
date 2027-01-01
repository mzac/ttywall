# School day plugin (`schoolday`)

Which period it is and how long until the bell, for a school corridor, a staff room, a youth club or a family with
school children. You type the timetable; nothing is fetched (unless you give a holiday calendar).

![The school day page of an invented school](../images/schoolday.webp)

Read-only: the only request it ever makes is a `GET` of the holiday calendar, when you set one.

## The account to create

None. Labels are what you type; the page asks for no names of pupils or teachers, and none belong on it.

## Terms and credit

Your own timetable. A holiday calendar you subscribe to has its publisher's terms.

## Setting it up

In the web interface add a source "School day (period now and the bell)", add the periods, then New page, "School day
page". In the bootstrap file:

```yaml
plugins:
  - id: school
    type: schoolday
    timezone: Europe/London
    plans:
      - {id: normal, label: normal day}
      - {id: short, label: Short day}
    periods:
      - {start: "08:40", end: "08:55", label: Registration}
      - {start: "08:55", end: "09:45", label: Period 1}
      - {start: "10:35", end: "10:55", label: Break, kind: break}
      - {plan: short, start: "08:40", end: "09:10", label: Registration}
    weekdays:                     # left out: Monday to Friday use the first plan
      - {days: mon-thu, plan: normal}
      - {days: fri, plan: short}
    week_start: "2027-01-11"      # any date in a week A; leave out without A and B weeks
    holidays:
      - {from: "2027-02-15", to: "2027-02-19", name: Half term}
```

A period without a `plan` belongs to the first plan. One source holds one timetable, and one page shows one plan: for
year groups with different bells add one source (and page) each.

### Pasting the timetable

On the Boards page the source has a list "Pasted timetable": paste CSV or plain lines and look at the preview before
you keep it. The columns are `Start, End, Label, Kind, Plan`; `Kind` (`lesson` or `break`) and `Plan` (empty: the
first plan) may be left out. "Break", "Lunch" and "Recess" are breaks by themselves.

```text
8:40,8:55,Registration
8:55,9:45,Period 1
10:35,10:55,Break
```

A plan with pasted rows uses those instead of the rows of the source; the other plans stay as they are. The pasted
list is runtime state (it is in a backup, not in the YAML export).

### Weeks, holidays and clock changes

With `week_start` the weeks alternate through `week_names` ("A, B"), counted as calendar weeks from the week of that
date; holidays do not stop the count. A `weekdays` row with a `week` wins over one without. A holiday is a range in
`holidays`, or an all-day event of the calendar whose address is the secret `holidays_url` (read every six hours; when
it cannot be read the last holidays stay). Every time is a time of day in `timezone`, as in schedules: on the night of
a clock change the day is 23 or 25 hours long and the bells keep their wall-clock times.

## Changing today

A short day, an assembly or a closed day is set for today only and ends by itself at midnight (in `timezone`). It is a
[board](board.md), `<source>/today`, with undo:

| Field | What it does |
|---|---|
| `plan` | Another plan for today, or "No school". Empty: as timetabled |
| `notice` | A line such as "Assembly in the hall" |
| `notice_period` | The label of the period it is about; that row is marked in the list |
| `notice_detail` | More about it, such as "Years 7 and 8" |

- **Web**: the Boards page (administrators).
- **Keyboard** on the display, in `operate` mode, on a school day page: `v` steps through the plans for today, `u`
  undoes.
- **MQTT**: a device per board with a select for the plan and texts for the notice
  ([boards](board.md)).
- **API**: `POST /api/v1/boards/<source>/today/set` with `{"field": "plan", "value": "Short day"}` (scope `control`).

## Bell

`bell: true` rings the display bell when a period starts or ends (off by default). It is a notification on a screen,
not a fire or safety alarm.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `periods` | list of rows |  | **Periods.** The rows of the day plans. They can also be pasted as CSV on the Boards page; a plan with pasted rows uses those |
| `plans` | list of rows |  | **Day plans.** Names of the plans: a normal day, a short day, an exam day. Any of them can be chosen for today |
| `weekdays` | list of rows |  | **Which plan on which day.** Empty: Monday to Friday use the first plan. A day no row names has no school |
| `week_start` | string |  | **A date in a first week.** Such as 2027-01-11, for A and B weeks: weeks are counted from the week of this date (empty: no A and B weeks) |
| `week_names` | string | `"A, B"` | **Names of the weeks.** *Advanced.* |
| `holidays` | list of rows |  | **Holidays.** |
| `timezone` | string | `"UTC"` | **Time zone.** Where the school is |
| `bell` | boolean | `false` | **Bell.** Ring the display bell when a period starts or ends |
| `time_format` | `inherit` / `24h` / `12h` | `"inherit"` | **Time format.** inherit: 24 h in the text boxes; the page follows the server setting *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `holidays_url` | Calendar feed address (ICS URL or webcal://) of the holidays: every all-day event is a day without school (optional); keep it secret | `holidays_url_file: /path` or `holidays_url_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

Nothing. The source raises no items.

## Widgets

| Widget | Shows |
|---|---|
| `now` | The period, the minutes left as large digits, a bar that empties towards the bell, what comes next and today's notice |
| `day` | Today's plan with the current row marked; outside school hours the next day's |

Both render from 40x8. Times are 24 h unless the source's `time_format` says `12h`.

## The page

`graphics: {scene: schoolday, source: <id>}` (options `title`, `hour_format`, `alerts`), or "School day page" under
New page. Left the period now with the minutes until the bell (in the last five minutes: minutes and seconds) and the
bar, below it what comes next and what is special today, right today's bells. Between periods it counts to the next
bell; before school it gives the first bell (counting from an hour before); after school, at weekends and in holidays
it says when the next school day starts. Text displays show the `now` and `day` widgets. Not run on real hardware.

## Facts

`tz`, `today` and `next` (`date`, `week`, `plan`, `override`, `holiday`, `holiday_until`, `periods` as
`[start, end, label, kind]` in epoch seconds), `empty`, `notice`, `notice_period`, `notice_detail`, and
`holidays_failed` while the holiday calendar cannot be read.
