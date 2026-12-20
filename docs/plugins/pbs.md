# Proxmox Backup Server plugin (`pbs`)

Shows a Proxmox Backup Server: how full each datastore is, how old the newest backup of every backup group is, and
whether garbage collection, verify, prune, sync or backup jobs failed. It polls the REST API on port 8007 every
10 minutes (listing groups and tasks is heavy on a big server); read-only, it never starts, stops or changes a job,
and it only sends `GET` requests to a closed list of paths: `/status/datastore-usage`,
`/admin/datastore/<store>/namespace`, `/admin/datastore/<store>/groups` and `/nodes/localhost/tasks`.

## The account to create

In the PBS web interface create a user (for example `wall@pbs`), then an API token for it (`ttywall`), and give
**the token** (not only the user) the role **Audit** on path `/`, for example
`proxmox-backup-manager acl update / Audit --auth-id 'wall@pbs!ttywall'`. The Audit role on `/datastore` alone
(or `DatastoreAudit`) is enough for the datastores and backup groups, but PBS then lists only the token's own tasks, so
failed jobs would never show: the task list needs `Sys.Audit` on `/system/tasks`, which the Audit role on `/` (or a
second ACL entry `acl update /system/tasks Audit ...`) gives. Untick "Privilege Separation" only if you cannot grant
the token its own role; the token then has what the user has. Enter the token ID
`wall@pbs!ttywall` as `token_id` and the token's secret as the `token_secret` secret. The Audit role cannot start or
change anything.

A self-signed certificate (the PBS default): pin it with the `fingerprint` option (the SHA-256 shown in the PBS
dashboard) or give a `ca_file`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Server URL.** e.g. https://pbs.example.com:8007 |
| `token_id` * | string |  | **API token ID.** user@realm!tokenname, e.g. wall@pbs!ttywall |
| `datastores` | list of text |  | **Datastores.** Only these; empty: every datastore the token can see |
| `ignore_groups` | list of text |  | **Ignore backup groups.** Patterns of store/type/id or store/namespace/type/id (for example main/vm/9*, */host/test-* or main/lab/*): not published, so never late |
| `warn_usage` | number | `85` | **Datastore warning at (%).** |
| `crit_usage` | number | `95` | **Datastore critical at (%).** |
| `task_window_hours` | number | `72` | **Look at tasks of the last (hours).** A failed garbage collection, verify, prune, sync or backup task is a problem until the same job runs well again, or this time passes *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.datastore_unavailable` | `ok` / `info` / `warn` / `crit` | `"crit"` | **datastore unavailable (offline, not mounted, maintenance).** |
| `severity.datastore_full` | `ok` / `info` / `warn` / `crit` | `"warn"` | **datastore above the warning level.** |
| `severity.datastore_critical` | `ok` / `info` / `warn` / `crit` | `"crit"` | **datastore above the critical level.** |
| `severity.verify_failed` | `ok` / `info` / `warn` / `crit` | `"crit"` | **verify task failed.** |
| `severity.task_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` | **garbage collection, prune, sync or backup task failed.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token_secret` | Secret of the API token (token with the Audit role on /) | `token_secret_file: /path` or `token_secret_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Datastore unavailable (offline, a removable datastore not mounted, maintenance mode `offline`) | crit (`datastore_unavailable`); its groups are not read |
| Datastore at or above `warn_usage` (default 85 %) | warn (`datastore_full`) |
| Datastore at or above `crit_usage` (default 95 %) | crit (`datastore_critical`) |
| Newest backup of a group older than 26 h / 50 h, or a group with no backup | warn / crit, raised by the core from `problems.backups` (see below) |
| The latest verify task of a job or group failed | crit (`verify_failed`) |
| The latest garbage collection, prune, sync or backup task of a job failed | warn (`task_failed`) |
| PBS not reachable | the source is `failed`: an unknown problem, the last data stays on screen with its age |
| Wrong token | `auth failed`, not retried quickly |

Tasks are read from the last `task_window_hours` (default 72). For every job (type and worker, for example
`verificationjob main:daily`) the newest finished task counts: a failure is a problem until the same job runs well
again or the failure is older than the window. A task that finished with warnings is not a problem; a running task
is ignored. The window is also the limit: a weekly job needs a window of at least 168 hours to be remembered. At
most 500 tasks are read per poll.

Item keys: `datastore/<store>`, `backup/<store>/<type>/<id>` (`backup/<store>/<namespace>/<type>/<id>` for a group in a
namespace), `task/<worker type>/<worker id>`.

## Namespaces

Backup groups are read from the root namespace and every namespace below it (up to 100 per datastore), so a PVE
cluster that backs up into its own namespace is covered. A group in a namespace is named `store/namespace/type/id`
(for example `main/lab/vm/300`); `ignore_groups` matches that name (`main/lab/*` hides a whole namespace). A server
older than PBS 2.2 has no namespaces: only the root is read.

## Late backups and the backups box

Every backup group is published as one backup job: an `ok` item with the labels `backup` (`store/type/id`, or
`store/namespace/type/id`) and `backup_last_ok` (epoch seconds of the newest backup, empty when there is none). The
core judges the age (docs/plugins.md, core widgets): a group whose newest backup is older than the limits of the
settings section `problems.backups` (default 26 h warn, 50 h crit, per job through `jobs`, for example
`{match: "offsite/*", warn_age: 8d, crit_age: 10d}`) or that never had one is a late-backup problem in the problems
list, flashing and MQTT, and it ends with the next backup. A core `backups` box (`sources: [<this source's id>]`)
lists the groups with the same limits. Such a problem is the store's, so this source's own `problems` widget does not
list it. `ignore_groups` (patterns such as `*/host/test-*`) keeps a group out entirely. PBS reports the time of the
newest snapshot, whether or not it verified; a failed verify is its own problem (above).

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: fullest datastore, backup groups (with the age of the oldest newest backup, or how many never had one), failed jobs. Renders from 40x8 |
| `datastores` | One bar per datastore with the share used and the size, coloured by its severity; an unavailable one first, in red |
| `problems` | The problems this source raises (datastores, failed tasks; late backups are in the core problems list) |

For the backup groups use the core `backups` box (above).

## Request rate

Per poll: one `GET /status/datastore-usage`, per available datastore one namespace list and one groups request per
namespace, and one tasks request (default every 10 minutes).
