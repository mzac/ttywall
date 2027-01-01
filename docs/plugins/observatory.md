# Observatory plugin (`observatory`)

![Observatory page](../images/observatory.webp)

Shows the state of a telescope setup as its own software reports it: mount, guiding, camera, focuser, filter wheel,
rotator, dome or roof, safety monitor, weather sensors and switches. Two adapters: **ASCOM Alpaca** (HTTP) and the
**PHD2 event server** (guiding). **Watch only**: Alpaca is asked with `GET` and nothing else (in Alpaca every action
and every set is a `PUT`), and ttywall never writes a byte to PHD2. No command can be sent to any device.

**This is not a safety system.** A wall display must never be what closes a roof or protects a telescope: the
network, the server or the display may be down exactly when it matters. "Safe" only repeats what your own safety
monitor says. Nothing here says it is safe to look at or near the Sun.

## The account to create

None at PHD2, and Alpaca defines none. Some Alpaca servers add HTTP basic authentication: then enter the user and
password (stored write-only).

**Alpaca and PHD2 have no authentication of their own, so anything on that network can already command the
telescope. Keep them on a trusted network** and never expose their ports to the internet.

- Alpaca: give the server's address (`http://192.0.2.10:11111`). The port differs from product to product. There is
  no discovery broadcast: type the host.
- Windows drivers (ASCOM COM) are reachable through **ASCOM Remote**, which presents them as an Alpaca server.
- PHD2: enable **Tools > Enable Server**; the event server listens on TCP 4400 (4401 for a second instance).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `alpaca_url` | string (uri) |  | **Alpaca server URL.** For example http://192.0.2.10:11111. Empty: no Alpaca devices |
| `devices` | list of rows |  | **Devices.** Which devices to show, in this order. Empty: all the server lists |
| `phd2_host` | string |  | **PHD2 host.** The machine PHD2 runs on. Empty: no guiding |
| `phd2_port` | integer | `4400` | **PHD2 port.** *Advanced.* |
| `pixel_scale` | number |  | **Guide camera pixel scale.** Arc seconds per pixel. Empty: guiding errors are shown in pixels (arcsec/px) |
| `rms_window` | integer | `600` | **Guiding window.** The last so many seconds make the RMS, the graph and the counts (s) *Advanced.* |
| `unsafe` | `off` / `info` / `warn` / `crit` | `"off"` | **Not safe.** The safety monitor reports not safe (or cannot be read) |
| `guide_warn` | number |  | **Guiding warning.** Total RMS at or above this (needs the pixel scale) (arcsec) |
| `guide_crit` | number |  | **Guiding critical.** Total RMS at or above this (needs the pixel scale) (arcsec) |
| `star_lost` | integer |  | **Guide star lost.** Warning when the star has been lost this long (s) |
| `cooler_warn` | number |  | **Cooler power warning.** Camera cooler power at or above this (%) |
| `temp_delta_warn` | number |  | **Sensor temperature warning.** Sensor this far from its set point while the cooler is on (C) |
| `roof_open_by_day` | `off` / `info` / `warn` / `crit` | `"off"` | **Roof open by day.** Dome shutter or roof open during the day hours |
| `not_tracking_while_guiding` | `off` / `info` / `warn` / `crit` | `"off"` | **Not tracking while guiding.** PHD2 guides but the mount says it is not tracking |
| `flip_minutes` | integer |  | **Meridian notice.** An information item this many minutes before the meridian (min) |
| `day_hours` | string | `"07:00-18:00"` | **Day hours.** When an open roof counts as open by day, HH:MM-HH:MM *Advanced.* |
| `timezone` | string | `"UTC"` | **Time zone.** Time zone of the day hours *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `alpaca_user` | User name, for an Alpaca server behind HTTP basic auth (optional) | `alpaca_user_file: /path` or `alpaca_user_env: VARIABLE` |
| `alpaca_password` | Password of that user (optional) | `alpaca_password_file: /path` or `alpaca_password_env: VARIABLE` |
<!-- END GENERATED:options -->

