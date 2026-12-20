# Longhorn plugin (`longhorn`)

Shows [Longhorn](https://longhorn.io) storage in a Kubernetes cluster: volume health (including rebuild progress),
nodes and their disks, and the newest backup of each volume. It reads the `longhorn.io/v1beta2` custom resources
through the Kubernetes API every 30 seconds. Read-only: it only sends `GET` requests to a closed list of list URLs
(`volumes`, `nodes`, `engines`, `backups`, `backupvolumes` in the Longhorn namespace), never touches Secrets, and
never changes a volume, replica, snapshot, backup or setting. It polls instead of watching.

The connection works as in the [kubernetes plugin](kubernetes.md): inside the cluster the ServiceAccount of ttywall
is used; otherwise paste a kubeconfig (secret `kubeconfig_data`), give a `kubeconfig` file path, or set `api_server`
with the `token` secret.

## The permission to grant

`get` and `list` on `volumes`, `nodes`, `engines`, `backups` and `backupvolumes` in the API group `longhorn.io`.
Without `engines` the rebuild progress is missing; without `backups` or `backupvolumes` the backup items are
missing (the rest keeps working). Helm: `rbac.extraResources: [{apiGroups: [longhorn.io], resources: [volumes,
nodes, engines, backups, backupvolumes]}]`. Kustomize: add `rbac-longhorn.yaml` to `deploy/kubernetes/kustomization.yaml`.
Both stay read-only (the CI RBAC check applies).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `kubeconfig` | string |  | **Kubeconfig file.** Path of a kubeconfig file on the server; or paste one above |
| `context` | string |  | **Kubeconfig context.** Of the pasted kubeconfig or the file; empty: its current-context |
| `api_server` | string (uri) |  | **API server URL.** https://host:6443; needs the token secret. Empty: in-cluster |
| `namespace` | string | `"longhorn-system"` | **Longhorn namespace.** |
| `ignore_volumes` | list of text |  | **Ignore volumes.** Patterns (* and ?) of the volume name or of namespace/pvc-name: not published, so never a problem |
| `degraded_after` | integer | `600` | **Degraded after.** Seconds a volume may be degraded (a rebuild is normal) before it is a problem; until then it is info with the rebuild progress (s) |
| `warn_usage` | number | `85` | **Disk warning at (%).** |
| `crit_usage` | number | `95` | **Disk critical at (%).** |
| `backups` | boolean | `true` | **Read backups.** The newest backup of each volume: offered to the core backups box (late ones are judged by problems.backups); a failed one is a warning |
| `severity` | group |  | **Severity mapping.** *Advanced.* |
| `severity.volume_faulted` | `ok` / `info` / `warn` / `crit` | `"crit"` |  |
| `severity.volume_degraded` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.node_down` | `ok` / `info` / `warn` / `crit` | `"crit"` |  |
| `severity.disk_unschedulable` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.disk_full` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.disk_critical` | `ok` / `info` / `warn` / `crit` | `"crit"` |  |
| `severity.backup_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token (only with api_server; in a cluster the ServiceAccount token is used) | `token_file: /path` or `token_env: VARIABLE` |
| `kubeconfig_data` | Pasted kubeconfig (YAML; replaces the in-cluster default) | `kubeconfig_data_file: /path` or `kubeconfig_data_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| Volume faulted (no healthy replica) | crit (`volume_faulted`) |
| Volume degraded for longer than `degraded_after` (default 10 minutes) | warn (`volume_degraded`); before that it is `info` with the rebuild progress |
| Node not ready | crit (`node_down`) |
| Disk unschedulable (a disk on which scheduling was turned off on purpose is ignored) | warn (`disk_unschedulable`) |
| Disk at or above `warn_usage` (default 85 %) / `crit_usage` (95 %) | warn (`disk_full`) / crit (`disk_critical`) |
| The newest backup of a volume failed (state `Error`) | warn (`backup_failed`); ends with the next good backup |
| Newest good backup older than 26 h / 50 h, or none | warn / crit, raised by the core from `problems.backups` (below) |
| API server or Longhorn not reachable | the source is `failed`: an unknown problem, the last data stays with its age |
| Wrong token, or no permission for volumes or nodes | `auth failed`, not retried quickly |

Detached volumes report health `unknown` in Longhorn; that is normal and not a problem. Disk usage is the share of
the disk that is not available, as Longhorn reports it (it includes what other programs use).

Item keys: `volume/<name>`, `node/<name>`, `disk/<node>/<disk>`, `backup/<volume>`, `backup-failed/<volume>`.
Volumes are named by their PersistentVolumeClaim (`namespace/claim`) when Longhorn knows it. `ignore_volumes` takes
patterns (`*`, `?`) matched against the volume name and the `namespace/claim` name.

## Backups and the backups box

Every volume that has a backup volume (with several backup targets, Longhorn 1.8 and later, the newest of them
counts) gets one `ok` item with the labels `backup` and `backup_last_ok`, so the core
`backups` box lists it and the core judges its age with the limits of `problems.backups` (docs/plugins.md). A volume
that never had a backup in Longhorn is not a backup job and is not listed. Only volumes that still exist are listed
(backups of deleted volumes would age forever). Turn the reading off with `backups: false`.

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: volumes (healthy, degraded, faulted), rebuilding, fullest disk and nodes down, backups. Renders from 40x8 |
| `volumes` | A table of volumes, the worst first: state, health with the rebuild progress, size, replicas, node |
| `nodes` | One bar per node: how full its Longhorn disks are, red when down |
| `problems` | The problems this source raises |

## Request rate

Per poll one list request each for volumes, nodes and engines (500 objects per page, at most 20 pages), every 30
seconds by default. The backups and backupvolumes lists grow with the backup retention, so they are read at most
every 5 minutes; a failed or new backup shows up within that time.
