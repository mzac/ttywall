# Shelly energy meter plugin (`shelly_em`)

![Energy page](../images/energy.webp)

Power of a Shelly energy meter read over the local network: Generation 2/3 (Pro EM, Pro 3EM, EM Gen3) through the RPC
API, or the Generation 1 EM / 3EM through `/status`. The meter is either the **grid connection** (`role: grid`,
positive = import, publishes `grid_w`) or the **solar feed** (`role: pv`, publishes `pv_w`). The facts are those of
the [energy](energy.md) source; the widgets are `power` (a sparkline with the current value) and `today` (the energy
of the day).

Read-only: `GET` only. Per poll the power (`/rpc/EM.GetStatus?id=N`, `/rpc/EM1.GetStatus?id=N` or `/status`) and, on
Generation 2/3, the lifetime counters (`/rpc/EMData.GetStatus?id=N` or `/rpc/EM1Data.GetStatus?id=N`; Generation 1 has
them in `/status`). It never switches, resets counters or changes the meter's configuration.

## The account to create

None to create: the local API of a meter has no login unless you set one. When you have, enter it as the `password`
secret. Generation 2/3 uses HTTP digest login with SHA-256 (the user is always `admin`; a meter offering a weaker
digest is refused). Generation 1 uses HTTP basic login with `username` and `password`; basic sends the password in
clear over http, so use it on a trusted network only.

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
- Daily energy is today's share of the meter's lifetime counters: `import_today_kwh` and `export_today_kwh` for `role:
  grid`, `pv_today_kwh` for `role: pv` (`invert` swaps the two counters). It is shown only when the last reading of
  the day before is known (at most 15 minutes old), so after adding the source (or changing its URL, channel, model,
  role or sign) it starts at the next midnight. A meter without the counters, or a poll where they cannot be read,
  still shows the power. A meter that sums three phases adds up each phase's counters; it does not net one phase
  against another.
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
| `username` | string | `"admin"` | **User name (Generation 1).** Only used with a password; Generation 2+ always signs in as admin *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password of the meter's login (digest on Generation 2+, basic on Generation 1); leave empty without a login | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## Graphics page

This source can also fill a full-screen [energy page](energy.md#graphics-page) on graphics displays. It
keeps 5-minute means of its power values for today and yesterday.

## What counts as a problem

The meter has no threshold problems; an unreachable meter, an HTTP error or an answer without a power value fails the
source (grey), a login error shows `auth_failed`.

## Widgets

- `power`: a sparkline of the measured power with the current value (signed: a grid meter below 0 exports).
- `today`: bars of today's energy, import and export for a grid meter or solar production (see the notes for when it
  starts).
