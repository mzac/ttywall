# Clock plugin (`clock`)

Time and date in a time zone, as facts, with a `clock` widget (time, date, zone). No source is contacted, so there is nothing to authorise and nothing can be a problem. Publishes every second.

## The account to create

None: this plugin reads nothing from outside ttywall.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `timezone` | string |  |  |

`*` required. Common to every plugin: `id`, `interval`, `verify`, `ca_file`.
<!-- END GENERATED:options -->

## What counts as a problem

Nothing. The plugin only publishes time facts.

## Widgets

Widget `clock`: option `seconds` (default true).

## Request rate

None (no network). Interval 1 s by default.
