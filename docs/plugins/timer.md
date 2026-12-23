# Timer plugin (`timer`)

Countdowns, timers and stopwatches that ttywall owns (issue #105): a maintenance window that ends at 18:00, tea that is
ready in five minutes, a stopwatch for a test run. Nothing is fetched from anywhere: the definitions are the `timers`
option of the source, what is running (the END time, not the time left) is kept in the runtime state, so a restart of
ttywall does not lose a timer. Home Assistant can start, pause and cancel them over MQTT, and react when one finishes;
Home Assistant's own `timer.*` entities can be shown in the same widgets. Read-only towards everything it reads; the
only writes are ttywall's own MQTT topics and its own runtime state.

## The account to create

None: this plugin reads nothing from outside ttywall. (To show Home Assistant's own timers it needs a `homeassistant`
source; see below.)

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `timers` | list of rows |  | **Timers.** Countdowns, timers and stopwatches (the Timers page edits these) |
| `timezone` | string |  | **Time zone.** For countdown moments; default: the server's zone |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

Each entry of `timers`:

| Option | Meaning |
|---|---|
| `id` | letters, digits, `-` and `_`; used in topics, commands and widget options |
| `label` | shown above the digits (default: the id) |
| `kind` | `timer` (a duration you start; default), `countdown` (to a moment) or `stopwatch` (counts up) |
| `duration` | timer: `90`, `25m`, `1h30m`, `1:30:00` (a bare number is seconds) |
| `target` | countdown: `2026-12-24 18:00` (in the source's zone; add `Z` or `+02:00` for an absolute moment), `18:00` with `repeat: daily`, `mon 18:00` with `repeat: weekly` |
| `start` | countdown without repeat: when the progress bar starts (`2026-12-24 08:00`) |
| `repeat` | `none`, `daily` or `weekly`: the moment comes again at the same wall-clock time in the zone, also across a daylight saving change (a 09:00 countdown is 23 or 25 hours long on that day); the bar runs from the last moment to the next |
| `days` | countdown with `repeat: daily`: only on these weekdays, e.g. `mon,tue,wed,thu,fri` (default: every day); the bar runs from the last such moment to the next, also over a weekend |
| `timezone` | zone of this timer (default: the source's `timezone`, else the server's) |
| `seconds` | show seconds (default true); off shows `H:MM` rounded up |
| `role` | colour: `accent` (default), `ok`, `info`, `warn`, `crit`; a finished timer is red, a paused one grey |
| `finish_item` | `off` (default), `info`, `warn` or `crit`: an item while the timer is finished, so the wall flashes "Tea: finished" until it is acknowledged (ttywall's own acknowledge) |
| `bell` | `true`: when it finishes, ring the console bell of every display whose `bell` setting is not `off` (not in its quiet hours, not while muted; docs/display-device.md). Default false; quick timers ring |
| `finish_hold` | minutes the finished item stays (default 10; `0` = until the timer is started again or cancelled; on a repeating countdown, which shows "finished" for half a minute and then counts to its next moment, `0` means 10) |
| `last_minutes`, `last_severity` | an item (`info` default, or `warn`) during the last N minutes of a running timer or countdown (0 = off) |

Examples:

```yaml
plugins:
  - id: kitchen
    type: timer
    timezone: Europe/Berlin
    timers:
      - {id: tea, label: Tea, duration: 5m, finish_item: warn, finish_hold: 5}
      - {id: pomodoro, label: Focus, duration: 25m, role: ok, last_minutes: 5}
      - {id: window, label: Maintenance window ends, kind: countdown, target: "2026-12-24 18:00", start: "2026-12-24 08:00", last_minutes: 15, last_severity: warn}
      - {id: standup, label: Stand-up, kind: countdown, target: "09:30", repeat: daily, days: "mon,tue,wed,thu,fri", seconds: false}
      - {id: run, label: Test run, kind: stopwatch}
```

Quick timers (below) belong to the first timer source in alphabetical order.

## The Timers page

The menu of the page (a list to pick from on a phone):

- **Running now**: every timer with its time left in large digits, when it ends (your browser's time zone, "in 2 h
  15 min"), the pages and displays that show it, and Start, Pause, Resume, +1 min, Reset (Remove for a quick timer).
- **Quick timer**: preset lengths or a number of minutes. With no `timer` source yet, an administrator's first quick
  timer creates one called `timers`. A quick timer shows in every timer box that is not limited to certain ids; it
  cannot be aimed at one display.
- **Countdowns** and **Timers and stopwatches** (administrators): add, edit and delete. Each kind has its own form. A
  repeating countdown takes weekday buttons ("Every day" and "Weekdays" are shortcuts): one day is saved as
  `repeat: weekly`, several as `repeat: daily` with `days`. The id is made from the name (it can be set under More
  options when adding, and not changed later).
- **Show on a display** (administrators): how to add a timer box, and the timer boxes there are now.
- **Home Assistant timers**: the read-only rows of `homeassistant` sources (see below).

![Timers: running now](../images/web-timers.png)

![Timers: the form of a repeating countdown](../images/web-timers-countdown.png)

## What counts as a problem

Nothing, unless a timer asks for it (both are off by default, per timer): `finish_item` raises `<id>/finished` while
the timer is finished (until acknowledged and gone after `finish_hold` minutes), `last_minutes` raises `<id>/ending`
in the last minutes. The usual acknowledge, mute and rules apply to these items.

## Commands

One surface for everything, through the controller (the latest command wins; each is stamped with who gave it):

| Action | Timer | Stopwatch | Countdown |
|---|---|---|---|
| `start` (optional seconds) | runs for the duration (or the seconds given); on a running timer it starts again | starts from zero, or resumes a paused one | none: a countdown runs by itself |
| `pause`, `resume` | yes (the time left is kept) | yes | |
| `cancel` | back to idle (removes a quick timer) | reset | |
| `add` (seconds) | more time; on a finished timer it starts one for that long | | |
| `label` | a new label until it is empty again | same | same |

From the web interface and the API: `POST /api/v1/timers/<source>/<id>/<action>` (`{"seconds": 60}`, `{"label": "..."}`,
`start` also takes `{"minutes": 10}`), `POST /api/v1/timers/quick` (`{"label": "Pasta", "minutes": 12}`), `GET
/api/v1/timers` (state, time left, progress, who touched it last; needs the `control` scope for the POSTs and is
audited). The Timers page does the same with buttons.

From the display's keyboard (operate mode, #86): open the details of a timer box (Tab to the box, Enter), then `s`
start, `p` pause or resume, `c` cancel, `+` add a minute. They act on the first timer the box shows. No new key works
on the page itself.

## Home Assistant over MQTT

Renaming a `timer` source (Sources > Rename) keeps the running timers, but the Home Assistant entities carry the source id: Home Assistant sees new entities and the old ones are removed, so update automations and dashboards that use them.

With MQTT on, every configured timer gets a device (via the ttywall server) with stable `unique_id`s
`<instance>_timer_<source>_<id>_<entity>`:

| Entity | For | What |
|---|---|---|
| `sensor` Ends at (`device_class: timestamp`) | timer, countdown | the moment it ends (unknown while not running) |
| `sensor` Remaining (`duration`, seconds) | timer, countdown | exact in the last minute, to 10 s up to ten minutes, to the minute above (use Ends at for exactness: a running timer does not publish every second) |
| `sensor` Elapsed | stopwatch | seconds, to 10 s above a minute |
| `sensor` Status (`enum`) | all | `idle`, `running`, `paused`, `finished` |
| `binary_sensor` Running | all | |
| `button` Start, Pause, Resume, Cancel (Reset) | timer, stopwatch | commands |
| `number` Minutes + `button` Start for minutes | timer | start with the number of minutes set (default: the duration) |
| `text` Label | timer, stopwatch | the label, settable |
| `event` Finished | timer, countdown | fires when it finishes: trigger automations on it |

On the ttywall server device, as soon as one `timer` source exists (even with no timers defined): the quick timer,
`text` Quick timer label, `number` Quick timer minutes and `button`
Start quick timer. A timer that finishes also publishes, not retained, `{"event_type": "finished", "timer":
"<source>/<id>", "label": ..., "kind": ..., "at": <epoch>}` on `<instance>/timer/<source>/<id>/event` (quick timers
only on `<instance>/timer_event`, where every finish arrives). Command topics are
`<instance>/timer/<source>/<id>/<entity>/set` (`PRESS`, a number or text).

Automation sketches: "washing machine started" calls the Start for minutes button after setting Minutes to 90; "tea
finished" triggers on the Finished event entity.

## Home Assistant's own timers

The `homeassistant` source (read-only) turns the selected `timer.*` entities, `input_datetime` helpers with date and
time and sensors with the timestamp device class into countdown rows (a `timers` fact; select them like any entity in
its `entities` option). The timer widgets show them with the option `from: [<homeassistant source id>]`
(in the page editor: **Choose a configured source...**) and `own: false` to leave out ttywall's own. They are
read-only: no start or pause reaches Home Assistant. A `timer` source must exist to draw the widget and to keep the
page ticking.

## Widgets

Widgets `big`, `list` and `tile`. Common options: `timers` (ids to show), `from` (homeassistant sources), `own`,
`kinds`, `idle` (show timers that are not running, default true). Rows are sorted finished, running (soonest first),
paused, idle.

| Widget | Shows | Options |
|---|---|---|
| `timer.big` | the first timer in big digits, the label above, a progress bar and the state ("DONE", "paused") below | `bar`, `style` (digit style), `label` |
| `timer.list` | one row per timer: label, time, state and a small bar (wide boxes) | `max` |
| `timer.tile` | one tile per timer, big time when tall enough | `size` |

Time is `MM:SS` under an hour, `H:MM:SS` from an hour and `Nd HH:MM:SS` from a day. From a day on the big digits
(`timer.big`, `timer.tile`) are the number of days alone, with "days HH:MM:SS" under them (beside them in a tile), so a
countdown three weeks away reads "20", not "496:10:00". Countdown digits round up, so 00:00 appears exactly when the
timer finishes. Tiles leave three blank columns between each other, and are made wide enough for the longest time when
the box is tall enough for big digits.

## Request rate

None: no request leaves ttywall. While anything is counting the source publishes once a second (like the clock); idle
it publishes about every `interval` / 2 seconds.

## Built-in exception to `scripts/plugin-check`

`timer` is a built-in: it imports `ttywall.core.timers` (the engine the controller and MQTT bridge share), so check 3c
reports it, as it does for `clock`. It has no fake server (checks 2b, 3a, 3b) since it reads nothing.
