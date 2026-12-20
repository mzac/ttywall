# Proxmox VE plugin (`proxmox`)

Shows a Proxmox VE cluster (or a single node): nodes online with CPU and memory, VMs and containers that are not
running although they should be, storage usage, HA service problems, failing replication jobs, the newest good
backup of every node and cluster quorum. One source per cluster; ask any node. Read-only: every request is a `GET`
on a fixed allow-list of `/api2/json` paths (`cluster/status`, `cluster/resources`, `cluster/ha/status/current`,
`cluster/tasks`, `nodes/<node>/replication`, `nodes/<node>/apt/versions`, `nodes/<node>/<qemu|lxc>/<vmid>/config`, `version`); the plugin refuses to build any other path.

## The account to create

An API token with the read-only `PVEAuditor` role, nothing else:

1. Datacenter > Permissions > Users: add `ttywall@pve` (realm `pve`, no password needed).
2. Datacenter > Permissions > API Tokens: add token `wall` for that user. Tick **Privilege Separation** only if you
   then also give the token itself the role. The token ID is `ttywall@pve!wall`; the secret is shown once.
3. Datacenter > Permissions: add path `/`, the user (and token if privilege-separated), role `PVEAuditor`,
   propagate.

Enter the token ID as `token_id` and the secret as the `token_secret` secret. A self-signed certificate (the Proxmox
default): copy the SHA-256 fingerprint from the node's Certificates page into `fingerprint`, or give `ca_file`.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Proxmox VE URL.** Any node of the cluster, e.g. https://pve1.example.net:8006 (the plugin adds /api2/json; a self-signed certificate: pin it with `fingerprint`) |
| `token_id` * | string |  | **API token ID.** user@realm!tokenname, e.g. ttywall@pve!wall |
| `expected_running` | list of text |  | **Guests that must run.** One per line, VM ID or name pattern (* and ? allowed). A stopped guest that matches, or that HA wants started, is a problem |
| `ignore` | list of text |  | **Ignored.** One per line, patterns of guest names/IDs, storages and nodes that are never a problem *Advanced.* |
| `storage_warn` | number | `85` | **Storage warning.** (%) *Advanced.* |
| `storage_crit` | number | `95` | **Storage critical.** (%) *Advanced.* |
| `mem_warn` | number | `90` | **Node memory warning.** (%) *Advanced.* |
| `backups` | boolean | `true` | **Backups.** Offer the newest good vzdump backup of every node to the backups widget; a failed run is a warning *Advanced.* |
| `replication` | boolean | `true` | **Replication.** A replication job with failures is a warning (one extra request per online node) *Advanced.* |
| `onboot` | boolean | `true` | **Start at boot.** A stopped guest set to start at boot is a warning (reads the config of stopped guests: at most 5 requests per poll, kept 10 minutes) *Advanced.* |
| `failed_tasks` | boolean | `true` | **Failed tasks.** Tasks other than backups that failed in the last 24 hours are a warning per node *Advanced.* |
| `pending_reboot` | boolean | `false` | **Pending kernel reboot.** Info when a newer kernel than the running one is installed (one extra request per online node; needs Sys.Audit on /nodes) *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token_secret` | Secret (the UUID) of the API token; the token needs the PVEAuditor role | `token_secret_file: /path` or `token_secret_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| Cluster without quorum (the cluster is read-only) | crit |
| Node offline | crit |
| Node memory at or above `mem_warn` | warn |
| VM/CT stopped that matches `expected_running` | crit |
| VM/CT stopped that HA wants started (request state `started`) | warn |
| Storage at or above `storage_warn` / `storage_crit` | warn / crit |
| Storage not `available` (shared storage: on any online node; an offline node's storage counts as the node's problem only) | crit |
| HA service in state `error` or `fence` | crit |
| HA service in state `recovery`, or an HA agent (LRM) not answering | warn |
| VM/CT stopped that is set to start at boot (`onboot=1`) | warn |
| Task other than a backup that ended with an error in the last 24 hours (one item per node) | warn |
| A newer kernel than the running one is installed (`pending_reboot`, off by default) | info |
| Replication job with failures (`fail_count` above 0 or an error) | warn |
| Newest finished vzdump task of a node did not end `OK` (`WARNINGS` is accepted) | warn |
| Proxmox VE not reachable | the source is `failed`; the last data stays on screen with its age |
| Wrong token or missing role | `auth failed`, not retried quickly |

Templates are not guests. A stopped guest that nothing expects to run is not a problem. Shared storage (listed once
per node by Proxmox) is shown once; local storage as `node/name`. A cluster without HA configured has no HA problems.
A single node has no quorum item.

## Start at boot, failed tasks, pending reboot

`onboot`: the cluster list does not carry a guest's start-at-boot flag, so the plugin reads the config of each
*stopped* guest (`GET nodes/<node>/<qemu|lxc>/<vmid>/config`), keeps the answer 10 minutes and asks for at most 5
guests per poll (a guest due for a refresh beyond that keeps its last answer); running guests are never asked. A guest
already expected to run is reported as before. A config that cannot be read (moved, no permission) is skipped.

`failed_tasks`: from the cluster task list, every task with an end time in the last 24 hours and a status other than
`OK`/`WARNINGS` is counted per node (backups excluded: the backup item covers them). The list holds only recent history.

`pending_reboot` (not yet checked against a real cluster): `nodes/<node>/apt/versions` lists the kernel packages and the
running kernel; an installed kernel package newer than `RunningKernel` means a reboot is pending (info). It needs `Sys.Audit`
and is off by default; a refused or unknown answer gives no item, never an error.

## Backups

Each node that has vzdump tasks in the cluster task list gives one item with the labels `backup` (`<node> vzdump`)
and `backup_last_ok` (end time of its newest good run), which the core `backups` widget turns into an age with its
own limits (docs/plugins.md, `backups`). The task list holds only recent history: a node whose last run has rotated
out shows no item. Switch off with `backups: false`.

## Widgets

`proxmox.summary` (quorum, nodes, guests, fullest storage), `proxmox.nodes`, `proxmox.guests` (not running first;
options `max`, `all` to list running guests too), `proxmox.storage` (options `max`; colours follow `storage_warn`/`storage_crit`), `proxmox.problems`.

## Request rate

Every 30 seconds: 3 requests (`cluster/status`, `cluster/resources`, `cluster/ha/status/current`) plus
`cluster/tasks` (backups) plus one `replication` request per online node (switch off with `replication: false`).
