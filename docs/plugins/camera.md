# Camera plugin (`camera`)

![Camera page](../images/cameras.webp)

Pictures from any camera that gives a **snapshot URL** (JPEG or PNG over HTTP or HTTPS) or an **RTSP stream** (read
by `ffmpeg`). The pictures are shown on **camera pages** of displays in graphics mode (`graphics: {scene: cameras}`,
see below). Read-only: only `GET` requests and RTSP reads, never PTZ, never a setting.

Other camera inputs: the `homeassistant` source (`camera.*` entities, [homeassistant.md](homeassistant.md)) and the
`protect` source (UniFi Protect directly, [protect.md](protect.md)).

## Privacy, in one place

- A camera picture is **visible to everyone who can see the display**. The web interface, the API, MQTT, exports and backups
  never contain a camera picture ([uploaded pictures](#uploaded-pictures) are in backups); the web interface has no image endpoint at all. `/view` and the text mirror show a text
  placeholder (`[camera Driveway] 12:03:04 640x360`).
- The last picture of a camera lives **in memory only** and is forgotten 30 seconds after the last display stopped
  showing it. Cameras are fetched **only while a display shows them** (start on demand), not otherwise (unless you
  turn on `monitor`).
- Camera URLs never hold a credential: `user:password@` and credential query parameters (`password`, `token`, `key`,
  ...) are refused when the source is saved. Put the login in the secrets and write `{username}`, `{password}` or
  `{token}` in the URL; they are filled in (percent-encoded) when the camera is fetched.
- While `ffmpeg` runs, its command line holds the RTSP URL **with the password**: other processes of the same user
  inside the container can read it. Use a camera account that can only view the stream.
- Errors shown anywhere are redacted (secret values, URLs, `Authorization` headers). The metrics
  `ttywall_camera_*` are labelled by source only, never by camera name or URL.

## The account to create

Use a camera account that can **only view** the picture or stream (most cameras and NVRs can make one); ttywall only ever
reads. Give its username in `username` and its password in the `password` secret (a bearer token in `token`).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `cameras` * | list of text |  | **Cameras.** One per line: Name = url [transport=tcp/udp] [mode=stream/grab]. http(s) URLs are snapshots (JPEG/PNG), rtsp(s) URLs are streams read by ffmpeg. No password in the URL: write {password} |
| `username` | string |  | **Username.** Used for basic/digest authentication and for {username} in URLs |
| `auth` | `none` / `basic` / `digest` / `bearer` | `"none"` | **Snapshot authentication.** How snapshot cameras are asked for the picture (RTSP puts the login into the stream address) |
| `monitor` | boolean | `false` | **Report cameras without a picture.** Fetch one picture of every camera each interval, even when no display shows it (uses bandwidth; off by default) |
| `severity` | group |  | **Severity overrides.** *Advanced.* |
| `severity.no_picture` | `ok` / `info` / `warn` / `crit` | `"warn"` | **No picture for 3 minutes.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Camera password (used for {password} and for basic/digest authentication) | `password_file: /path` or `password_env: VARIABLE` |
| `token` | Bearer token (auth: bearer; also {token} in a URL) | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

Cameras, one per line: `Name = url [transport=tcp|udp] [mode=stream|grab]`.

```yaml
plugins:
  - id: cams
    type: camera
    username: viewer
    auth: digest                       # none | basic | digest | bearer, for snapshot cameras
    password_env: CAM_PASSWORD         # or stored encrypted by the web interface
    cameras:
      - Driveway = https://cam1.example.net/snap.jpg
      - Rack = rtsp://cam2.example.net:554/stream2 transport=tcp mode=stream
      - Door = https://cam3.example.net/snap?user={username}&pwd={password}
```

- **Snapshot cameras** (`http`/`https`): one `GET` per picture. Redirects are not followed (a camera that redirects is
  refused: use its final address). Pictures larger than 16 MiB are refused. With `auth: digest` or `basic` the login
  is sent as the standard header; a rejected login is `auth failed` and is **not retried for 15 minutes** (so a wrong
  password cannot lock the camera's account).
- **RTSP cameras** (`rtsp`/`rtsps`): `ffmpeg` reads the stream. `mode: stream` keeps one ffmpeg running and takes one
  picture every interval (`fps=1/interval`, scaled to at most 1920 pixels wide); `mode: grab` starts ffmpeg once per
  picture (used automatically for intervals of 30 s and more). ffmpeg is killed when no display shows the camera, a
  stream that delivers nothing for `max(15 s, 3 x interval)` is killed and restarted with back-off. The username and
  password are put into the stream address in memory only. The container image ships `ffmpeg`; without it RTSP
  cameras say "ffmpeg is not installed" and snapshot cameras still work (`TTYWALL_FFMPEG` points at another binary).
- `monitor: true` fetches one picture of every camera each `interval` (default 60 s) even when no display shows it and
  makes an item `camera/<name>`: warn (`severity.no_picture`) after 3 minutes without a picture. Off by default.
- **Test** (web interface, admin) fetches one picture of up to four cameras and reports **sizes only**
  (`Driveway: 1920x1080 JPEG 412 kB in 0.3 s`). Test sends no picture to the browser. The one place the web interface
  can show camera pictures is the page editor's Graphics preview, when asked for (below).

## A camera page

```yaml
pages:
  cams:
    graphics:
      scene: cameras
      cameras: [{source: cams, camera: Driveway}, {source: ha, camera: camera.front_door, label: Front door}]
      layout: auto        # auto | 1 | 2x2 | 3x3 | 1+3 | custom (a free layout, see below)
      fit: fit            # fit = whole picture on black bars, fill = centre crop
      interval: 2         # seconds between pictures, 0.5 to 3600
      captions: true      # name and time of the picture; STALE when it is old
      sharpen: false
      resolution: auto    # auto | full | half (half = a quarter of the bytes)
      tolerance: 8        # 0..32: brightness change (4x4 block means) the display ignores as sensor noise
displays:
  wall:
    pages: [overview, cams]
    mode: graphics        # camera pages need graphics mode and a display that offers true colour
    bandwidth: 2000       # kB/s; a 1080p picture every 2 s needs about this much when the whole scene moves
```

Up to nine cameras. An entry is the short form `<source>/<camera>` (`cams/Driveway`, `ha/camera.front_door`), the long
form above, or a mapping with **per-camera settings** (all optional):

```yaml
      cameras:
        - cams/Driveway
        - camera: cams/Porch       # <source>/<camera>; or give source: and camera: separately
          label: Porch             # the name shown (default: the source's name for the camera)
          interval: 5              # 0.5-60 seconds (0.1 with video, below), only for this tile (and for its full-screen view)
          fit: fill                # fit | fill, for this tile
          rotate: 90               # 0 | 90 | 180 | 270 degrees clockwise (a camera mounted sideways)
          crop: [10, 20, 50, 50]   # x, y, width, height in percent of the (rotated) picture: zoom into an area
          sharpen: true
          caption: false
```

The picture is turned first, then cut (`crop`), then fitted into the tile. Settings left out follow the page. Mistakes
are named with their place: `pages.cams.graphics.cameras.1.rotate: allowed: 0, 90, 180, 270 (degrees clockwise)`.
Whether a camera is read as an RTSP stream or one picture at a time (`grab`) stays a **source** setting: `mode=stream`
or `mode=grab` on the camera's line in the `camera` source (see above).

### A free layout (`layout: custom`)

With `layout: custom` every camera is a box you place yourself on a grid of cells: `graphics.grid` is `[columns, rows]`
(each 1 to 24, default `[12, 8]`) and each camera is a mapping with `at: [x, y, width, height]` in cells (x and y count
from 0).

```yaml
pages:
  cams:
    graphics:
      scene: cameras
      layout: custom
      grid: [12, 8]
      cameras:
        - {camera: cams/Driveway, at: [0, 0, 8, 8]}   # the big one: 8 of 12 columns, all 8 rows
        - {camera: cams/Porch,    at: [8, 0, 4, 3]}
        - {camera: cams/Garage,   at: [8, 3, 4, 3]}
        - {camera: cams/Yard,     at: [8, 6, 4, 2], rotate: 90}   # per-camera settings work as before
```

The grid is scaled to the picture area (below the header, above the key hints). Cells that touch share an edge with the
usual small gap between the tiles; **cells without a camera stay black**. Every camera needs an `at`, inside the grid,
and no two may overlap; a mistake names the entry (`pages.cams.graphics.cameras.2.at: overlaps the camera at
cameras.0.at`, `...at: outside the 12x8 grid`, `...at: layout custom needs a place for every camera`). The presets
(`auto`, `1`, `2x2`, `3x3`, `1+3`) are unchanged and ignore `at`. On the display Up/Down pick cameras in **reading
order** (by row, then column of `at`, not the order of the list); Enter shows one full screen as before.

`source` is the id of a `camera`, `homeassistant` or `protect` source; `camera` is the camera
name (`camera` source), the entity id (`camera.driveway`, `homeassistant`) or the camera id or name (`protect`).
Only the picture area that changed is sent (tolerance above); a still scene sends only the header clock. On a text
display, in the text mirror and in `/view` the page shows one placeholder line per camera; a text display never causes
a fetch. A display whose framebuffer is not RGB565 or XRGB8888 (24 bit, odd channel orders, big endian) shows camera
pages as text.

### The web editor

Pages > **New page** > **Camera page** (or Kind: camera page on a page) shows a Cameras form instead of YAML:

- **Available cameras**: every camera the `camera`, `protect` and `homeassistant` sources list, grouped by source, with a
  filter box and a status (`last picture 12 s ago, 1280x720`, `no picture: timeout`, or `not fetched now`: pictures are
  fetched only while a display shows them). The list comes from `GET /api/v1/cameras` (viewer role): names, kind and
  status only, **never a URL, a credential or a picture**.
- **On this page, in order**: drag the handle or use the up/down buttons (keyboard); each row opens its settings: label,
  interval, fit, rotate, crop (four numbers, percent), sharpen, caption. Empty = the page's value. With the custom
  layout the list is numbered row by row, as the display picks the cameras (no reorder buttons: the places decide).
- **Page**: layout (`auto`, `1`, `2x2`, `3x3`, `1+3`, **Custom (drag and resize)**), fit, interval, captions, sharpen.
  Keys the form does not know (for example `tolerance`, `resolution`) are kept as they are.
- **Custom layout**: choosing it starts from where the current layout puts the cameras (converted to cells, so nothing
  jumps) and draws a grid over the server's preview (the same stage as other pages, which shows labelled placeholder tiles; the grid covers the page's area between the header and footer rows) with one box per camera, labelled with its name and a status dot (never a
  picture). It follows the page editor's rules: drag a box to move it, drag its edges or corners to resize it, the other
  boxes make room. With the keyboard: Tab to a box, arrow keys move it, Shift + arrow keys resize it (the change is
  announced). You can also drag a camera from **Available cameras** onto the grid (the dashed outline shows where it will land, red when there is no room), or press its **Place** button, move the outline with the arrow keys and press Enter, or click or tap a cell of the grid (Escape cancels): the new box is about a third of the grid with its top left on that cell, the other boxes make room (when they cannot move or shrink, the box under the cell gives up the half the cell is in), and Undo takes it away. A camera you add with its tick box takes the first free spot; when the boxes fill the grid, the largest box gives up half
  of its place (it says so). **A new camera goes to** can instead split the selected box even when there is room, and
  **and takes** picks which half the new camera gets (right or lower, left or upper). **Undo** and **Redo** (buttons,
  Ctrl+Z, Ctrl+Shift+Z or Ctrl+Y, up to 50 steps) cover adding, removing, ordering, moving, resizing, the grid and the
  layout; typed settings keep their field's own undo. Removing a camera frees its cells. **Grid columns / rows** change the grid: the boxes keep
  their share of the screen (a 24-column grid doubles every box's columns); when that cannot be done exactly (a coarser
  grid), boxes outside it are brought in, or the change is refused with a message. Save writes `layout: custom`,
  `grid` and an `at` per camera, the cameras in reading order; choosing a preset again drops `grid` and `at`. The
  server's preview draws labelled placeholders at the places, numbered as the display picks them.
- The preview draws labelled tiles in the right layout, no pictures. **Preview: Graphics** shows the picture a graphics
  display shows, with placeholders for the cameras; tick **Live camera pictures** to see the real ones. Only a signed-in
  administrator gets them (an API token never does); they come from the same in-memory fetch a display uses, are sent
  with `Cache-Control: no-store` and are not written anywhere.
  **Show on display (30 s)** on a camera sends the camera command to the chosen display, so the framing is checked on
  the real screen.
- A page managed by the configuration file is read only (Show on display still works).

### Choosing a camera on the screen

With a keyboard on the display (`displays.<id>.keyboard.mode` navigate or operate) a camera page has these keys:

| Key | Does |
|---|---|
| Up / Down | highlight a tile (amber frame, reading order; the first press highlights tile 1) |
| Enter | show the highlighted camera full screen (whole picture area, caption, refresh every second or the camera's own `interval`); Enter again goes back |
| Esc | back to the grid, then clear the highlight |
| Up / Down in full screen | the previous / next camera of the page |
| Left / Right, `<` `>`, 1-9 | change the page, as everywhere (this ends the view) |

The view is gone after the keyboard's idle time and on any page change; while a camera is open full screen the page does
not rotate away. Only the cameras on screen are fetched: the grid's tiles, or the one shown full screen. `?` lists the keys.

### Showing a camera by command (doorbell)

A command shows one camera full screen on a display in graphics mode (whose client offers true colour), on **any** page,
for a time, and then the display goes back to what it showed. The latest command wins: a page command, another camera
or `clear` ends it; Esc on the display's keyboard ends it too.

- API: `POST /api/v1/displays/{id}/command` with `{"command": "camera", "camera": "Front Door", "seconds": 60}` (the
  camera as shown, or `<source>/<camera>`; `seconds` 0-3600, default 120, 0 = until cleared) and
  `{"command": "camera_clear"}`. A text display answers `409 not_graphics`, a client without true colour `409
  no_truecolour`, an unknown name `422 unknown_camera`.
- MQTT: every display has a **Camera** select (`none` first, then the cameras of its camera pages and every camera the
  sources list; a camera named `none` is offered as `none (<source>)`). Selecting a camera shows it for two
  minutes; `none` clears. To choose the time publish JSON to
  `<instance>/display/<id>/camera/set`: `{"camera": "Front Door", "seconds": 60}`.
- While a command is active, `/view?display=<id>` (the text mirror) still shows the page's text version, with
  `CAMERA: Front Door (until 12:30)` in its status line (the end in the server's time zone; name only).
- Both are audited like the other display commands. Only camera names leave the server (the select's options); never a
  picture or a URL.

```yaml
# Home Assistant: on a doorbell press show the front door camera on the wall display for a minute
automation:
  - alias: Doorbell shows the camera
    triggers:
      - trigger: state
        entity_id: binary_sensor.front_door_doorbell
        to: "on"
    actions:
      - action: mqtt.publish
        data:
          topic: ttywall/display/wall/camera/set
          payload: '{"camera": "Front Door", "seconds": 60}'
```

## Uploaded pictures

A still picture (a floor plan, a map, a sign) can be a tile of a camera page. An administrator uploads it in the camera
page editor (**Uploaded pictures**: choose a file, give it a name, Upload) and ticks it under Available cameras. In YAML
it is `ttywall.picture/<name>`:

```yaml
      scene: cameras
      cameras: [cams/Driveway, ttywall.picture/Floor plan]
```

- JPEG or PNG, at most 8 MiB and 40 megapixels; at most 20 pictures. Names: 1 to 40 letters, digits, spaces, `.`, `_`, `-`.
- The picture is decoded and written again: it is turned as its EXIF says, transparent areas become black, it is scaled
  to 1920x1080 at most, and **all metadata is dropped** (camera model, GPS position, comments, colour profile).
- It is stored in the settings database, so **backups contain it**; the YAML export does not. There is no way to
  download it again.
- It takes the per-camera settings (fit, rotate, crop, label, caption) and the camera command and MQTT select like a
  camera. It is never STALE and its caption has no time.
- Deleting it (same place) takes it off the displays; a page that still names it shows "no picture".
- Uploading under an existing name replaces the picture.
- A `<source>.camera` box on a text page does not take uploaded pictures (camera pages only).

## Thumbnails on text displays

A camera page shows one line per camera on a text display. With `thumbnail: true` (the "thumbnails on text displays"
checkbox in the page editor; **off by default**) it also draws a small picture of each camera in text cells, two pixels
per cell in the 16 console colours:

```yaml
      scene: cameras
      cameras: [cams/Driveway, cams/Porch]
      thumbnail: true
```

- Only where the display's font has half blocks: the client's patched console font (`glyphs: blocks`) or an xterm-like
  viewer. A stock console font keeps the lines. A video wall that shows text draws them across the wall.
- With it a text display **fetches** the pictures (every 5 seconds at most, or the camera's longer `interval`).
- It is coarse (at most 64x18 cells per camera): enough to see that a car is in the drive, not who is in it. Colours
  follow the theme's palette.
- The web interface's text mirror and `/view` leave the thumbnails blank: the web never shows a picture.

## A camera box on a text page

Any page can hold one or more camera boxes next to the usual widgets (a **pixel box**, [wire.md 5.5](../wire.md)):

```yaml
pages:
  front:
    boxes:
      - {widget: problems, at: [0, 0, 6, 12]}
      - {widget: cams.camera, at: [6, 0, 6, 6], title: DRIVEWAY, options: {camera: Driveway, interval: 5}}
      - {widget: ha.camera,   at: [6, 6, 6, 6], options: {camera: camera.front_door, fit: fill, caption: false}}
```

Options: `camera` (the camera as for a camera page), `fit` (`fit` | `fill`), `interval` (seconds, default 5), `caption`,
`sharpen`. The widget is `<source>.camera` for the `camera`, `homeassistant` and `protect` sources. On a display in
graphics mode whose client offers pixel boxes the box shows the picture (the border and title stay text); everywhere
else (text displays, the text mirror, `/view`, a client without a true-colour framebuffer, a box smaller than 4x2
cells) it shows `[camera Driveway] 12:03:04 640x360`, `... no picture yet` or `... text display`, never an error. A text
display never causes a fetch. A menu or help window drawn over a box takes the picture away until it is closed.
Boxes and camera pages share the fetch of a camera.

## What counts as a problem

With `monitor: false` (the default) the source makes no problems of its own. A camera shows `STALE m:ss` (picture dimmed) when its last good picture is older than `max(10 s, 5 x interval)`, and
the tile says "no picture" with the redacted reason when there never was one. Errors back off from 1 s to 60 s; the last
good picture stays until it is forgotten.

## Smooth video (opt-in, up to four cameras)

A camera page with one to four cameras can ask for up to 10 pictures a second with `video: true` (YAML, import or the "smooth video" checkbox in the page editor):

```yaml
      scene: cameras
      cameras: [cams/Driveway]
      video: true
      interval: 0.2        # 0.1 to 3600; without video the least is 0.5
```

It is the same picture path as everything else, so the display's `fps` and `bandwidth` caps still apply and the rate
falls back when they are spent: raise them on the display for video (a still scene needs 200 to 400 kB/s at 10 pictures
a second at 1080p, a busy one 1 to 2 MB/s; `resolution: half` quarters it). Snapshot cameras keep one picture a second
at most; RTSP cameras with the `stream` mode can use it, at up to about one core on the server per 1080p camera. With several cameras use
their low-resolution substreams (640x360 or so: a tile is no larger than 960x540 anyway), which cost little. A page with
more than four cameras and `video` is refused. Numbers and limits: `docs/design/camera-video.md`.
