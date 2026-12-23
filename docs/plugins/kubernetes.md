# Kubernetes plugin (`kubernetes`)

Shows nodes, workloads and problems of one cluster, with changes on screen in under a second. It talks to the API
server directly with aiohttp (list, then watch with bookmarks, re-list on `410 Gone` and every `resync` seconds).
Read-only: only `GET`. It never reads Secrets and never needs a write verb.

## The account to create

Inside the cluster (ttywall runs as a pod) the pod's ServiceAccount is used, and its token is re-read for every
request, so rotation works; that stays the default when nothing else is configured. Outside a cluster, or to watch
another cluster, **paste a kubeconfig** into the source form (write-only secret `kubeconfig_data`; it is stored
encrypted and never shown, exported or put in an unencrypted backup), give the **path** of a kubeconfig file
(`kubeconfig`), or set `api_server` plus the `token` secret. A pasted or file kubeconfig beats the in-cluster default.

- **Context.** When the kubeconfig has several contexts the form shows a drop-down filled from the pasted file
  ("Read contexts"; `POST /api/v1/plugin-types/kubernetes/contexts` answers context names only, never a credential or a
  server address); it is also read when a file is pasted and when a source with a stored kubeconfig is edited.
  Empty means the file's `current-context`. Choosing another context for a stored kubeconfig is checked against
  it when saving.
- **Authentication.** A `token`, a `tokenFile` (file kubeconfigs only), or an embedded client certificate and key
  (`client-certificate-data` + `client-key-data`; mutual TLS). `exec` credential plugins and auth providers are not
  supported. A pasted kubeconfig must embed everything (`kubectl config view --raw --flatten --minify` produces
  one): references to files on the server (`certificate-authority`, `tokenFile`, ...) are refused. Saving and Test
  report a clear error (never quoting the file) for invalid YAML, a missing server, an unsupported credential.
- `insecure-skip-tls-verify` in a kubeconfig is ignored: the server certificate is checked against the
  kubeconfig's CA unless the source's own `verify: false` (Connection options) says otherwise.
- The CA and client key are written to private temporary files (directory 0700, files 0600) and removed when the
  source stops or the Test ends.

Bind a read-only ClusterRole. The Helm chart in this repository creates exactly this; for a hand-made account:

```yaml
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRole
metadata:
  name: ttywall-reader
rules:
  - apiGroups: [""]
    resources: [nodes, pods, events, persistentvolumeclaims]
    verbs: [get, list, watch]
  - apiGroups: [apps]
    resources: [deployments, statefulsets, daemonsets]
    verbs: [get, list, watch]
  - apiGroups: [batch]
    resources: [jobs, cronjobs]
    verbs: [get, list, watch]
  - apiGroups: [policy]
    resources: [poddisruptionbudgets]
    verbs: [get, list, watch]
  # optional, for CPU and memory in the usage widgets (see "What each widget needs"):
  - apiGroups: [metrics.k8s.io]
    resources: [nodes, pods]
    verbs: [get, list]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: ttywall-reader
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: ttywall-reader}
subjects:
  - {kind: ServiceAccount, name: ttywall, namespace: monitoring}
```

