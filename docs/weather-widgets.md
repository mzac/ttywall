# Weather widgets and the history graph (text versions)

Five core widgets for weather facts and for any time series. They work with every source that publishes the facts
(the [`weatherflow`](plugins/weatherflow.md) and [`weather`](plugins/weather.md) sources do) or the series (plugin API
1.8, see [graph.md](graph.md)); the box says which source with `source`. They draw in text (block elements, from 40x8).
Pixel versions for graphics displays are separate work.

| Widget | Shows | Minimum size |
|---|---|---|
| `wind` | A ring of 16 compass points with the from-direction marked `@`, the speed in the middle; `avg`, `gust`, `lull` with unit, Beaufort force, the 10 minute spread of directions | 24x9 (below that, lines of text) |
| `trend` | Pressure with its 3 hour change and a word (`steady`, `rising`, `falling rapidly`), or rain; a 24 h graph | 24x5 |
| `suntimes` | Sunrise, sunset, daylight length and a day bar with the sun at its time | 24x3 |
| `forecast` | A strip of days (or hours): condition, high/low with unit, chance and amount of rain | 36x5 |
| `history` | Up to six rows on one shared time axis, 24 h by default | 30x6 |

## The rules they follow

- Every number carries its unit and statistic (`avg 14.2 km/h`, `gust 19.1 km/h`, `Δ3h +2.1 hPa/3h`).
- The data age is on the widget (`obs 14:52, 6 s`). When the source is stale, or older than `stale` seconds (default 600,
  forecast 3 h), the numbers become `---` in dim and the line says `STALE`. Very small boxes may leave the age line out.
- Colour only means a threshold: amber or red from a configured `thresholds: {warn, crit}`, or for wind from Beaufort 8
  (gale) and 10. Everything else is neutral; unknown or missing is grey. Structure (the spread of wind directions) is cyan.
- Fixed scales: give `min` and `max` on a row and the graph never moves. Without them the range snaps to round
  numbers (pressure in hPa snaps to 5). Time runs left to right and the right edge is now (`now`), so data that
  stopped coming moves left; hour labels every 3 h (local time).
- Min and max come with their times: `max 18.4 @13:12  min 6.1 @05:47`. Derived values are marked (`Δ3h`).
- Colour is never the only carrier: the words (`CALM`, `Gentle breeze`, `rising`) are always there.

## Options

All widgets: `source`, `stale`. The page editor shows a form generated from the options.

- `wind`: `speed`, `gust`, `lull`, `dir`, `spread` (fact keys; defaults `wind`, `wind_gust`, `wind_lull`, `wind_dir`,
  `wind_dir_hist`), `unit` (default fact `wind_unit`), `average` (the name of the statistic, default `avg`),
  `thresholds`. Under 1 kt the widget says `CALM` and hides the direction.
- `trend`: `kind` (`pressure` | `rain`), `value`, `fact`, `series`, `unit`, `unit_fact`, `delta`, `hours` (as for `history`), `min`, `max`,
  `digits` (default 1, 2 for `inHg` and `in`), `label`.
- `suntimes`: `sunrise`, `sunset` (fact keys; epoch seconds, ISO time or `HH:MM`), or `latitude` and `longitude` to
  compute them here (about a minute accurate, polar day and night are said so).
- `forecast`: `mode` (`daily` | `hourly`), `count`, `step` (hourly: hours between columns). Reads the `daily` / `hourly`
  facts of the `weather` source.
- `history`: `hours` (1 to 168; default 24, or the source's `history_hours` when every row reads a list fact), `rows`, each with `label`, `series` (name of a published series) or `fact` (a list fact
  of evenly spaced values ending now, as the `*_history` facts of `weatherflow`, with `step` seconds between points),
  `value` (fact with the current value), `unit` / `unit_fact`, `min`, `max`, `digits`, `style` (`area` | `line`),
  `thresholds`, `source` (per row).

```yaml
pages:
  weather:
    grid: {cols: 12, rows: 12}
    boxes:
      - {widget: wind, at: [0, 0, 5, 6], options: {source: station}}
      - {widget: trend, at: [5, 0, 7, 3], options: {source: station}}
      - {widget: history, at: [0, 6, 12, 6], options: {source: station, rows: [
          {label: Temperature, fact: temp_history, value: temperature, unit_fact: temp_unit},
          {label: Pressure, fact: pressure_history, value: pressure, unit_fact: pressure_unit, min: 990, max: 1030}]}}
```

The box border follows the problems of the sources read, like a `value` box.
