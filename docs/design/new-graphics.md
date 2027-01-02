# New graphics pages: design notes

Status: mockups approved 2026-12-22. **Built: Transit** (#742: `render/gfx/transit.py`, with the shared parts in
`render/gfx/pagekit.py`) **and Energy** (#743: `render/gfx/energy.py`, day history in `plugins/_energy_day.py`; without
the optional motion); Satellites, HF propagation and Starlink are not built (#744-#746). Five sources that
had only text widgets get a full-page graphics design (1920x1080), a box version (960x540, a widget on a mixed page)
and one abnormal state each. All data in the pictures is synthetic. The mockup scripts the notes name (`*.py`,
`kit.py`) are not in the repository; the pictures and these notes are the reference.

| Design | Full page | Abnormal state | Box |
|---|---|---|---|
| Satellites | `satellites-page.png` | `satellites-page-nopass.png` (nothing up, next pass in 3 h 28, element sets stale) | `satellites-box.png` |
| Energy | `energy-page.png` | `energy-page-outage.png` (grid outage, battery low) | `energy-box.png` |
| HF propagation | `hfprop-page.png` | `hfprop-page-blackout.png` (R3 radio blackout, G2 storm) | `hfprop-box.png` |
| Transit | `transit-page.png` | `transit-page-disrupted.png` (cancellations, delay, severe alert) | `transit-box.png` |
| Starlink | `starlink-page.png` | `starlink-page-obstructed.png` (searching, obstructed, thermal throttle) | `starlink-box.png`, `starlink-box-obstructed.png` |

## The family

The pages follow the approved weather pages (`docs/design/weather-mockup-pro.png`):

- **Same kit.** `kit.py` draws with the product's `render/gfx/wxcanvas.py` (canvas, palette, bundled DejaVu fonts): 3x
  supersampling, flat fills only, LANCZOS reduction, so the pictures survive RGB565.
- **Same furniture.** Header (title, live dot, source line, clock), one status strip (the page as one mono line, the
  alarm pills at its right end), cards on the dark background, one footer line.
- **Type.** One hero number of 84 px or more per page, secondary values 28-46 px, caps labels 13-17 px. Text under
  about 20 px is for someone standing at the screen.
- **State is colour + shape + word.** OK = green disc with a tick, warning = amber triangle, critical = red octagon with a
  cross, unknown = grey ring with "?", info = cyan disc. Amber and red are used for state only; series colours
  (cyan, teal, yellow) carry identity.
- **Each layout follows its data**: a sky plot, a flow diagram, a matrix, a board, a dome. No shared card grid.

Two things in `kit.py` would become product code when any of this is built:

1. **Status glyphs and badges** (`sev_glyph`, `badge`): small.
2. **World map** (`WorldMap`): equirectangular, land filled, with day, twilight band and night computed from the clock.
   The land fill joins the chunked coastline of the bundled `mapdata/world.bin` into closed outlines (`land_rings`);
   no new data file is needed. Used by Satellites and HF propagation. The base picture is drawn once per size and
   cached; only the night masks change (every 5 minutes is enough: the terminator moves 0.25 degree a minute).

## Satellites

Pictures: `satellites-page.png`, `satellites-page-nopass.png`, `satellites-box.png`; script `satellites.py`. The numbers
come from a small circular-orbit simulator in the script (not SGP4) for a made-up observer at 0 N 0 E, so the sky plot,
the table and the map agree with each other.

**Focal point:** the sky plot with the pass in progress, and above it the hero number (time until the satellite sets, or
until the next one rises).

### What is shown and what feeds it

| Element | Fed by (plugin `satellites`, as published today) |
|---|---|
| Header info "positions every 10 s · element sets 0.6 d old" | poll interval, fact `elements_age_days` |
| Header strip: tracked, above, look angles of what is up, the next pass | facts `tracked`, `above`, `sats[]` (`az`, `el`, `range`), `passes[0]` |
| Alarm pills: "ISS pass now" (info), "Elements 9.4 d old" (warn) | items of kind `pass` (only with `alert_minutes` set) and `elements/stale` |
| "Pass in progress" / "Next pass", satellite name | `passes[]`: the one with `rise <= now < set`, else the first |
| Hero number "7:00 sets in" / "3 h 28 rises in" | `passes[].set` or `.rise` minus now |
| "az 305° el 28° 816 km away" | `sats[]`: `az`, `el`, `range` |
| "rises NW at 05:38, max 31°, sets SE", "lasts 10 min" | `passes[]`: `rise_az`, `rise`, `max_el`, `set_az`, `set` |
| Eye mark + "visible: dark sky, satellite in sunlight" | `passes[].visible` |
| Sky plot: path of the pass (travelled part dim, rest bright, arrow at the set end) | `passes[].arc` (azimuth, elevation points) |
| Sky plot: rise and set times on the rim, tick and "max 60°" at the peak | `passes[]`: `rise`, `set`, `peak`, `max_el` |
| Sky plot: satellites (filled = in sunlight, hollow = in Earth's shadow), names | `sats[]`: `az`, `el`, `above`, `sunlit`, `name` |
| Sky plot: thin arc of other passes in progress, dashed arc of the next pass | `passes[].arc` |
| "2 above the horizon" | fact `above` |
| Pass table: one row per satellite, soonest first: rise, in, peak, path, visible | `passes[]` grouped by `name` |
| Pass table lane: 12 h, one bar per pass, bar height = peak elevation, yellow = visible | `passes[]`: `rise`, `set`, `max_el`, `visible` |
| Stale banner: age, limit, the refresh error | fact `elements_age_days`, option `stale_days`, fact `refresh_error`, item `elements/stale` |
| "~" before times when the elements are stale | derived from the same warn item (a design proposal, not today's behaviour) |
| Map: day, twilight, night, sub-solar point | the server clock only |
| Map: where each satellite is, filled or hollow | `sats[]`: `lat`, `lon`, `sunlit` |
| Map: dashed circle "area that can see it now", "420 km up, 7.7 km/s" | `sats[]`: `alt`, `speed` (the circle's radius follows from the altitude) |
| Map: path of the next orbit and the dotted path behind | **needs new data** |

The observer's position is drawn only when the page asks for it (`show_position`, #775, off by default): it is a
write-only secret in the plugin, and the map card says when it is not shown. The sky
plot is from the observer's point of view by nature, as the text `sky` widget is.

### What moves, and how often

- **The countdown** ticks once a second while a pass is in progress (one tile row, like the clock box), once a minute
  otherwise.
- **Satellite markers** move every poll (10 s): on the sky plot a few pixels during a pass, on the map about 2 px for
  a low orbit. Draw the plot face and the map base once per size and cache them; lay the markers and paths over them.
  Only the tiles under a marker change.
- **Pass arcs and the table** change when a pass starts or ends and at the 15-minute pass refresh.
- **Night shading** every 5 minutes. No decoration moves.

### Text fallback

The existing widgets `satellites.sky` (polar plot in half blocks), `passes` (table) and `tiles` (positions). Text
displays, the mirror and `/view` keep them. The map has no text version; `tiles` carries the same positions as numbers.

### Needs new data

- **Ground track** (the orbit path on the map): a fact per satellite with its sub-satellite points, for example every
  minute from 25 minutes back to one orbit ahead (about 120 points, rounded to 0.1 degree as `lat`/`lon` are). The
  plugin already has the propagator (`plugins/_orbit.py`); computing it for the satellite of the current or next pass
  only keeps it cheap. Without it the map still shows positions, the visibility circle and day/night.
- **Sun at the observer** (a "dark sky from 19:10 to 04:50" band on the pass lane): the plugin computes the Sun's
  altitude for `visible` but does not publish it. Not drawn.
- **Brightness (magnitude)**: not computed by the plugin (it says so). Not drawn.

### Build estimate: **large**

Three pieces: the sky plot with label placement (medium), the pass table with lanes (small), the world map with
terminator and paths (medium; shared with HF propagation). Plus the one-second countdown, which needs the animation
hook the weather page introduced. Without the map (sky plot, hero and table only, which is also the box) it is medium.

### Not satisfied with

- **Label placement on the sky plot** is a simple first-fit search. With many satellites up at once (the `visual` group
  has 100) labels will run out of room; the build needs a rule (label the pass in progress and the highest few only).
- **The "next:" label** in the quiet state sits beside its dashed arc, not on it, and is small (15 px).
- **The pass lane bars are narrow** (a 10-minute pass is 4 px on a 12-hour lane, drawn 7 px wide); they show when and
  how high, not how long.
- **Two satellites close together on the map** (as ISS and METEOR-M2 3 here) get labels on opposite sides, which works
  for two but not for a cluster.
- **Real satellite names** (ISS, NOAA 19 ...) are used because they are public catalogue names; everything else is
  invented.
- The simulator ignores orbital precession and Earth's flattening; fine for a mockup, the product uses SGP4.

## Energy

Sources: `energy`, `enphase`, `fronius`, `shelly_em` (one set of facts). Files: `energy.py` -> `energy-page.png`,
`energy-page-outage.png`, `energy-box.png`. Every number in the pictures is synthetic (a simulated day).

**Focal point:** the power-flow diagram, with the house's consumption as the hero number (124 px).

### What is shown and what feeds it

| Element | Fact / item | Notes |
|---|---|---|
| Solar node: sun icon, number (88 px) | `pv_w` | dimmed under 30 W |
| House node: hero number (124 px) | `load_w` | computed by the plugin when there is no load sensor |
| Grid node: number, word "exporting"/"importing"/"idle" with an arrow | `grid_w` (+ = import) | |
| Grid outage: octagon glyph, "OUTAGE", cause line, red dotted link with a cross, red card edge, header pill | `grid_ok` = 0, item `grid` (severity, detail "outage: grid voltage 0 V") | "since 19:05" is the problem's start time from the state store, not a plugin fact |
| Battery: five-cell level, percentage (80 px), "+1.50 kW charging" | `battery_pct`, `battery_w` (+ = charging) | |
| Battery low / critical: amber or red level, glyph + "LOW" / "CRITICAL" pill, card edge, header pill | item `battery` (warn / crit) | thresholds are the plugin's `battery_low_pct` / `battery_critical_pct` |
| Ribbons between nodes | derived from `pv_w`, `load_w`, `grid_w`, `battery_w` | allocation rule in the scene: solar serves the house first, then the battery, then the grid; battery then grid cover the rest. The footer says so. Width = power, fixed scale (20 px per kW on the page, 14 in the box) |
| Bar and line under the house ("100% solar", "62% solar 38% battery") | same derivation | |
| Today: "Solar produced" bar split into used-or-stored / exported | `pv_today_kwh`, `export_today_kwh` | exported part is hatched and outlined, not only another colour |
| Today: "House consumed" bar split into own power / imported | `load_today_kwh`, `import_today_kwh` | both bars share one kWh scale |
| Self-sufficiency, self-consumption (72 px) | `self_sufficiency_pct`, `self_consumption_pct` | a block is left out when its fact is missing (enphase and shelly_em publish fewer day counters) |
| Day curve: solar area, house line, grid bars (up = import, down = export), battery line (up = charging) | **needs new data**, see below | |
| Dashed "yesterday" solar curve | **needs new data**, see below | shows what to expect for the rest of the day without a forecast |
| Readouts right of the curve: current values, "peak 5.8 @13:00" | current facts; the peaks come from the day series | |
| Outage band on the curve | start time of the `grid` problem | |
| Header strip (mono line), "source solar1 · fronius · 6 s ago" | the facts above, source freshness | the fronius fact `mode` could be appended here; not drawn |

Direction never rests on colour: a ribbon is cut by V-shaped gaps into arrow segments and ends in a point; a link that
carries nothing is a dotted line; a dead grid is a red dotted line with a cross, the octagon glyph and the word OUTAGE.

Not drawn because nothing publishes it: sunrise and sunset, forecast, per-phase values, tariffs and cost, battery
capacity or time to full or empty, inverter temperature.

### What moves, and how often

- Numbers and ribbon widths change with the poll (10 s default). A change redraws the flow card only; the Today card
  changes when a kWh figure moves in its first decimal; the curve gains one column every 5 minutes.
- Optional motion: the V gaps step along the ribbons (`ribbon(..., phase=)` is already a parameter), 4 phases at 1-2
  fps. Only the ribbon area changes (about 500 x 300 px, flat colours), so the tile differ sends a few small tiles.
  With `motion: off`, or the pump at its floor, the still frame is complete: the gaps and the pointed ends already give
  the direction.
- Nothing else animates. Idle links stay dotted and still.

### Text fallback

The existing `energy.flow` (flow diagram from 40x8, arrows or ASCII), `energy.today` (bars) and `energy.power`
(sparklines) widgets, unchanged: text displays, the mirror and `/view` keep them. The page's text version is those
three boxes.

### Needs new data

1. **Day series** (the bottom card). Today the facts carry `<key>_spark` only: 120 points x 30 s = the last hour from
   the direct sources (`_energy_direct.SeriesKeeper`, memory only), or up to 240 points of whatever the Home Assistant
   source keeps for `energy`. Wanted: 5-minute means of pv, load, grid and battery since local midnight (288 points
   each) plus yesterday's, kept in the runtime state so a restart does not empty the curve. Place: `SeriesKeeper` in
   `_energy_direct.py` and the same bucket keeper in `energy.py`. Until then the card can only show the last hour (a
   strip like the weather page's history) and no "yesterday" ghost.
2. **Day peaks** ("peak 5.8 @13:00"): fall out of item 1, no separate fact.
3. Optional, not drawn: `battery_pct` history for a state-of-charge line. Would be one more key in the same keeper.

### Build estimate: **medium**

The drawing is a port of `energy.py` onto `wxcanvas` (ribbon geometry, four nodes, two bar rows, one chart) and one
scene plus one pixel box; the day-series keeper with runtime-state persistence and the optional motion hook are the
parts that need care. No client change.

### Not satisfied with

- Where three ribbons leave the trunk and bend, the V gaps on the inner side of the bend look slightly skewed. A larger
  corner radius needs more vertical room than the card has.
- A thin ribbon (under about 0.7 kW at 20 px per kW) shows its gaps only as small notches; its direction then rests
  mostly on the pointed end. A minimum display width, or chevrons that stick out of thin ribbons, would fix it.
- The fixed px-per-kW scale must come from an option (`max_kw` or the plant's peak): a 10 kW plant at 20 px per kW gives
  a 200 px trunk, too wide for the card.
- The bottom corners of the flow card are empty by design of the cross layout; in the outage picture, with one thin
  ribbon, the card looks sparse.
- The day curve is empty to the right of "now" until evening; the yesterday ghost fills it only for solar.
- The two pages are two different synthetic days (the outage day peaks lower), so their numbers do not continue each
  other.
- The box version has no abnormal render (it uses the same code path: red or amber card edge, OUTAGE block, LOW pill).

## HF propagation

Source `hfprop` (HAMQSL solar feed). Script `hfprop.py` -> `hfprop-page.png`, `hfprop-page-blackout.png`, `hfprop-box.png`.

**Focal point:** the band conditions matrix (top left, about half the page). Words are 46 px bold, band names 42 px bold,
and the K, X-ray and SFI numbers 80-112 px.

### What is shown and what feeds it

| Element | Fed by | Notes |
|---|---|---|
| Header strip (mono one-liner) | facts `sfi ssn a k xray solarwind bz geomag noise` | same content as the text widget `solar` |
| Header "updated ..." and box note | fact `updated` | the feed's own text |
| Alarm badges in the strip | severity of items `solar/k`, `solar/xray` | only when `warn_kp`/`crit_kp`/`warn_xray`/`crit_xray` are set; otherwise "no alarms" |
| Band matrix, 4 rows x Day/Night | facts `band_<group>_<day\|night>` (0/1/2), or the `band/<name>` items' labels `day`/`night` | word + fixed colour (green/yellow/red, not the alarm amber/red) + 1/2/3 filled bars. No column is highlighted: the plugin has no location, so "day or night here" is unknown; the card says so |
| MHz line under each band name | static, from the band name | not from the feed; drop it if the feed ever names other groups |
| K index card: number, word, 0-9 scale with G1-G5, "night K" | facts `k`, `k_night`; item `solar/k` severity for the edge, glyph and number colour | scale colours are fixed. The amber tick on the scale is the option `warn_kp` |
| X-ray card: class, R level and word, flux, log scale with R1-R5 at M1/M5/X1/X10/X20 | facts `xray`, `xray_flux`; item `solar/xray` severity | R level is derived from `xray_flux` (pure arithmetic). A-class is clamped into the first segment |
| Solar flux card: SFI big, track 60-300, SSN, A | facts `sfi`, `ssn`, `a` | no judgement colours on SFI |
| Solar wind and Bz card | facts `solarwind`, `bz` | Bz bar is centred on zero with south at the left. The words ("fast stream" from 600 km/s, "south: couples in") are derived |
| Field, noise, MUF card | facts `geomag`, `noise`, `muf`, `fof2`, `protons`, `electrons` | a missing fact shows "not reported", never zero |
| VHF phenomena rows | items of kind `vhf` (labels `name`, `location`, `state`) | anything other than "Band Closed" is highlighted (filled cyan mark + bold); a closed row has a hollow ring |
| Grey-line map: day, twilight band, night, sub-solar point | the server clock only (`kit.sun_point`, `kit.WorldMap`) | labelled "computed from the clock, no station position" |
| Blackout badge at the sub-solar point | item `solar/xray` severity + derived R level | shown only when the X-ray item is warn/crit |
| Footer credit "HAMQSL.com (N0NBH)" | static | required credit, as in the text widgets |

### What moves, and how often

Nothing animates. The feed is polled hourly, so every card is static between polls. The grey line shifts 0.25 degree of
longitude a minute, about 0.65 px on this map: redraw the map card every 5 minutes (about 3 px). Only the terminator
edge tiles change, so the cost is a few kB per redraw. Draw the land/coast base once per size and cache it; only the
night masks are recomputed.

### Text fallback

The existing `hfprop.bands` (table Band / Day / Night with coloured words) and `hfprop.solar` (K meter row, SFI, SSN, A,
X-ray, wind, Bz, MUF) widgets, plus `problems`. No text version of the map is needed (it carries no feed data). The VHF
rows exist only as items today; a small `vhf` text table would complete the fallback (small).

### Needs new data

- **Spots** (PSKReporter, RBN, WSPR, DX cluster): not published, so not drawn. Would need a new receive-only source and
  a callsign/locator as write-only secrets.
- **Station marker, and "it is day/night here"** to highlight the applicable matrix column: needs a location or locator
  secret (as `satellites`/`weather` have). With it, the sun altitude at the station picks the column and the map gets a
  marker. Not drawn.
- **History of K, SFI and X-ray** (a 3-day K bar strip is the classic companion): not published. Either the plugin keeps
  a ring of its own hourly polls in the runtime state (K changes every 3 h, so 24 values cover 3 days), or it reads the
  SWPC planetary-K and GOES X-ray JSON as a second read-only GET. Not drawn.
- **Nearest-ionosonde MUF / MUF map** (KC2G): not built; MUF and foF2 show only when HAMQSL reports them.
- **D-layer absorption footprint** (SWPC D-RAP) for the blackout state: the mockup only labels the sunlit side from the
  clock and the X-ray class; a real footprint needs the SWPC product.

### Build estimate: **medium**

All data is already there and static; the work is one scene with seven cards and the world map. The map with land fill
and terminator is the only new drawing piece; it is shared with the satellites page, and without the map this design
would be small.

### Not satisfied with

- The day / twilight / night steps on the map are subtle (flat fills close in value), and the legend swatches are hard
  to tell apart; the twilight band may need more contrast on a real panel.
- The matrix cannot say which column applies now; until a location exists both columns have equal weight, which
  weakens the focal point.
- The SFI number (108 px) competes a little with the matrix; it could drop to about 90 px.
- The R4/R5 marks sit close together at the right end of the X-ray scale (readable, but tight).
- The map card only gets a state badge in the blackout case; the K storm has no map expression (an auroral oval would
  need data).
- The MHz line under the band names is static knowledge, not feed data.
- The header clock is local (14:27) and the map says 13:27 UTC, with a made-up one-hour offset; the product should take
  the display's timezone.

## Transit

Pictures: `transit-page.png`, `transit-page-disrupted.png`, `transit-box.png`; script `transit.py`.

**Focal point:** the first row of each stop: the minutes until the next departure (132 px; 80 px on the other rows).

### What is shown and what feeds it

| Element | Source (plugin `transit`, as published today) |
|---|---|
| Header info "2 stops · 10 departures · feed 14 s old · names from the static GTFS" | number of configured stops, facts `departures`, `feed_age`, `static_names` (false reads "ids only (no static GTFS)") |
| Header strip: next running departure per stop | first non-cancelled departure item of each stop (labels `stop_name`, `route`, `dest`, `time`) |
| Header alarm pills | the source's warn/crit/info items (alert, cancelled next departure, delayed next departure) |
| Stop card title and id | labels `stop_name`, `stop`; card order from label `order` |
| Row: route badge (neutral) | label `route` |
| Row: destination | label `dest` (shrinks to 82 % first, then an ellipsis by measured width) |
| Row: minutes (hero), "now" at 0 | label `time` (predicted, epoch) minus now, the text widget's rule |
| Row: clock time | label `time` |
| Row: struck scheduled time, "+4 min" | `time` minus `delay`, and label `delay` (seconds) |
| Row: "on time" with a tick | `delay` = 0 |
| Row: "no delay information" | `delay` empty (the feed gave a time but no delay) |
| LATE pill (clock shape + amber + word), amber minutes | `delay` of 5 min or more, the same limit the text widget uses |
| CANCELLED tag, dimmed row, struck destination and time, "does not run" | label `cancelled` |
| Stop header pill "next running departure in 9 min" (only when the first row is cancelled) | fact `stop/<stop_id>/next_minutes` |
| Stop header pill "next departure 12 min late" | first row's `delay` at or over `delay_warn_minutes` (the item's info severity) |
| Card edge amber | the stop's first departure is cancelled (item severity warn) |
| Alert row: glyph by level | item severity (crit for SEVERE, warn, info) |
| Alert row: effect word, route chips | labels `effect`, `routes` |
| Alert row: headline, description | item title, item detail (up to 140 characters, clipped to the room left) |
| "No service alerts on your stops and routes" | fact `alerts` = 0 |
| Footer: cancelled and alert counts | facts `cancelled`, `alerts` |

Items of kind `cancellation` (a cancelled trip of a configured route with no stop times) are not drawn in the mockup.
In the build they would be one extra line in the alert band ("route 4: trip cancelled"), because they belong to no stop.

Colour use: white is normal, amber means late, red means cancelled or a severe alert, and cyan means info. Each one
also has a shape and a word (clock pill "LATE", octagon-cross "CANCELLED", strike-through, the kit's state glyphs), so
the board reads in greyscale. Route badges are neutral on purpose: the design imitates no agency's signage, and the
plugin does not publish route colours.

### What moves, and how often

- The minutes count down once a minute. Only the number cell of each row changes, a few tiles per row.
- Rows shift up when a departure leaves, about once every few minutes. That repaints one stop card.
- Delay marks and alerts change only when the feed changes (poll every 30 s, most polls change nothing).
- No animation: no blinking "now", no scrolling alert text. Long alert text is clipped; the full text stays in the text
  `alerts` widget.
- The alert band keeps its height when empty, so the cards never reflow.

### Text fallback

The existing `transit.board` and `transit.alerts` text widgets, unchanged (stop, route, destination, minutes / `now` /
`CANC`, delay). Text displays, the mirror and `/view` keep them.

### As built (#742)

Differences from the mockup and the table above, decided in the issue or needed by the data:

- **One limit for late.** The LATE mark, the amber minutes and the "next departure N min late" pill all follow
  `delay_warn_minutes` (the plugin labels the departure `late`). The text `board` widget still colours from 5 minutes.
- **CANCELLED follows the item's severity** (colour and mark): by default amber for a stop's next departure and cyan for
  a later one; red with `severity.cancelled: crit`. So the card edge, the pills and the problem list agree.
- **Any number of stops:** 1 to 3 cards side by side, 4 in two rows of two, 5 and 6 in two rows of three; more are
  counted in the footer. A stop without departures keeps its card (fact `stops`).
- **Cancelled trips without a stop** are rows of the alert band.
- **A feed that is not current** shows no departures: grey cards with the reason.
- The footer names no host.

### Needs new data (none of it is drawn)

- **Route colour and text colour**: static GTFS `routes.txt` `route_color` / `route_text_color`. The plugin already
  reads the zip and would add them as labels. Agency colours would need a contrast check on the dark card.
- **Vehicle kind (bus / tram / rail icon)**: `routes.txt` `route_type`.
- **Platform or track**: `stops.txt` `platform_code` (static), or the realtime `StopTimeUpdate` assigned stop.
- **Scheduled departures the feed does not mention, and delay-only updates**: static `stop_times.txt` plus the calendar
  files. The plugin deliberately lists predictions only; the mockup says so in the footer.
- **Crowding and vehicle position**: the GTFS-realtime VehiclePositions feed (`occupancy_status`, `position`), a third
  feed URL.
- **Alert end time ("until 14:00")**: the alert's `active_period` end. The plugin parses it for filtering but does not
  publish it; one more label.

### Build estimate: **small to medium**

One new pixel scene or box reading labels that already exist: a table with a fixed row geometry, measured-width clipping
and no animation. The work is the layout rules, not the drawing: how many stops and rows fit at each size, one stop
versus two or three, and the box sizes.

### Not satisfied with

- **More than two stops**: the page shows two side by side. Three would need narrower cards with shorter destinations,
  or paging; not designed.
- **Empty alert band**: on a normal day it spends 152 px on one line. It is kept for a stable layout; the alternative is
  to let the cards grow to a sixth row when there are no alerts.
- **Cancelled destination contrast**: grey on dark with a strike-through is deliberately weak, and the red tag carries
  the row. From 4 m the struck name is at the limit of legibility.
- **Two different limits for "late"**: the LATE pill appears from 5 min (the text widget's rule), while the stop-header
  pill follows `delay_warn_minutes` (10). That mirrors today's plugin, but the owner may want one limit.
- **Cancelled colour versus severity**: the tag is red (as the text widget's `CANC`), while the item's default severity
  is warn (amber card edge). This matches the plugin today but is a mixed signal the owner could settle.
- **Box title row**: the "NEXT IN 9 MIN" pill and the feed-age note share the row and get tight if the stop name is long.

## Starlink

Built as `graphics: {scene: starlink}` (#746) with one change to the design below (owner decision): there is **no
directional obstruction map** and no second request to the dish. The full page uses the dome of the box mockup (gauge
arc, dish symbol) and has no clear/blocked legend. Pictures of the built page: `docs/plugins/starlink.md`.

Files: `starlink.py` -> `starlink-page.png`, `starlink-page-obstructed.png`, `starlink-box.png`,
`starlink-box-obstructed.png`.

**Focal point:** the "Link and sky" card: the sky dome with the gauge arc for the blocked share, the state as glyph +
word + colour, and the blocked share as a 96 px number. Download (136 px) is the second anchor.

### What is shown and what feeds it

| Element | Fact / item (plugin `starlink`) | Today? |
|---|---|---|
| State glyph + word (CONNECTED / SEARCHING / BOOTING), card edge colour | `state`, severity of item `link` | yes |
| "cause: obstructed", "for 8 min" | detail of item `link`; `dur` of the newest entry in `outages` | yes |
| "up 12 d 4 h" | `uptime` | yes |
| Gauge arc around the dome, "Sky blocked 0.4 %", "limit 5 %" | `obstruction_pct`, option `obstruction_warn`, severity of item `obstruction` | yes |
| "CLEAR NOW" / "BLOCKED NOW" badge | `obstructed_now` | yes |
| Sky dome cells (clear / blocked by direction), full page only | the dish's obstruction map | **needs new data** |
| Download / upload hero numbers and fixed-scale bars (0-300, 0-40 Mbit/s) | `down_mbps`, `up_mbps` | yes |
| "peak 1 h", "avg", peak tick on the bars | max / mean of `history_down`, `history_up` | yes |
| Latency number, 0-200 ms scale, limit tick, OK / HIGH / NO PING badge | `latency_ms` (absent = "–"), option `latency_warn`, item `latency` | yes |
| Packet loss number, 0-20 % scale, limit tick, OK / LOSSY badge | `loss_pct`, option `loss_warn`, item `loss` | yes |
| Last hour: down area (up from the axis), up area (mirrored below) | `history_down`, `history_up` (120 polls, memory only) | yes |
| Last hour: latency line with dashed limit | `history_latency` | yes, see alignment note |
| Last hour: loss ticks | a loss ring | **needs new data** |
| Last hour: red "LINK DOWN" bands | on the mockup taken from loss = 100 %; in the product from `outages` (`at`, `dur`) | yes |
| Outages 24 h: count, total time, bar with red blocks and notches, latest three rows (age, duration, cause) | `outages` (`at`, `dur`, `cause`), `outages_24h`, `outage_seconds_24h` | yes |
| Dish alerts rows (glyph + text; update/roaming as info) | `alerts`, items `alert/<name>` | yes |
| Quiet device line | `uptime`, `hardware`, `software` | yes |
| Header strip and alarm pills | `strip`, the warn/crit items | yes |

The box (960x540) uses only today's facts: an empty dome with a generic dish icon and the gauge arc, the state,
down/up, latency, loss, the outage count and the 24 h bar, plus the first alert or "no dish alerts". The full page shows
the dome with the directional map; without that data the page draws the same empty dome as the box.

### What moves, and how often

- Nothing animates. Everything changes at most once per poll (30 s).
- A normal poll changes the number tiles, the two bar fills and the history plot, which shifts by one sample (about
  1000x320 px of flat colour, cheap after zlib). The dome, gauge, outage bar and alerts change only when their facts do.
- The obstruction map changes slowly (minutes to hours); redraw it only when its token changes.
- No pulsing on "searching": the crit state is carried by the red card edge, glyph and header pill. The runtime's
  existing problem flash could be applied to the card edge at 1 Hz in two phases if the owner wants it.

### Text fallback

The existing `status` widget (KPI tiles and sparklines), `outages` (24 h bar and list) and `problems`. Nothing new is
needed; the sky map has no text version beyond "obstructed 0.4 %".

### Needs new data

1. **Directional obstruction map** (dome cells). Source: the dish's `dish_get_obstruction_map` gRPC request, a second
   read-only request, polled rarely (for example every 15 min). The plugin sends only `get_status` today and its tests
   assert the exact request bytes, so this is a deliberate change to the read allow-list, and the field layout is
   unverified against a real dish. Publish it reduced, for example 36 x 7 cells of clear / blocked / no data. The mockup
   assumes the dish sees from 20 degrees elevation up; the real field of view and the map's orientation (north
   reference) must be checked on hardware.
2. **Loss history**: one more ring `history_loss` beside the three existing ones in `plugins/starlink.py` (trivial).
3. **Time-aligned history**: the rings carry no timestamps, and a poll without a latency value appends nothing, so the
   latency series drifts against down/up after an outage. For the shared axis with gaps, append `None` for a missing
   sample (or keep one ring of timestamps). Small plugin change.
4. Not drawn because not published: dish azimuth/tilt, SNR, outages older than 24 h or from before ttywall started.

### Build estimate: **medium** (with the obstruction map: medium to large)

With today's data plus the loss ring and aligned history: one scene, fixed scales, a plot and a bar, all with existing
canvas helpers. The obstruction map adds a new request, a protobuf layout to verify on a real dish, and the reduction
to cells.

### Not satisfied with

- The healthy outages card is half empty when there is one outage (it fills in the abnormal state).
- The dome's elevation labels (30°, 60°) are small and sit on cell edges; they are for someone standing at the screen.
- The map's cell size, field of view and orientation are guesses until item 1 is verified on hardware.
- Scale maxima (300 / 40 Mbit/s, 200 ms, 20 % loss, 20 % sky) are fixed in the mockup; they probably need to be options.
- On the abnormal page the peak tick on the grey throughput bars has no label next to it (the "peak 1 h" number is at
  the right).
- The synthetic outage list is not fully consistent with the hour plot (durations in the list versus band widths).
- Download (136 px) and the state card compete a little for the eye on the healthy page.

## Tide and surf (#786)

Built to its own approved mockup (the tide as a seascape, four cards, a week strip), with larger type and fewer numbers
than the other pages because it is read from across a shop. As described in `docs/INTERFACES.md` section 30 and
`docs/plugins/tides.md`. Differences from the mockup: the moon's figures come from `core/astro.py`; the air temperature
is a small line in the water card when a weather source is named; without a marine source the week shows each day's
highest water instead of swell. Not run on real hardware.

## Rooms (#811)

Built to the approved board mockup of #804 (idea 2), as described in `docs/INTERFACES.md` section 30 and
`docs/plugins/rooms.md`. Differences from the mockup: no "no alarms" word in the strip (a public page); today's all-day
notices stand at the right of the strip; rooms with old data have a grey edge, their age and a greyed free word; seven
and eight rooms get lower rows and more rooms turn in pages. The resource rows (`render/gfx/resourcerows.py`) are meant
for #794, #822 and #823. Not run on real hardware.

## Word wall (#828)

Built to the approved mockup of #804 (idea 20), as described in `docs/plugins/wordwall.md`. Differences from the
mockup: no "no alarms" word in the strip; the footer does not name Tatoeba (a credit is the source's own `credit`
text); the sentence card gives its place to the other cards when a card has no sentence the font can show; a long
meaning or sentence goes on two lines. No user font file yet, so CJK, Arabic and Indic words show in their reading.
Not run on real hardware.

## School day (#822)

Built to the approved mockup of #804 (idea 14), as described in `docs/plugins/schoolday.md`. Differences from the
mockup: no "no alarms" word in the strip; the footer names the ways a day is changed; times have a leading zero as in
the other pages' clocks; in the last five minutes the number shows minutes and seconds (the mockup's notes). The list
is its own drawing (a column, not time bars); now and next come from the resource rows' model. Not run on real
hardware.

## Grid now (#809, scene `gridmix`)

Mockup approved with the curve ideas of #804. Built as drawn: `docs/plugins/gridmix.md`. Differences from the mockup:
the footer starts with the source's credit line; the day card is the kit's curve card (axis words 20 units); a zone
with more than six sources sums the smallest in "All others"; what a provider does not forecast is left out and said
so.

## Household board (#825)

Built to the approved mockup of #804 (idea 17), as described in `docs/plugins/household.md`. Differences from the
mockup: the card "Holiday" is "Marked date" (any typed date); "Tomorrow morning" is "Next bus" with "Leave by" for the
first departure that can still be walked to, because a departure feed does not reach the next morning reliably; coming
up shows a person only for an event marked as theirs ("Swimming (Nora)"); names are initials by default.

## News (#903, scene `news`)

Built as the approved "front page" design (a lead story with its summary and a bar, seven more headlines, a lane per
feed for the last 12 hours) with the opened story and its QR code; `docs/plugins/rss.md`. Differences from the mockup:
the QR code has the full quiet zone of four modules; up to eight feeds get lower lanes. The second layout of the design
(a wire list) and pictures from feeds are not built.