Give an Alpaca URL, a PHD2 host, or both. `devices` limits and orders what is shown and can name each device; empty
means all the server lists (`/management/v1/configureddevices`, at most 16). The names you give are shown by `equipment`. A second device of a type
gets the prefix `camera2`, `focuser2` and so on; only the first telescope and the first observing-conditions device
are read into `mount.*` and `conditions.*`. If the Alpaca server refuses the user name or password, the whole source is `auth_failed`, guiding included, until that is corrected (repeating a refused login could lock it).

```yaml
plugins:
  - id: obs
    type: observatory
    alpaca_url: http://192.0.2.10:11111
    phd2_host: 192.0.2.10
    pixel_scale: 1.9
    unsafe: crit
    guide_warn: 1.0
```

## What counts as a problem

Nothing, until you set a limit: a parked telescope by day is normal and stays quiet. The one exception is an adapter
that cannot be reached while the other can (grey `unknown`); when nothing can be reached the source itself fails.
PHD2 not running counts as unreachable, so leave `phd2_host` empty if you start PHD2 only now and then and do not
want to see that.

| Option | Condition | Severity |
|---|---|---|
| `unsafe` | the safety monitor says not safe; `unknown` when it cannot be read | as chosen |
| `guide_warn`, `guide_crit` | total guiding RMS at or above the limit, while guiding (needs `pixel_scale`) | warning, critical |
| `star_lost` | the guide star has been lost for so many seconds | warning |
| `cooler_warn` | camera cooler power at or above the percentage | warning |
| `temp_delta_warn` | sensor further than this from the set point while the cooler is on | warning |
| `roof_open_by_day` | shutter open or opening during `day_hours` in `timezone` (clock hours, not the Sun) | as chosen |
| `not_tracking_while_guiding` | PHD2 guides while the mount says it is not tracking | as chosen |
| `flip_minutes` | the target reaches the meridian within so many minutes | information |

## The meridian and your position

The telescope's site members (latitude, longitude, elevation) and its sidereal time are **never read**. The time to
the meridian is worked out from the mount's altitude, azimuth and declination and from which way they move while it
tracks, so it appears a few reads after tracking starts and is not shown for a mount that is stopped or within a
degree of the celestial pole. It is a hint, **not the mount's own flip plan**: your mount or capture software decides
when it flips.

The coordinates and the meridian time on the wall, together with the clock, let a reader who knows astronomy work
out roughly where the telescope stands, as a photograph of any planetarium screen would. If that matters, do not put
the `status` box on a display that visitors see.

## Widgets

