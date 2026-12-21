# HF propagation plugin (`hfprop`)

The classic shack panel: solar flux, sunspots, A and K index, X-ray class, solar wind, Bz and the calculated day and
night conditions of the HF band groups (80m-40m, 30m-20m, 17m-15m, 12m-10m), from the public
[HAMQSL solar feed](https://www.hamqsl.com/solar.html) (N0NBH). Credit goes to HAMQSL.com; the widgets carry it as a footer.

Read-only and receive-only: one `GET` of `/solarxml.php`. No key, no account, **no callsign and no locator**: nothing
personal is read, stored or sent. Documents with a DOCTYPE or entity declaration are refused.

**Nothing is a problem by default.** Rows are `ok` until you set `warn_kp` / `crit_kp` or `warn_xray` / `crit_xray`.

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

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `warn_kp` | number |  | **Warn from K index.** Unset: the K index is never a problem (K 5 is a G1 storm) |
| `crit_kp` | number |  | **Critical from K index.** |
| `warn_xray` | `M1` / `M5` / `X1` / `X10` |  | **Warn from X-ray class.** Unset: the X-ray class is never a problem (M5 is an R2, X1 an R3 radio blackout) |
| `crit_xray` | `M1` / `M5` / `X1` / `X10` |  | **Critical from X-ray class.** |
| `url` | string (uri) | `"https://www.hamqsl.com"` | **HAMQSL URL.** Change only for a mirror or a test server *Advanced.* |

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

## Widgets

| Widget | Shows |
|---|---|
| `bands` | Band groups with the calculated day and night condition (Poor red, Fair yellow, Good green) and the HAMQSL.com credit. Renders from 32x6; no options |
| `solar` | The K index as a 0-9 bar, SFI, SSN, A, X-ray class, solar wind, Bz and MUF when reported. Renders from 32x5; no options |
| `problems` | The warn/crit rows only, worst first |

Facts (for value widgets and rules): `sfi`, `ssn`, `a`, `k`, `k_night`, `xray` (class text), `xray_flux` (W/m2),
`solarwind` (km/s), `bz` (nT), `muf`, `fof2` (MHz, only when reported), `protons`, `electrons`, `geomag` (text),
`noise` (text), `updated` (text), and `band_<group>_<day|night>` such as `band_80m_40m_day` (0 poor, 1 fair, 2 good).

## Not built yet

This is the first step of the ham radio umbrella: the nearest-ionosonde MUF (KC2G), the SWPC extras, spots from
PSKReporter, WSPR, RBN or a DX cluster, WSJT-X and rig status, and a map. Callsign and locator, when those steps need
them, will be write-only secrets.