The last rule is optional (metrics, see below). `get` on `nodes/proxy` (node disk, network, uptime) is **not**
in it and not in the chart by default: read [the warning below](#what-each-widget-needs) first. No `secrets`, no `*`, no write verb, no `pods/exec`. Check it: `kubectl auth can-i get secrets --as
system:serviceaccount:monitoring:ttywall` must say `no`. Nodes are cluster-scoped, so they need the ClusterRole
even when `namespaces` restricts the rest (namespaced `Role`s then cover pods, workloads and so on in just those
namespaces). A 403 on any resource makes the source `auth_failed` with "check the ClusterRole".

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `kubeconfig` | string |  | **Kubeconfig file.** Path of a kubeconfig file on the server (token or client certificate); or paste one above |
| `context` | string |  | **Kubeconfig context.** Of the pasted kubeconfig or the file; empty: its current-context |
| `api_server` | string (uri) |  | **API server URL.** https://host:6443; needs the token secret. Empty: in-cluster |
| `namespaces` | list of text |  | **Only these namespaces.** Empty = all namespaces (needs a ClusterRole) |
| `exclude_namespaces` | list of text |  | **Ignore these namespaces.** |
| `maintenance_annotation` | string | `"ttywall/maintenance"` | **Maintenance annotation.** Nodes and workloads with this annotation (not 'false') are not problems |
| `pending_after` | integer | `300` | **Pending after.** Seconds a pod may stay Pending (s) |
| `unavailable_after` | integer | `300` | **Unavailable after.** Seconds a workload may have unavailable replicas (s) |
| `backup_crit_age` | string | `"50h"` | **Backup late (critical).** Same, critical (at least twice the schedule's longest gap + 2h); a CronJob that never succeeded counts from its creation |
| `backup_cronjobs` | list of text |  | **Backup CronJobs.** Patterns of 'namespace/name' (* and ? allowed) for CronJobs that run backups: each is offered to the core backups widget with its last successful run |
| `backup_warn_age` | string | `"26h"` | **Backup late (warn).** A backup CronJob without a successful run for this long is a warning (seconds, or 30m / 26h / 2d; at least its schedule's longest gap + 2h); 0 = never a problem |
| `not_ready_after` | integer | `300` | **Not ready after.** Seconds a running pod may be not Ready (or Terminating) before it is a problem (s) |
| `oom_window` | integer | `900` | **OOMKilled window.** (s) |
| `pod_exclude_namespaces` | list of text |  | **Pod problems: ignore these namespaces.** |
| `pod_namespaces` | list of text |  | **Pod problems: only these namespaces.** Pod problems and the unhealthy-pods widget only look here (empty = all in scope) |
| `restart_threshold` | integer | `5` | **Restarts.** Container restarts within the window that make a pod a problem; 0 = never |
| `restart_window` | integer | `3600` | **Restart window.** (s) |
| `events` | boolean | `true` | **Show Warning events.** Recent Warning events become info items |
| `kubelet_stats` | boolean | `false` | **Read kubelet node statistics.** Disk, network and uptime per node through the API server proxy. Needs get on nodes/proxy, which reaches the whole kubelet API (exec included): opt-in |
| `metrics` | boolean | `true` | **Read node and pod metrics.** metrics.k8s.io (metrics-server): CPU and memory. Optional: without it the columns are hidden |
| `poll_interval` | integer | `15` | **Poll interval.** Seconds between lists of the resources that are not watched (s) *Advanced.* |
| `resync` | integer | `300` | **Full re-list every.** (s) *Advanced.* |
| `watch_timeout` | integer | `300` | **Watch length.** (s) *Advanced.* |
| `severity` | group |  | **Severity overrides.** *Advanced.* |
| `severity.node_notready` | `ok` / `info` / `warn` / `crit` | `"crit"` |  |
| `severity.node_pressure` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.cordoned` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.crashloop` | `ok` / `info` / `warn` / `crit` | `"crit"` |  |
| `severity.imagepull` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.pod_error` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.pending` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.oomkilled` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.workload` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.workload_down` | `ok` / `info` / `warn` / `crit` | `"crit"` |  |
| `severity.job_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.cronjob` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.pvc_lost` | `ok` / `info` / `warn` / `crit` | `"crit"` |  |
| `severity.pdb` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.event` | `ok` / `info` / `warn` / `crit` | `"info"` |  |
| `severity.pod_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.not_ready` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.restarts` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.terminating` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token (only with api_server; in a cluster the ServiceAccount token is used) | `token_file: /path` or `token_env: VARIABLE` |
| `kubeconfig_data` | Pasted kubeconfig (YAML; replaces the in-cluster default) | `kubeconfig_data_file: /path` or `kubeconfig_data_env: VARIABLE` |
<!-- END GENERATED:options -->

**Maintenance.** A node or workload that carries the annotation (`ttywall/maintenance` unless you change
`maintenance_annotation`) with any value except `false`, `0`, `no` or `off` is never a problem: what would be a
warning or critical shows as `info` ("maintenance: NotReady"). Annotate the node before you drain it
(`kubectl annotate node node2 ttywall/maintenance=true`) and remove it afterwards. ttywall never sets it.

## What counts as a problem

| Object | Condition | Severity (key in `severity`) |
|---|---|---|
| Node | `Ready` is not `True` | crit (`node_notready`) |
| Node | `MemoryPressure`, `DiskPressure`, `PIDPressure` or `NetworkUnavailable` is `True` | warn (`node_pressure`) |
| Node | Cordoned (`SchedulingDisabled`) without the maintenance annotation | warn (`cordoned`) |
| Pod | A container waiting with `CrashLoopBackOff` | crit (`crashloop`) |
| Pod | `ImagePullBackOff`, `ErrImagePull`, `InvalidImageName` | warn (`imagepull`) |
| Pod | `CreateContainerConfigError`, `CreateContainerError`, `RunContainerError` | warn (`pod_error`) |
| Pod | `Pending` longer than `pending_after` (default 300 s) | warn (`pending`) |
| Pod | Last termination `OOMKilled` within `oom_window` (default 900 s) | warn (`oomkilled`) |
| Deployment, StatefulSet, DaemonSet | Fewer ready than wanted for longer than `unavailable_after` (default 300 s); none ready = crit | warn / crit (`workload`, `workload_down`) |
| Job | Failed, unless a later Job of the same CronJob succeeded | warn (`job_failed`) |
| CronJob | No success within twice the longest gap between two scheduled runs, plus a minute (a weekday job: 2 x 3 days; a `CRON_TZ=` prefix is fine; suspended CronJobs and schedules it cannot read are skipped) | warn (`cronjob`) |
| Backup CronJob (matched by `backup_cronjobs`) | No success for `backup_warn_age` / `backup_crit_age` (default 26h / 50h, at least the schedule's longest gap + 2h / twice it + 2h; a CronJob that never succeeded counts from its creation; replaces the CronJob row above for these jobs; item `backup/<ns>/<name>`, also read by the core `backups` widget) | warn / crit |
| PersistentVolumeClaim | `Lost` | crit (`pvc_lost`) |
| PodDisruptionBudget | Healthy pods below the required number | warn (`pdb`) |
| Pod | `Failed` (for example `Evicted`), not a Job's pod | warn (`pod_failed`) |
| Pod | Running but not Ready longer than `not_ready_after` (default 300 s) | warn (`not_ready`) |
| Pod | Deleting (`Terminating`) longer than `not_ready_after` | warn (`terminating`) |
| Pod | `restart_threshold` or more restarts within `restart_window` | warn (`restarts`) |
| Warning event | Seen in the last 15 minutes (newest 30) | info (`event`) |

Completed pods are ignored, as are namespaces in `exclude_namespaces`. Pod, workload and event items exist only
while they are a problem; nodes always have an item. Item keys: `node/<name>`, `pod/<ns>/<name>`,
`workload/<kind>/<ns>/<name>`, `job/...`, `cronjob/...`, `pvc/...`, `pdb/...`, `event/...`.

## Strip text

The source publishes the fact `strip` for the core `strip` widget, such as `8/8` (ready nodes).

## Cluster version

The source publishes the fact `version`, the API server's version from `GET /version` (for example `v1.33.2`; a
distribution suffix such as `+k3s1` is kept). `/version` is open to every client through the built-in
`system:public-info-viewer` role, so the ClusterRole needs no extra rule. The fact is missing until the call has
worked, and a failed call keeps the last value. Source `endoflife` can use it as the running version of the control
plane: `kubernetes:fact:<instance>.version`.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `nodes` | Name, status (Ready, NotReady, SchedulingDisabled, maintenance), roles (only `control-plane`, `master`, `worker`, `etcd`; other `node-role.kubernetes.io/*` labels are tags, not roles; no role label means `worker`), kubelet version, age. With `long: true` the `node_usage` form. Nodes are grouped under a row per role (see below). | `max`, `long`, `roles` (`false` hides ROLES), `role_labels` (list of other `node-role.kubernetes.io/<x>` labels to show after the roles), `group_by` (`role`, the default, or `none`), `warn`, `crit` |
| `node_usage` | Nodes in long form: status, role, CPU / memory / disk as bars with numbers, network rx/tx rate (a decimal only below 10: `117M/43M`), kubelet version (a long one without its distribution suffix: `v1.31.4+k3s1` shows as `v1.31.4`), uptime, age. The bars get their width before the status and role columns grow; a cordoned node shows `Cordoned` here and in `nodes` with `long: true` (the short `nodes` table and the details keep `SchedulingDisabled`). Boxes narrower than 200 columns use the headers NET, VER and UP for NET RX/TX, VERSION and UPTIME, so the bars get those cells. Nodes are grouped under a row per role (see below). | `max`, `roles` (`false` hides ROLES), `role_labels` (other `node-role.kubernetes.io/<x>` labels to show after the roles), `group_by` (`role`, the default, or `none`), `warn`, `crit` (percent, default 75 and 90: bar colours) |
| `workloads` | "N/M workloads fully ready" and the ones with missing replicas, with a meter of the ready ones; grouped by namespace when there are several. | `max` |
| `summary` | Nodes ready, pods by phase, unhealthy pods, workloads and per kind (Deployments, StatefulSets, DaemonSets) available, PVCs bound, cluster CPU and memory (or why metrics are missing), number of problems. The shares (nodes, workloads, PVCs, CPU, memory) have meters when the box is wide enough (a narrow one keeps the one of the nodes). Optional lines drop first in a short box. | none |
| `problems` | This source's problem list. | `max` |
| `pods_unhealthy` | Pods that are not Running and Ready: `namespace/pod`, reason, ready, restarts, age, node; worst first (red crit, amber warn, grey = still inside its grace period). "all N pods healthy" when empty. | `max`, `namespaces`, `exclude_namespaces` |
| `top_pods` | The pods using most CPU (or memory), as bars with values; the value column is kept first in a narrow box and long names are cut in the middle, keeping the pod hash. | `by` (`cpu` or `memory`), `max` (10), `namespaces`, `exclude_namespaces` |
| `pods_summary` | Pods by phase, and pods per namespace as horizontal bars (largest namespaces); bars are at most 48 cells wide. | `max` (8), `exclude_namespaces` |

**Group rows** (`▼ worker  2 nodes`, with `v` for the triangle on the stock console font) appear only when the box holds
every row together with the headings; a shorter box shows the flat table. `nodes` and `node_usage` group when there are
at least two roles and fewer roles than nodes, and then drop the ROLES column (unless `role_labels` is set).

Example box (`kubernetes` source with the id `k8s`):

```yaml
- {widget: k8s.pods_unhealthy, options: {exclude_namespaces: [kube-system]}}
- {widget: k8s.nodes, options: {long: true, warn: 70, crit: 85}}
- {widget: k8s.top_pods, options: {by: memory, max: 8}}
```

### What each widget needs

Everything below the first row is **optional**: a `403`, `404` or `503` from the metrics endpoints never fails the
source. The columns that need them are hidden, the widget prints a hint naming the missing piece, and the data is
requested again every few intervals, so installing metrics-server later just works.

| Widget / column | Needs |
|---|---|
| `nodes`, `workloads`, `pods_unhealthy`, `pods_summary`, `summary` (without CPU/memory), `problems` | The basic ClusterRole above (watch on nodes and pods). |
| `node_usage` CPU and MEM, `summary` CPU and memory | metrics-server in the cluster (`metrics.k8s.io`) and `get`/`list` on `nodes` and `pods` of `metrics.k8s.io`. Allocatable CPU and memory come from the Node objects. |
| `node_usage` DISK, NET RX/TX, UPTIME | Opt-in: `kubelet_stats: true` on the source **and** `get` on `nodes/proxy` (chart: `rbac.kubeletStats: true`; kustomize: add `rbac-kubelet-stats.yaml`). The kubelet summary API (`/api/v1/nodes/<node>/proxy/stats/summary`) is read through the API server, one GET per Ready node per interval. The network rate needs two samples, so it appears one interval after the start. Without it these columns are simply not shown (no hint). |
| `top_pods` | metrics-server and `get`/`list` on `pods` of `metrics.k8s.io` (per namespace when `namespaces` is set; a namespaced `Role` is enough then). |

Why `nodes/proxy` is opt-in: Kubernetes has no finer permission for the kubelet summary. `get` on `nodes/proxy`
reaches the **whole** kubelet API of every node through the API server, and the kubelet authorises a WebSocket
upgrade (used by `exec`, `attach` and `portforward`) as a `get`, so the holder can run commands in any pod on any
node. ttywall only ever requests the `stats/summary` path, but a leaked ServiceAccount token would not be so
polite. That is why neither the chart nor the kustomize manifests grant it unless you ask, and the source's
`kubelet_stats` is off by default; everything except DISK, NET RX/TX and UPTIME works without it.
`metrics: false` stops all metric requests.

### Pod problems

Unhealthy pods are also problems, with a severity by reason (all overridable in `severity`): crit for
`CrashLoopBackOff`; warn for `ImagePullBackOff`, container configuration errors, `OOMKilled` (last 15 minutes), a
pod that has been `Pending` longer than `pending_after`, running but not Ready for longer than `not_ready_after`
(300 s), `Terminating` for longer than that past its deletion grace period, phase `Unknown` (node lost) for longer than
that, `Failed` pods such as `Evicted` (pods of a Job are left to the Job's own
item), and `restart_threshold` (5) or more container restarts within `restart_window` (3600 s; counted from what
ttywall has seen; the history of a pod that restarted inside the window is kept in the runtime state, so a ttywall
restart does not reset its count and restarts during the downtime count from the next poll; for other pods the count
starts again, and a restart that finished inside the window always counts as one).
An item without a start time from Kubernetes takes the time ttywall first saw its severity; those times are kept in
the runtime state, so a ttywall restart does not restart them.
`pod_namespaces` / `pod_exclude_namespaces` limit which pods are looked at; a pod inside its grace period (Pending
or not ready for a short time) is listed by the widget in grey and is not a problem yet; the `summary` and the
widget's header count only real problems ("3 unhealthy of 120 pods, 2 starting"). A Pending pod that is already
scheduled says what it waits for (`Init:1/2`, `ContainerCreating`). Completed pods are ignored.

## Request rate and liveness

Three watches (nodes, pods, deployments) hold three of the four connections `ctx.http` allows; the other kinds are
listed every `poll_interval` (15 s) through the fourth. A watch lasts `watch_timeout` (300 s) and is re-started
from the last resource version; a bookmark or event keeps it current, `410 Gone` triggers a re-list, and every
`resync` seconds all kinds are listed again. Snapshots are published at most four times a second and only when
something changed. If any watch cannot reconnect for longer than the interval (at least 2 s) the source fails
and the box shows the age; the old data stays on screen. A kind the API server does not serve at all (HTTP 404,
for example `policy/v1` on a very old or trimmed cluster) is logged once and ignored, and checked again every
`resync` seconds. With `namespaces` set, every namespaced kind is listed once per namespace; the three watches
then go to nodes and to pods of the first two namespaces, and everything else is polled, so keep that list short.
Metrics are polled every source interval (30 s by default) with plain GETs through the same connection pool, one
request each for node and pod metrics and with `kubelet_stats` one per Ready node for the kubelet summary (fetching stops while the API
answers 403/404/503, and is retried every three intervals). The watches are unchanged. Usage history for sparklines is
not kept yet.
