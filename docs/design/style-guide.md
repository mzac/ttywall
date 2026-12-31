# Style guide for the full-screen graphics pages

For whoever builds or reviews a graphics page or pixel box (#904). The rules are what the approved pages do
(measured from `render/gfx/` and their synthetic data); where pages differ, the rule is what most of them do and the
rest is listed in the [audit](#audit). Start a new page from the kit (`render/gfx/pagekit.py`,
`render/gfx/wxcanvas.py`) and the sample below, not from a copy of an older page. How to register a page:
`docs/INTERFACES.md` section 30. Design notes per page: [new-graphics.md](new-graphics.md),
[weather-graphics.md](weather-graphics.md).

![The sample page: header, type roles, levels, values, card states and colours](../images/style-sample.webp)

The sample is `scripts/style_sample.py`, drawn with the kit's own functions and colours (with a warning on the server
and the key bar, as a display shows a page). `scripts/gfx-screenshots.py` regenerates the picture.

## Layout

All coordinates are reference units: a full page is 1920 x 1080 and one unit is one pixel at 1080p. Design for that
first.

| Part | Where |
|---|---|
| Side margins | 32 left, right edge at 1888 |
| Header (`P.header`) | y 0-116: title (40 bold, at most 700 wide), live dot and word, source line (18), date (19) and clock (56) at the right |
| Strip (part of the header) | y 72-106: the page in one mono line (18) at the left, alarm pills (14, worst first; the last ones are dropped) at the right |
| Content | y 124 to 1040, cards with 16 between them. No fixed card grid: the layout follows the data |
| Footer (`P.footer`) | one line, 14 `DIM`, baseline 1064 |
| Card (`P.card`) | radius 14, caps label 15 at (22, 32) from the top left, dim note 13 at the top right |

- **Key bar.** `PageScene` takes its height (58 px at 1080p) off the picture when there are hints and scales the page
  into the rest. A page draws nothing of its own there, and nothing for the alert border, banner or help list.
- **Smaller and larger screens.** The page is scaled by `min(width / 1920, height / 1080)`, centred, and stays in
  proportion. Below 480 x 270 it says "display too small". At 1280 x 720 the smallest text is 9 px.
- **Upright and very wide screens** get the same page with empty bands. A page may bring its own upright layout (the
  photo page does); no page has a very wide one.

## Type

DejaVu Sans (bundled), DejaVu Sans Mono for the strip and tables of figures. Titles, table headings, caps labels and
words on pills are bold; numbers are regular.

| Role | Size | Read from (24 inch 1080p) |
|---|---|---|
| Hero number: one per page | 84 or more (approved pages: 96-150) | 3-4 m |
| Secondary values | 28-72 | 1.5-2 m for 28-40 |
| Page title / clock | 40 / 56 | across the room |
| Body and detail lines | 18-26 | about 1 m |
| Caps labels, notes, footer, axes | 13-16 | standing at the screen |

**Smallest size: 13.** Anything a person must read from a distance is 28 or more. The distances follow
[weather-graphics.md](weather-graphics.md) section 1.1. Cut long text with `P.fit` (ellipsis); a long name may first
shrink to about 0.8 of its size. Text from a source is cleaned and length-limited before it reaches the picture.

## Colour

Flat fills only (no gradients): the picture has to survive RGB565. Take colours from the kit; blend two of them with
`wx.mix` for tints and dimmed marks.

| Use | Name | Value |
|---|---|---|
| Page background | `BG` | `#0a0d13` |
| Card | `CARD` | `#131821` |
| Card edge | `CARD_EDGE` | `#1d232f` |
| Empty bar or badge | `TRACK` | `#232a38` |
| Grid lines | `GRID` | `#202734` |
| Text: values, titles | `TXT` | `#eaedf3` |
| Text: detail | `SOFT` | `#bcc3d0` |
| Text: labels, units | `LABEL` | `#7c879a` |
| Text: notes, footer, axes | `DIM` | `#586274` |
| State ok | `GOOD` | `#60d680` |
| State info | `CYAN` | `#60c4ff` |
| State warn | `AMBER` | `#ffaa28` |
| State critical | `RED` | `#ff4c40` |
| State unknown | `UNKNOWN` | `#60646e` |
| Live dot | `LIVE` | `#58de78` |
| Text on a filled pill | `INK` | `#120a06` |
| Data: high | `HOT` | `#ff7660` |
| Data: low | `COLD` | `#60c4ff` |
| Data: feels like | `FEELS` | `#ffba52` |
| Data: pressure, grid | `PRESS` | `#b094ff` |
| Data: humidity, battery | `HUMID` | `#48cebe` |
| Data: rain | `RAIN` | `#529cff` |
| Data: sun, solar | `SUN` | `#ffc448` |

