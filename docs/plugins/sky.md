# Night sky plugin (`sky`)

![Tonight page](../images/tonight.webp)

The night for one observing site: when it gets dark and for how long, how much of that is without the Moon, where the
Moon and the planets are, Jupiter's moons, and which deep-sky targets are high while it is dark. **No network at all:**
everything is calculated by ttywall (standard library only, no new dependency). Nothing is a problem, ever.

It says nothing about the weather, and nothing here tells anyone it is safe to look at or near the Sun.

## The account to create

None. No service is contacted.

## Your location (secret)

The write-only secret `location` holds the site as `lat,lon` in decimal degrees (for example `45.0,0.0`) or as a
Maidenhead grid square of 4, 6 or 8 characters (for example `JJ00aa`). It is required. It is never published, logged,
returned by the API or shown, and no fact or item carries a coordinate.

**What the wall shows does narrow it down.** Sunset, twilight and meridian times and altitudes depend on where you are:
someone who sees them, or reads the facts, can work out your area. So that they get no further than the area, everything
is calculated for your position rounded to a tenth of a degree (about 10 km; it moves the times by a few seconds). If
that is still too close, give a coarse square or a point some distance away: the times move by a few minutes.

## Request rate

None. The default interval of 1 minute only updates "where is it now"; the night itself is calculated once.

## Widgets

| Widget | Shows |
|---|---|
| `sky.night` | Time to darkness, dark from/to, moon-free hours, the moon, and the night as a one-row bar |
| `sky.targets` | Object, best time, altitude then, hours dark and above `min_altitude`, degrees from the Moon |
| `sky.planets` | Best time, altitude, rise and set; Jupiter's moons as `1`-`4` (Io to Callisto) around `O`, east left. On graphics displays a [picture](#planets-picture) with a bar over the night for every planet; `pixels: off` keeps the text |
| `sky.altitude` | Altitude curves over the night for your targets, the `min_altitude` line and now. On graphics displays a picture with the twilight steps and the Moon; `pixels: off` keeps the text |
| `sky.problems` | The source's items (only the darkness notice) |
| `sky.tonight` | The night in brief: on graphics displays a picture (time to darkness, Moon, the night as a bar, up to six targets), else the text of `sky.night`; `pixels: off` keeps the text |

All draw from 40x8. Each takes `hour_format` (`inherit`, `24h`, `12h`); `sky.altitude` also `max` (curves, 1 to 6);
`sky.planets`, `sky.altitude` and `sky.tonight` take `pixels` (`auto`, `off`).


### Planets picture

The `sky.planets` box as a picture:

![Planets box](../images/planets-box.webp)

Each row has the planet's best time and altitude, its rise and set, and a bar over the night: a thin line while it is
above the horizon, a thick bar while it is above `min_altitude`, bright where it is dark as well, and a dot at the best
time. A planet that is never high enough in the dark is dimmed. The axis, the twilight steps and the line for now are
those of the altitude picture below: the line shows from an hour before sunset to an hour after sunrise. Where there is
room, a strip shows Jupiter's moons as they stand now, east on the left. A narrow box leaves out the rise and set times. A box smaller than 36x8 characters inside its
border keeps the text.

### Altitude picture

The `sky.altitude` box as a picture:

![Altitude box](../images/altitude-box.webp)

The curves are your own targets (else the suggestions with the most hours), at most `max`, as in the text; the Moon is
dashed. The axis runs from an hour before sunset to an hour after sunrise, and the line for now shows only within it,
moving every two minutes. A box smaller than 36x8 characters inside its border keeps the text, as do text displays, the
mirror and `/view`. A line above the chart says when there is no darkness or the data is old.

The `sky.tonight` box as a picture:

![Tonight box](../images/tonight-box.webp)

## The Tonight page

A full-screen planning page for graphics displays (Dashboards > Pages > **New Tonight page**): the time to darkness and
the Moon, the night chart (twilight steps, the Moon, the brightest planet and up to five targets), the sky conditions
hour by hour on the same time axis, and the targets.

```yaml
pages:
  tonight:
    graphics:
      scene: tonight
      source: sky1                # a sky source: required
      conditions: cast1           # optional, a skycast source: cloud, seeing, wind, dew and the "worth it" lane
      satellites: sats1           # optional: the next visible pass as a pill
      space: hazards1             # optional: Kp as a pill when high
      pinned: [M 42, M 45]        # optional: at most 5 curves; default: the first of the source's list
      title: Tonight
      hour_format: inherit        # or 24h, 12h
```

