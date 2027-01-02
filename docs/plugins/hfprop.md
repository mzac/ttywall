# HF propagation plugin (`hfprop`)

![HF propagation page](../images/hfprop.webp)

The classic shack panel: solar flux, sunspots, A and K index, X-ray class, solar wind, Bz and the calculated day and
night conditions of the HF band groups (80m-40m, 30m-20m, 17m-15m, 12m-10m), from the public
[HAMQSL solar feed](https://www.hamqsl.com/solar.html) (N0NBH). Credit goes to HAMQSL.com; the widgets carry it as a footer.

Read-only and receive-only: one `GET` of `/solarxml.php` (and, with `swpc: true`, of five public NOAA SWPC files,
[below](#noaa-swpc-extras)). No key, no account, **no callsign and no locator**: nothing
personal is read, stored or sent. Documents with a DOCTYPE or entity declaration are refused.

**Nothing is a problem by default.** Rows are `ok` until you set `warn_kp` / `crit_kp` or `warn_xray` / `crit_xray`.

The source states the credit "HAMQSL.com": boxes that do not already print it carry it on their bottom line when it fits, and the details view (`i`) always shows it.

## The account to create

None. The ttywall host must reach `https://www.hamqsl.com` (or the mirror in `url`). A 401/403 is an ordinary failure,
never `auth failed`.

```yaml
sources:
  - id: hfprop
    type: hfprop
    warn_kp: 5        # optional: K 5 (a G1 storm) and up is a warning
    warn_xray: M5     # optional: an R2 radio blackout and up is a warning
    crit_xray: X1
```

## Request rate

Default interval one hour, one request per poll. The feed changes about every three hours; HAMQSL asks for no more
than hourly polling: with a shorter `interval` the plugin reuses its last answer until an hour has passed (the
threshold options still apply at every poll). The Test button always asks the feed.

## NOAA SWPC extras

Off by default. With `swpc: true` the source also reads five public files of the
[NOAA Space Weather Prediction Center](https://www.swpc.noaa.gov/) (US public domain, no key; the ttywall host must then
reach `https://services.swpc.noaa.gov`). Nothing about your station is sent.

| Figure | Facts | Read at most every |
|---|---|---|
| Observed 10.7 cm flux (the daily noon value) and its 90-day mean | `f107`, `f107_mean90` | hour |
| Predicted 10.7 cm flux for the next three days | `f107_forecast_1`, `f107_forecast_2`, `f107_forecast_3` | hour |
| Daily sunspot number (SESC) | `swpc_ssn` | hour |
| GOES X-ray flux (0.1-0.8 nm): now and the 6 hour peak | `goes_xray`, `goes_xray_peak` (class text), `goes_xray_flux` (W/m2) | 5 minutes |
| D-RAP: the highest frequency anywhere on Earth absorbed by 1 dB or more | `drap_mhz` | 5 minutes |

A file is read when the source polls, so with the default interval of one hour the X-ray flux and D-RAP are up to an
hour old; set `interval: 5m` to follow flares (HAMQSL is still asked only hourly). A value too old to be current (X-ray
30 minutes, D-RAP one hour, daily figures three days) is left out. A file that cannot be read is a grey `unknown` row of
its own; the rest stays. The `solar` widget and the full-screen page show the figures. The thresholds (`warn_xray`, ...)
keep judging the X-ray class of the HAMQSL feed: the SWPC figures are never a problem by themselves.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `warn_kp` | number |  | **Warn from K index.** Unset: the K index is never a problem (K 5 is a G1 storm) |
| `crit_kp` | number |  | **Critical from K index.** |
| `warn_xray` | `M1` / `M5` / `X1` / `X10` |  | **Warn from X-ray class.** Unset: the X-ray class is never a problem (M5 is an R2, X1 an R3 radio blackout) |
| `crit_xray` | `M1` / `M5` / `X1` / `X10` |  | **Critical from X-ray class.** |
| `url` | string (uri) | `"https://www.hamqsl.com"` | **HAMQSL URL.** Change only for a mirror or a test server *Advanced.* |
| `swpc` | boolean | `false` | **NOAA SWPC extras.** Also read the observed and predicted 10.7 cm flux, sunspot number, GOES X-ray flux and D-RAP absorption from NOAA SWPC |
| `swpc_url` | string (uri) | `"https://services.swpc.noaa.gov"` | **SWPC URL.** Change only for a mirror or a test server *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| The K index from `warn_kp` / `crit_kp` (K 5 is a G1 storm) | warn / crit |
| The X-ray class from `warn_xray` / `crit_xray` (M5 is an R2, X1 an R3 radio blackout) | warn / crit |
| The feed cannot be read or is not solar data | the source is `failed` (retried with back-off) |

Band conditions, the solar flux and the VHF phenomena are always `ok` rows. Values the feed reports as "No Report" are
left out (no fact), never shown as zero. Text from the feed is untrusted and reduced to printable ASCII.

## Full-screen page

A page with `graphics: {scene: hfprop}` shows the source full screen on graphics displays: the band conditions by day
and night, the K index with the G scale, the X-ray class with the R scale, solar flux, sunspots and A index, solar wind
and Bz, geomagnetic field, noise, MUF and foF2, the VHF phenomena, and a world map with day, twilight (the grey line)
and night. In the web interface: Pages > New page > HF propagation page.

```yaml
pages:
  hf:
    graphics: {scene: hfprop, source: hfprop}
displays:
  shack: {pages: [hf], mode: graphics}
```

| Page option | Default | Description |
|---|---|---|
| `source` | | The id of an `hfprop` source (required) |
| `title` | `HF propagation` | Heading, at most 40 characters |
| `tz` | the general time zone | Time zone of the header clock |
| `hour_format` | `inherit` | `24h`, `12h` |
| `alerts` | `true` | Coloured border while there is a problem |

The map is computed from the clock alone: there is no station position, so both the day and the night column are shown.
No spots, callsign or locator. A value the feed does not report says so. When the source is missing, of another type or
not current, the page says why and shows no values; when the feed's own `updated` time is 12 hours old or more it is
marked "Old feed". Text displays, the text mirror and `/view` show the `bands`, `solar` and `problems` widgets instead
(the VHF phenomena are not among them).

## Widgets

| Widget | Shows |
|---|---|
| `bands` | Band groups with the calculated day and night condition (Poor red, Fair yellow, Good green) and the HAMQSL.com credit. Renders from 32x6. On graphics displays that support pixel boxes it is a picture with the K index, X-ray class and solar figures beside or below the table (option `pixels`: `auto` or `off`) |
| `solar` | The K index as a 0-9 bar, SFI, SSN, A, X-ray class, solar wind, Bz and MUF when reported. Renders from 32x5; no options |
| `problems` | The warn/crit rows only, worst first |

Facts (for value widgets and rules): `sfi`, `ssn`, `a`, `k`, `k_night`, `xray` (class text), `xray_flux` (W/m2),
`solarwind` (km/s), `bz` (nT), `muf`, `fof2` (MHz, only when reported), `protons`, `electrons`, `geomag` (text),
`noise` (text), `updated` (text), with `swpc` those [listed above](#noaa-swpc-extras), `warn_kp`, `crit_kp`, `warn_xray`, `crit_xray` (only when set), and `band_<group>_<day|night>` such as `band_80m_40m_day` (0 poor, 1 fair, 2 good).

The `bands` box as a picture:

![Band conditions box](../images/hfprop-box.webp)

## Not built yet

Still open in the ham radio umbrella: the nearest-ionosonde MUF (KC2G), spots from RBN or a DX cluster, WSJT-X and
rig status, and a D-RAP map overlay. Spots are their own sources ([`pskreporter`](pskreporter.md),
[`wspr`](wspr.md)).
