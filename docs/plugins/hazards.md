# Hazards plugin (`hazards`)

Earthquakes near you and space weather on the wall, from two public feeds: the
[USGS earthquake GeoJSON summary feeds](https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php) and the
[NOAA Space Weather Prediction Center](https://www.swpc.noaa.gov/) JSON products. Useful for anyone who cares about
quakes, or about radio, GPS and ADS-B conditions (the Kp index, geomagnetic storms, radio blackouts).

**Nothing is a problem by default.** Quakes and space-weather values are shown as `ok` rows until you set a
threshold (`warn_magnitude`, `warn_kp`, `warn_scale`, ...): a wall that cried wolf about every M4 on the other side of
your continent would be ignored.

Optionally (`gdacs: true`) also floods, tropical cyclones and volcanoes from
[GDACS](https://www.gdacs.org/).

Read-only: only `GET` requests. No key, no account.

## The account to create

None. The ttywall host must reach `https://earthquake.usgs.gov` (quakes) and `https://services.swpc.noaa.gov` (space
weather), or the mirrors in `usgs_url` / `swpc_url`. A 401/403 is an ordinary failure, never `auth failed`.

## Your location (secret)

The write-only secret `location` holds your position as `lat,lon` in decimal degrees (for example `47.5,8.2`) or as a
Maidenhead grid square (locator) of 4, 6 or 8 characters (for example `JJ00aa`), which means its centre. It is
used for one thing: to keep quakes within `radius_km` and to show their distance. It is never published, logged,
returned by the API or shown. Rows carry the distance **rounded to 5 km** and no bearing and no coordinate. Without
the secret (or with `radius_km: 0`) quakes are worldwide and have no distance. A malformed value makes the source fail
with a message that does not quote it. Note that the distances of several quakes, together with their public
epicentres, narrow your position down to roughly the rounding: if the wall can be seen by people who should not know
where it is, leave the secret out or keep `radius_km` large.

## Earthquake map (graphics page)

A full-screen page with a map of one region, a mark for each quake and the newest ones listed below
(`graphics: {scene: quakes, source: <id>, region: europe}`; in the web interface **Pages > New page > Earthquake map**).

![Earthquake map](../images/quakes.webp)

Mark size grows with magnitude, older marks are fainter, and a quake at `warn_magnitude` / `crit_magnitude` is an
amber triangle / a red octagon. Regions (`region`, default `world`): `world`, `pacific`, `north-america`,
`south-america`, `europe`, `africa`, `west-asia`, `east-asia`, `southeast-asia`, `oceania`, `alaska`. Other page
options: `title`, `tz`, `hour_format`, `alerts`. Text displays show the `region` widget with the same region.

The map takes every quake of the USGS feed from `min_magnitude` up (at most 300, the strongest), **whatever
`radius_km` and your location are**, and shows no distance. The region is what you choose on the page; it is never
derived from the `location` secret, and nothing marks or centres on it.

What somebody looking at the wall can still infer: the region you chose (which says something about what you care
about), and, from the page's alert border, that some problem exists. That border and the problem count are the
display's usual ones: with `warn_magnitude` set and a location secret, they come on only for quakes within
`radius_km`, so a viewer who sees the border come on for one mark and not for another learns roughly which part of
the map you are in. Use `alerts: false` on the page, or no thresholds, where that matters.

## Request rate

Default interval 5 minutes (the USGS feeds update about once a minute). A poll makes one request for quakes and three
for space weather (Kp index, scales, alerts; the alerts request is skipped with `alert_hours: 0`).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `quakes` | boolean | `true` | **Earthquakes (USGS).** |
| `space` | boolean | `true` | **Space weather (NOAA SWPC).** |
| `min_magnitude` | number | `4.0` | **Smallest magnitude.** Quakes below this are not listed |
| `radius_km` | integer | `500` | **Radius.** Only quakes this close to the location secret; 0 or no location = worldwide (km) |
| `warn_magnitude` | number |  | **Warn from magnitude.** Unset: no quake is ever a problem |
| `crit_magnitude` | number |  | **Critical from magnitude.** |
| `warn_kp` | number |  | **Warn from Kp.** Unset: the Kp index is never a problem (Kp 5 is a G1 storm) |
| `crit_kp` | number |  | **Critical from Kp.** |
| `warn_scale` | integer |  | **Warn from NOAA scale.** G (geomagnetic), R (radio blackout) or S (radiation) level now in force, 1 to 5. Unset: never a problem |
| `crit_scale` | integer |  | **Critical from NOAA scale.** |
| `alert_hours` | integer | `12` | **Show SWPC alerts of the last.** 0 shows none (hours) |
| `alert_severity` | `ok` / `info` / `warn` / `crit` | `"ok"` | **Severity of a SWPC alert.** |
| `feed` | `significant` / `4.5` / `2.5` / `1.0` / `all` | `"2.5"` | **USGS feed.** Minimum magnitude class of the USGS summary feed (or 'significant'); keep it at or below the smallest magnitude you want *Advanced.* |
| `period` | `hour` / `day` / `week` | `"day"` | **USGS period.** How far back the feed reaches *Advanced.* |
| `max_quakes` | integer | `20` | **Most quakes listed.** *Advanced.* |
| `usgs_url` | string (uri) | `"https://earthquake.usgs.gov"` | **USGS URL.** Change only for a mirror or a test server *Advanced.* |
| `swpc_url` | string (uri) | `"https://services.swpc.noaa.gov"` | **SWPC URL.** Change only for a mirror or a test server *Advanced.* |
| `gdacs` | boolean | `false` | **Disasters (GDACS).** Floods, tropical cyclones and volcanoes from GDACS (UN / European Commission) |
| `gdacs_min_level` | `green` / `orange` / `red` | `"orange"` | **Lowest GDACS alert level.** green lists many small floods |
| `warn_gdacs_level` | `green` / `orange` / `red` |  | **Warn from GDACS level.** Unset: no disaster is ever a problem |
| `crit_gdacs_level` | `green` / `orange` / `red` |  | **Critical from GDACS level.** |
| `gdacs_radius_km` | integer | `0` | **Disaster radius.** Only events whose centre is this close to the location secret; 0 or no location = worldwide (km) |
| `gdacs_days` | integer | `3` | **Keep ended events for.** Current events are always listed (days) |
| `gdacs_floods` | boolean | `true` | **Floods.** *Advanced.* |
| `gdacs_cyclones` | boolean | `true` | **Tropical cyclones.** *Advanced.* |
| `gdacs_volcanoes` | boolean | `true` | **Volcanoes.** *Advanced.* |
| `gdacs_url` | string (uri) | `"https://www.gdacs.org"` | **GDACS URL.** Change only for a mirror or a test server *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | Your position as 'lat,lon' or a grid square (locator, such as JJ00aa), used only to filter quakes (and disasters) by distance and to show the distance (never published, logged or shown). Without it quakes are worldwide, without a distance | `location_file: /path` or `location_env: VARIABLE` |
<!-- END GENERATED:options -->

Choose `feed` at or below `min_magnitude`: the `2.5` feed cannot contain a quake of magnitude 2.0. `significant`
is USGS' own selection (large or widely felt) and ignores `min_magnitude` for what USGS leaves out. Only events of
type `earthquake` are listed (quarry blasts and explosions are not).

## Floods, cyclones and volcanoes (GDACS)

Off by default. With `gdacs: true` one more request per poll,
`GET <gdacs_url>/gdacsapi/api/events/geteventlist/SEARCH`, asks for the chosen types (`gdacs_floods`,
`gdacs_cyclones`, `gdacs_volcanoes`) of at least `gdacs_min_level` (default `orange`) that are current or ended within
`gdacs_days` (it asks for at least the last 7 days, because a current event can go days without a new bulletin). The request holds no position: your `location` is only used here, on your machine, for the distance to the
event's centre point (rounded to **50 km**) and for `gdacs_radius_km`. An event can reach far from its centre, so keep
the radius generous. GDACS returns at most 100 events per request, so `green` with a long `gdacs_days` may be cut off;
at most `max_quakes` are listed.

Nothing is a problem until `warn_gdacs_level` or `crit_gdacs_level` is set.

**Terms and attribution.** GDACS is a framework of the United Nations and the European Commission. Its
[disclaimer and terms of use](https://www.gdacs.org/About/termofuse.aspx) say the data is automatic and indicative, has
no warranty, and must not be used for decisions without confirmation from the responsible authority. European Union
content is reusable under CC BY 4.0 with credit (the
[Commission's legal notice](https://commission.europa.eu/legal-notice_en#copyright-notice)); the `disasters` widget
credits GDACS. If you show the events in another way, credit it yourself. With `gdacs` on, the other boxes of the source (problems) and the details view (`i`) carry the GDACS credit too; the earthquake and space weather boxes do not. Do not rely on a wall display for your safety.

## What counts as a problem

| Condition | Severity |
|---|---|
| A quake in range with magnitude from `warn_magnitude` / `crit_magnitude` | warn / crit |
| The latest Kp index from `warn_kp` / `crit_kp` (Kp 5 is a G1 storm, Kp 9 a G5) | warn / crit |
| A NOAA scale in force now (G geomagnetic storm, R radio blackout, S radiation storm) at `warn_scale` / `crit_scale` or above | warn / crit |
| A SWPC alert issued within `alert_hours` | `alert_severity` (default `ok`) |
| A GDACS event at `warn_gdacs_level` / `crit_gdacs_level` or above | warn / crit |
| One of the feeds cannot be read (the others can) | a grey `unknown` row named after it; all failing makes the source `failed` |

A quake row clears when the event leaves the feed's period (`period`, default one day); the Kp and scale rows clear when
the values fall below the thresholds. Text from the feeds (place names, alert titles) is untrusted and reduced to
printable ASCII.

## Widgets

| Widget | Shows |
|---|---|
| `quakes` | Magnitude, distance, age and place of the quakes in range, newest first. Renders from 32x4; narrow widths drop the distance and place. Option `max` (1-100) limits the rows |
| `region` | Magnitude, age and place of the quakes of a map region, newest first, without distances and not limited by `radius_km`: the text version of the map page. Options `region`, `max` |
| `space` | The Kp index as a 0-9 bar, the G/R/S scales now in force with their text, and the recent SWPC alerts. Renders from 32x4. On graphics displays that support pixel boxes it is a picture (below; option `pixels`: `auto` or `off`) |
| `disasters` | GDACS events: alert level, type, distance, age and name, highest level first, with the GDACS credit on the last line. Option `max` |
| `problems` | The warn/crit rows only, worst first |

### The space weather box as a picture

![Space weather box](../images/space-box.webp)

On a graphics display the `space` box shows the planetary Kp index large, with a word (quiet, unsettled, active, or the
G storm level) and a 0-9 meter with the G1-G5 marks; the G, R and S levels in force as three badges with NOAA's word;
and the newest SWPC alerts with their age, as many as fit, their titles shortened. The data is NOAA SWPC's, credited
in the picture. Amber and red marks come only from your thresholds, as in the text; a level above zero without one is
tinted with its colour on the scale. A value that is not there says so, and a source that is stale or failed shows
only that. The text version stays on text displays, in the text mirror and `/view`, with `pixels: off`, and in a box
under 48x9 characters inside the border.

Facts (for value widgets and rules): `quakes` (count in range), `quake_max_mag`, `quake_latest_mag`, `quake_latest_at`
(epoch), `quake_nearest_km`, `kp`, `kp_at`, `g`, `r`, `s` (scale levels 0-5), `alerts`, and with `gdacs`: `disasters`,
`disasters_red`, `disaster_nearest_km`. For the map page: `map_quakes` (`[lat, lon, magnitude, epoch, level, place]`,
epicentres to 0.1 degree), `map_period`, `map_min_magnitude`; they are public feed data and do not depend on your
location.
