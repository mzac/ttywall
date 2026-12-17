# Clock plugin (`clock`)

Time and date in a time zone, as facts, with a `clock` widget (time, date, zone). No source is contacted, so there is nothing to authorise and nothing can be a problem. Publishes every second.

## The account to create

None: this plugin reads nothing from outside ttywall.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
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
| `date` | true | weekday + date and zone lines under the digits (as many as fit) |

The stock `linux` console font has only the full block, so there the digits are made of `█` (and `#` in the ASCII
set); `linux-blocks` and `xterm` also use `▀ ▄`, which makes the digits half as tall.

## Request rate

None (no network). Interval 1 s by default.
