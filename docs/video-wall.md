# Video wall

One page drawn across several displays (for example 2x2 Raspberry Pis, or one PC with several monitors, one client per
console). Off unless a wall is declared (`walls:`). Issue #134. Text pages only in this first step.

## How it works

A wall is a grid of display ids. The server renders the page **once** at the combined size and sends every member its
own slice, each through its own differ. Boxes may span screens; the flash phase, the header clock and repaints come from
the one render, so they stay in step.

- Size: the width of a grid column is the widest connected member in it, the height of a row the tallest. A column or row
  with no display connected takes the largest known size. Nothing is drawn while no member is connected.
- Lead: the display at the top left. Its page drives the wall (page commands, rotation, dashboard of the lead). Set `page`
  to pin a page instead. Pages and keys on the other members have no effect while they belong to a wall. While the lead
  is not connected, the first connected member in reading order takes its place, so every member still shows the same
  page.
- Messages: a message for any member (or its dashboard) shows once across the whole wall, as the lead's
  `displays.<id>.messages` setting says, so the boxes stay lined up across the screens.
- Bezel: `bezel: {cols: N, rows: N}` hides N cells between two screens side by side (or on top of each other), so a
  line that crosses a bezel keeps its shape.
- Dismiss: `x` (or Esc) on any member puts the banner away on the whole wall, so every member still draws the same
  rows; it stays away when a member (the lead too) reconnects. A page key on a member does not put the banner away
  (on the lead it changes the wall's page, on the other members nothing).
- Mixed sizes and profiles: members may have different sizes and fonts (a `linux` console next to an `xterm`
  terminal); the page is rendered once for each terminal profile in use at the combined size, and every member gets its
  own slice.
- A member that disconnects leaves a hole: the others keep their slice, and the client's own DISCONNECTED screen
  stays local. When it returns, it gets a full repaint.
- A display in a wall shows the text version of the page (graphics mode, screensaver and the keyboard layer are
  not used while it is a member). A display belongs to one wall at most.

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

One command reaches every member: **screen** on/off, **page**, **next** and **previous page**, **identify**.

- Web: the buttons on the Walls page (under Displays), `POST /api/v1/walls/<id>/command` (control).
- MQTT (Home Assistant): every enabled wall is a device `<instance> wall <id>` with Screen, Page, Next page, Previous
  page, Identify and a "Members connected" sensor. Topics are under `<instance>/wall/<id>/`. A wall with a fixed
  `page` offers that page only and refuses page commands.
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

Graphics pages across displays, per-wall rotation and keyboard on members, an installer option for a second client
instance.
