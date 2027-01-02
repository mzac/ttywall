# Digital-mode spots plugin (`pskreporter`)

Who hears your station and whom it hears, on FT8, FT4, JS8 and the other digital modes: band by band, with distance
and bearing from your locator. The reports come from [PSK Reporter](https://pskreporter.info/) (run by Philip Gladstone),
whose credit the widgets carry as a footer. In a box too small for the footer the credit goes on the bottom border when it fits, and the details view (`i`) always shows it.

**Your callsign is sent to PSK Reporter.** It is part of the query (`GET
https://retrieve.pskreporter.info/query?callsign=...`), because that is what is being asked. Nothing else about your
station is sent: your locator stays in ttywall and only serves to compute distance and bearing. Like any web request,
the query also shows the service your public IP address.

Read-only and receive-only: one `GET`. Nothing is transmitted, logged or uploaded as a reception report, and there is
no account. The reports exist only when other people's software (or yours, for what you hear) sends them to PSK
Reporter; ttywall does not do that.

## The account to create

None: the retrieval API needs no account and no key. The ttywall host must reach `https://retrieve.pskreporter.info`.

## What to set

| Secret | Required | Meaning |
|---|---|---|
| `callsign` | yes | Your callsign. Write-only, sent to PSK Reporter. Reports of the same call with a prefix or suffix (`/P`) in an answer count as yours |
| `locator` | no | Your grid square of 4, 6 or 8 characters (or `lat,lon`). Write-only, never sent. Without it there are no distances or bearings. Four characters are enough for a shack wall |

Both are secrets: set them in the web interface, with `ttywall config secret`, or with `callsign_env` /
`callsign_file` and `locator_env` / `locator_file` in the bootstrap file. They are not logged, exported or returned by
the API, and your own callsign and position are never drawn. Other stations' callsigns are drawn, and with them distance
and bearing from you: anyone who reads the wall could estimate roughly where you are from those, so leave `locator`
unset where that matters.

```yaml
sources:
  - id: spots
    type: pskreporter
    callsign_env: PSK_CALLSIGN
    locator_env: PSK_LOCATOR
    window: 60          # minutes of reports
```

## Request rate

PSK Reporter [asks](https://pskreporter.info/pskdev.html) clients to retrieve no more often than once every five
minutes, and may block heavy users. The plugin stays well under that:

- once in **15 minutes** per callsign (a shorter `interval` shows the last answer again),
- at least 6 minutes between two requests to the same server, when you configure more than one callsign,
- an hour of silence after HTTP 429 or 503,
- the time of the next allowed request survives a restart; the Test button counts too and does not ask early.

Right after a restart or a change of settings the source can therefore stay "pending" for up to 15 minutes. The request
names the ttywall project page as `appcontact`, never your email address.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `window` | integer | `60` | **Minutes of reports.** Reports older than this are not shown or counted |
| `url` | string (uri) | `"https://retrieve.pskreporter.info"` | **Retrieval URL.** Change only for a mirror or a test server *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `callsign` | Your callsign (required; write-only, sent to PSK Reporter in the query) | `callsign_file: /path` or `callsign_env: VARIABLE` |
| `locator` | Your grid square (locator, such as JJ00aa) or 'lat,lon', for distance and bearing to the others (optional; write-only, never sent anywhere) | `locator_file: /path` or `locator_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

Nothing: reception reports are information. No reports at all is a count of zero. When the service cannot be read, the
source is `failed` (retried with back-off, within the limits above). Text from the service is untrusted: rows with
implausible callsigns, times or frequencies are dropped, and documents with a DOCTYPE or entity declaration are refused.

## Widgets

| Widget | Shows |
|---|---|
| `spots` | The newest report per station and band: `TX` (your signal was heard there) or `RX` (you heard them), callsign, band, mode, SNR, distance, bearing, age. Renders from 40x8. Options: `direction` (`both`, `heard_by`, `heard`), `max`, `units` (`km`, `mi`) |
| `bands` | Per band: stations that hear you, stations you hear, the farthest distance. Renders from 32x8. Option: `units` |

Facts (for value widgets and rules; distances in km): `heard_by` and `heard` (stations), `reports`, `bands`,
`best_band` (most stations hear you), `farthest_km` and `farthest_call` (who hears you), `farthest_km_heard` and
`farthest_call_heard` (whom you hear), `heard_by_<band>` and `heard_<band>` (such as `heard_by_20m`), `window_minutes`.

The newest 150 reports are kept as rows; the counts use all of the answer. The service is asked for about 1000 records
(it may send more or fewer), so on a very busy station the counts over a long `window` can be low. An answer over 8 MB
is refused: use a shorter `window` then.

## Not built yet

The Reverse Beacon Network, DX clusters, the PSK Reporter MQTT feed, WSJT-X and a map of the spots. WSPR spots are their own
source ([`wspr`](wspr.md)).
