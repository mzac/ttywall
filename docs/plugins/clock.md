# Clock plugin (`clock`)

Time and date in a time zone, as facts, with a `clock` widget (time, date, zone). No source is contacted, so there is nothing to authorise and nothing can be a problem. Publishes every second.

## The account to create

None: this plugin reads nothing from outside ttywall.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `hour_format` | `24h` / `12h` | `"24h"` | **Hours.** 24h (14:05) or 12h (2:05 PM); a clock box can override it |
| `timezone` | string | `"UTC"` | **Time zone.** IANA name, e.g. Europe/Berlin |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

Nothing. The plugin only publishes time facts.

## Widgets

Widgets `clock` and `big` (the same widget; `clock.big` is the name in the design): big block-character digits sized to the box (`render/bignum.py`), then the date and zone lines when
there is room; plain text when the box is too small for even the smallest digits. Options:

| Option | Default | Meaning |
|---|---|---|
| `size` | `auto` | `auto`: the largest digits that fit, dropping the seconds (unless `seconds` is set explicitly) when that makes them at least twice as big or lets big digits fit at all; `large`: the largest that fit, seconds kept; `small`: the smallest digits (3 rows on `linux-blocks`/`xterm`, 5 on the stock console) |
| `seconds` | true | show `HH:MM:SS` instead of `HH:MM` |
| `hour_format` | `inherit` | `inherit` (use the source's `hour_format`), `24h` or `12h`. 12h shows `9:05:12 PM`: hours 1-12 without a leading zero (right-aligned in the big digits, so 9:59 -> 10:00 does not jump), `AM`/`PM` as plain text beside the last digit or, when there is no room, on its own line under the digits; no locale involved |
| `pixels` | `auto` | `auto`: on a display in graphics mode whose client supports pixel boxes the clock is drawn as pixels (see below); text displays, the text mirror and `/view` keep the text clock. `off`: always the text clock |
| `date` | true | weekday + date and zone lines under the digits (as many as fit) |
| `style` | `auto` | `digital` / `analog` choose the pixel face (default `digital`; the text clock treats both as `auto`). Text styles: `auto`: filled digits whose strokes grow with the size on `linux-blocks`/`xterm` (`bold`), filled `█` digits on the stock console (`solid`, falling back to box-drawing `line` digits when those do not fit); also `thin` (one-pixel strokes), `line`, `double` |

The stock `linux` console font has only the full block, so there the digits are made of `█` (the 7-bit ASCII
set draws line digits); `linux-blocks` and `xterm` also use `▀ ▄`, which makes the digits half as tall.

## Pixel clock (graphics displays, #157)

With `pixels: auto` a clock box on a graphics-mode display is a pixel box (docs/INTERFACES.md 17.1): the border and title
stay text, the inside is a picture in the display's true-colour format, in the colours of the display's theme (foreground
= slot 15, background = slot 0, seconds and the second hand = cyan slot 6, each through the theme's roles like the text,
so a custom theme's `title`/`background` roles move them too; date lines are the foreground dimmed towards the
background).

- `style: digital` (default): large anti-aliased digits (bundled DejaVu Sans Mono Bold), seconds at half size, `AM`/`PM`
  small above the seconds in 12h, weekday + date and zone lines under the digits when the box is tall enough. Small
  boxes drop the date, then the seconds.
- `style: analog`: round dial with 12 hour ticks (60 minute ticks on a large dial), hour, minute and second hands (no
  second hand with `seconds: false`) and the time (and the date) under the dial when the box is tall enough, or beside
  it in a wide box (at least 1.6 times as wide as tall). Date lines too small to read (under 9 px) are left out.

The picture changes once per second (once per minute with `seconds: false`); only the changed tiles are
sent, within the display's `fps` and `bandwidth` caps. `seconds`, `date` and `hour_format` apply to both faces. The
widget has an `options_schema`, so the page editor offers these options and a write with an unknown value is refused
(in YAML write `pixels: "off"` in quotes; an unquoted `off` is read as false, which the widget also takes as off).

## Request rate

None (no network). Interval 1 s by default.

## 12-hour time

Source option `hour_format` (`24h` default, `12h`): `time` and `time_hm` follow it. `time_24`, `time_12` and `ampm` are
always present. The header clock and the footer's "MUTED until" follow `general.time_format` (`24h` | `12h`, Settings >
General). The key-layer overlays and the client's "DISCONNECTED since" screen stay 24 h.
