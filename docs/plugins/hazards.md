# Hazards plugin (`hazards`)

Earthquakes near you and space weather on the wall, from two public feeds: the
[USGS earthquake GeoJSON summary feeds](https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php) and the
[NOAA Space Weather Prediction Center](https://www.swpc.noaa.gov/) JSON products. Useful for anyone who cares about
quakes, or about radio, GPS and ADS-B conditions (the Kp index, geomagnetic storms, radio blackouts).

**Nothing is a problem by default.** Quakes and space-weather values are shown as `ok` rows until you set a
threshold (`warn_magnitude`, `warn_kp`, `warn_scale`, ...): a wall that cried wolf about every M4 on the other side of
your continent would be ignored.

Read-only: only `GET` requests to the two services. No key, no account.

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

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `location` | Your position as 'lat,lon' or a grid square (locator, such as JJ00aa), used only to filter quakes by distance and to show the distance (never published, logged or shown). Without it quakes are worldwide, without a distance | `location_file: /path` or `location_env: VARIABLE` |
<!-- END GENERATED:options -->

Choose `feed` at or below `min_magnitude`: the `2.5` feed cannot contain a quake of magnitude 2.0. `significant`
is USGS' own selection (large or widely felt) and ignores `min_magnitude` for what USGS leaves out. Only events of
type `earthquake` are listed (quarry blasts and explosions are not).

## What counts as a problem

| Condition | Severity |
|---|---|
| A quake in range with magnitude from `warn_magnitude` / `crit_magnitude` | warn / crit |
| The latest Kp index from `warn_kp` / `crit_kp` (Kp 5 is a G1 storm, Kp 9 a G5) | warn / crit |
| A NOAA scale in force now (G geomagnetic storm, R radio blackout, S radiation storm) at `warn_scale` / `crit_scale` or above | warn / crit |
| A SWPC alert issued within `alert_hours` | `alert_severity` (default `ok`) |
| One of the feeds cannot be read (the others can) | a grey `unknown` row named after it; all failing makes the source `failed` |

A quake row clears when the event leaves the feed's period (`period`, default one day); the Kp and scale rows clear when
the values fall below the thresholds. Text from the feeds (place names, alert titles) is untrusted and reduced to
printable ASCII.

## Widgets

| Widget | Shows |
|---|---|
| `quakes` | Magnitude, distance, age and place of the quakes in range, newest first. Renders from 32x4; narrow widths drop the distance and place. Option `max` (1-100) limits the rows |
| `space` | The Kp index as a 0-9 bar, the G/R/S scales now in force with their text, and the recent SWPC alerts. Renders from 32x4; no options |
| `problems` | The warn/crit rows only, worst first |

Facts (for value widgets and rules): `quakes` (count in range), `quake_max_mag`, `quake_latest_mag`, `quake_latest_at`
(epoch), `quake_nearest_km`, `kp`, `kp_at`, `g`, `r`, `s` (scale levels 0-5), `alerts`.

Not built yet: a region map of the quakes (waits for the raster helper of #103) and the optional GDACS feed.
