# Rooms plugin (`rooms`)

Now and next by room, for the foyer of a library, a community centre, a school, a co-working floor or a conference:
where something is, and whether a room is free. One calendar feed per room, or a conference schedule, or both.

![The Rooms page](../images/rooms.webp)

Read-only: only `GET` requests to the addresses you give. Nothing can be booked from the wall.

## The account to create

None. For a room, take the calendar's read-only feed address (ICS): the "secret address" of a Google calendar, the
publish link of Outlook, a Nextcloud share link, or the export link of your booking system. **The address grants read
access, so it is stored as a secret** and never shown, logged or returned.

For a conference, give `schedule_url`: the frab `schedule.json` that [pretalx](https://github.com/pretalx/pretalx) publishes per
event at `https://<server>/<event>/schedule/export/schedule.json`. It is public once the organiser has published the
schedule; no token is sent.

## Terms and credit

Feeds are your own calendars. The content of a schedule belongs to the event: the wall credits it with the event's
title and address (from the schedule itself) at the foot of the page.

## Setting it up

In the web interface add a source "Rooms (now and next)", add one row per room (its name and its calendar address),
then New page, "Rooms page". In the bootstrap file:

```yaml
plugins:
  - id: centre
    type: rooms
    timezone: Europe/Berlin
    rooms:
      - {name: Main Hall}
      - {name: Studio 1, busy_only: true}
    url1_env: ROOM_HALL_ICS
    url2_env: ROOM_STUDIO_ICS
```

```yaml
plugins:
  - id: conference
    type: rooms
    timezone: Europe/Berlin
    schedule_url: https://talks.example.com/example-conf/schedule/export/schedule.json
    rooms: [{name: Hall A}, {name: Lab}]     # picks and orders them; leave out for all rooms
```

A room with an address reads that feed; a room without one takes the sessions of the schedule room of the same name.
When the schedule has no room of that name the row says "Not read", and Test names the row.
Up to 24 rooms. The feeds are read four at a time, so one slow feed does not hold up the others.

## Privacy

A wall in a foyer is read by anybody. `busy_only` (per room, or for the whole source) replaces every title with "In
use" before it leaves the plugin, so the title is in no item, fact, page or export. Speaker names are shown only with
`show_speakers`; pictures and biographies of a schedule are never read.

## All-day entries

With `allday: notice` (the default) an all-day entry of today is a note ("All day: Lift out of order (Main Hall)") and
the room's state comes from its timed events. Use `allday: booking` when an all-day entry means the room is taken.
All-day entries of a `busy_only` room are not listed as notes, because the note would have no words.

## When a feed fails

The room keeps its last good events. After `stale_after` failed polls it is marked with their age, its free state is
greyed ("nothing known until ..."), and a room that was never read says "Not read" rather than "Free". When nothing at
all can be read the source fails.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `rooms` | list of rows |  | **Rooms.** One row each, in this order. A room with a calendar address reads that feed (the 1st row is the secret `url1`, the 2nd `url2`, and so on); a room without one takes its sessions from the schedule, by its name there. Empty with a schedule: all its rooms |
| `schedule_url` | string (uri) |  | **Schedule address.** A public frab schedule.json, as pretalx publishes it: https://<server>/<event>/schedule/export/schedule.json (optional) |
| `tracks` | list of text |  | **Only these tracks.** Schedule: names of the tracks to show (all when empty) *Advanced.* |
| `show_speakers` | boolean | `false` | **Show speakers.** Schedule: speaker names under a session. No pictures or biographies, ever *Advanced.* |
| `timezone` | string | `"UTC"` | **Time zone.** Where the rooms are: times are shown in it, and feed events without a zone are read in it |
| `busy_only` | boolean | `false` | **Show "In use" for every room.** No event title is shown: the wall is visible to anyone who passes |
| `allday` | `notice` / `booking` | `"notice"` | **All-day entries.** notice: listed as a note (closed today, room moved) and the room's state comes from the timed events; booking: the room is in use all day |
| `free_text` | string | `"Free"` | **Word for a free room.** |
| `soon_minutes` | integer | `0` | **Mark "soon".** A session starting within this many minutes becomes info, so that a rotation can hold the page (0: nothing is marked) (min) |
| `hide_empty_rooms` | boolean | `false` | **Hide rooms with nothing today.** |
| `time_format` | `inherit` / `24h` / `12h` | `"inherit"` | **Time format.** inherit: 24 h in the text boxes; the page follows the server setting *Advanced.* |
| `stale_after` | integer | `3` | **Stale after.** A feed that cannot be read keeps its last good events; after this many failed polls in a row the room is marked with their age (polls) *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `url1` | Calendar feed address (ICS URL or webcal://) of room 1 (the 1. entry of `rooms`); it grants read access, keep it secret | `url1_file: /path` or `url1_env: VARIABLE` |
| `url2` | Calendar feed address (ICS URL or webcal://) of room 2 (the 2. entry of `rooms`); it grants read access, keep it secret | `url2_file: /path` or `url2_env: VARIABLE` |
| `url3` | Calendar feed address (ICS URL or webcal://) of room 3 (the 3. entry of `rooms`); it grants read access, keep it secret | `url3_file: /path` or `url3_env: VARIABLE` |
| `url4` | Calendar feed address (ICS URL or webcal://) of room 4 (the 4. entry of `rooms`); it grants read access, keep it secret | `url4_file: /path` or `url4_env: VARIABLE` |
| `url5` | Calendar feed address (ICS URL or webcal://) of room 5 (the 5. entry of `rooms`); it grants read access, keep it secret | `url5_file: /path` or `url5_env: VARIABLE` |
| `url6` | Calendar feed address (ICS URL or webcal://) of room 6 (the 6. entry of `rooms`); it grants read access, keep it secret | `url6_file: /path` or `url6_env: VARIABLE` |
| `url7` | Calendar feed address (ICS URL or webcal://) of room 7 (the 7. entry of `rooms`); it grants read access, keep it secret | `url7_file: /path` or `url7_env: VARIABLE` |
| `url8` | Calendar feed address (ICS URL or webcal://) of room 8 (the 8. entry of `rooms`); it grants read access, keep it secret | `url8_file: /path` or `url8_env: VARIABLE` |
| `url9` | Calendar feed address (ICS URL or webcal://) of room 9 (the 9. entry of `rooms`); it grants read access, keep it secret | `url9_file: /path` or `url9_env: VARIABLE` |
| `url10` | Calendar feed address (ICS URL or webcal://) of room 10 (the 10. entry of `rooms`); it grants read access, keep it secret | `url10_file: /path` or `url10_env: VARIABLE` |
| `url11` | Calendar feed address (ICS URL or webcal://) of room 11 (the 11. entry of `rooms`); it grants read access, keep it secret | `url11_file: /path` or `url11_env: VARIABLE` |
| `url12` | Calendar feed address (ICS URL or webcal://) of room 12 (the 12. entry of `rooms`); it grants read access, keep it secret | `url12_file: /path` or `url12_env: VARIABLE` |
| `url13` | Calendar feed address (ICS URL or webcal://) of room 13 (the 13. entry of `rooms`); it grants read access, keep it secret | `url13_file: /path` or `url13_env: VARIABLE` |
| `url14` | Calendar feed address (ICS URL or webcal://) of room 14 (the 14. entry of `rooms`); it grants read access, keep it secret | `url14_file: /path` or `url14_env: VARIABLE` |
| `url15` | Calendar feed address (ICS URL or webcal://) of room 15 (the 15. entry of `rooms`); it grants read access, keep it secret | `url15_file: /path` or `url15_env: VARIABLE` |
| `url16` | Calendar feed address (ICS URL or webcal://) of room 16 (the 16. entry of `rooms`); it grants read access, keep it secret | `url16_file: /path` or `url16_env: VARIABLE` |
| `url17` | Calendar feed address (ICS URL or webcal://) of room 17 (the 17. entry of `rooms`); it grants read access, keep it secret | `url17_file: /path` or `url17_env: VARIABLE` |
| `url18` | Calendar feed address (ICS URL or webcal://) of room 18 (the 18. entry of `rooms`); it grants read access, keep it secret | `url18_file: /path` or `url18_env: VARIABLE` |
| `url19` | Calendar feed address (ICS URL or webcal://) of room 19 (the 19. entry of `rooms`); it grants read access, keep it secret | `url19_file: /path` or `url19_env: VARIABLE` |
| `url20` | Calendar feed address (ICS URL or webcal://) of room 20 (the 20. entry of `rooms`); it grants read access, keep it secret | `url20_file: /path` or `url20_env: VARIABLE` |
| `url21` | Calendar feed address (ICS URL or webcal://) of room 21 (the 21. entry of `rooms`); it grants read access, keep it secret | `url21_file: /path` or `url21_env: VARIABLE` |
| `url22` | Calendar feed address (ICS URL or webcal://) of room 22 (the 22. entry of `rooms`); it grants read access, keep it secret | `url22_file: /path` or `url22_env: VARIABLE` |
| `url23` | Calendar feed address (ICS URL or webcal://) of room 23 (the 23. entry of `rooms`); it grants read access, keep it secret | `url23_file: /path` or `url23_env: VARIABLE` |
| `url24` | Calendar feed address (ICS URL or webcal://) of room 24 (the 24. entry of `rooms`); it grants read access, keep it secret | `url24_file: /path` or `url24_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

Nothing by default. With `soon_minutes` a session that starts within that time is `info`, so that a rotation can hold
the page.

## Widgets

Both render from 40x8 and have no options. Times are 24 h unless the source's `time_format` says `12h`.

| Widget | Shows |
|---|---|
| `rooms` | One row per room: name, state (the free word, "in use", "in N min"), what is on and until when, what comes next |
| `now_next` | Two lines per room with the columns now and next, for narrow boxes |

## The page

`graphics: {scene: rooms, source: <id>}` (options `title`, `tz`, `hour_format`, `turn`, `alerts`), or "Rooms page"
under New page. Each row has the room's name, what is on now (or "Free until ..."), and a bar from the last full hour
before now over seven hours, with a "now" line through all rooms. Six rooms fill the screen, seven and eight get
lower rows; more are shown in pages that change every `turn` seconds. Text displays show the `rooms` widget.

## Facts

For value widgets and rules: `rooms` (`id`, `name`, `read`, `stale`, `since`), `rooms_total`, `events`,
`feeds_failing`, `tz`, `fetched`, and with a schedule `schedule` (its title).
