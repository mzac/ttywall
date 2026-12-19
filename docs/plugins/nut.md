# NUT plugin (`nut`)

Shows every UPS a Network UPS Tools server (`upsd`) offers: mains or battery, battery charge and runtime, load, and
whether the battery needs replacing. It polls every 10 seconds over the plain NUT TCP protocol (port 3493);
read-only: after an optional login it sends only `LIST UPS` and `LIST VAR <ups>` (and `LOGOUT`). It never sends
`INSTCMD`, `SET` or `FSD`, so it cannot test, calibrate or shut down a UPS.

## The account to create

Most set-ups let any allowed host read without a login: then leave `username` empty and restrict the hosts that may
connect in `upsd.conf` (`LISTEN`) and by firewall. NUT traffic is not encrypted: keep it on a trusted network. If
your `upsd.users` needs a login to read, create a user with **no `actions` and no `instcmds`** (it can then only read):

```
[ttywall]
    password = <long random password>
```

Enter the
name as `username` and the password as the `password` secret. Names and passwords with spaces or line breaks are
refused.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `host` * | string |  | **NUT server.** Host name or address of upsd, e.g. nut.example.net |
| `port` | integer | `3493` | **Port.** |
| `ups` | list of text |  | **UPS names.** Only these UPSs (as in ups.conf); empty: every UPS upsd offers |
| `username` | string |  | **User name.** Only when upsd needs a login to read; leave empty otherwise |
| `load_warn` | integer | `80` | **Load warning.** Warn when ups.load is above this (%) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.on_battery` | `ok` / `info` / `warn` / `crit` | `"crit"` | **on battery.** |
| `severity.low_battery` | `ok` / `info` / `warn` / `crit` | `"crit"` | **low battery.** |
| `severity.replace_battery` | `ok` / `info` / `warn` / `crit` | `"warn"` | **replace battery.** |
| `severity.load` | `ok` / `info` / `warn` / `crit` | `"warn"` | **load.** |
| `severity.stale` | `ok` / `info` / `warn` / `crit` | `"warn"` | **stale.** |
| `severity.bypass` | `ok` / `info` / `warn` / `crit` | `"warn"` | **bypass.** |
| `severity.overload` | `ok` / `info` / `warn` / `crit` | `"warn"` | **overload.** |
| `severity.alarm` | `ok` / `info` / `warn` / `crit` | `"warn"` | **alarm.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password of the NUT user (optional; most set-ups allow reading without a login) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| On battery (`OB`); the detail shows charge and runtime | crit (`on_battery`) |
| Low battery (`LB`) | crit (`low_battery`) |
| Replace battery (`RB`) | warn (`replace_battery`) |
| `ups.load` above `load_warn` (default 80 %) | warn (`load`) |
| The UPS driver delivers no data (`ERR DATA-STALE`) or upsd has lost it (`ERR DRIVER-NOT-CONNECTED`); only that UPS | warn (`stale`) |
| Bypass (`BYPASS`), overload (`OVER`), alarm (`ALARM`) | warn (`bypass`, `overload`, `alarm`) |
| upsd not reachable | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Wrong user or password, or access denied | `auth failed`, not retried quickly |

## Strip text

The source publishes the fact `strip` for the core `strip` widget, such as `100% 30m` (lowest charge and its runtime; `on battery` in front when a UPS runs on battery).

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks for one UPS (the one in the worst state, or box option `ups: name`): state, battery charge, runtime, load. Renders from 40x8 |
| `ups` | One row per UPS: state, charge, runtime, load |
| `problems` | The problems of this source |

## Request rate

One TCP connection per poll (default every 10 seconds): `LIST UPS` and one `LIST VAR` per UPS.
