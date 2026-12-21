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

## Left open

Web editor with a preview of the whole wall, MQTT entities for the wall (page, screen on/off), graphics pages across
displays, a wall `screen` command, per-wall rotation and keyboard on members, mixed terminal profiles (the page is
rendered once per profile in use).
