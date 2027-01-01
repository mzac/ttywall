# Rocket launches plugin (`launches`)

The next rocket launches with a countdown, from [Launch Library 2](https://thespacedevs.com/llapi) by The Space Devs.
For schools, space fans, a club room. No account is needed and it works on text displays.

![The Rocket launches page](../images/launches.webp)

Read-only: only `GET <url>/launches/upcoming/?mode=detailed`.

## The account to create

None. An API key of The Space Devs (for their supporters) is optional and only raises the service's limit; ttywall
asks no more often with it. The ttywall host must reach `ll.thespacedevs.com` over HTTPS.

## Terms and credit

The Space Devs describe the service as open to everyone for free, 15 requests an hour without a key. No statement on
reuse, credit or public display was found in their pages, so the wall always prints "Launch data: The Space Devs,
Launch Library 2" and shows text fields only: the feed's pictures and logos carry licences of their own and are never
fetched. The rocket on the page is a plain drawing, the same for every vehicle.

## How often it asks

Every `interval` (default 15 minutes, at least 10), and never more than 6 requests an hour. The countdown runs on the
server's clock in between. A restart within the interval uses the saved list and asks nothing. After 403, 429 or a
server error ttywall waits longer before each new try (`Retry-After` is honoured). Other failures are tried again after
a few seconds, a minute, and then every 10 minutes.

So **a slip is seen only at the next request**: a countdown can be up to `interval` behind a late change.

## The countdown

* `NET` means "no earlier than". Times slip often.
* The count ticks only for a time the feed gives to the minute. For an hour it says "about"; for a day, a month, a
  quarter or a year it shows just that and no count.
* At zero it counts up as `T+`, with "time passed, no report yet" until the feed says what happened. For a launch that
  was only "to be confirmed" it says "time passed, not confirmed by the source".
* On hold there is no count, only `HOLD`.
* From a source that is not fresh no countdown is shown, only the last known time.
* A launch with a result stays half an hour, one without a result three hours (longer for a time that is only a day or
  a month).
* A time that moved is shown struck through beside the new one for a day.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `providers` | list of text |  | **Only these providers.** Name or short name as the feed writes it (whole words). Empty: all |
| `sites` | list of text |  | **Only these sites.** Words of the launch site or pad name. Empty: all |
| `crewed_only` | boolean | `false` | **Crewed launches only.** |
| `count` | integer | `6` | **Launches shown.** The next one and those after it |
| `notice_minutes` | integer | `0` | **Notice before a launch.** An info item this long before the next launch. 0: none (minutes) |
| `timezone` | string |  | **Time zone.** Launch times are shown in it. Empty: the server's |
| `hour_format` | `24h` / `12h` | `"24h"` | **Hours.** |
| `url` | string (uri) |  | **Service URL.** Only for the development mirror or an own cache: <url>/launches/upcoming/ *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `api_key` | Optional: a key of The Space Devs (supporters), for a higher limit of the service | `api_key_file: /path` or `api_key_env: VARIABLE` |
<!-- END GENERATED:options -->

`providers` and `sites` match whole words, any case: a provider's name or short name, and the name of the site or pad.
The filter looks at the next 50 launches of the feed, so a rare provider can leave the list empty.

## Secrets

`api_key` (optional), see above. It is sent as `Authorization: Token ...` to the service URL.

## What counts as a problem

Nothing by default. With `notice_minutes`, one `info` item that long before the next launch (only for a time known to
the minute, and not on hold).

## Widgets

Both render from 40x8 and have no options.

| Widget | Shows |
|---|---|
| `next` | The next launch: rocket and mission, the countdown in large digits, time, pad and site, status |
| `list` | The next launches, one line each: time, rocket and mission, status (`*`: the time moved) |

## The page

`graphics: {scene: launches, source: <id>}` (options `title`, `tz`, `hour_format`, `alerts`), or "Rocket launches
page" under New page. The countdown as the large number, the count as a rail from an hour before liftoff to twelve
minutes after (with the feed's timeline where it has one), the next five launches (fewer with a `count` under 6, never more)
and a world map of the launch sites.
Text displays show the `next` and `list` widgets.

## Facts

For value widgets and rules: `launches` (per launch `id`, `rocket`, `mission`, `kind`, `about`, `orbit`, `provider`,
`pad`, `site`, `lat`, `lon`, `status` = `go`, `tbc`, `tbd`, `hold`, `inflight`, `success`, `deployed`, `partial`,
`failure` or `unknown`, `net`, `precision` = `minute`, `hour`, `day`, `month`,
`quarter`, `half` or `year`, `window_start`, `window_end`,
`probability`, `was`, `timeline`), `count`, `fetched`, `tz`, `hour_format`, `filtered`, `credit`, `credit_required`.
