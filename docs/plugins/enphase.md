# Enphase gateway plugin (`enphase`)

![Energy page](../images/energy.webp)

Solar production, house consumption and grid power of an Enphase IQ Gateway (Envoy) read over the local network.
The facts are those of the [energy](energy.md) source (`pv_w`, `load_w`, `grid_w` with positive = import,
`pv_today_kwh`, `load_today_kwh`, sparkline series), so the widgets `flow`, `today` and `power` work unchanged.

Read-only: one `GET /production.json?details=1` per poll (every 15 s by default; the gateway updates its figures
about that often). It never changes the gateway's configuration.

## The account to create

Firmware 7 and newer wants an access token. Sign in at Enphase Enlighten, create a token for your gateway's serial
number (valid for one year) and store it as the `token` secret. Old firmware answers without a token: leave it empty.
The gateway's certificate is self-signed: give its `fingerprint` or turn `verify` off for this source. Use an
`https://` URL when a token is set: the token is sent as a bearer token, and a redirect from `http://` to `https://`
drops it (the source then shows `auth_failed`).

```yaml
sources:
  - id: solar
    type: enphase
    url: https://envoy.example.net
    token_env: ENVOY_TOKEN
    verify: false
```

## Notes

- Production comes from the metered production (`eim`) when the gateway has the meter enabled, else from the sum of
  the microinverters (no daily total then). A small negative night value is shown as 0.
- House load and grid power need the consumption CT clamps; without them only `pv_w` is published.
- Batteries (Encharge) are not read; use `energy` with Home Assistant when you need them.
- The sparkline series are kept in memory (one sample per 30 s, 120 samples).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Gateway URL.** Base URL of the gateway, e.g. https://envoy.example.net (the certificate is self-signed: set a fingerprint or turn verification off in the connection options) |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Access token of the gateway (JWT from Enlighten, valid for a year); leave empty on old firmware without a token | `token_file: /path` or `token_env: VARIABLE` |
<!-- END GENERATED:options -->

## Graphics page

This source can also fill a full-screen [energy page](energy.md#graphics-page) on graphics displays, and its `flow`
box is drawn as a picture there. It keeps 5-minute means of its power values for today and yesterday.

## What counts as a problem

No threshold problems. An unreachable gateway, an HTTP error or an answer without power values fails the source
(grey); a refused token shows `auth_failed`.

## Widgets

`flow`, `today` and `power`: as in the [energy](energy.md) source.
