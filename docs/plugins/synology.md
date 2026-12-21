# Synology DSM plugin (`synology`)

Shows the health of a Synology NAS running DSM 6 or 7: volumes and storage pools (state and how full), disks (status,
SMART state, bad-sector and wear flags, temperature), the system temperature, CPU and memory, the result of each Hyper
Backup task, and whether DSM has an update waiting. One source per NAS. It polls the DSM Web API every 60 seconds
with `GET` requests only; read-only.

The plugin never sets, repairs, scrubs, replaces or upgrades anything. `SYNO.API.Auth` `login` opens a session (DSM
needs one for every call) and `logout` closes it at the end of each poll; nothing else changes on the NAS.

## The account to create

DSM only shows storage information to members of the `administrators` group, so a fully unprivileged account does
not exist for this. Narrow it down as far as DSM allows:

1. Create a dedicated user (for example `ttywall`), put it in `administrators` (needed for `SYNO.Storage`), and
   give it a long random password. Do not reuse a personal account.
2. In **Control Panel > User & Group > Edit > Applications** deny every application (File Station, DSM, Drive ...)
   except what DSM itself requires; in **Permissions** give no shared folder access.
3. Do not turn on 2-step verification for this account (ttywall cannot enter a code): a login that needs a code
   is reported as `auth failed` and says so. Instead limit the account with **Control Panel > Security >
   Account > Auto Block** / the firewall so it can sign in only from the ttywall server's address.
4. Enter the user name as `username` and the password as the `password` secret.

DSM listens with HTTPS on port 5001 by default with a self-signed certificate: give `ca_file` or `fingerprint`, or,
on a trusted management network only, `verify: false`. Use HTTPS: the DSM login call is a `GET` and carries the
account name and password in its query string, as DSM's Web API defines it (the plugin never logs it). Keep a
reverse proxy in front of DSM from writing query strings to its access log.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **DSM URL.** Base URL of DSM, e.g. https://nas1.example.net:5001 |
| `username` * | string |  | **User name.** A dedicated DSM account without 2-step verification (see the plugin page) |
| `updates` | boolean | `true` | **Pending DSM update.** Show an item when DSM reports a newer version (the NAS asks Synology) |
| `usage` | boolean | `true` | **CPU and memory.** Read the current CPU and memory use |
| `backups` | boolean | `true` | **Hyper Backup tasks.** Show the result of each Hyper Backup task (skipped when Hyper Backup is not installed) |
| `volume_warn` | number | `85` | **Volume full warning at.** (%) *Advanced.* |
| `volume_crit` | number | `95` | **Volume full critical at.** (%) *Advanced.* |
| `disk_temp_warn` | number | `55` | **Disk temperature warning at.** (C) *Advanced.* |
| `disk_temp_crit` | number | `65` | **Disk temperature critical at.** (C) *Advanced.* |
| `temp_warn` | number | `70` | **System temperature warning at.** (C) *Advanced.* |
| `temp_crit` | number | `85` | **System temperature critical at.** (C) *Advanced.* |
| `cpu_warn` | number | `90` | **CPU warning at.** (%) *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.volume_degraded` | `ok` / `info` / `warn` / `crit` | `"warn"` | **volume degraded.** |
| `severity.volume_crashed` | `ok` / `info` / `warn` / `crit` | `"crit"` | **volume crashed.** |
| `severity.disk_warning` | `ok` / `info` / `warn` / `crit` | `"warn"` | **disk warning.** |
| `severity.disk_failing` | `ok` / `info` / `warn` / `crit` | `"crit"` | **disk failing.** |
| `severity.update` | `ok` / `info` / `warn` / `crit` | `"info"` | **update.** |
| `severity.backup_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` | **backup failed.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password of the DSM account | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| A volume or storage pool is `degraded` (or any state other than normal/crashed) | warn (`volume_degraded`) |
| A volume or storage pool is `crashed` | crit (`volume_crashed`) |
| A volume is used from `volume_warn` (85 %) / `volume_crit` (95 %) | warn / crit |
| A disk has a status other than normal (`warning`), SMART state `warning`, exceeded bad sectors or worn out | warn (`disk_warning`) |
| A disk status is `critical`/`failing`/`crashed` or SMART state `failing` | crit (`disk_failing`) |
| A disk is from `disk_temp_warn` (55 C) / `disk_temp_crit` (65 C) | warn / crit |
| The system temperature is from `temp_warn` (70 C) / `temp_crit` (85 C), or DSM's own over-temperature flag is set | warn / crit |
| CPU load from `cpu_warn` (90 %) | warn |
| DSM reports a newer version | info (`update`) |
| A Hyper Backup task's last backup failed or was only partial | warn (`backup_failed`) |
| A Hyper Backup task's last backup was cancelled or ended in a state the plugin does not know | info |
| NAS not reachable | the source is `failed`: an unknown problem, and the last data stays on screen with its age |
| Wrong account or password, 2-step verification, an account outside `administrators` | `auth failed`, not retried quickly |

Notes:

- A disk that is `not_use` or `initialized` (an empty slot's spare) is not a problem.
- The update item comes from `SYNO.Core.Upgrade.Server check`, which makes the NAS ask Synology's update server; it
  needs the NAS to have internet access, so it runs on the first poll and then at most every 6 hours (the last answer
  is kept in memory in between). `updates: false` skips it. A NAS that answers nothing there shows no item.
- CPU and memory come from `SYNO.Core.System.Utilization`; `usage: false` skips it. Both optional calls are
  skipped quietly when a DSM version does not have them.
- Hyper Backup tasks come from `SYNO.Backup.Task list` (the task's `last_bkp_result`); `backups: false` skips it,
  and it is skipped quietly when Hyper Backup is not installed. Other backup apps (Active Backup, Snapshot
  Replication, USB Copy) are not read.
- DSM error codes: 400 wrong name or password, 401 disabled account, 402 no permission, 403/404/406 2-step
  verification, 105/106/119 no permission or lost session.

## Widgets

| Widget | Shows |
|---|---|
| `health` | CPU and memory meters, counts of volumes, disks and backup tasks with the fullest volume and hottest disk, temperature, a pending update, model, DSM version and uptime. Renders from 40x8 |
| `volumes` | Volumes and storage pools, worst first, with state and percent used. Option `max` |
| `disks` | Disks, worst first, with model, state and temperature. Option `max` |
| `problems` | The problems of this source |

## Request rate

Up to seven `GET` requests per poll (default every 60 seconds): login, storage, system, utilization, Hyper Backup
tasks, logout, and the update check at most every 6 hours.

## Facts

`model`, `version`, `uptime` (seconds), `temperature` (C), `cpu`, `mem` (percent), `volumes_ok`, `volumes_bad`,
`volume_used` (percent of the fullest volume), `disks_ok`, `disks_bad`, `disk_temp` (the hottest disk, C),
`update_available` (none when not asked or not answered), `backups_ok`, `backups_failed` (none when not asked or
Hyper Backup is not installed). Volume items carry the labels `used_pct` and `note`; backup items (`backup/<task id>`) the label `result`; disk items the
labels `model`, `temp` and `smart`.
