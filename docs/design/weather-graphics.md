# Weather graphics for ttywall (Tempest page and beyond)

Status: research and proposal, nothing built. Scope: the `weatherflow` source (widgets `now`, `wind`, `history`,
`station` in `src/ttywall/plugins/weatherflow.py`), and any later weather source (Home Assistant `weather.*`,
`mqtt_topic`) that publishes the same fact names (the contract: docs/weather-contract.md, issue #587). The owner finds the current page "very blocky" and asked for
professional weather graphics: a windsock showing wind speed, a spinning anemometer or fan, wind direction, rainfall,
wind speed and so on.

All examples use a made-up station, "Harrowmere Ridge".

## 0. Summary

- Build a shared drawing module, `render/gfx/wx/`, and a set of **pixel boxes** (`PixelBox`, plugin API 1.4) on the
  `weatherflow` source. Each one has a **text fallback** that is better than today's text, because text displays,
  the web mirror and `/view` will keep using it.
- First set, picked for a wall seen from across a room: **(1) wind compass** (16-point rose, arrow at the
  direction the wind comes from, speed in the middle, a gust/lull speed ring, a 10-minute variability arc),
  **(2) windsock** (ICAO/FAA look: 5 stripes, fully out at 15 kt, droop and gentle sway), **(3) thermometer and big
  temperature** (fixed temperature colour scale, feels-like and today's high/low marks), **(4) barometer dial**
  (aneroid face, a ghost "set hand" at the value of 3 h ago, trend words), **(5) rain gauge** (tube filling with
  today's rain, rain-rate bar with the AMS bands, falling drops while it rains), **(6) UV meter** (WHO colours) and
  **(7) anemometer** (three cups, spin rate follows the wind; cheap, and the owner asked for it).
- Next: lightning distance rings, wind rose and direction trace, sun arc, forecast strip. The last two need data
  the plugin does not have yet (latitude/longitude, a forecast).
- Two pieces of framework are needed: an **animation hook** for pixel boxes (today a box only redraws when its
  token changes in a render pass) and **weather pixel roles** in the themes. The plugin also needs about eight more
  facts (section 6).
- Readability from 3-4 m needs headline numbers of **about 80 px or more** on a 1080p 24" screen. A text cell
  (20 px at 192x54) can be read from about 1 m. That size gap is the main reason the text page looks blocky and
  reads poorly from far away; see section 1.1.

## 1. What good weather displays do (research)

### 1.1 Reading from across a room

- Legibility is set by the visual angle of the character height. Ergonomic guidance mostly falls between
  **16 and 22 arcminutes** ([CDC/NIOSH study citing ISO 9241](https://stacks.cdc.gov/view/cdc/202727/cdc_202727_DS1.pdf)).
  Cartographers' "rule of 32": 1 inch of type per 32 ft of distance ([Esri](https://esri.com/arcgis-blog/?p=120831)).
  A vendor guide for 55" factory TV dashboards suggests at least 24 px for text and 36-48 px for key numbers
  ([iFactory](https://ifactoryapp.com/analytics-reporting/manufacturing-dashboards-55-inch-tv-design-rules), unsourced).
- Worked out for ttywall: at 4 m and 20 arcmin, characters need to be about 23 mm high. On a 24" 1080p panel
  (0.277 mm pixel pitch) that is about **84 px**. At 192x54 a text cell is 20 px high (5.5 mm), readable at about 1 m.
  So:
  - Each widget gets **one hero number** at 80 px or more: wind speed, temperature, rain today.
  - Labels and secondary values go at 28-40 px (readable at 1.5-2 m).
  - Anything smaller is for someone standing at the screen.
  - From a distance, shape and colour carry the meaning: needle angle, sock extension, fill level, the colour band.
- Good dashboards: few elements, large numbers, colour for state only, and no decoration that changes between
  frames for no reason (Davis's console centres one large wind rose with 4 tiles around it,
  [Davis templates](https://www.manula.com/manuals/pws/davis-kb/1/en/topic/weatherlink-console-display-templates)).

### 1.2 Per quantity

| Quantity | What the good ones draw | Standard conventions |
|---|---|---|
| Wind direction | Compass rose with N/E/S/W large and 16 points (N, NNE, NE, ...). The arrow or wedge sits on the rim at the bearing the wind blows **from**. Vaisala's ATC wind display puts the instant wind in the centre, an instant-direction arrow on the perimeter, the 2-min average, and a **10-min variation arc** in a second colour ([Vaisala WID511 ATC layout](https://docs.vaisala.com/r/M211109EN-L/en-US/GUID-1E284424-28CE-4698-8777-0038B726583E/GUID-F2804EFD-EDD6-4F8A-B58A-51D4A571171A/GUID-43BF1FEF-2DD0-4416-8F55-F462E5381B08)). HA cards: [compass-card](https://www.github.com/tomvanswam/compass-card), [HA-Weatherstation-Card](https://github.com/GB-1972/HA-Weatherstation-Card) (16-point rose plus value chips). | Meteorological direction = from. Aviation averages direction over 2 min. Direction is "variable" at 6 kt or less, or when it swings 60° or more; METAR writes the range as `180V240` ([SKYbrary](https://skybrary.aero/articles/wind-velocity-reporting)). |
| Speed / gust / lull | Large number, units small. The gust shown as a second marker or needle on the same scale (SteelSeries gauges in [Cumulus](https://www.cumuluswiki.org/a/SteelSeries_FAQ)). Tempest's app colours its rapid-wind bar by speed ([Tempest forum](https://community.tempest.earth/t/january-2021-tempest-app-updates/11696?page=2)). Davis added 2-min and 10-min average and high tiles ([Davis](https://www.davisinstruments.com/blogs/newsletter/weatherlink-console-update-increases-dashboard-customization-at-a-glance-data-insights)). | **Beaufort scale** in knots: 0 <1, 1 1-3, 2 4-6, 3 7-10, 4 11-16, 5 17-21, 6 22-27, 7 28-33, 8 34-40, 9 41-47, 10 48-55, 11 56-63, 12 64+ ([HKO](https://www.hko.gov.hk/en/education/weather/meteorology-basics/00112-beaufort-wind-scale.html), [Met Office](https://metoffice.gov.uk/guide/weather/marine/beaufort-scale)). ICAO reports a gust when the 10-min peak is 10 kt or more above the mean ([SKYbrary](https://skybrary.aero/articles/wind-velocity-reporting)). |
| Windsock | Airport sock: orange (or orange and white) stripes, **fully extended at 15 kt**; with 5 stripes, each stripe that stands out adds about 3 kt ([SKYbrary windsock](https://skybrary.aero/articles/windsock), [FAA AC 150/5345-27D](https://www.faa.gov/documentLibrary/media/advisory_circular/150-5345-27D/150_5345_27d.doc), [Pilot Institute](https://pilotinstitute.com/reading-windsocks/)). | The 15 kt full extension is ICAO Annex 14 / FAA. The 3 kt per stripe reading is FAA/Transport Canada practice, not a confirmed ICAO rule. The sock points **downwind**. |
| Wind history | **Wind rose**: 16 petals, stacked by speed band (Belchertown/Highcharts, [weewx-belchertown](https://github.com/poblabs/weewx-belchertown); [lovelace-windrose-card](https://www.github.com/aukedejong/lovelace-windrose-card); Cumulus rose built on RGraph). Direction-over-time scatter (weewx Seasons). Speed line with gust band. | 16 sectors of 22.5°, petal length = share of time, colour = speed band (Beaufort colours). |
| Temperature | Large number. Thermometer or arc gauge coloured on a **fixed** scale. Today's high/low. Feels-like next to it. Dew point as a comfort cue. | No world standard, but blue (cold) to red (hot) is near-universal ([Springer 2026](https://link.springer.com/article/10.1007/s42489-026-00214-7), [Xweather](https://xweather.com/docs/mapsgl/reference/color-scales)). The Met Office uses one **static scale all year** so a colour always means the same temperature, and revised it for colour-blind readers ([Met Office](https://weather.metoffice.gov.uk/learn-about/how-forecasts-are-made/forecast-colour-scales), [2026 blog](https://www.metoffice.gov.uk/blog/2026/evolution-for-met-office-colour-scales)). |
| Humidity | Arc gauge 0-100 %, comfort band. The dew point is the better comfort measure. | Common comfort bands: under 30 % dry, 30-60 % comfortable, over 60 % humid. |
| Pressure | Aneroid barometer dial (950-1050 hPa) with the words Stormy / Rain / Change / Fair / Very dry. A **set hand** shows the earlier reading. A trend arrow. | 3-hour tendency, in the shipping forecast's words: steady under 0.1 hPa, slowly 0.1-1.5, (plain) rising/falling 1.6-3.5, quickly 3.6-6, very rapidly over 6 ([table via weatherandclimate.com](https://weatherandclimate.com/barometric-pressure-forecast); the [Met Office](https://weather.metoffice.gov.uk/guides/observations/how-we-measure-atmospheric-pressure) confirms the 3-h tendency categories). |
| Rain | Rain gauge (tube) for today's total. Rate as a bar or number. Hourly bars for 24 h. "Raining now" state. | Rate per AMS: light up to 2.5 mm/h, moderate 2.6-7.6, heavy over 7.6. "Violent" over 50 mm/h (Met Office/WMO usage) ([AMS glossary](https://glossary.ametsoc.org/w/index.php?curid=4721), [Barani summary](https://barani.squarespace.com/faq-articles/2020/1/19/rain-rate-intensity-classification)). Radar-style colours: light blue, blue, yellow, red, magenta. |
| UV | Segmented gauge or a large number in a coloured chip. | **WHO/WMO**: 0-2 green, 3-5 yellow, 6-7 orange, 8-10 red, 11+ violet ([WHO guide](https://www.who.int/publications/i/item/9241590076), [ICNIRP](https://www.icnirp.org/en/applications/uv-index/index.html)). Report whole numbers. |
| Solar radiation | W/m² number plus a small history line. Sometimes a "sun intensity" glow. | Clear-sky noon tops out around 1000 W/m². |
| Lightning | Strike count (1 h / 3 h), last distance and its age. Detector software draws **range rings** and plots strikes by age ([Boltek NexStorm](https://www.manualsdir.com/manuals/361582/boltek-nexstorm-lite.html?page=9), [Sferic range rings](https://earthnetworks.com/blog/sferic-maps-update-lightning-range-rings)). | Tempest gives **distance only, no bearing**. So rings are honest only as distance bands; dots at made-up angles would mislead. |
| Forecast | Strip of 5-7 days or 12-24 hours: icon, high/low, precipitation probability ([Tempest Better Forecast](https://weatherflow.github.io/Tempest/releases/ios.html)). | Icon families: clear, partly cloudy, cloudy, rain, showers, thunder, snow, fog, wind. |
| Sun | Arc from sunrise to sunset with the sun's current position, day length and change from yesterday. | Computed locally from latitude/longitude (NOAA solar equations). |
| Station health | Battery voltage, signal (RSSI bars), last packet age, sensor faults. Small and only loud when bad. | Status colours only: ok / warn / crit. |

### 1.3 Lessons

1. **Instrument metaphors work when they also carry the number.** A dial alone is slow to read; a dial with a large
   number in it is readable from 4 m (number) and from 8 m (needle angle). Every widget below keeps its number.
2. **Fixed scales.** Colour bands for temperature, UV, Beaufort and rain rate are fixed, not stretched to the
   day's range (the Cumulus FAQ notes how auto-ranged gauges confuse users).
3. **Two time constants.** Show instant (3-second rapid wind) next to averaged values (2 or 10 min). Aviation shows
   both, and so does Tempest (rapid wind plus averages).
4. **Motion only where it means something.** Animation is for wind (sock, cups) and active rain, never for decoration.
   A wall that moves everywhere reads as noise.

## 2. The two drawing targets

- **Text** (`render(view, canvas, caps)`): always needed (text displays, the web mirror, `/view`, graphics-display
  fallback).
  - 16 colours, no blink, absolute addressing.
  - Stock `linux` profile: box drawing, `░ ▒ █ · … •`. **No** half blocks, eighths or arrows.
  - `linux-blocks` and `xterm` add `▀ ▄ ▁-▇`, `▓` and arrows.
  - ASCII fallback set.
  - Widgets must render from 40x8. `render/raster.PixelCanvas` already gives lines and rings on a cell grid
    (half-block pixels where the profile allows), as `adsb.radar` uses it. Big digits come from `render/bignum.py`.
- **Pixels** (`pixel_state` and `render_pixels`): true colour, drawn with Pillow in the gfx worker. `LayerScene`
  re-calls `render_pixels` only when the box's token changes. The tile differ and zlib encoding send only changed
  tiles, so a small changing area is cheap. The pump runs at most 30 fps, drops to a 5 fps floor under load,
  and has a bandwidth cap. `clockface.py` is the model: pure functions of the size, font cached with `lru_cache`, draws
  what fits at any size.

### 2.1 Framework additions

1. **Animation hook.** Today a pixel box changes only when a render pass produces a new token: render passes are
   event-driven, rapid wind arrives every 3 s, and the clock ticks at 1 Hz. Proposal, plugin API minor bump:
   - Optional `PixelBox.pixel_motion(view, env, now) -> float`: frames per second wanted, 0 = still.
   - When it is positive, `LayerScene.render(t)` calls `render_pixels(..., now=t)` on every pump tick, throttled to
     `min(motion, pump fps)`, for that box only.
   - The widget's picture must be a pure function of (token, quantised `t`).
   - A display option `motion: on|off` (default on, off for slow links), and an automatic off when the pump is at
     its floor or capped. An animated box then shows its still frame.
2. **Pre-rendered faces.** Dial faces, rose rings, ticks and labels are drawn once per (size, colours, units) into an
   `lru_cache`d RGBA image. Each frame pastes the face and draws only the needles or rotors. Pillow has no
   anti-aliased polygons, so moving parts are drawn at 2x and reduced with `Image.reduce(2)` (cheap at these
   sizes); faces are drawn at 3x once.
3. **Weather pixel roles** in `render/themes.py` (`PixelEnv.role`, API 1.8):
   - Structure follows the theme: `wx_dial` (face), `wx_tick`, `wx_needle`, `wx_gust`, `wx_lull`, `wx_trace`.
   - The scientific scales stay fixed and are not theme roles: temperature, UV, Beaufort, rain rate. A theme may
     only switch them as a whole to a colour-blind-safe set (`wx_scale: standard|cb`).
   - Text-mode colours are the 16-colour mapping in section 5.

## 3. Widget designs

Sizes are in cells at 192x54 (10x20 px per cell at 1920x1080) and in px. "Cost" is an estimate to be checked
with the `ttywall_gfx_*` metrics: the moving area times frames per second, about 2 bytes/px before zlib, which
usually compresses flat-colour drawings 5-15x.

### 3.1 `wind_compass`: the hero

Shows: rapid wind direction (arrow on the rim at the from-bearing, pointing inward); speed large in the centre with
the unit and the 16-point name; gust and lull below. A **speed ring** around the rose: an arc filled 0..speed in
the Beaufort colour, a bright tick for the gust (the "second needle") and a dim tick for the lull. A translucent
**10-minute variability sector** from the minimum to the maximum direction, like Vaisala's ATC display, so
"steady SW" versus "swinging W-S" reads at a glance. "VRB" replaces the arrow at 6 kt or less with a wide spread.

```
 pixel (min 24x12 cells, best 60x30 = 600x600 px)        text (min 20x9; arrows only on blocks/xterm)
            N                                              ┌──────── N ────────┐
       NW   ·   NE          speed ring (outer arc)         │  NW     ·     NE  │
         ╲  ▼  ╱   <- arrow at FROM bearing                │      ╲  ▼  ╱      │
   W ·  ( 14.2 )  · E      big number                      │ W ·   14.2 kt  · E│
         ╱ kt  ╲   SW 225°                                 │      ╱ SW  ╲      │
       SW ░░░░░ SE        ░ = 10-min spread arc            │  SW  g19 l9   SE  │
            S                                              └──────── S ────────┘
      gust 19  lull 9                                      ring of 16 points; the from-point in yellow bold;
                                                           points inside the 10-min spread in cyan
```

- Pixel look:
  - Face: thin outer ring, ticks every 10°, long ticks every 45°.
  - N, E, S, W in a font about 1/10 of the diameter; NE/SE/SW/NW smaller. The other 8 points are ticks only.
  - The arrow is a solid wedge in `wx_needle`, its length about 22 % of the radius.
  - Speed font about 30 % of the diameter: about 90 px tall in a 600 px box, so readable at 4 m.
  - Speed-ring scale 0-40 kt by default (option `max`). Past the end it shows a `+` and turns to the gale colour.
- Animation: none needed; it changes with rapid wind every 3 s. Optionally ease the arrow over 0.5 s (6 frames)
  to the new bearing, about 70x70 px of tiles, about 10-20 KB a step. Cost: negligible.
- Text fallback:
  - 16 positions on an ellipse (the cell aspect is 2:1), via `PixelCanvas` rings on blocks profiles; letters only
    on `linux`.
  - The from-point in bold yellow; points inside the spread in cyan.
  - Speed in `big_number` when the box is 40x14 or larger, else one bold line.
  - Replaces `draw_compass` (7x5, 8 points).

### 3.2 `wind_sock`: the owner's request

Shows: speed via extension and stripes, direction via the sock's heading, gustiness via sway.

```
 pixel, 3/4 view (min 20x8, best 48x15 = 480x300 px)
                                                            calm (0-2 kt)      12 kt (4 stripes)    15+ kt
   ●──┐                                                     ●                  ●▄▄▄▄▄▄▄▄▄▄          ●▄▄▄▄▄▄▄▄▄▄▄▄▄
   │  █▓█▓█▓█▓▒▒  ~ tail flutter                            │▌                 │█▓█▓█▓█▓▒░          │█▓█▓█▓█▓█▓█▓█▓
   │   ▀▀▀▀▀▀▀▀                                             │▌                 │                    │
   │      12 kt  SW -> NE                                   │▌ hangs           │                    │
  ─┴─  (ground ellipse with N tick)                         │                  │                    │
```

- Geometry:
  - The pole stands on a small ground ellipse with N/E/S/W ticks: an oblique view so the direction is visible.
  - The sock is a tapered tube of **5 segments**, alternating `wx_sock_a` (aviation orange `#ff6a00`) and
    `wx_sock_b` (white).
  - Droop angle from hanging (0 kt) to horizontal (15 kt or more, converted from the plugin's unit):
    `angle = 90° * min(1, v/15)^0.7`.
  - Segments beyond `floor(v/3)` are drawn limp (they curve down and narrow), matching "each stripe ≈ 3 kt".
  - Heading = wind-from bearing + 180°, projected with the oblique view: the sock foreshortens when it points to or
    from the viewer, and the ground ellipse resolves the ambiguity.
- Animation:
  - Sway of ±(2° + gust-lull spread × 0.8°/kt) at 0.6-1 Hz, plus a sine flutter on the last 1-2 segments.
  - Fixed **6 fps**. The sock sweep area is about 200x120 px, about 15-30 KB/frame after zlib, so about 100-180 KB/s.
    That is the most expensive widget; under `motion: off` it is a still frame.
  - It goes still at 0 kt; no sway at under 1 kt.
- Text fallback (no shapes on the console): a row of stripes plus words.
  ```
  ●█▒█▒█▒█░░░  12 kt SW → NE        (stripes lit = floor(v/3), red/white; ░ = limp)
  │            gust 19 · lull 9
  ```
  On `linux`, `█` alternates red and white; limp segments are `░` dim.

### 3.3 `anemometer`: spinning cups or fan

Shows: speed as rotation rate, plus the Beaufort number and name ("5 Fresh breeze"). Optional style `fan` (a
three-blade propeller seen from the front) for those who prefer it.

```
 pixel, top view (min 12x6, best 24x12 = 240x240 px)       text
        ◖                                                  Bft 5  Fresh breeze
     ╲  │  ╱                                               ▕█████▒░░░░░░▏ 17 kt
      ──●──      <- 3 cups at 120°, rotor blur at high v    (13-cell Beaufort scale, current force filled)
        ◗
    5 · Fresh breeze
```

- Aliasing: three cups are symmetric at 120°, so a step of 60° or more per frame looks like turning backwards (the
  wagon-wheel effect). Cap the step at 40° a frame. At 8 fps that is 320°/s, about 0.9 rev/s.
- Map speed to apparent rate on a log curve that saturates at Beaufort 8. Above that, add a translucent blur disc
  instead of more speed.
- Phase is integrated over time (`phase += rate * dt`) so the rotor never jumps when the speed changes.
- Cost: rotor area about 160x160 px at **8 fps**, about 8-15 KB/frame, about 100 KB/s. Still at 0 kt.
- Text: the Beaufort bar. It is static: no text animation (the "no blink" rule, and text redraws cost all viewers).

### 3.4 `wind_rose` and `wind_trace` (history, phase 2)

- `wind_rose`: 16 petals, each split into speed bands coloured by Beaufort (calm share as a centre disc), over the
  plugin's history window (option 1 h / 6 h / 24 h). Static, redrawn on new data.
- `wind_trace`: direction dots over time (y = N, E, S, W, N; colour = speed) with a speed and gust band under it.
  It can reuse `GraphWidget` (#319 look) for the speed part.
- Text: 16 bars in a row (`N NNE NE ...`) with `▁-▇` heights (blocks) or `░▒█` (linux).
- Needs plugin facts `wind_dir_hist16` with speed bands and a longer window (section 6).

### 3.5 `thermometer`

Shows: temperature large; a glass-tube thermometer whose fill has the colour of the current temperature on the
fixed scale; feels-like as a hollow marker on the tube; today's high and low as small ticks; the dew point as a
small drop marker. A trend arrow (°/h) beside the number.

```
 pixel (min 14x8, best 44x30)              text (min 16x6)
   ┌─┐  40                                   ▕█▏ 21.4°C ↑         big_number when the box is ≥ 30x8
   │ │  30      21.4°C  ↑                   ▕█▏ feels 23 · dew 12
   │█│◁ 20  <- feels-like marker             ▕█▏ ▲27 ▼14
   │█│  10      feels 23 · dew 12            ▕█▏ (tube: █ in the scale colour, ░ above)
   ( ● )         ▲ 27  ▼ 14
```

- Scale: fixed (default -20..40 °C, or 0..100 °F), auto-shifted by 10° steps only when the value leaves it.
- Colours (pixel, about Met Office style): ≤-10 violet `#7b5cd6`, 0 blue `#2f7de1`, 10 cyan-green `#3fb5a5`,
  20 yellow `#f2c230`, 30 orange `#f07b1f`, ≥38 red `#d7262b`, linear between.
- Number font: up to 45 % of the box height. Unit at 1/3 size.
- Animation: none.
- Text: an 8-level fill in one column (eighths on blocks, `░▒█` on linux) in the 16-colour mapping, plus the
  `big_number` temperature.

### 3.6 `barometer` (with humidity as the same gauge)

Shows: sea-level pressure on a 270° aneroid dial, 950-1050 hPa (28.1-31.0 inHg); a **ghost set hand** at the value
of 3 h ago (from `pressure_history`), so the gap between the hands is the tendency, like a real barometer's
reference needle; the trend word in shipping-forecast terms ("falling quickly"); the classic words
Stormy / Rain / Change / Fair / Very dry along the rim, dim.

```
 pixel (min 18x9, best 40x24)                 text (min 24x4)
      Rain   Change   Fair                      1013.2 hPa  ↓ falling quickly (-4.1/3h)
    ╭───────────────────╮                       950 ░░░░░░░░░█▒░░░░░░░░ 1050   (█ now, ▒ 3 h ago)
   ╱     ╲   ┊            ╲  ┊ = ghost hand      Change
  Stormy  1013.2      Very dry
           ↓ -4.1 hPa/3h
           falling quickly
```

- `humidity` uses the same dial: 0-100 % with a comfort band shaded 30-60 %, and the dew point printed under it
  with a comfort word (dry, comfortable, sticky, oppressive). The dew point says more than RH.
- Number at about 22 % of the dial diameter. Animation: none (pressure changes slowly).
- Text: a linear scale with `█` at the value and `▒` at the 3-h value, plus the number and trend.

### 3.7 `rain_gauge`

Shows: today's rain as a graduated cylinder; a rate bar beside it with AMS bands (light, moderate, heavy, violent)
in radar colours; the last 24 h as hourly bars at the bottom; a "raining" state with falling drops; precipitation
type (rain, hail, mix) from the plugin.

```
 pixel (min 16x8, best 36x24)                    text (min 20x5)
   ╷   ╷  rate                                   ▕   ▏ 12.4 mm today
   │   │ ▐ heavy  9.8 mm/h                       ▕▄▄▄▏ rate 9.8 mm/h HEAVY
   │▓▓▓│ ▐                                       ▕███▏ ▁▁▂▅▇█▃▁ (last 8 h)
   │▓▓▓│ ▐ ' , '  <- drops while raining
   └───┘ 12.4 mm today
   ▁▁▂▅▇█▃▁▁▁ 24 h
```

- Tube scale: auto steps 5 / 10 / 25 / 50 / 100 / 200 mm (0.2 / 0.5 / 1 / 2 / 4 / 8 in). On overflow it shows a
  second "lap" in a darker shade, like a gauge emptied once.
- Rate colours: light `#8ecbff`, moderate `#2f7de1`, heavy `#f2c230`, very heavy `#e0402e`, violent `#c03ccf`.
- Animation: only while `raining`. Drops fall over the tube at **4 fps**: about 120x200 px, short dashes, cheap
  (5-10 KB/frame). Drop count follows the rate band.
- Text: the tube with an eighths top (blocks) or `░█`, the rate word coloured, and the hourly sparkline.

### 3.8 `uv_meter`

Shows: UV index as a large whole number on a chip in the WHO colour; a segmented 0-11+ arc below it with the
current segment lit; the risk word (Low, Moderate, High, Very high, Extreme). Optional solar radiation (W/m²) as a
small line under it, and illuminance.

```
 pixel (min 12x6, best 36x15)                  text (min 16x3)
    ▁▂▃▅▆▇█▇  arc of 11 segments              UV 7 HIGH
   [ 7 ]  HIGH                                 ███████░░░░  (2 green, 3 yellow, 2 orange, 3 red, 1 violet)
   812 W/m²                                    812 W/m²
```

Animation: none. The text segments use the 16-colour UV map in section 5.

### 3.9 `lightning` (phase 2)

Shows: concentric **distance rings** (default 5, 10, 20, 40 km; 3, 6, 12, 25 mi) around the station; each ring
**band** is shaded by how many strikes fell in it in the last hour (no angles: Tempest has no bearing); the newest
strike's band outlined brightly; count 1 h / 3 h and "last 8 km, 3 min ago" large; "no strikes in 3 h" dimmed when
quiet.

```
 pixel (min 16x8, best 36x15)          text (min 24x3)
     ( ( ( ● ) ) )                      ⚡ 14 strikes/1 h, last 8 km 3 min ago   (`*` instead of ⚡)
       ▓ = 10-20 km band, 9 strikes     0 ·····█▒··░······ 40 km  (density per distance band)
     14 / 1h · last 8 km · 3 min
```

- On a new strike: one pulse that brightens the band once (two frames, under 1 Hz; it obeys the "no blink" spirit).
  Cost about zero otherwise.
- Severity colour rises as the last distance shrinks (over 20 km dim, 10-20 yellow, under 10 km red). This is a
  display cue; alert items stay the plugin's job.

### 3.10 `sun_arc` (phase 2, needs latitude/longitude)

Shows: a horizon line with a half-ellipse from sunrise to sunset; the sun disc at its current position (below the
horizon at night, with a twilight band); sunrise and sunset times; day length and "+2 min vs yesterday". Solar
radiation can tint the disc glow.

```
 pixel                                    text
        .-☀-.                             06:42 ───────●────── 18:11   11 h 29 m (+2 m)
     .´       `.
  ──┴───────────┴──   06:42   18:11
```

Animation: none (redraws once a minute).

### 3.11 `forecast` strip (phase 2, needs a data source)

Shows: 5-7 day or 12-24 h columns, each with an icon, high/low (temperature-scale colour) and precipitation %.
Icons are drawn procedurally (sun, cloud, rain lines, snow dots, bolt, fog bars, wind streaks) so they scale and
follow the theme; no bundled bitmaps needed. Text: a 3x2-cell icon per column from box and shade glyphs, or the
words `CLR PCL CLD RA SH TS SN FG`.

```
 pixel                                   text
  Mon   Tue   Wed   Thu   Fri            Mon  Tue  Wed  Thu  Fri
  ☀    ⛅    🌧    ⛈    ☁               CLR  PCL  RA   TS   CLD
  24/13 22/12 17/11 19/12 21/13          24/13 22/12 17/11 19/12 21/13
        10%  80%  60%  20%                    10%  80%  60%  20%
```

The local UDP feed has no forecast. Options: the Tempest cloud REST forecast (token as a `ctx.secret()`), a Home
Assistant `weather.*` entity through the `homeassistant` source, or a later generic forecast source. Out of scope
for the first set.

### 3.12 `station` (keep text; small pixel polish optional)

Battery voltage with a battery glyph, RSSI bars (device and hub), last packet age and sensor faults. It stays quiet
(dim) when everything is fine and goes yellow/red otherwise. The text version is fine as it is.

## 4. Animation and cost budget

| Widget | Animated part | fps | Area (px at 1080p) | Estimate |
|---|---|---|---|---|
| wind_sock | sway + flutter | 6 | ~200x120 | 100-180 KB/s |
| anemometer | rotor | 8 | ~160x160 | ~100 KB/s |
| rain_gauge | drops, only while raining | 4 | ~120x200 | 20-40 KB/s |
| wind_compass | needle ease on change | 6 for 0.5 s every 3 s | ~70x70 | <10 KB/s |
| lightning | one pulse per strike | 2 frames | band area | about 0 |
| others | none | on data change | whole box | about 0 |

- A full weather page with sock and anemometer: about 250-350 KB/s while windy, well inside a LAN and the
  default bandwidth cap. Render cost is dominated by the 2x supersample of moving parts: about 1-3 ms per box per
  frame. Measure on a Pi-class server before setting defaults.
- On a pump at its floor or over the bandwidth cap, motion stops first (still frames), before data updates slow down.

## 5. Colours in text mode (16 colours)

| Scale | Mapping |
|---|---|
| Temperature | ≤-10 magenta, ≤0 blue, ≤10 cyan, ≤20 green, ≤27 yellow, ≤33 bright yellow (`C_YELLOW` bold), >33 red, ≥38 bright red |
| UV (WHO) | 0-2 green, 3-5 bright yellow, 6-7 yellow (brown on linux; reads as orange), 8-10 red, 11+ magenta |
| Beaufort | 0-1 grey, 2-3 cyan, 4-5 green, 6-7 yellow, 8-9 red, 10+ magenta |
| Rain rate | light cyan, moderate blue, heavy yellow, very heavy red, violent magenta |
| Structure | ticks and labels `C_DIM`, needle/accent `C_YELLOW` bold, spread/history `V_SPARK`, bars `V_BAR`/`V_BAR_EMPTY` (theme slots 16-23) |

Colour is never the only carrier: every coloured band also has its word (HIGH, heavy, Fresh breeze) or number,
because of colour-blind readers and themes like amber.

## 6. Plugin facts needed (`weatherflow.py`)

Present today:
- `wind_now`, `wind_now_dir`
- `wind`, `wind_gust`, `wind_lull`, `wind_dir`
- `wind_gust_history` (10 min)
- `wind_dir_hist` (8 bins)
- `temperature`, `apparent`, `dew_point`, `humidity`
- `pressure`, `pressure_trend` (3 h), `trend`
- `precipitation`, `rain_today`, `precip_type`, `raining`
- `uv`, `solar`, `illuminance`
- `lightning_1h`, `lightning_dist`, `lightning_age`
- `temp_history`, `pressure_history`, `wind_history`, `rain_history`
- battery and RSSI

To add:

1. `wind_dir_min` / `wind_dir_max` over 10 min: the circular range of the rapid samples, as the sector of 360° minus
   the largest gap. Also `wind_variable` by the METAR rule (6 kt or less, or a swing of 60° or more).
2. `wind_dir_hist16` with speed bands (16 x Beaufort groups) and a selectable window, for the rose.
3. `temp_high` / `temp_low` today and their times (reset at local midnight like `rain_today`).
4. `pressure_3h_ago` (the set hand) and `trend_word` in the shipping-forecast bands.
5. `rain_rate` in mm/h (from the last minute's `precipitation`, scaled) and `rain_rate_band`.
6. `rain_hourly_24h` (24 sums).
7. `strikes` = a list of (age_min, distance) for the last 3 h, or banded counts per ring, plus `lightning_3h`.
8. Options `latitude`/`longitude` (optional) for `sun_arc`: sunrise, sunset, day length, sun altitude computed
   locally. No network.
9. Speeds are needed in knots internally for the sock (15 kt) and Beaufort: keep the raw m/s in the widget path,
   or add `wind_ms` facts.

All are read-only and local; no new secrets.

## 7. Recommended first set and page layout

### 7.1 First set (in build order)

1. `wind_compass`: biggest information gain; replaces the 7x5 text compass.
2. `thermometer` with the big temperature: the number people look for first.
3. `wind_sock`: the owner's wish and the strongest across-the-room cue (how windy, which way).
4. `barometer` (plus `humidity` with the same dial code).
5. `rain_gauge`.
6. `uv_meter`.
7. `anemometer` (or `fan`): small, delightful, uses the same animation hook as the sock.

The shared work comes first: `render/gfx/wx/` (dial face cache, supersampled needle, scale colours, fit-text from
`clockface._fit_size`), the animation hook (2.1), the weather pixel roles, and the facts in section 6 items 1, 3,
4, 5, 6.

### 7.2 Full page at 1920x1080 (text grid 192x54, 10x20 px cells)

```
 x: 0                 64               112            156          192
 y0 ┌─ Wind ──────────┬─ Windsock ─────┬─ Temperature ┬─ UV ───────┐
    │                 │  ●─█▓█▓█▓▒░    │  ┌─┐         │ [7] HIGH   │
    │   wind_compass  │   12 kt SW     │  │█│  21.4°  │ ▁▂▃▅▆▇█    │  rows 0-14
    │   64x30         ├─ Anemometer ───┤  │█│  feels  ├─ Lightning ┤
    │   (600x600 px)  │   ╲ │ ╱  Bft 4 │  ( )  23     │ ((( ● )))  │  rows 15-29
    │                 │   ──●──  17 kt │  44x30       │ 36x15 each │
 y30├─ Pressure ──────┼─ Humidity ─────┼─ Rain ───────┴────────────┤
    │  barometer      │  humidity dial │ rain_gauge   │ history    │
    │  40x24  1013.2↓ │  36x24 58%     │ 36x24 12.4mm │ graph 80x24│  rows 30-53
    └─────────────────┴────────────────┴──────────────┴────────────┘
```

Exact boxes: compass 0,0 64x30. Sock 64,0 48x15. Anemometer 64,15 48x15. Thermometer 112,0 44x30. UV 156,0 36x15.
Lightning 156,15 36x15 (or `station` until lightning is built). Barometer 0,30 40x24. Humidity 40,30 36x24.
Rain 76,30 36x24. History 112,30 80x24: the existing `history` or a `GraphWidget` for temperature/pressure; later
the forecast strip or the wind rose.

From 4 m the following read: wind speed (about 90 px), temperature (about 120 px), rain today and pressure (about
60-70 px), the sock's extension and the compass arrow.

### 7.3 The same page on a text display

- **192x54 text**: identical box grid. Each widget draws its text fallback:
  - compass as a 16-point ellipse with `big_number` speed
  - sock as a stripe row
  - anemometer as the Beaufort bar
  - thermometer as an eighths tube with `big_number`
  - barometer and humidity as linear scales with now/3-h markers
  - rain as a tube plus rate word plus sparkline
  - UV as 11 coloured cells
  - lightning as a distance ruler

  Nothing animates. Everything stays readable at desk distance, and the large digits keep the key values readable
  from a few metres.
- **Small text (80x24 / 40x8 per box)**: widgets step down in this order: drop the scale or tube art, keep the
  number and the word, then only the number.

  | Widget | At 40x8 |
  |---|---|
  | Compass | `14 kt SW g19` plus a 7x5 point marker |
  | Sock | `●█▒█▒░ 12 kt SW` |
  | Thermometer | `21.4°C ↑ feels 23` |
  | Rain | `12.4 mm · 9.8 mm/h heavy` |

  For really small screens the existing `now` widget remains the one-box summary. Suggested: a demo dashboard
  "Weather" in `deploy/dev/demo.yaml` using the 7.2 grid, plus a "Weather compact" for 80x24.
- **Graphics display with `motion: off` or a weak link**: pixel faces, no motion. **Mirror and `/view`**: text
  versions (as for every pixel box).

## 8. Open questions for the owner

1. Wind arrow convention on the compass: arrowhead on the rim pointing inward at the from-bearing (aviation, Vaisala,
   most station apps; recommended) or a needle through the centre pointing downwind (like the sock)?
2. Default speed unit for the Beaufort/sock logic when the display unit is km/h or m/s: the 15 kt full-sock rule is
   converted internally either way. Should the sock's stripe labels show knots or the display unit?
3. Animation default on graphics displays: on (proposed: 6-8 fps for the sock and cups only) or opt-in per page?
4. Forecast source for phase 2: Tempest cloud API (token), Home Assistant weather entity, or both?
5. Add `latitude`/`longitude` options to `weatherflow` for the sun arc, or take them from a server-wide location
   setting (which would also suit a future astronomy/clock use)?

## 9. Sources

- SKYbrary, Windsock: https://skybrary.aero/articles/windsock
- SKYbrary, Wind velocity reporting: https://skybrary.aero/articles/wind-velocity-reporting
- FAA AC 150/5345-27D (wind cone assemblies): https://www.faa.gov/documentLibrary/media/advisory_circular/150-5345-27D/150_5345_27d.doc
- Pilot Institute, How to read a windsock: https://pilotinstitute.com/reading-windsocks/
- Vaisala WID511 ATC layout: https://docs.vaisala.com/r/M211109EN-L/en-US/GUID-1E284424-28CE-4698-8777-0038B726583E/GUID-F2804EFD-EDD6-4F8A-B58A-51D4A571171A/GUID-43BF1FEF-2DD0-4416-8F55-F462E5381B08
- NWS ASOS wind sensor: https://www.weather.gov/asos/WindSensor.html
- Hong Kong Observatory, Beaufort scale: https://www.hko.gov.hk/en/education/weather/meteorology-basics/00112-beaufort-wind-scale.html
- Met Office, Beaufort scale: https://metoffice.gov.uk/guide/weather/marine/beaufort-scale
- WHO, Global solar UV index, a practical guide: https://www.who.int/publications/i/item/9241590076
- ICNIRP, UV index: https://www.icnirp.org/en/applications/uv-index/index.html
- AMS Glossary, rain intensity: https://glossary.ametsoc.org/w/index.php?curid=4721
- Barani, rain rate intensity classification: https://barani.squarespace.com/faq-articles/2020/1/19/rain-rate-intensity-classification
- Met Office, pressure observations: https://weather.metoffice.gov.uk/guides/observations/how-we-measure-atmospheric-pressure
- Barometric tendency bands (shipping-forecast terms): https://weatherandclimate.com/barometric-pressure-forecast
- Met Office forecast colour scales: https://weather.metoffice.gov.uk/learn-about/how-forecasts-are-made/forecast-colour-scales and https://www.metoffice.gov.uk/blog/2026/evolution-for-met-office-colour-scales
- Temperature colour schemes (Springer 2026): https://link.springer.com/article/10.1007/s42489-026-00214-7
- Xweather colour scales: https://xweather.com/docs/mapsgl/reference/color-scales
- Tempest app release notes: https://weatherflow.github.io/Tempest/releases/ios.html, forum: https://community.tempest.earth/t/january-2021-tempest-app-updates/11696?page=2
- Davis WeatherLink Console: https://www.davisinstruments.com/blogs/newsletter/weatherlink-console-update-increases-dashboard-customization-at-a-glance-data-insights, https://www.manula.com/manuals/pws/davis-kb/1/en/topic/weatherlink-console-display-templates
- weewx Belchertown skin: https://github.com/poblabs/weewx-belchertown
- Cumulus SteelSeries gauges FAQ: https://www.cumuluswiki.org/a/SteelSeries_FAQ
- Home Assistant cards: https://www.github.com/aukedejong/lovelace-windrose-card, https://www.github.com/tomvanswam/compass-card, https://github.com/GB-1972/HA-Weatherstation-Card
- Lightning range rings: https://earthnetworks.com/blog/sferic-maps-update-lightning-range-rings, https://www.manualsdir.com/manuals/361582/boltek-nexstorm-lite.html?page=9
- Legibility and visual angle: https://stacks.cdc.gov/view/cdc/202727/cdc_202727_DS1.pdf, https://esri.com/arcgis-blog/?p=120831, https://ifactoryapp.com/analytics-reporting/manufacturing-dashboards-55-inch-tv-design-rules

## 10. Professional weather displays

Question from the owner: what do *professional* weather displays look like, "like one a meteorologist would use", so
the Tempest page stops looking like a hobby dashboard? Sections 1-9 already cover hobby apps, TV graphics, the airport
windsock, Beaufort, the AMS rain bands and the shipping-forecast tendency words; this section adds what operational
users (forecasters, air traffic control, ship bridges, crane and road operators) look at, and turns it into rules.
The station is still the made-up "Harrowmere Ridge"; the display ID `HRWM` is made up too and is not an ICAO code.

### 10.1 What forecasters look at

Forecasters do not look at gauges. They read **plotted observations, time series and coded text**: dense, monochrome
apart from a few meaningful colours, fixed positions, units implied by convention.

- **Surface station model (station plot).** The plotted symbol on every surface analysis, in AWIPS/CAVE (the NWS
  forecaster workstation draws METARs through a plot model file, `stdObsDesign.svg`; [CAVE plot models](https://training.weather.gov/wdtd/buildTraining/awips/cave2/presentation_content/external_files/CAVE_plotModels.pdf),
  [Unidata AWIPS tips](https://www.unidata.ucar.edu/blogs/news/entry/awips-tips-creating-metar-station)), MetPy, IDV.
  Each value has a **fixed place** around the sky-cover circle, so no labels and no units are needed
  ([Wikipedia: Station model](https://en.wikipedia.org/wiki/Station_model)):
  - temperature upper left, dew point lower left, present-weather symbol left of the circle, visibility left of that;
  - sea-level pressure upper right in **three digits** (tens, units, tenths: 1013.2 hPa -> `132`), under it the
    **3-h change** in tenths with sign and the **tendency symbol**, under that past weather;
  - the circle filled in eighths (oktas) for cloud cover; UK automated stations draw a triangle instead;
  - the **wind barb** shaft from the circle toward the from-direction; short barb 5 kt, long 10 kt, pennant 50 kt,
    rounded to 5 kt; calm = a second circle around the station ([NOAA JetStream plot symbols](https://www.noaa.gov/jetstream/wxmaps-max/jetstream-max-surface-weather-plot-symbols)).
- **Pressure tendency characteristic** (WMO code table 0200, `a`): nine shapes of the last 3 h, drawn as a tiny
  line glyph ([NOAA JetStream](https://www.noaa.gov/jetstream/wxmaps-max/jetstream-max-surface-weather-plot-symbols),
  [WMO 0200 via NODC](https://www.nodc.noaa.gov/archive/arc0021/0002199/1.1/data/0-data/HTML/WMO-CODE/WMO0200.HTM),
  [WMO register 0-10-063](https://codes.wmo.int/bufr4/codeflag/0-10-063)). Higher than 3 h ago: 0 rising then
  falling `/\`, 1 rising then steady `/‾`, 2 rising `/`, 3 falling or steady then rising `\/` or `_/`. Same: 4
  steady `‾‾`. Lower: 5 falling then rising `\/`, 6 falling then steady `\_`, 7 falling `\`, 8 steady or rising then
  falling `‾\` or `\\` (steeper). Automatic stations that cannot classify the shape may report just 2, 4 or 7. US METARs carry
  it as the remark `5appp` (`53002` = code 3, +0.2 hPa;
  [NWS METAR decode key](https://www.weather.gov/media/wrh/mesowest/metar_decode_key.pdf)). ttywall has 1-minute
  pressure, so it can compute the real 0-8 code from the 3-h curve (compare the start, middle and end thirds).
- **Meteograms.** A station's time series as **stacked panels sharing one time axis**: temperature (solid) and dew point
  (thinner or dashed, never crosses above), pressure, wind (barbs along the axis, plus speed/gust), precipitation
  bars, sometimes cloud and RH ([MetPy meteogram](https://unidata.github.io/MetPy/dev/examples/meteogram_metpy.html),
  [UW-Madison](https://aos.wisc.edu/~hopkins/aos100/metgm.htm), [U. Kentucky](https://weather.uky.edu/metgram1.htm)).
  The NWS station time series page pairs the chart with a **table of every report** (72 h default), SPECI rows in
  bold yellow, and colour only on values past a threshold ([NWS time series](https://www.weather.gov/wrh/timeseries?site=DLNM)).
  ECMWF's ENS meteograms show the spread as box plots, cloud cover in oktas, 6-h precipitation totals
  ([ECMWF meteograms](https://confluence.ecmwf.int/spaces/FUG/pages/673551076/Section+8.1.4+Meteograms)); forecast only,
  not our case, but the panel discipline is the same.
- **METAR / SYNOP text.** The densest summary there is: `dddffGggKT dddVddd TT/TdTd Qpppp` plus remarks
  (`SLPppp`, `5appp`, `Pnnnn` hourly rain, `T` group in tenths, `AO2` automated with precipitation sensor)
  ([NWS decode key](https://www.weather.gov/media/wrh/mesowest/metar_decode_key.pdf),
  [aviationweather.gov data help](https://www.aviationweather.gov/help/data/)). Forecasters read it faster than any
  dashboard. aviationweather.gov's Terminal Weather Dashboard shows the last 13 METARs oldest to newest as columns
  and colours only by impact (red high, orange moderate, yellow slight, blank none)
  ([TWD help](https://aviationweather.gov/impactboard/help.html)).
- **Skew-T / soundings: out of scope.** They need upper-air profiles; a surface station has none. Do not fake one.
- Broadcast systems (Baron, IBM/WSI Max): their on-air data panels are TV graphics, already covered in section 1.

### 10.2 Aviation: AWOS/ASOS, ATIS, tower wind displays

- **Several time constants side by side, each labelled.** Vaisala's tower wind displays (WID511/512/513, now WID525)
  show 3-s, 2-min and 10-min averages, 10-min minimum and maximum, the 10-min direction variation, plus QNH, QFE,
  transition level and 3-h tendency ([WID513 datasheet](https://manualmachine.com/vaisala/wid513/17910543-datasheet),
  [WID525](https://www.vaisala.com/en/products/avimet-panel-display-wid525)). The 2-min average direction is **hidden when
  calm** (under 1 kt) ([Vaisala WID wind fields](https://docs.vaisala.com/r/M211109EN-L/en-US/GUID-1E284424-28CE-4698-8777-0038B726583E/GUID-F147F3E9-F1CE-45AB-AF03-9DFDB6509DAF)).
- **Runway components.** ATC gives head/tail and crosswind components that crews check against limits; ATIS wind is
  a 2-min mean, and tower winds are magnetic while METAR winds are true ([SKYbrary wind reporting](https://skybrary.aero/articles/wind-velocity-reporting)).
  WID511 lists a head/tailwind and crosswind view. An FAA study found pilots judged components faster from a
  **runway-relative** wind display than from a north-up one ([FAA/DOT report](https://rosap.ntl.bts.gov/view/dot/57213/dot_57213_DS1.pdf)).
  Maths: cross = V·sin(θ), head = V·cos(θ), θ = wind-from minus runway heading; negative head = tailwind
  ([UBC ATSC 113](https://www.eoas.ubc.ca/courses/atsc113/flying/met_concepts/02-met_concepts/02d-crosswind/index.html)).
- **Bad data is blanked, not guessed.** FAA AC 91-54: digital displays blank the altimeter setting (or show a fixed
  error code) until it is valid ([AC 91-54](https://www.faa.gov/documentLibrary/media/Advisory_Circular/AC_91-54.pdf)).
  Vaisala displays raise visible and audible alarms for sensor or system failure, and have day and night modes
  ([WID513 intro](https://docs.vaisala.com/r/M211676EN-G/en-US/GUID-7D1404C8-5417-4FEE-975C-E4969CC15857)).
- **Colour = threshold state, everything else neutral.** The Met Office aerodrome table uses Red/Amber/Green per cell
  against thresholds, **black** for values without a threshold (dew point), **grey** where the state cannot be
  determined ([Met Office MAVIS](https://docs.mavis.metoffice.gov.uk/guidance/aerodrome-threshold-table/)).
- Borrow: labelled `2m`/`10m`/`3s` values; a runway (or any orientation) component panel; blank-on-invalid; RAG only
  where a threshold exists, a distinct "unknown" grey.

### 10.3 Industrial, marine, research

- **Campbell Scientific RTMC** (the screen builder bundled with LoggerNet): generic tiles, gauges and charts bound
  to logger tables, **multilevel alarms with an alarm log**, the same screen pushed to run-time viewers
  ([RTMC Pro](https://www.campbellsci.com/products/rtmcpro), [brochure](https://s.campbellsci.com/documents/us/product-brochures/b_rtmcpro.pdf)).
  Borrow: alarms are levels with a log, not just a colour.
- **Ship wind instruments** (Raymarine, B&G, Garmin): one needle on a 360° dial with a **red port / green starboard
  close-hauled sector** (Raymarine i60: 20-60° each side; AWA dial 0-60°), **min/max angle markers** since reset,
  apparent and true kept strictly separate (Garmin: shaded needle apparent, plain needle true)
  ([Raymarine AWA/AWS dial](https://docs.raymarine.com/81401/en-US/latest/AWAAWSDialOverview-B9F1A5F6.html),
  [i60 wind](https://www.raymarine.com/en-gb/our-products/marine-instruments/i50-and-i60-series/i60-wind),
  [Garmin close-hauled](https://www8.garmin.com/manuals/webhelp/gnxwind/EN-US/GUID-9FA29E4C-CE1A-4081-8772-7D666599EC22.html)).
  B&G's SailSteer sectors resize with recent wind shifts. Borrow: min/max markers on the rim (we already have the
  10-min spread arc) and coloured sectors that mean "a reference orientation", here a runway or a configured axis.
- **Cranes and ports.** UK tower crane guidance: out of service at 38 mph (16.5 m/s) unless the manual says
  otherwise, typical design limit 45 mph (20 m/s); cab and outside indicators show a **warning level and an alarm
  level** ([CPA TIN 020](https://cpa.uk.net/downloads/175/CPA-TCIG-TIN-020-Issue-D-140819.PDF)). Port of Tyne uses crane-top
  sensors with on-screen alarms that tell the operator when to clear the cab ([Campbell case study](https://s.campbellsci.com/documents/us/case-studies/england-port-of-tyne.pdf)).
  The Hong Kong Observatory gust alarm fires on the **10-min maximum gust** against two preset levels
  ([HKO gust alarm, WMO](https://old.wmo.int/extranet/pages/prog/amp/pwsp/documents/PWSGroupInventoryFramework-hko_Gust_Alarm_Lam.pdf)).
  Borrow: a limit band with two levels, and saying **which statistic** is tested (10-min mean vs 3-s gust vs 10-min max).
- **Road weather (RWIS).** Surface temperature, freeze point (calibrated for NaCl), surface state
  dry/moist/wet/snowy/icy (plus "chemically wet"), grip 0-1 (dry about 0.8, ice 0.2-0.3); "warning" = slippery
  possible, "alarm" = slippery now ([BC RWIS definitions](https://www.th.gov.bc.ca/RWIS/dataDef.htm),
  [Montana glossary](https://mdt.mt.gov/travinfo/atms-glossary.aspx), [MSU evaluation](https://scholarworks.montana.edu/server/api/core/bitstreams/bd414ee0-f7a4-49b7-b73d-580fb18b6539/content)).
  The Tempest has no surface sensor; what transfers is the **air temperature/dew point near 0 °C = frost/ice risk** cue.
- **Agriculture.** Spray-window panels show **Delta-T** (dry bulb minus wet bulb): about 2-8 °C suitable, above 10
  unsuitable, below 2 drift/inversion risk, and calm nights flag a likely surface inversion
  ([GRDC spray manual 10.3](https://grdc.com.au/resources-and-publications/grownotes/technical-manuals/spray-application-manual/preparing-for-spraying/module-10-weather-monitoring-for-spraying-operations/10.3-temperature-and-humidity),
  [10.4 inversions](https://grdc.com.au/resources-and-publications/grownotes/technical-manuals/spray-application-manual/preparing-for-spraying/module-10-weather-monitoring-for-spraying-operations/10.4-surface-temperature-inversions)).
  Shows the pattern: a **derived decision value** with its own band, computed from raw facts the station already has.
- **Quality flags.** MesoWest marks each value OK / caution / suspect / suspect time / unknown
  ([MesoWest QFLAG](https://mesowest.utah.edu/html/help/key.html)); the Met Office treats public observations as
  preliminary until its own QC ([WOW FAQ](https://wow.metoffice.gov.uk/support/faq)). Professional pages say how old and
  how trustworthy a number is.

### 10.4 Professional look: rules for ttywall's weather page

1. **Every number has its unit and its statistic.** `14 kt 2m`, `19 kt G10m`, `1013.2 hPa QNH`. Never a bare "wind".
   Instant values only where they are labelled `3s`.
2. **Show the time of the observation and its age** on the page (`obs 14:52:10, 6 s`); past the stale limit the
   values **blank to `---`** (dim, not red), the way AC 91-54 blanks an invalid altimeter. A stale number that looks
   live is the worst failure.
3. **Colour only means a threshold state.** Neutral text for normal values; amber/red only when a configured limit
   (or a fixed standard band: UV, Beaufort gale and above, rain "heavy") is crossed; a separate grey for "unknown /
   sensor fault". Decorative colour stays in the fixed scales of section 1.3 and never competes with alarm colours.
4. **Fixed scales and fixed positions.** A value never moves when it changes; dials and axes never auto-range (a
   meteogram pressure axis can snap to 5 hPa steps, but not stretch to the day).
5. **Min/max with times.** Today's high/low as `max 18.4 @13:12  min 6.1 @05:47`; the 10-min wind min/max as rim
   markers (Raymarine/Vaisala).
6. **Two (or three) time constants for wind**: 2-min mean as the hero, 10-min max as the gust, 3-s as the moving
   needle. Hide the direction when calm (under 1 kt), print `CALM`; print `VRB` / `200V260` under the rules in 1.2.
7. **Meteorological notation where it is shorter**: wind barbs (not arrows) in history and in the station plot;
   METAR-style `23014G19KT`; tendency as code + glyph + `+2.1 hPa/3h` (shipping word in the tooltip/text version).
8. **Time series are stacked panels on one shared time axis** (meteogram), oldest left, now at the right edge, with a
   "now" tick and hour labels every 3 h; T and Td in the same panel, Td thinner.
9. **A tabular history exists**: the last 6-12 hourly rows, newest at the top, monospace and right-aligned decimals.
10. **Quality and health in one quiet line** at the bottom: station age, sensor status, battery, signal, packet age;
    it turns amber/red only on a fault (ties to the sensor_status fix in #557).
11. **Alarms say what they test.** A limit shows its rule (`gust 10m max >= 35 kt`), its level (warn/alarm), when it
    started; alarms go through the normal problem model so they flash and ack like any other problem.
12. **No decoration that is not data.** No skies, no photos, no gradients behind numbers; animation only per section
    1.3 rule 4, and off in a "control room" style option.
13. **Dark background, high contrast, one weight per role** (hero numbers bold, labels dim, units smaller): the night
    mode of aviation displays. Light theme optional, not default.
14. **Derived values are marked derived** (`Δ-T`, crosswind, tendency code) so nobody takes them for a sensor.
15. **Text mode stays a first-class view**: a METAR-style line and the obs table *are* the professional text page;
    they are not a fallback.

### 10.5 Widgets professionals have that hobby dashboards lack

All are cheap from existing facts unless noted. Sketches show the text versions (grid 192x54 page); pixel versions
follow the same layout with barbs and lines drawn properly.

**(a) `station_plot`: surface station model.** The forecaster's symbol, large, as one tile. Tempest has no cloud
cover or visibility: draw the automated-station triangle in place of the okta circle (UK practice) and leave the
visibility slot empty; present weather derived from precipitation type and lightning only (rain, hail, thunder) and
marked derived.

```
            tendency glyph and 3-h change
   14       132          <- T upper left (°C or source unit), SLP coded 1013.2
       ╲    +21 /        <- 3-h change +2.1 hPa, code 2 glyph
   ●    ╲─▲              <- present weather (● rain), barb shaft to the from-bearing, ▲ automated station
    8                    <- Td lower left
   barb: ── long = 10 kt, ─ short = 5 kt, ▶ pennant = 50 kt; calm = ◎
```

**(b) `meteogram`: 24 h stacked panels**, the one panel a meteorologist would put on the wall. T/Td, pressure with
the tendency code at the right edge, wind speed + gust band with barbs every hour, hourly rain bars with the
running total. Shared time axis, now at the right.

```
 T/Td °C  18┤      ╭──╮                     max 18.4 @13:12
            │  ╭───╯  ╰──╮                  T  ──  Td ┄┄
         6  ┤──╯┄┄┄┄┄┄┄┄┄┄╰┄┄┄┄             min  6.1 @05:47
 hPa   1015 ┤              ╭────            1013.2  code 2 /  +2.1/3h
       1010 ┤──────────────╯
 kt      20 ┤     ░░▓▓░░        ░▓░         gust ░  2m mean ▓
            ┤ ╲  ╲─ ╲═ ╲═  ╲─  ╲═ ╲─        barbs hourly
 mm/h     2 ┤           ▂▅█▃                today 4.2 mm
            └──┬─────┬─────┬─────┬─────┬    
              18    00    06    12   now
```

**(c) `wind_limits`: limit band with configurable levels and statistic**, as cranes, ports and the HKO gust alarm
use. Options: `statistic: mean_2m|mean_10m|gust_10m|rapid_3s`, `warn`, `alarm`, optional `hold` (minutes under the
level before it clears). The bar is the fixed scale; the alarm feeds the problem model (rule 11).

```
 WIND LIMITS  (10-min max gust)                   warn 30  alarm 38 kt
 0 ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━│▒▒▒▒▒▒▒▒│████████ 50
                    ▲ 19 kt                    OK  since 09:14
```

**(d) `wind_components`: crosswind for a chosen orientation** (a runway, a valley, a sea wall, a boat ramp):
`axis: 240` (degrees true; say so, runways are magnetic), optional `cross_limit`, `tail_limit`. Shows head/tail and
left/right cross for the 2-min mean and the 10-min gust, drawn runway-relative (FAA study).

```
        RWY 24 (240° T)               2m        G10m
            │  ↙ 230/14             HEAD 14    HEAD 19
          ══╪══                     X  L 2     X  L 3     limit X 15 kt
            │                       (no tailwind)
```

**(e) `obs_table` + `metar_line`: the professional text page.** Hourly rows, newest first, and one METAR-style line
on top (not a real METAR: no ICAO ID, no cloud/visibility groups; marked `AUTO` and with the Tempest-derived remarks).

```
 HRWM 201452Z AUTO 23014G19KT 200V260 14/08 Q1013 RMK SLP132 52021 P0004 T01440081   obs 6 s ago

 TIME   WIND        T     Td    RH   QNH     3h    RAIN  UV  SOLAR
 14:00  230/14G19   14.4  8.1   66  1013.2  +2.1   0.4   4   612
 13:00  220/12G17   15.1  8.3   64  1012.6  +1.8   1.2   5   701
 12:00  220/09      13.9  8.0   68  1011.8  +1.1   2.6   4   455
 ...                                         max 18.4 @13:12  min 6.1 @05:47
 station ok · age 6 s · battery 2.61 V · rssi -71 · sensors ok
```

Other derived values worth a later tile: **Delta-T / spray window** (agriculture bands above), **frost/ice risk**
(T or Td at or below +1 °C with clear-sky night radiation), **wind chill / heat index** shown only when they apply
(NWS practice), and **pressure tendency code** as part of the barometer (3.6).

### 10.6 What suits a station wall

- Yes, and in this order: the **meteogram** (24 h, the best "what is happening" picture), the **station plot**
  (one tile, the meteorologist's signature look), **wind barbs** in all history, the **METAR-style line** in the
  header, the **obs table** on a second page or in text mode, **wind limits** and **components** when the owner
  configures limits or an axis.
- The hobby instruments from section 3 (compass, windsock, anemometer, thermometer, barometer) stay as the hero row
  for distance reading; the professional widgets go under them for someone at 1-2 m. A "pro" page layout could put
  the compass + station plot top, meteogram middle full width, obs table + quality line bottom.
- Not suitable: skew-T (no upper-air data), cloud and visibility groups (no sensor; never invent them), RVR, QFE and
  transition level (aerodrome-only), surface state/grip (no road sensor).
