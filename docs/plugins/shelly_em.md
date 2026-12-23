# Shelly energy meter plugin (`shelly_em`)

![Energy page](../images/energy.webp)

Power of a Shelly energy meter read over the local network: Generation 2/3 (Pro EM, Pro 3EM, EM Gen3) through the RPC
API, or the Generation 1 EM / 3EM through `/status`. The meter is either the **grid connection** (`role: grid`,
positive = import, publishes `grid_w`) or the **solar feed** (`role: pv`, publishes `pv_w`). The facts are those of
the [energy](energy.md) source; the widget is `power` (a sparkline with the current value).

Read-only: one `GET` per poll (`/rpc/EM.GetStatus?id=N`, `/rpc/EM1.GetStatus?id=N` or `/status`). It never switches,
resets counters or changes the meter's configuration.

## The account to create

Usually none: the local API of a meter has no login unless you set one. Generation 1 supports HTTP basic login: set
`username` and the `password` secret. Generation 2 uses digest login, which is **not supported**: leave the login off
on a trusted network (or the source fails with an authentication error).

```yaml
sources:
  - id: grid-meter
    type: shelly_em
    url: http://shelly-em.example.net
    role: grid
```

## Notes

- Several meters (grid and solar) are two sources; the `power` widget shows one source. Use `energy` with a Home
  Assistant source when you need the combined flow diagram.
- `model: em` sums all phases (Pro 3EM, Generation 1 3EM). A meter with independent channels (Pro EM-50, Generation 1
  EM, whose two clamps often measure different things) needs `model: em1` and the `channel` to read.
- Turn the sign with `invert` when a clamp is fitted the other way round.
- Daily energy is not built: the meter reports lifetime counters, not a day total.
- The sparkline series are kept in memory (one sample per 30 s, 120 samples) and start empty after a restart.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Meter URL.** Base URL of the meter, e.g. http://shelly-em.example.net |
| `generation` | `2` / `1` | `"2"` | **Generation.** 2 for the Pro EM / Pro 3EM / Gen3 (RPC), 1 for the old EM / 3EM |
| `model` | `em` / `em1` | `"em"` | **Meter type.** em = all phases summed (Pro 3EM, Gen1 3EM); em1 = one channel, picked by channel (Pro EM-50, Gen1 EM, a Pro 3EM in monophase mode) |
| `channel` | integer | `0` | **Channel.** Meter id (Generation 2) or emeter index (Generation 1 with model em1) |
| `role` | `grid` / `pv` | `"grid"` | **What it measures.** grid: positive = import from the grid; pv: solar production |
| `invert` | boolean | `false` | **Turn the sign.** For a clamp fitted the other way round |
| `username` | string | `"admin"` | **User name (Generation 1).** Only used with a password *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password of the meter's login, Generation 1 only (HTTP basic); leave empty without a login | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## Graphics page

This source can also fill a full-screen [energy page](energy.md#graphics-page) on graphics displays, and its `flow`
box is drawn as a picture there. It keeps 5-minute means of its power values for today and yesterday.

## What counts as a problem

The meter has no threshold problems; an unreachable meter, an HTTP error or an answer without a power value fails the
source (grey), a login error shows `auth_failed`.

## Widgets

`power`: a sparkline of the measured power with the current value (signed: a grid meter below 0 exports).