- **Amber and red mean state** (`P.LEVEL_COLOURS`). A data series has its own colour, which says what it is, not how
  it is.
- **Colour is never the only sign.** A state is colour + shape + word: `P.sev_glyph` (tick disc, "i" disc, triangle,
  octagon, "?" ring) and `P.badge`; the same shape as an outline (`P.handled_glyph`) says somebody has it (acknowledged, in a downtime). Series also differ by a label, a legend mark, a line style or a position.
- **Themes** of the display do not recolour a page; only the alert border and banner take the theme's colours.
- **Night mode** (`night: red`) filters the whole picture to reds by brightness. Where two things differ by colour
  alone, add a second cue when `self.night` is set (dashed line, dashed warning border).

## States

| State | What is shown | Where |
|---|---|---|
| Live | green dot, "Live"; age of the data in the source line ("updated 4 s ago", "feed 14 s old") | header |
| Old or stale | grey ring dot and the reason in words; no current values from a source that is not fresh. History may stay when it says it is old | header, cards |
| Failed, no source, wrong source | the same words everywhere ("source not found", "waiting for data", "the feed cannot be read"), and what to do when there is something to do | header live word, an `unknown` pill or "alarms unknown", the empty card |
| No data for one value | `–` in `DIM`, or words ("not reported"). **Never 0** | the value |
| Nothing to show | say what there is none of ("No departures in the next hour"), with the `info` mark | the card |
| Problem on the page | pill in the strip (worst first), tinted card edge (`P.card(level=...)`), mark and word at the value | strip, card |

The strip never says "no alarms" while the page knows nothing. A card takes the worst level in it (`P.worst`).

## Words, numbers, units, time

- Plain words; sentence case for headings of rows, caps for card labels, no jargon the source did not use.
- Unit after the number, smaller and `LABEL`, on the same baseline (`c.value`); in running text a space between them
  ("5.68 kW", "0.4 %"). A negative number on its own or on an axis uses the minus sign `−`; signed flows show `+`.
  Thousands are split with a space ("1 240"). No more decimals than the source can be trusted for.
- Missing is `–` (the weather family uses `---`), never zero, and a percentage or average of nothing is missing too.
- **Time** follows the page's `tz` and `hour_format` (24 h by default). A time that can be half a day away from now
  (a pass, darkness, sunrise, a meridian) says AM or PM with 12 h. The header clock and times within the next hour
  have none, as on most pages. Ages are "4 s ago", "3 h 12 min ago"; durations "2 h 21".
