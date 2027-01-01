# The day as a picture

A page that paints the day from the wall's own data: one stroke every five minutes around a ring. No source outside
the wall is asked for anything. Graphics displays get the picture; text displays get the incident timeline of the day
and the day's values as big numbers.

![Today being painted, yesterday finished and the days before (invented data, invented place)](images/daypicture.webp)

## How to read it

Midnight is at the bottom, 06 on the left, noon at the top, 18 on the right.

| Part of the stroke | Means |
|---|---|
| Colour | Light of the sky from the sun's height (night, twilight, low sun, day); cloud turns it grey |
| Length | Temperature outside, on a fixed scale (`temp_min` to `temp_max`, -10 to 35 °C), the same all year |
| Bend | Wind: upright in a calm, bent over in a gale |
| Dots beyond the tip | Rain (blue), snow below 0.5 °C (white), stars on clear nights |
| Yellow bar inside | Power from the sun (`power_max`, 7 kW, is the longest bar) |
| Line inside | What the house used, on the same scale |
| Arc on the ring | A source that had a warning, a critical problem or no data, for as long as it lasted |
| White bead | A message was posted (its text is not kept) |
| Hollow grey stub | Nothing was known for these five minutes: never a guess |

The same data always gives the same picture. A clock that goes forward leaves the missing hour empty.

## Set it up

New page, "The day as a picture", or in YAML:

```yaml
pages:
  day:
    graphics:
      scene: daypicture
      source: weather                 # the source of the outside air
      inputs:                         # optional: <source>.<fact> per role
        solar: roof.pv_w
        load: roof.load_w
```

| Option | Default | |
|---|---|---|
| `source` | required | A weather source or station. Temperature, wind, cloud and rain come from it |
| `inputs` | none | Per role (`temperature`, `wind`, `cloud`, `rain`, `solar`, `load`) another `<source>.<fact>`. A fact ending in `_w` is read as watts, others as kW |
| `keep_days` | 6 | Days kept beside today, 1 to 7 |
| `day` | 0 | 0: today with the days before. 1 to 7: that many days ago, alone and large, with its numbers and incidents |
| `temp_min`, `temp_max` | -10, 35 | Temperature of the shortest and longest stroke, in °C |
| `power_max` | 7 | Power of the longest bar inside, in kW |
| `tz`, `hour_format`, `title`, `alerts` | server | As on the other pages |

A role whose source has nothing to give is left out: without an energy source the ring is empty inside, without cloud
cover the colours stay clear. The colour of the sky needs the place of the source: `weather`, `metno` and `nws` know it
from their `location`, `weatherflow` from its options or its cloud station. It is held in memory only and never shown.
Without it the strokes have one blue, greyed by cloud.

## What is recorded

While a page of this scene is configured, ttywall keeps the five-minute means of those values, and the times at which
messages were posted, in its runtime state, for `keep_days` days (a few kilobytes a day). Values are taken only while
their source is fresh. Recording starts when the page is added: earlier hours are grey stubs. Another `source`, `tz` or `inputs` starts a new
record, and at most four different ones are recorded at a time. The incidents come from
the [incident history](INTERFACES.md) ttywall keeps anyway.
