# Video wall

One page drawn across several displays (for example 2x2 Raspberry Pis, or one PC with several monitors, one client per
console). Off unless a wall is declared (`walls:`). Issue #134.

## How it works

A wall is a grid of display ids. The server renders the page **once** at the combined size and sends every member its
own slice, each through its own differ. Boxes may span screens; the flash phase, the header clock and repaints come from
the one render, so they stay in step.

- Size: the width of a grid column is the widest connected member in it, the height of a row the tallest. A column or row
  with no display connected takes the largest known size. Nothing is drawn while no member is connected.
- Lead: the display at the top left. Its settings are the wall's settings: pages, dashboard, KPI strip, rotation and
  keyboard. Set `page` to pin a page instead. The wall has one current page: a page or rotation command for any member
  changes it for all. While the lead is not connected, the first connected member in reading order takes its place, with
  the same page and the lead's settings.
- Messages: a message for any member (or its dashboard) shows once across the whole wall, as the lead's
  `displays.<id>.messages` setting says, so the boxes stay lined up across the screens.
- Bezel: `bezel: {cols: N, rows: N}` hides N cells between two screens side by side (or on top of each other), so a
  line that crosses a bezel keeps its shape.
- Dismiss: `x` (or Esc) on any member puts the banner away on the whole wall, so every member still draws the same
  rows; it stays away when a member (the lead too) reconnects. A page key puts it away too (not on a wall with a fixed
  page, where the key changes nothing).
- Mixed sizes and profiles: members may have different sizes and fonts (a `linux` console next to an `xterm`
  terminal); the page is rendered once for each terminal profile in use at the combined size, and every member gets its
  own slice.
- A member that disconnects leaves a hole: the others keep their slice, and the client's own DISCONNECTED screen
  stays local. When it returns, it gets a full repaint.
- Screensavers and the camera command are not used on a member of a wall (the command is refused). A display belongs
  to one wall at most.

## Rotation

The wall rotates as one, on one clock: the pages and seconds of the lead's dashboard (or the lead's `pages` and
`rotate`), including `hold_on_problem`. A page is skipped when the whole wall (not one screen) is too small for it. A
wall with a fixed `page` does not rotate. Switch rotation with the Rotation buttons on the Walls page, the API or the
MQTT switch.

## Keyboard

A key on any member acts on the whole wall. The lead's `keyboard` setting applies to every member (also to one whose
own setting is off, and the other way round). There is one selection, focus and overlay for the wall: help, details,
go-to and confirmations are drawn once in the middle of the combined picture, so they can cross a bezel. Page,
dashboard, rotation, screen off and wake, identify, night look and repaint apply to every member.

## Graphics pages

A page with a `graphics` scene (radar, cameras, clock, weather, source pages) is drawn once at the combined pixel size
and each member gets its part, through its own pictures, acknowledgements, frame rate and bandwidth cap (a console
turned by 90 or 270 degrees counts with its upright size). The lead's `fps`, `bandwidth`, theme and night look set up
the scene; a bezel of N cells is N cells of the first member's font in pixels.

The rule is all or nothing: pictures only when **every connected member** is in graphics mode, has a framebuffer, and
all use the same pixel format. Otherwise the whole wall shows the text version of the page. A disconnected member does
not count; the wall is redrawn at the remaining size. A wall of more than 20 million pixels together (3x3 of 1920x1080
fits, 2x2 of 3840x2160 does not) shows text, because the server holds the picture in memory several times. Pixel boxes on text pages (`pixels`) stay text on a wall. While a
member shows its identify screen, the pictures of all members start again.

Cost, measured on one core of a desktop CPU (AMD Ryzen 5 9600X) for a 2x2 wall of 1920x1080 32-bit framebuffers
(3840x2160 together), all four members in one server, without the network:

| Scene | 1 display | 2x2 wall |
| --- | --- | --- |
| clock, 10 fps | 3 % of a core, 25 kB/s, 81 MB | 15 % of a core, 43 kB/s, 251 MB |
| radar (sweep), 15 fps, no aircraft | 13 % of a core, 580 kB/s, 89 MB | 45 % of a core, 1.7 MB/s, 186 MB |

Memory is the peak size of the whole benchmark process (21 MB before the scene). The first picture of the radar wall
takes 0.8 s of CPU. A slow server or a `bandwidth` cap lowers the frame rate as on one display. The full-screen pages
need more (weather at 3840x2160 about 350 MB). Expect several times these CPU figures on a small ARM server. Not tried on real hardware.

## Configuration

```yaml
walls:
  lobby:
    grid:                  # rows of display ids; the first is the lead
      - [wall-a, wall-b]
      - [wall-c, wall-d]
    page: overview         # optional: a fixed page; without it the lead display's page
    bezel: {cols: 2, rows: 1}
    enabled: true
```

`ttywall config set walls ...`, `PUT /api/v1/settings/walls` (admin) or the YAML import. Every id in `grid` must have
an entry under `displays:` (an empty `wall-b: {}` is enough for a display that is only paired), with the same number of
displays in each row. A display configuration that a wall still names cannot be deleted; renaming a page in the web
interface also renames it in `walls.<id>.page`, and the page counts as used by the wall. Wall ids are letters, digits,
`_`, `.` and `-` (up to 64), not ending in `_file` or `_env`.

## In the web interface

Walls (admin) lists every wall with its members, what it shows and the commands. Edit sets the rows and columns,
picks a display for each place, the page ("follow the lead" or a fixed one) and the bezel, and saves the `walls`
setting (a wall managed by the configuration file is read-only here). Preview draws the whole wall as one picture
with the part each display gets outlined; a display that is not connected counts with the size it last reported
(else 160x45), a row or column nobody fills takes the largest known size.

## Commands

One command reaches every member: **screen** on/off, **page**, **next** and **previous page**, **rotation** on/off,
**identify**.

- Web: the buttons on the Walls page (under Displays), `POST /api/v1/walls/<id>/command` (control).
- MQTT (Home Assistant): every enabled wall is a device `<instance> wall <id>` with Screen, Page, Next page, Previous
  page, Rotation, Identify and a "Members connected" sensor. Topics are under `<instance>/wall/<id>/`. A wall with a fixed
  `page` offers that page only and refuses page and rotation commands.
- Identify on one member (Displays > Identify, MQTT, API) shows the id on that display only, at its own size; the
  others keep their slice.

## One PC with several monitors

Run one client per console (or per seat) and pair each as its own display. The installer sets up one client (the
`ttywall-display.service` unit on `--tty`, default tty1); for every further monitor, copy that unit under another name
and give its client its own console and files: `--tty /dev/ttyN`, `--config` (a copy of `client.conf` with its own
`framebuffer: /dev/fbN` when graphics are used) and `--state-dir` (its own key and pin). Pair each one with
`ttywall-tty --config ... --state-dir ... --pair`, then put the displays in a wall as above. The installer has no option
for a second instance yet, and this has not been tried on real hardware.

## Left open

An installer option for a second client instance; a try on real hardware.