- Date in the header: weekday, then "13 June 2026".
- **Credits.** Open data is named in the footer, first. `P.footer` prints the credit that the page's source states
  (#805); a page adds no second copy of it, and a box picture that names its provider is not credited on the box border
  again. The rest of the footer is notes on how to read the page.

## Charts, gauges, maps, tables

| Use | When | How |
|---|---|---|
| Number | one value now | the number first; a bar or dial only adds to it, never replaces it |
| Bar | a share or a position against a limit | `TRACK` behind, amber limit mark, parts of a share also differ by hatching or outline |
| Dial or arc | a direction or a scale people know (compass, barometer) | the number inside; fixed scales, not stretched to the day's range |
| Line or area | how a value changed | the [curve card](#the-curve-card): a "now" line with the current value at its head; estimates dashed |
| Table | several things, the same figures | caps `DIM` column heads, numbers right-aligned, thin rules, "+N more" when cut |
| Map | the place is the information | the bundled map (`worldmap.py`); marks differ by shape and size, age fades them; the note says what is not on it |

### The curve card

New pages draw a curve over time with `P.curve_card` (or `curve_parts` in a `PartsScene`), not with code of their own
(`docs/INTERFACES.md` section 30). It has stacked shares, a typical range, a forecast and a dense trace. What it keeps
to:

- Every word and number is 20 units (axes too): it is read from across a room.
- Measured is solid, forecast is dashed and, in a stack, dimmed. A hole in the data stays a hole, never zero.
- The value at the head of the "now" line is shown only while the last value is current; else it says "now".
- Series colours say what a series is, never amber or red; names stand in a legend and inside the bands of a stack,
  and the night look dashes the lines differently.
- The time axis is local time, 12 or 24 h; a day of a clock change is 23 or 25 hours wide.

The energy page's day card (two lanes, signed bars) is its own and stays as it is.

## Motion and updates

- `PageScene` asks for its model once a second and draws only when it changed; nothing moves. Put values that change
  at different rates in `PartsScene` parts, so that a countdown does not repaint a map.
- Count seconds only while it matters (a pass in progress). Slow things are redrawn slowly (day and night on a map:
  every 5 minutes).
- Animation only where the movement is information (the windsock), with a still picture that is complete.
- Bandwidth: the pump's limits are 15 fps and 500 kB/s by default. Flat colours and unchanged pixels are what keep a
  page cheap; no noise, no gradients, no decoration that changes between frames.
- Burn-in: the pages have no pixel shifting. That is left to the display's screensaver, schedules and brightness.

## Privacy

- Never a position, not even rounded to a place on a map, unless the page has an option that is off by default
  (`show_position` on the satellite page). Say when something is left out ("your position is not shown").
- No secrets, URLs, credentials, callsigns or account names. A camera or photo name is what the user chose.
- Pictures for the docs and tests use synthetic data only.

## Boxes

- A pixel box (`PixelBox`, `box_picture`) is the page's subject in one card: the same model, marks and words, without
  header and footer. Design at 960 x 540 and scale by the box.
- A small box drops parts, least important first (the dome, then lower rows; a diagram becomes large figures); text
  is not simply shrunk until it cannot be read.
- Below its `pixel_min` (cells inside the border; 4 x 2 when not set) the box shows its text widget. Set `pixel_min`
  to the size under which the picture reads worse than the text.
- The text widget is always there and says the same: text displays, the mirror and `/view` show it.

## Icons and art

Draw icons in code (`wxcanvas` icons, `sev_glyph`). Art, fonts, map data and photos are our own or free to
redistribute, with the licence and credit recorded (`render/fonts/LICENSE-DejaVu.txt`, `render/gfx/mapdata/README.md`,
`docs/images/CREDITS.md`). No logos or trademarks of a service. The current weather symbol is the night one after
dark (#922).

## Pages with their own look

Radar, cameras, the studio clock, photos, games and screensavers have their own furniture and type. These rules still
apply: colour is never the only sign; missing is never zero; old data is never shown as current; the server's alert
border, banner, help list and key bar; privacy; credits; icons and art; the motion and bandwidth limits; a notice
when the screen is too small.

## Checks

`tests/render/gfx/test_style.py`:

- no text under 13 on the source pages, with full data, a failed source and no source;
- no colour written out in a page module that the kit does not have (a new module must be put on one of its lists);
- the colour table above equals the code, and the sample page calls every part of `pagekit`.

Today's differences are named there (`SMALL_TEXT`, `OWN_COLOURS`). Shorten those lists; do not add to them without a
reason in the pull request.

## Checklist

For the author and the reviewer of a page or box:

- [ ] `PageScene` or `PartsScene`, `P.header`, `P.card`, `P.footer`; margins 32, content 124-1040
- [ ] one hero number of 84 or more; nothing under 13; long source text cut with `P.fit`
- [ ] colours from the kit; amber and red only for state; every state has shape and word; night red checked
- [ ] looked at: live, stale, failed, no source, nothing to show, one value missing, with a problem, with key bar
- [ ] 1920 x 1080, 1280 x 720, 3840 x 2160, upright, and the box at its smallest size
- [ ] 12 h and 24 h; missing is never zero; units on every number
- [ ] credit in the footer; no position, secret or real name; synthetic data in pictures and tests
- [ ] only what changes is redrawn; nothing moves without a reason
- [ ] text version says the same; picture and gallery entry added (`tests/test_docs_pictures.py`)
- [ ] `tests/render/gfx/test_style.py` passes without new exceptions

## Audit

Differences from the guide in the pages as they are (2026-12). None is repaired here; each repair is a small change of
its own.

| # | Page(s) | Difference |
|---|---|---|
| 1 | observatory, tonight | the header clock says AM/PM with 12 h; transit, energy, Starlink, satellites, HF propagation, quakes and both weather pages do not |
| 2 | weather, weather pro | observation, high and low times stay 24 h with `hour_format: 12h` |
| 3 | Starlink | live word is "no data" or "stale"; the reason is only in the pill and cards |
| 4 | transit, observatory, tonight | a missing value is `-`; the weather family uses `---` |
| 5 | observatory, energy (strip), tonight | ASCII `-` as minus; no space before `%` on tonight and in "100% solar" |
| 6 | Starlink 12, satellites 12, weather 12, observatory 11, tonight 11, weather pro 10 | text under 13 |
| 7 | weather dashboard, weather pro | card functions of their own; the dashboard's cards have radius 18 and a dot before the label, its own amber and red (`WARN`, `CRIT`) and no footer |
| 8 | weather dashboard, tonight | no name of the forecast's source in a footer (#805 prints only the credit of the page's own source) |
| 9 | transit, energy, weather pro | the footer starts with a state word ("TRANSIT OK"); the others do not |
| 10 | quakes | the date has no year; no hero number (the map is the page) |
| 11 | all page modules but `weather`, `weatherdata` and `spacebox` | colours written out instead of taken from the kit (`OWN_COLOURS` in the test) |
| 12 | all pages but photos | no upright layout |