| Widget | Shows |
|---|---|
| `status` | mount state in large letters, target RA and Dec, altitude and azimuth, pier side, time to the meridian |
| `pointing` | a polar sky plot (horizon, rings at 30 and 60 degrees) with a mark where the telescope points; on graphics displays a [picture](#boxes-as-pictures) |
| `guiding` | total RMS in big digits, RA and Dec, a graph of the window (RA and Dec are different marks), "star lost"; on graphics displays a [picture](#boxes-as-pictures) |
| `equipment` | safety, camera, focuser, filter, rotator, roof or dome, cover, switches |
| `conditions` | the values of the observing-conditions device |
| `problems` | the items above that are warnings or critical |

Facts for `value` and `template` boxes are flat keys such as `mount.state`, `mount.meridian_in_s`,
`guide.rms_total`, `camera.ccd_temperature`, `focuser.position`, `filter.name`, `dome.shutter`, `safe`,
`conditions.cloudcover`, `switches.values`. Sequence progress and frame statistics are not available from these two
adapters and are absent.

## Boxes as pictures

On a graphics display `guiding` is the page's guiding card and `pointing` the sky chart with the time to the meridian.
`pixels: off` keeps the text, as do text displays, the mirror, `/view` and boxes smaller than 36x10 (`guiding`) or
30x10 (`pointing`) characters inside their border.

![Guiding box](../images/guiding-box.webp)

![Pointing box](../images/pointing-box.webp)

`pointing` takes `east` (`left`, the default: the sky as you look up; `right`: as a map), `stars` (bright stars on the
picture, drawn while the mount tracks), `hour_format` and `pixels`; `guiding` takes `pixels`. A box reads its own source
only: the planets, the Moon and the name of the nearest object are on the [page](#graphics-page), with `sky`.

## Guiding numbers

RMS is the standard deviation of PHD2's raw RA and Dec distances over `rms_window` seconds, without the frames of a
dither and its settling. Without `pixel_scale` they are in pixels: PHD2 would have to be asked for the scale, and
ttywall asks it nothing. "Lost" counts the guide frames without a star, so one long loss counts several. History and counts start when ttywall connects.

## Request rate

Alpaca: the telescope every `interval` (default 5 s: 10 `GET`s, one after the other), everything else every 30 s (one
`GET` per value). PHD2: one TCP connection, listening; it is opened again after 5 minutes of silence (90 s while
guiding).

## Graphics page

A page with `graphics: {scene: observatory}` is a full-screen picture for graphics displays; text displays, the mirror
and `/view` show the `status`, `guiding` and `equipment` boxes instead (when the page has no `boxes` of its own), with
`sky` also that source's `altitude` curves. It is
**read only**: nothing on it, and no key, acts on any equipment.

In the web interface: **Pages > New page > Observatory page**. In YAML:

```yaml
pages:
  scope:
    boxes: []
    graphics:
      scene: observatory
      source: obs        # the id of an observatory source
      sky: sky1          # optional: a sky source (planets, Moon, the name of what the telescope points at)
      title: "Dome"      # optional
      east: left         # left: the sky as you look up; right: as the satellites page
      stars: true        # bright stars on the sky chart
      alerts: true       # coloured border while there is a problem
      # tz and hour_format as on the other pages
```

- **Telescope**: altitude (or the target's name when a source publishes one), azimuth, RA and Dec, the time to the
  meridian, and a sky chart with the spot the telescope points at. While the mount tracks, the chart also gets bright
  stars, the path behind (dim) and the path ahead (dashed) with a mark on the meridian.
- **With a [`sky`](sky.md) source** (`sky`, optional): the chart also shows the Moon (a disc in a ring) and the
  planets (diamonds), each with its name. While the mount tracks and no source publishes a target name, the object of
  the sky source's list (its targets, the planets, the Moon) within 1 degree (the Moon 1.5) of where the telescope
  points gives the card its name. It needs the mount's right ascension and declination; without data from the sky source
  the card says so and shows none of this. The planets and the Moon are placed for the sky source's `location`.
- **Guiding**: total, RA and Dec RMS and the graph of the last minutes at a fixed scale of plus or minus 2. RA is a
  thick line, Dec a thin one. Without PHD2 the card says that no guider is connected.
- **Equipment**: a tile for each thing the source has, nothing for what it does not have.
- A card or tile is coloured only for an item of the source, so set the limits under
  [What counts as a problem](#what-counts-as-a-problem) to be warned.

**The chart and your position.** No position is configured or read. The chart's stars are placed from one pointing of
the tracking mount (hour angle, declination, altitude, azimuth), which tells how the sky is tilted where the telescope
stands; this is kept in memory only. The picture therefore shows the sky of roughly your latitude, as the coordinates
and the clock already do. `stars: false` leaves the stars out; the path of the target still shows its shape.

**Sequence and last frame.** Alpaca and PHD2 know neither, so those cards are not there and the others are larger. The
page shows them when a source publishes `sequence.*` and `frame.*` facts (a later N.I.N.A. adapter); the picture at
the top of this page has both.

## A manual check with the simulator

Not part of CI. The official [ASCOM Alpaca Simulators](https://github.com/ASCOMInitiative/ASCOM.Alpaca.Simulators)
run on Linux x64 and aarch64 (release downloads, or build the repository's Dockerfile). Start them on a trusted
machine, add a source with `alpaca_url: http://192.0.2.10:32323` (use the port the simulator prints), press Test,
then open a page with the `status` and `equipment` widgets and change the simulated devices in the simulator's own
web page. PHD2 can be tried with its built-in camera and mount simulators.
