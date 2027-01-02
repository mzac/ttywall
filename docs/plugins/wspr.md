# WSPR spots plugin (`wspr`)

Where your WSPR signal is heard and whom your station hears, band by band, with SNR and with distance and bearing from
your locator. The spots are those published at [wsprnet.org](https://wsprnet.org/), read through the
[wspr.live](https://wspr.live/) database; the widgets carry `WSPRnet via wspr.live` as a footer. It is the WSPR sibling
of [`pskreporter`](pskreporter.md) (same widgets, same privacy rules).

**wspr.live is for non-commercial use only.** Its terms allow research and hobby projects as long as the results are
free of charge for everyone, forbid commercial or profit-oriented use, and guarantee nothing about correctness or
availability (read them at [wspr.live](https://wspr.live/)). Do not use this source on a wall that is part of a paid
service or product. The data is raw: duplicates and false spots happen.

**Your callsign is sent to wspr.live.** It is part of the database query, because that is what is being asked. Nothing
else about your station is sent: your locator stays in ttywall and only serves to compute distance and bearing. Like
any web request, the query also shows the service your public IP address.

Read-only and receive-only: one `GET` with one `SELECT`. Nothing is transmitted or uploaded as a spot, and there is no
account. ttywall does not receive or decode WSPR itself: the spots exist only when a receiver (yours or somebody
else's) uploads them to wsprnet.org.

## The account to create

None. The ttywall host must reach `https://db1.wspr.live`.

## What to set

| Secret | Required | Meaning |
|---|---|---|
| `callsign` | yes | Your callsign as you transmit it. Write-only, sent to wspr.live. Spots of the same call with a suffix (`/P`) count as yours |
| `locator` | no | Your grid square of 4, 6 or 8 characters (or `lat,lon`). Write-only, never sent. Without it there are no distances or bearings |

Both are secrets: set them in the web interface, with `ttywall config secret`, or with `callsign_env` /
`callsign_file` and `locator_env` / `locator_file` in the bootstrap file. They are not logged, exported or returned by
the API, and your own callsign and position are never drawn. Other stations' callsigns are drawn, and with them distance
and bearing from you: anyone who reads the wall could estimate roughly where you are from those, so leave `locator`
unset where that matters.

```yaml
sources:
  - id: wspr
    type: wspr
    callsign_env: WSPR_CALLSIGN
    locator_env: WSPR_LOCATOR
    window: 60          # minutes of spots
pages:
  wspr:
    layout: 1x2
    slots:
      - {widget: wspr.spots}
      - {widget: wspr.bands}
```

## Request rate

wspr.live allows [20 requests a minute](https://wspr.live/) and asks that queries be limited by time and band. The
plugin stays far under that:

- once in **15 minutes** per callsign (a shorter `interval` shows the last answer again),
- at least a minute between two requests to the same server, when you configure more than one callsign,
- an hour of silence after HTTP 429 or 503,
- the time of the next allowed request survives a restart; the Test button counts too and does not ask early.

Every query names all amateur bands and the time window, and asks for at most the newest 5000 spots.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `window` | integer | `60` | **Minutes of reports.** Reports older than this are not shown or counted |
| `url` | string (uri) | `"https://db1.wspr.live"` | **Database URL.** Change only for a mirror or a test server *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `callsign` | Your callsign (required; write-only, sent to wspr.live in the query) | `callsign_file: /path` or `callsign_env: VARIABLE` |
| `locator` | Your grid square (locator, such as JJ00aa) or 'lat,lon', for distance and bearing to the others (optional; write-only, never sent anywhere) | `locator_file: /path` or `locator_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

Nothing: spots are information. No spots at all is a count of zero. When the service cannot be read, the source is
`failed` (retried with back-off, within the limits above). Text from the service is untrusted: rows with implausible
callsigns, times or frequencies are dropped.

## Widgets

| Widget | Shows |
|---|---|
| `spots` | The newest spot per station and band: `TX` (your signal was heard there) or `RX` (you heard them), callsign, band, mode, SNR, distance, bearing, age. Renders from 40x8. Options: `direction` (`both`, `heard_by`, `heard`), `max`, `units` (`km`, `mi`) |
| `bands` | Per band: stations that hear you, stations you hear, the farthest distance. Renders from 32x8. Option: `units` |

Facts (for value widgets and rules; distances in km): those of [`pskreporter`](pskreporter.md#widgets) (`heard_by`,
`heard`, `reports`, `bands`, `best_band`, `farthest_km`, `farthest_call`, `farthest_km_heard`, `farthest_call_heard`,
`heard_by_<band>`, `heard_<band>`, `window_minutes`) and `snr_best_<band>`: the best SNR (dB) with which you were heard
on that band, among the newest spot of each station.

`reports` counts one spot per station, band and direction, not every transmission. On a very busy station a long
`window` can exceed the 5000 spots asked for; the oldest are then left out.

## Not built yet

The Reverse Beacon Network, DX clusters, WSJT-X and a map of the spots.
