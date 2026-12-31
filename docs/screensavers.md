# Screensavers

A display can show an animation instead of its dashboard while nothing needs attention (issue #89). It is **off by
default**; nothing changes until you turn it on for a display.

By default the server draws it: a saver is cells in the same grid as a page, sent as ordinary `D` frames through the per-viewer
differ, and the display client draws it like a page. On a display in [graphics mode](display-device.md) all built-in styles are
[drawn in pixels by the client itself](#drawn-in-pixels) instead. One small wire addition (docs/wire.md 4.3a): while a saver shows, a client with the `keys` capability is asked to report every key press, so any key ends it, not only the keys of the display's key set; an older client or server keeps the old behaviour.

## Savers

| Name | What it is |
|---|---|
| `rain` | Digital rain: streams of changing glyphs fall at mixed speeds, bright head, green body, dim tail. Letters, digits, punctuation and a few Latin-1 symbols (no katakana: console fonts do not have it); printable ASCII on a 7-bit terminal. |
| `starfield` | Stars fly out from the middle; near stars are brighter and faster. `· • *` (`. + *` on a 7-bit terminal). |
| `wireframe` | Vector art: a rotating wireframe cube, octahedron or icosahedron, then the extruded `ttywall` lettering turning on its vertical axis, perspective projected, nearer edges brighter. Half-block profiles (`xterm`, patched console font) draw it with twice the vertical resolution; others draw lines with `- \| / \` by slope. |
| `flyby` | Flying objects: home-lab hardware with little wings (a rack unit, a tower, a floppy disk, a terminal (now and then one whose screen shows the display's own name), a switch trailing a cable, a UPS that flies lowest and slowest) crosses the screen in three parallax layers over a sparse starfield; LEDs twinkle, now and then a formation of floppies. ASCII art drawn for this project. |
| `bounce` | The `ttywall` wordmark in a frame bounces off the edges and changes colour at each bounce. Cheap. |
| `life` | Conway's Game of Life on a torus, new cells bright and old ones dim; a new random start when it settles or repeats. |
| `pipes` | Three pipes grow in box-drawing glyphs (`- \| +` on a 7-bit terminal), turning at random, each in its own colour; wiped when half full (one full repaint). |
| `fire` | **Heavy.** Heat-diffusion fire along the bottom of the screen, red, amber, then white. Shades of the profile's font (`░ ▒ █` on the stock console, ` .:*#` on a 7-bit terminal). |
| `plasma` | **Heavy.** Slow sine fields summed into shade and colour bands (blue, cyan, magenta); fills the screen, only band edges change per frame. |
| `maze` | A maze is carved with a recursive backtracker, then solved with a visible path, then wiped and a new one started. Light. |
| `aquarium` | Small ASCII fish in several sizes and colours swim both ways, bubbles rise, seaweed sways, now and then a larger visitor crosses. Light. |
| `clock` | The time in big digits (with a small AM/PM in the 12 h format), with the date under them (`Tue 2026-12-22`, the server's time zone, as in the header), moving to a new place every 150 ticks (30 s at 5 fps; set `fps: 1` for the calmest, cheapest version). The best quiet-night choice; under 1 kB/s. |
| `fireworks` | Rockets climb and burst into sparks that fall and fade (`*`, `+`, then a dim dot); never red, red means a problem. Light. |
| `snow` | Snow falls with a gentle sway and piles up on the bottom; when the drift is deep (a fifth of the screen) it melts away and starts again. Light. |
| `boids` | A flock of arrow heads (`< > ^ v`) that keep their distance, match headings and stick together; the screen wraps around. Light. |
| `polylines` | Closed lines whose corners bounce off the edges, each leaving a short trail of its earlier shapes (two lines on a large screen). `- \| / \\` by slope, or half-block pixels. |
| `ant` | Langton's ant, one to three of them on a torus, each in its own colour: the chaos they paint turns into a "highway". A new start after a while, or when a third of the screen is painted. Half-block profiles have twice as many rows. Light. |
| `sort` | A shuffled bar chart is put in order by quick sort, heap sort, shell sort and bubble sort in turn (the name is in the top left); the bars being moved are bright, a sorted chart turns green, then it is shuffled again. |
| `scribe` | A small neural network learns to write while you watch: a teacher traces a character of a script that does not exist, the network writes it again and again, older attempts dim, and after a few new characters it writes everything it knows in a line ([what is computed](#scribe)). |
| `orb` | A slowly turning sphere of points is an associative memory: a band of doubt goes over it, and behind the band a stored pattern is recalled, or not ([what is computed](#orb)). |
| `random` | One of the above, picked each time a saver starts (not the heavy ones unless `allow_heavy`). |

All use only the 16 console colours, so the theme of the display (green, amber, ...) recolours them. Nothing blinks.
`life` is played on half-block pixels (twice the rows) on profiles whose font has them (`xterm`, patched console font); on the stock console one cell is one pixel.
`life`, `fire`, `plasma` and `rain` change the most cells (a `life` generation every 3 ticks; the byte cap thins them). A saver needs a display of at least 40x9 characters (one row is the status line).

## A page as screensaver

`page:<name>` shows a page of your own while the display is idle: a [photo page](photos.md), a clock page, a weather
page, any page of the configuration (not a game). It does not have to be on the display's dashboard.

```yaml
displays:
  desk-1:
    mode: graphics
    screensaver: { style: "page:family", after: 10 }
```

It is chosen like the other styles: in the display's settings (Style, "page: family"), as a dashboard's default, in a
schedule (`set: { screensaver: "page:family" }`), in the MQTT select, and with the screensaver command of the API.
It starts and ends by the same rules (`after`, `interrupt_on`, `with_problems`, `resume_after`, a key).

- The server streams the page as it streams any page: in pixels on a graphics display where the page has pixels, else
  as its text version. Nothing is kept on the display and the display client needs no update. A lost connection shows
  DISCONNECTED as always.
- The [status line](#the-status-line) is on it: a small plate at the top or bottom edge of a graphics page, the header or
  footer row of a text page.
- The page underneath stays: it is what MQTT and the API report, rotation waits, and the rest of its dwell time runs
  when the saver ends. A page that is also in the rotation may be the saver.
- The keyboard does not work the shown page: the first key ends the saver and is not passed on.
- A page that does not exist (any more), or whose `min_size` is larger than the display, is not shown: the dashboard
  stays and the web interface says why. Renaming a page in the web interface renames it here too. A video wall shows
  no screensaver.
- In a `playlist` a page is one more entry (`playlist: ["page:family", rain]` with `style: random`). `random` picks pages
  only when the playlist names them; one that cannot be shown is left out.
- `fps`, `max_kbytes`, `speed` and `pixel_fps` of the screensaver settings are for animations; a page uses the
  display's own `fps` and `bandwidth`.
- A still page can burn into a screen that is prone to it. A photo page changes its picture by itself.

Photos as a screensaver, step by step: [docs/plugins/immich.md](plugins/immich.md#photos-as-a-screensaver).

## Drawn in pixels

On a display whose mode is `graphics`, with a client that can do it, these styles are animated **on the display**, on
its framebuffer: `rain` (fading tails), `starfield` (stars with streaks), `wireframe` (icosahedron, cube and
octahedron with depth shading), `bounce`, `clock`, `fireworks`, `snow` (with a drift that piles up), `life`, `pipes`
(shaded tubes), `maze`, `aquarium`, `flyby`, `boids`, `polylines`, `ant`, `sort`, `fire`, `plasma`, `scribe` and `orb`. Savers of your
own, every display in text mode and every client that does not list the style show the text saver: a client from before
a style was added keeps the text version of that one until it is updated.

![Six screensavers drawn in pixels](images/screensavers-pixels.webp)

![More screensavers drawn in pixels](images/screensavers-pixels-2.webp)

The drawings are made at the screen's own resolution, with smooth edges and some shading (issue #879): fish with fins
and an eye, hardware with panels and feathered wings, round tubes, rounded lettering. The display prepares these pictures
itself when a saver starts, a little in every frame, so nothing waits for it: for up to a few seconds after the start
(a guess for a Raspberry Pi) some things are not there yet, for example the lettering of `bounce` and `clock`, the
falling characters of `rain` or the birds of `boids`. The prepared pictures are held in memory, at most 8 MB or two screens' worth,
whichever is more (`starfield`: 16 MB). Movement and speeds are as before. It needs no setting; a client from before keeps the blockier look
until it is updated.

`fire` and `plasma` are worked out at a low resolution (8x8 pixels per point at 1920x1080), 15 times a second, and scaled
up. The `wireframe` solids come in turns: three as wire frames, then the same three with filled, shaded faces, 20 seconds
each.

Some of them as text (aquarium, pipes, maze, life, polylines, ant, sort, boids):

![Eight text screensavers](images/screensavers-text.png)

- The server still decides when a saver starts and ends; it sends only the style, a seed, the speed, the time, the
  number of open problems and the theme's colours ([wire.md 2.5a](wire.md)). No picture goes over the network, and
  the server only draws the text version once a second for the text mirror.
- 30 frames per second (`pixel_fps`, 5-60; YAML or API, no field in the web form). The client lowers the rate by itself
  when its frames take too long. `fps` and `max_kbytes` concern text savers only.
- The status line (time, and "all clear since" or the number of open problems) stays on screen and swaps between top and
  bottom every 10 minutes.
- The text mirror shows the text version. The Preview button shows, for a display in graphics mode, a still picture of the
  pixel version in the colours of the display's theme (a theme of your own: the default colours).
- The background is always black, so a display with a light theme gets the colours of the default theme.
- A new style needs a client update; the Displays page shows when one is due.

Time to draw one frame at 1920x1080, 16 bit, on a desktop PC (x86_64, not a display device), from
`scripts/saver-bench.py` (90 seconds of animation per style at 30 frames per second; about a minute to run):

| Style | Mean | Slowest 1 % | Share of one core at 30 fps |
|---|---|---|---|
| `starfield` | 3.5 ms | 5.2 ms | 10.4 % |
| `wireframe` | 2.3 ms | 5.6 ms | 7.0 % |
| `rain` | 0.4 ms | 0.8 ms | 1.3 % |
| `bounce` | 0.1 ms | 1.0 ms | 0.3 % |
| `clock` | 0.1 ms | 0.8 ms | 0.2 % |
| `fireworks` | 0.2 ms | 0.4 ms | 0.6 % |
| `snow` | 0.5 ms | 0.6 ms | 1.3 % |
| `life` | 0.2 ms | 2.0 ms | 0.7 % |
| `pipes` | 0.0 ms | 0.4 ms | 0.0 % |
| `maze` | 0.0 ms | 0.5 ms | 0.1 % |
| `aquarium` | 1.0 ms | 2.5 ms | 2.8 % |
| `flyby` | 0.4 ms | 0.6 ms | 1.1 % |
| `boids` | 0.8 ms | 1.2 ms | 2.5 % |
| `polylines` | 1.7 ms | 4.7 ms | 5.2 % |
| `ant` | 0.0 ms | 0.0 ms | 0.0 % |
| `sort` | 0.1 ms | 0.2 ms | 0.2 % |
| `fire` | 0.1 ms | 0.3 ms | 0.4 % |
| `plasma` | 0.3 ms | 0.5 ms | 0.7 % |
| `scribe` | 1.2 ms | 2.8 ms | 3.5 % |
| `orb` | 1.1 ms | 2.0 ms | 3.3 % |

The slowest single frames are the ones that make a new picture (a new kind of thing to prepare, a new `life` start):
about 10 ms here. A Raspberry Pi is several times slower (an early test on a Pi 4 needed 10-15 ms for starfield and
wireframe with the blocky drawing). The smooth drawings cost no more per frame than the blocky ones before them on this
PC, and for the styles with large moving shapes about half; `maze` alone does a little more (0.01 -> 0.03 ms). `fire`
and `plasma` rewrite most of the screen, so on a display device the memory of the framebuffer, not the calculation, is
likely to set their cost. Not yet measured with this code on real hardware.

## scribe

![scribe: the network writes a character over the teacher's trace; the ones it knows stand at the sides](images/screensaver-scribe.webp)

A teacher's hand traces a character of a script that does not exist. A pupil, a small neural network, writes it in
light over the trace. The first attempt is wrong, because it starts from a character the network already knows. It
tries five to twelve times, and the light fades like a long exposure, so the last attempts lie over each other. When it
has it, a bright pass runs along the character, sparks fly, and the character shrinks and flies to the ones it knows,
which travel up the left edge of the screen and down the right one. After every three lessons it makes a character up
(violet): no teacher, two known ones mixed. After every four new characters it writes all it knows in one line (gold).

What is computed, on the display itself, while it runs (nothing is recorded or trained beforehand):

- The network: the place along the writing (24 sines and cosines) goes into one layer of 28 units, and each character
  has a small output layer of its own that gives x, y and pen pressure: about 700 shared weights and 87 per character.
- Learning: ordinary gradient descent with backpropagation, one sample at a time, about 200 samples a second. A quarter
  of them repeat characters it already knows, so it does not forget them.
- The pen is where the network says at that moment, with a little inertia. It has got a character when the pen's mean
  error is under about 1/40 of the half height of the character.
- The small characters at the edges and the line are written again from what the network answers then, so they can
  drift a little.
- The teacher's characters are random strokes from a seeded generator, not from any alphabet; one may look like a
  letter by chance.

On text displays (and on a client from before this style) a simpler version runs on the server with the same kind of
network: the teacher's dots, the pen's light in four steps and the line; no flight and no characters at the edges. On a
screen smaller than 200 pixels in its short side the known characters are not shown at the edges. On a slow device
that draws few frames a second it learns more slowly. Not yet run on real hardware.

## orb

![orb: a sphere of points around a glowing middle; rays run to the units that change their mind](images/screensaver-orb.webp)

A sphere of up to 900 points turns slowly around a glowing middle. Every point is a unit that is on (teal) or off
(violet), so what the sphere holds is the pattern one sees: bands, a spiral, caps, continents, lunes, an eye. In calm
a unit shimmers now and then. A thought starts at one spot: a band of doubt moves over the sphere, rays run from the
middle to units that change their mind, and behind the band the new pattern stands. Then it is left alone for a
moment. If it holds the pattern, a white wave runs from where the thought began to the other side, the middle flares
and a ring of light leaves the sphere. If it settled on something else, there is no wave: the middle and the sphere
go dim, the sphere shivers, and it tries again.

What is computed, on the display itself, while it runs:

- The memory: a Hopfield associative memory, one unit per point, with seven stored patterns and the projection
  (pseudo-inverse) rule. A unit's field is what the stored patterns say, weighted by how much of each the whole sphere
  holds, plus a cue.
- Units decide again one at a time with a temperature (Glauber dynamics), 400 to 1600 decisions a second.
- The verdict: with the cue taken away, the measured overlap with the pattern asked for has to be at least 0.955.
  Otherwise it is a miss (a mixture, a wrong or an inverted pattern).
- Some cues are hard: about one in seven is a mixture of three patterns, one in seven is damaged (30 % of the units
  flipped) and weak. A clean cue is normally recalled, a mixture seldom. After a miss it gets the clean cue.
- After every third recall one pattern is forgotten and a new one learned.
- The rays, the flashes and the middle's brightness follow the units that really changed.

What is staged:

- Where and when a thought starts, the band's way over the sphere, and the schedule of temperature and cue (hot in the
  band, cool behind it). What the units do in the band is the memory.
- A ray shows only a part of the changes (up to 22 at a time); such a unit shows its new state when the ray arrives.
- The white wave, the flare, the ring, the dimming and the shiver of a miss (the shiver is a real rise of
  temperature), the glass around the sphere, the faint points at the sides and the breathing of the middle.

The colours come from the theme's cyan and magenta; a theme of one colour (amber, green, red) shows "off" as dim
units. The sphere is drawn 30 times a second. On text displays (and on a client from before this style) a small
version runs on the server with the same kind of memory: a few dozen to 260 characters (`Oo.` on, `x+,` off), four
patterns, no rays and no ring. Not yet run on real hardware.

## Settings

Per display, in the display's settings (section Screensaver), in the YAML file, or by `PUT /api/v1/displays/{id}/assignment`:

```yaml
displays:
  desk-1:
    screensaver:
      style: rain        # off (default) | page:<page name> | rain | starfield | wireframe | flyby | bounce | life | pipes | fire | plasma | maze | aquarium | clock | fireworks | snow | boids | polylines | ant | sort | scribe | orb | x-<name> | random
      after: 10          # minutes without a problem or a key; 0 = only by schedule or command
      fps: 5             # 1-10 frames per second at most
      max_kbytes: 32     # most it may send to this display, kB/s (5 s average), 4-128
      blocked_by: []     # [acked]: acknowledged problems keep the saver away too
      interrupt_on: [problem, message, key]   # what ends a showing saver (default: all three)
      resume_after: 0    # minutes of quiet after an interruption before it may start again; 0 = same as "after"
      with_problems: false # true: open problems do not keep it away; only a new or worse one ends it
      allow_heavy: false # savers marked heavy (fire, plasma) may be picked by "random"/the playlist; a style named directly always runs
      speed: normal      # slow | normal | fast, text and pixel savers
      pixel_fps: 30      # 5-60 frames per second of a saver the display draws in pixels
      options: {}        # of your own savers: {x-name: {option: value}}
      playlist: []       # style random picks from these (default: all savers)
      every: 0           # minutes; with random the saver changes this often while showing (0 = once per start)
```

With `with_problems: true` the saver also runs while problems are open, critical ones too. The status line then says how
many are open instead of "all clear". A problem that is new, or gets worse, still ends the saver so that the dashboard is
seen; it may start again after the quiet time (`resume_after`, else `after`). Without `problem` in `interrupt_on` it
keeps running even then, and a new or worse problem does not restart the quiet time before it starts either (#879),
so frequent alerts do not keep it away. A problem that comes and goes counts as new each time.

`interrupt_on` only concerns a saver that is already showing; a problem or message still keeps one from starting (with
`with_problems`, see above). A key
that is not in `interrupt_on` is swallowed (not passed on to the dashboard) and the saver stays. Identify, a camera command,
and the screen off always end it. With `every` set, a random saver steps through the playlist in order.

A dashboard may carry a default: `dashboards.<id>.screensaver: rain` (a Screensaver field in the dashboard form). It
applies to displays showing that dashboard whose own `style` is `off` (the default); a display that sets a style, or a
command, MQTT select or schedule, wins. A display cannot be set to "off" against its dashboard except by such a command.

Other ways to start one (a "command"; the saver then shows after 30 seconds without a problem or a key):

- MQTT: the select **Screensaver** of the display (`off`, the savers above, `random`); the state is the style in force.
  `off` switches it off until the setting is set back by another command.
- A schedule: `set: { screensaver: starfield }` (the Schedules page has a Screensaver field). At the end of the window the
  display goes back to its own setting. The usual rule applies: a boundary acts only if it is later than the last command.
- Preview: on the display's settings page (section Screensaver) the Preview button draws the chosen saver, server
  rendered, at the display's size and in its theme (`POST /api/v1/screensaver/preview` with `style`, `cols`/`rows` or `display`,
  optional `theme`; admin). Nothing is sent to the display.
- MQTT: the binary sensor **Screensaver showing** of the display is on while a saver is on its screen (`screensaver_showing` in
  the display state topic), for automations.
- MQTT: per display the numbers **Screensaver after (minutes)** and **Screensaver resume after (minutes)** and the switch
  **Screensaver blocked by acknowledged problems** override `after`, `resume_after` and `blocked_by: [acked]` now (kept like
  other runtime state; the web form is not changed by them).
- MQTT, more options, registered but **disabled** in Home Assistant until you enable them on the display's device page:
  the select **Screensaver ended by** (`interrupt_on`: `problem, message, key`, any smaller set, or `nothing`), the text
  **Screensaver playlist** (saver names separated by commas, `all` for every saver, empty text = as set; a name this
  server does not have is refused; Home Assistant holds at most 255 characters), the number **Screensaver change every
  (minutes)** (`every`) and the switch **Screensaver heavy ones allowed** (`allow_heavy`). A new playlist counts from the
  next saver that starts or the next change.
- API: `POST /api/v1/displays/{id}/command` with `{"command": "screensaver", "screensaver": "rain"}` (`null` = as set).

A key press ends a saver that was started by a command (web interface, API, MQTT select): the display goes back to its own
setting, as with `null`, and the web interface and MQTT show that. This needs `key` in `interrupt_on` and the saver on the
screen; a key in the 30 quiet seconds before it shows leaves the command in place. A saver from a schedule keeps its
period: a key only hides it, and it returns after 30 quiet seconds. When a command replaced a schedule's saver during its
period, a key also goes back to the display's own setting; the schedule acts again at its next start or end. An `off` command is not changed by a key, and a saver
from the display's or dashboard's setting comes back after its quiet time.

## What ends it, what keeps it away

A saver shows only when **none** of these is true; when one becomes true the next render pass is the dashboard, painted in
full (at most about 100 ms later):

- a page saver whose page is missing or does not fit the display;
- an unacknowledged problem (warn or critical, or a stale or failed source). An acknowledged problem does not count
  (unless `blocked_by` has `acked`); a muted one does (mute is not "all clear"). With `with_problems` only a new or worse one counts;
- a message on the board for this display;
- identify, a camera command, the on-screen keyboard in use, or the screen off;
- any key on a display with the keyboard on: the key ends the saver and is **not** passed on to the dashboard. The quiet
  time then starts again; a saver started by a command does not come back.

If a saver raises an error, the display shows the dashboard and the saver stays off for that session (logged,
`ttywall_screensaver_fallbacks_total`).

## The status line

The time stays on screen (the owner's requirement for displays, docs/architecture.md 17.7): one row shows the clock and
"all clear since HH:MM", or how many problems are open. The time is when the last problem ended (resolved or
acknowledged), not when the screen last became quiet: a key or a message does not move it. After a restart it counts from
when every source has reported again, because what happened while the server was down is not known. While the time is not
known, or is a day or more ago (the line has no date), it says only "all clear". It swaps between the top and the bottom row every 10 minutes and shifts sideways a little, so it
does not burn in. It cannot be turned off.

On a display in graphics mode the page's picture stops while an animation runs, text or pixels, and comes back when it ends.

## Cost

A saver is the busiest thing a display can show: a rain at 5 fps on 240x67 sends a few kB per frame. The frame rate is
capped (1-10, default 5, never above the 10 renders per second of the render loop) and a byte budget per display
(`max_kbytes`, default 32 kB/s) skips frames while the 5-second average is over it. Skipping is always correct: the next
frame is a difference against what the display really has. For a display on a slow or metered link set `fps: 1` and a low
budget, or leave the saver off. Metrics: `ttywall_screensaver_showing`, `_frames_total`, `_bytes_total`, `_fallbacks_total`.

The byte budget is also a hint to the saver (`density`): below the default 32 kB/s `rain`, `starfield`, `flyby`, `fireworks`, `snow`, `boids`, `polylines` (shorter trails) and `ant` (fewer ants) thin
themselves (fewer streams, stars, objects, rockets and sparks, flakes and birds, down to a fifth) instead of only dropping frames. A new budget starts the
saver again with the new density; the preview on the Displays page uses the display's budget too.

## Heavy savers and measured cost

`fire` and `plasma` are marked heavy (in the web interface too), drawn in pixels or not: as text they change a third of the screen or more each frame
and need the most bandwidth and, on the device, the most console redraw work. `random` and the playlist skip them unless
`allow_heavy` is set (Screen > Screensaver, "allow the heavy ones"); naming one as the style always runs it.
Measured with the differ at 240x67, 5 fps, stock linux console (`tests/render/test_savers.py::test_bandwidth_is_pinned`
pins a ceiling per saver, about 30 % over these): clock 0.3 kB/s, maze 0.5, bounce 0.5, pipes 0.7, flyby 2.9, aquarium
3.2, fireworks 3.9, snow 5.8, boids 3.1, ant 0.7, sort 8.4, wireframe 17, rain 22, polylines 24, life 25-33, plasma 31, fire 34, starfield 27 (thinned from 64 kB/s). The default cap of
32 kB/s skips frames above it; `fps: 1` and a low `max_kbytes` suit a slow link.

## Your own saver

A saver can come from outside ttywall, like a source plugin: a `.py` file in a directory of `TTYWALL_PLUGIN_DIRS` (in the
Home Assistant app the plugin directory), or a Python package with an entry point in the group `ttywall.screensavers`.
It is loaded when the server starts. Start from
[`examples/screensaver-template/sparkle.py`](../examples/screensaver-template/sparkle.py):

```python
from ttywall.plugin_api import Canvas, SaverContext, Screensaver


class Dot(Screensaver):
    api = 1             # the screensaver contract it is written for
    name = "dot"        # a-z, 0-9, _ (24 at most); configured and shown as x-dot
    title = "one dot"
    heavy = False       # true: "random" only picks it with allow_heavy
    options_schema = {"type": "object", "properties": {
        "colour": {"type": "string", "title": "Colour", "enum": ["white", "green"], "default": "white"}}}

    def start(self, ctx: SaverContext) -> None:   # ctx: cols, rows, glyphs, ascii, rng, density, options
        self.ctx, self.x = ctx, 0

    def step(self) -> None:                       # one fixed tick: no clock, no I/O
        self.x = (self.x + 1) % self.ctx.cols

    def draw(self, canvas: Canvas) -> None:       # paint the whole state; the canvas starts empty
        colour = 2 if self.ctx.options["colour"] == "green" else 7
        canvas.put(self.x, self.ctx.rows // 2, "*", colour, bold=True)
```

- It works like a built-in one: style, playlist, `random`, dashboards, schedules, the MQTT select, the preview, the byte
  budget. It needs at least 40x8 and is text only.
- It is handed the area, the glyph set of the display's font, a seeded random number generator, the `density` hint and
  its own options. It gets no other settings, no store, secrets, source data, display name or network access.
- Only glyphs of the display's font (others show as `?`) and the 16 console colours reach the screen. Keep red out: red
  means a problem.
- A saver that raises, or takes more than 50 ms a frame (100 ms when `heavy`) three frames in a row or 1 s once, hands
  the display back to its dashboard and stays off for that session, like any saver that fails.
- This is a guard against mistakes, not a sandbox: the code runs in the server with the server's rights, and a call that
  never returns stops the server. Install only what you trust.
- A setting that names a saver this server does not have stays valid; the display then shows its dashboard (the reason
  is "not installed").

### Options

`options_schema` is a flat JSON schema object of at most 16 options, each with a `type` (`string`, `integer`, `number`
or `boolean`) and optionally `title`, `description`, `default`, `enum`, `minimum`, `maximum` and `maxLength` (text is at
most 200 characters). A saver with any other schema is refused and logged. The web interface makes a form from it
(display settings, section Screensaver, "Options of ..."); Preview shows the form's values before they are saved. The
values are kept per display:

```yaml
displays:
  desk-1:
    screensaver:
      style: x-dot
      options:
        x-dot: { colour: green }
```

`ctx.options` holds the defaults and what the display sets. A value that does not fit is refused by the web interface and
the API; one that reaches the server from a YAML file, or was saved before the saver changed, is left out with a warning
in the log. Changing an option starts the saver again. Options are plain settings, readable and exported: never put a
password or token in one.

Check a saver with `scripts/plugin-check --saver dot --file my/dot.py`: it loads, imports only `ttywall.plugin_api` and
harmless standard library modules, draws the same frames from the same seed, uses only the fonts' glyphs, and stays within
the time and byte budgets.

## Limits

A client without the `keys` capability is not asked for every key while a saver shows: that is not planned. Such a client
is one without keyboard support, and updating it gives it both. Not run on real hardware: the load on the device is not
measured (#539).