Without `conditions` the lower card is a larger target table that says so. A dew pill appears only when the skycast
source has `dew_warn` set. "Worth it" shows the dark hours within your own skycast limits and names what ends them; it
is not a rating. During the night it names the longest good stretch still ahead, and "was good" once all are over. Text displays, the mirror and `/view` show the sources' own boxes (`sky.night`, `sky.altitude`,
`sky.targets`, and `skycast.hours` when named). The position is never shown.

## Targets

`targets` lists what you want to see. An entry is an id of ttywall's own table (the 110 Messier objects and a few NGC
ones such as `NGC 869`, `NGC 2244`, `NGC 5139`, `NGC 7000`), or your own object:

```yaml
sources:
  - id: sky1
    type: sky
    name: Back garden
    timezone: Europe/London
    location_env: TTYWALL_SKY_LOCATION
    targets:
      - M 42
      - NGC 2244
      - {name: My comet, ra: "10 00 00", dec: "+20 30"}     # ra in hours, dec in degrees, J2000
```

In YAML put `ra` and `dec` in quotes when they are written with colons (`"10:00:00"`), or YAML reads them as one number.

With `suggest` (on by default) bright catalogue objects that are well placed for at least an hour fill the list up to
eight; they are drawn in grey. The table is typed in for this project; no third-party catalogue is bundled.

## Darkness

`dark: astronomical` (default) means the Sun below -18 degrees, `nautical` below -12. A summer night at higher latitudes
may never be astronomically dark: the boxes then say so and use nautical darkness. Where there is neither, or the Sun
does not set, targets have no hours. A night runs from one solar noon to the next; after sunrise the boxes turn to the
coming night.

## What counts as a problem

Nothing: the sky is never `warn` or `crit`, so it never flashes. The only item is opt-in: with `notify_dark_minutes` an
`info` item "dark in N min" appears that long before darkness and goes when it is dark.

## Accuracy

Sun and Moon as in `core/astro.py` (checked against the U.S. Naval Observatory), planets from JPL's approximate orbital
elements (checked against JPL Horizons: within a quarter of a degree, altitudes within 0.2 degrees), Jupiter's moons by
a low-accuracy method (within about half a Jupiter radius). Good for planning, not for pointing a telescope.

## Facts

Times are epoch seconds; an event that does not happen is left out. `sunset`, `civil_end`, `nautical_end`, `astro_end`,
`astro_start`, `nautical_start`, `civil_start`, `sunrise`, `dark_start`, `dark_end`, `dark_hours`, `dark_kind`
(`astronomical`, `nautical`, `none`), `moonfree_hours`, `moonrise`, `moonset`, `moon_lit` (%), `moon_name`, `moon_age`,
`moon_alt`, and the lists `targets`, `planets`, `sky` (what is above the horizon now), `jupiter_moons` (see
`docs/INTERFACES.md`).

## Not included

Cloud and seeing forecasts, a horizon profile for trees and roofs, bright stars and constellation lines, light
pollution maps (`bortle` and `sqm` are numbers you type in, shown as given).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `name` | string | `"Sky"` | **Site name.** Shown on the boxes; do not put the place's coordinates here |
| `timezone` | string |  | **Time zone of the site.** Times are shown in this zone; empty: the server's |
| `hour_format` | `24h` / `12h` | `"24h"` | **Hours.** |
| `dark` | `astronomical` / `nautical` | `"astronomical"` | **What counts as dark.** The sun below -18 or -12 degrees; a summer night without astronomical darkness falls back to nautical |
| `min_altitude` | number | `30` | **Lowest useful altitude.** (deg) |
| `targets` | list of rows |  | **Targets.** A catalogue id (M 42, NGC 7000) alone, or your own name with ra (hours) and dec (degrees), J2000 |
| `suggest` | boolean | `true` | **Suggest targets.** Add bright, well-placed Messier and NGC objects up to 8 targets |
| `planets` | boolean | `true` | **Planets (Mercury to Saturn).** |
| `outer_planets` | boolean | `false` | **Uranus and Neptune.** |
| `bortle` | integer |  | **Bortle class of the sky.** Your own estimate, shown as given |
| `sqm` | number |  | **Sky quality (mag/arcsec2).** Your own reading, shown as given |
| `notify_dark_minutes` | integer |  | **Announce darkness ahead.** An info item this many minutes before it gets dark; unset: none (min) |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | Your position as 'lat,lon' or a grid square (locator, such as JJ00aa), needed for every time and altitude. Never published, logged or shown; the times and altitudes do narrow it down | `location_file: /path` or `location_env: VARIABLE` |
<!-- END GENERATED:options -->
