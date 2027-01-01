# SpaceAPI plugin (`spaceapi`)

The sign at the door of a hackerspace, repair café or club workshop: are we open, which machines are free, what is on
this week. The open state comes from the space's own [SpaceAPI](https://spaceapi.io/docs/) endpoint (schema versions
13 to 15).

![The makerspace page of an invented workshop](../images/makerspace.webp)

Read-only: the only request it ever makes is a `GET` of the address you give.

## The account to create

None. The endpoint is public.

## Terms and credit

The document is the space's own; SpaceAPI is a schema, not a service.

## What is read, and what is not

Read: `space`, `state.open`, `state.lastchange`, `state.message`, `location.timezone`, the sensor kinds you choose
(value, unit, place) and, if you turn `events` on, each event's `name`, `type` and `timestamp`.

Never read: `state.trigger_person`, the names of people present, contacts, the position and everything else. SpaceAPI
events can name people, so they are off by default, and check-ins, check-outs and the like are dropped even when on.
Do not put names of people into machine names or notes.

**Unknown is not closed.** When the document has no `state.open`, or the endpoint cannot be read, the sign shows a grey
"?", never CLOSED.

## Setting it up

In the web interface add a source "SpaceAPI (makerspace open or closed)", then New page, "Makerspace page". In the
bootstrap file:

```yaml
plugins:
  - id: space
    type: spaceapi
    url: https://example.com/spaceapi.json
    sensors: [temperature, people_now_present]

pages:
  door:
    graphics:
      scene: makerspace
      source: space
      subtitle: community workshop
      welcome: Not a member yet? Just come in and ask.
      calendar: events          # a calendar source: "Coming up"
      printer: printer1         # a printer3d source: the job card
      machines:
        - {name: 3D printer 1, source: printer1, fact: state}
        - {name: Laser cutter, source: shed, item: topic/shed/laser, note_item: topic/shed/laser_note}
        - {name: CNC mill, source: shed, item: topic/shed/cnc, out: "broken", note: belt on order}
        - {name: Wood lathe, source: ha, fact: entity/switch.lathe/state}
        - {name: Electronics bench, source: bookings, room: Bench}
```

## Machines

Each row reads one thing from a source you already have and says **free**, **in use**, **out of order** or **unknown**.

| Key | Meaning |
|---|---|
| `name`, `source` | Required |
| `fact` | A fact of the source: `state` of a [3D printer](printer3d.md), `entity/<id>/state` of [Home Assistant](homeassistant.md) |
| `item` | An item of the source: `topic/<topic>` of [MQTT topics](mqtt_topic.md) (its value, without the unit's note) |
| `room` | A room of a [rooms](rooms.md) source: in use until the booking ends. Booking titles are never shown |
| `free`, `busy`, `out` | Comma-separated values that mean it (case does not matter). Empty: `free, idle, off, finished, cancelled, false, 0`; `in use, busy, on, printing, paused, true, 1`; `out of order, error, shutdown, broken` |
| `note` | Shown while the machine is out of order |
| `note_fact`, `note_item` | Text of the same source shown under the name, such as "until 19:45" |

Give exactly one of `fact`, `item` and `room`. A list you give counts before the usual words of the others, so `free: "on"` works for a
switch that is on while the machine is free. A value that is in none of the lists, and a source that is stale or
failed, is "unknown", never "free". In YAML put `"on"`, `"off"`, `"0"` and `"1"` in quotes. The page draws up to 12
machines beside the other cards and counts the rest as "+N more"; 24 rows at most.

The same rows make the core box **Machines** (`widget: machines`, options `rows`, `time_format`) on any page.

## A space without SpaceAPI

An MQTT switch can be the open sign. Put an [MQTT topics](mqtt_topic.md) source on the topic your door switch
publishes to, and show it with a box such as the big value, beside the machines:

```yaml
plugins:
  - id: door
    type: mqtt_topic
    topics:
      - {topic: space/door, name: Open sign, values: {"open": ok, "closed": ok}}

pages:
  door:
    boxes:
      - {widget: value, at: [0, 0, 5, 12], options: {source: door, item: topic/space/door, label: The workshop}}
      - widget: machines
        at: [5, 0, 7, 12]
        options:
          rows:
            - {name: Laser cutter, source: door, item: topic/space/laser}
```

The full-screen page needs a `spaceapi` source. A space that wants it without running a public SpaceAPI can serve a
small file of its own: `{"api_compatibility": ["15"], "space": "The Tool Shed", "state": {"open": true}}`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **SpaceAPI address.** The space's own endpoint, such as https://example.com/spaceapi.json (schema versions 13 to 15). Do not put a key or password in it |
| `sensors` | list of text |  | **Sensors to show.** Kinds of readings the space publishes, such as temperature, humidity or people_now_present (a count only: names are never read) |
| `events` | boolean | `false` | **Show the space's events.** SpaceAPI events are about things that happened and their subject can be a person: turn this on only if yours are fit for the wall. Check-ins and check-outs are always dropped |
| `open_info` | boolean | `false` | **Info when open.** The space becomes info while it is open, so that a rotation can hold a page *Advanced.* |
| `timezone` | string |  | **Time zone.** Empty: the one the document names, else UTC |
| `time_format` | `inherit` / `24h` / `12h` | `"inherit"` | **Time format.** inherit: 24 h in the text boxes; the page follows the server setting *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

Nothing by default. With `open_info: true` the space is `info` while it is open, so that a rotation can hold the page.
A stale or failed source is the usual `unknown` problem.

## Widgets

| Widget | Shows |
|---|---|
| `state` | OPEN, CLOSED or UNKNOWN in block letters, since when, the message and the chosen sensors |
| `events` | The space's recent events (only with `events: true`) |

Both render from 40x8.

## The page

`graphics: {scene: makerspace, source: <id>}` with `title` (default: the space's name), `subtitle`, `welcome`,
`machines`, `calendar`, `printer`, `tz`, `hour_format`, `alerts`. Left the open sign, since when and the space's
message (while closed without a message: the next calendar entry); right the machines, "Coming up" from the calendar
(without one: the space's recent events) and the printer's job. Cards that are not configured are left out. Text
displays show the `state` widget, the machines, the calendar's agenda (or the events) and the printer's job. Not run on
real hardware.

## Facts

`space`, `open` (`true`, `false` or empty when unknown), `since`, `message`, `readings` (`label`, `value`, `unit`),
`events` (`name`, `type`, `t`), `events_on`, `read`, `tz`, `time_format`, `strip`. One item, `space`.
