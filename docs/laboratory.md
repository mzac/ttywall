# ttywall in a laboratory

Recipes for a screen by the lab door, in the freezer room or the instrument room: whether cold storage is all right,
which shared instrument is free, what is due, how long the timer has to run, who is on duty. Everything here uses
sources and widgets that exist. These recipes come from the documentation of the sources: they have not been tried in a
laboratory.

**ttywall is a second view and a notice board.** It is not a validated monitoring system, not a record and not a safety
alarm. Read [Limits](#limits) before you hang a screen.

## How to use the snippets

All names, topics and addresses are invented; replace them with your own. Two ways:

- **One bootstrap file.** Put the snippets into one YAML file and join the parts: one `plugins:` list, one `rules:`
  list, one `pages:` mapping. What the file declares is locked in the web interface.
- **One at a time.** Import a snippet under Settings > Import and export (preview first), in the order of this page.
  The web interface does not accept `*_env:` lines: delete them and type the secret into the source's form instead.
  An import **replaces** what has the same name, and the whole list of alert rules: if you already have rules, leave
  the `rules:` part out and add that rule under Alerts.

Passwords, tokens and calendar addresses never go into the file: `password_env: LAB_MQTT_PASSWORD` names an environment
variable of the server.

## Cold storage and rooms

One tile per freezer, fridge or incubator, a list with the age of each value, and a flashing box for a critical value.
Freezers themselves mostly offer a dry alarm contact or a 4-20 mA output, so you need a sensor or a small gateway that
publishes the value.

### From MQTT

Source [`mqtt_topic`](plugins/mqtt_topic.md). Without `host` it reads the broker ttywall itself uses (Settings > MQTT);
give that user, or a separate one, read access to your topics.

```yaml
plugins:
  - id: cold
    type: mqtt_topic
    topics:
      - 'lab/freezer/f1/temperature title="Freezer 1" path=value unit=C warn=-70 crit=-60 stale=900'
      - 'lab/freezer/f2/temperature title="Freezer 2" path=value unit=C warn=-15 crit=-10 stale=900'
      - 'lab/fridge/r1/temperature title="Fridge 1" path=value unit=C warn=8 crit=10 stale=900'
      - 'lab/coldroom/door title="Cold room door" map=closed:ok,open:warn stale=7200'

rules:
  # a door that is open for less than two minutes is not a problem
  - {match: {source: cold, key: "topic/lab/coldroom/door"}, for: 2m}

pages:
  lab-cold:
    grid: {cols: 12, rows: 12}
    boxes:
      - {widget: cold.tile, at: [0, 0, 4, 4], title: Freezer 1, options: {topic: Freezer 1}}
      - {widget: cold.tile, at: [4, 0, 4, 4], title: Freezer 2, options: {topic: Freezer 2}}
      - {widget: cold.tile, at: [8, 0, 4, 4], title: Fridge 1, options: {topic: Fridge 1}}
      - {widget: cold.list, at: [0, 4, 12, 4], title: All sensors}
      - {widget: problems, at: [0, 8, 12, 4]}
```

- `warn` and `crit` mean "at this value or warmer", which is what cold storage needs. One line has one direction. For an
  incubator that must not be too cold either, use `homeassistant` or `rtl433` below: both take several limits.
- **Always set `stale`.** The default is never, and a dead sensor would keep its last number. Pick a time somewhat
  longer than the sensor's publish interval. A value older than that is `unknown`, shown as stale and listed as a
  problem.
- Write **one line per sensor**, as above. With a wildcard (`lab/freezer/+/temperature`) a sensor that has said nothing
  since ttywall started is not known at all, so it cannot be reported missing.
- A retained message counts as new when ttywall receives it, so after a restart an old retained value looks fresh until
  `stale` has passed. Have the sensor or gateway publish regularly.
- A [`value` box](plugins.md) shows one number in very big digits. It greys a reading that is too old but does not show
  the age, so the recipe adds a list, which does.
- By default only `crit` flashes. A warning is listed in the problems box without flashing.

### From Home Assistant

Source [`homeassistant`](plugins/homeassistant.md), for probes Home Assistant already reads (Zigbee, ESPHome, Shelly,
door contacts). In Home Assistant, give the entities to show the label `ttywall`, and those that may raise a problem
the label `ttywall-alert`.

```yaml
plugins:
  - id: rooms_ha
    type: homeassistant
    url: https://homeassistant.example.com:8123
    token_env: LAB_HA_TOKEN
    thresholds:
      - "sensor.incubator_1_temperature > 37.5 crit"
      - "sensor.incubator_1_temperature < 36.5 crit"
      - "sensor.incubator_1_co2 < 4.5 warn"
      - "sensor.culture_room_humidity > 70 warn"

pages:
  lab-rooms:
    grid: {cols: 12, rows: 12}
    boxes:
      - {widget: rooms_ha.entities, at: [0, 0, 8, 12], title: Incubators and rooms}
      - {widget: problems, at: [8, 0, 4, 12]}
```

An entity that stays unavailable for two minutes becomes a warning (`unavailable_after`). A sensor that keeps sending
the same old number is not noticed by this: that is for Home Assistant or the sensor to catch.

### From cheap radio thermometers

Source [`rtl433`](plugins/rtl433.md): 433/868 MHz thermometers and door sensors, heard by an rtl_433 you run. Only the
devices you list are shown. Radio packets get lost and neighbouring sensors exist: use it for convenience, not for a
freezer whose contents matter.

```yaml
plugins:
  - id: radio
    type: rtl433
    devices:
      - 'Buffer-fridge model=Acme-Thermo id=1234 channel=1 warn=temperature_C>8 crit=temperature_C>10 warn=temperature_C<2 stale=900'

pages:
  lab-radio:
    grid: {cols: 12, rows: 12}
    boxes:
      - {widget: radio.list, at: [0, 0, 12, 12]}
```

## Instrument board

Source [`rooms`](plugins/rooms.md) with `kind: instruments`: one row per shared instrument, with free, in use or out of
order, until when, and what is next. It reads one calendar feed (ICS) per instrument from your booking system or shared
calendar, up to 24.

```yaml
plugins:
  - id: instruments
    type: rooms
    kind: instruments
    timezone: Europe/London
    rooms:
      - {name: Confocal microscope}
      - {name: Flow cytometer}
      - {name: Plate reader}
    url1_env: LAB_CONFOCAL_ICS
    url2_env: LAB_CYTOMETER_ICS
    url3_env: LAB_PLATE_READER_ICS
    out_keywords: [out of order, service]

pages:
  lab-instruments: {graphics: {scene: rooms, source: instruments, title: Instruments}}
```

- A display in graphics mode shows a timeline; every other display shows the same rows as text.
- **Booking titles are not shown**: a booked instrument reads "Busy". Keep it that way unless the people who book agree
  to have their names on the wall (`show_titles`).
- Out of order: put "out of order" (or "service", as above) into a calendar event's title, or add the instrument under
  "Out of order" on the Boards page. Neither locks the instrument or stops a booking: hang a sign too.

## Due dates

Source [`due_dates`](plugins/due_dates.md): calibration, service, safety checks, training. Rows turn amber and then red
as the date comes near.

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
      - {name: Fume hood inspection, date: "2027-05-31", repeat: yearly}
      - {name: Gas cylinder order, date: "2027-02-01", repeat: monthly, warn: "7", crit: "2"}

pages:
  lab-due:
    grid: {cols: 12, rows: 12}
    boxes:
      - {widget: checks.list, at: [0, 0, 8, 12]}
      - {widget: checks.next, at: [8, 0, 4, 12]}
```

A red row is a critical problem: it flashes and holds the rotation on its page until somebody acknowledges it. For
dates that only need to be seen, write `crit: "off"`: such a row turns red only when it is overdue.

"Done" on the wall moves a row to its next date. It is a reminder, not a record: it says nothing about who did what, or
with which result. Write that down where you always have.

## Bench timers and session timer

Source [`timer`](plugins/timer.md): timers with a fixed length, and a countdown to the end of a teaching session.

```yaml
plugins:
  - id: timers
    type: timer
    timezone: Europe/London
    timers:
      - {id: lysis, label: Lysis, duration: 30m, finish_item: warn, finish_hold: 10, bell: true}
      - {id: stain, label: Staining, duration: 10m, finish_item: warn, finish_hold: 10}
      - {id: session, label: Practical ends, kind: countdown, target: "mon 17:00", repeat: weekly, last_minutes: 15, last_severity: warn}

pages:
  lab-timers:
    grid: {cols: 12, rows: 12}
    boxes:
      - {widget: timers.big, at: [0, 0, 12, 6], options: {timers: [session]}}
      - {widget: timers.big, at: [0, 6, 6, 6], options: {timers: [lysis]}}
      - {widget: timers.big, at: [6, 6, 6, 6], options: {timers: [stain]}}
```

Start them on the Timers page (a phone will do), over MQTT or the API, or on the display's keyboard (see the last
snippet): open the timer's box (`Tab` to it, `Enter`), then `s` starts, `p` pauses, `c` cancels, `+` adds a minute. The
keys act on the first timer of a box, so each bench timer has its own. The bell sounds only on a display whose `bell`
setting is on. Do not rely on a wall timer for a step where a late reaction spoils something that
matters: use a timer that you carry.

## Who is on duty, and notices

The duty rota as a calendar feed ([`calendar`](plugins/calendar.md)), a fixed note with whom to call, and the
[message board](messages.md) for the notice of the day.

```yaml
plugins:
  - id: duty
    type: calendar
    name: On duty
    timezone: Europe/London
    url_env: LAB_DUTY_ICS
    days: 7

pages:
  lab-duty:
    grid: {cols: 12, rows: 12}
    boxes:
      - {widget: duty.agenda, at: [0, 0, 6, 8], title: Duty rota}
      - {widget: messages, at: [6, 0, 6, 8], title: Notices}
      - widget: note
        at: [0, 8, 12, 4]
        title: If something is wrong
        options:
          text: "Freezer alarm: call the duty person above.\nBuilding services: extension 4242"
          align: center
```

A duty rota shows names, so ask the people in it (`busy_only` hides every title). Post a notice under Messages, from
Home Assistant, or with the API:

```
curl -s -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
     -d '{"text":"Water off on Thursday 08:00-10:00","severity":"warn","ttl":86400}' \
     https://ttywall.example.net/api/v1/messages
```

## Put them on one screen

Import this one last: a dashboard can only name pages that exist. Take out the pages you did not make. The display is
the one you paired, by its name. In the web interface leave the `displays:` part out and choose the dashboard and the
keyboard mode in the display's settings on the Displays page: an import would replace that display's other settings
(graphics mode, theme, schedules).

```yaml
dashboards:
  lab:
    pages: [lab-cold, lab-instruments, lab-due, lab-timers, lab-duty]
    every: 30s

displays:
  lab-door:
    dashboard: lab
    keyboard: {mode: operate}
```

A critical problem brings up a page that shows it. `keyboard: {mode: operate}` lets anyone at the display's keyboard
start timers and mark dates done; leave it out for a screen in a public corridor.

## Limits

- **Not a validated system.** Not for GxP, 21 CFR Part 11, EU GMP Annex 11, ISO/IEC 17025 or IEC 62304 use, or any
  other regulated record. What the wall shows is not a record and not evidence that a limit was kept.
- **Not an alarm, and not for gas.** Do not use it for gas or oxygen deficiency alarms, fire, fume hoods or door
  interlocks. Those need their certified detectors with their own sounders and beacons. A wall can be switched off,
  showing another page, showing a screensaver, muted, acknowledged, disconnected or frozen by a fault.
- **It tells nobody.** ttywall sends no e-mail or text message and has no escalation. The system that phones people at
  night stays the system that phones people at night.
- **No patient or sample identifiers.** No patient names or numbers, no sample ids, no animal ids, no result views from
  a LIS or LIMS. Visitors, cleaners and cameras see the screen. This also holds for calendar titles, messages, notes
  and board texts: ttywall does not check what you type.
- **Read-only.** Every source only reads. ttywall does not talk to analytical instruments, and you should not point a
  source at an instrument's own interface where a second client could disturb a run: take values from the lab's own
  acquisition software (MQTT, a file, a database).
- **Your network.** The server is one container and can run inside the lab network; a display needs only an outgoing
  connection to it. Ask whoever runs the network before you put your own computer on it.

## Not built

Run and queue status for instruments or a compute queue (for example Slurm), a generic OPC UA or SiLA 2 source, and an
EPICS, Tango or Bluesky source are not built, and will not be unless a laboratory asks. If you work in one, say what
you would want on the screen in [Discussions](https://github.com/mzac/ttywall/discussions).
