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
---
apiVersion: rbac.authorization.k8s.io/v1
kind: ClusterRoleBinding
metadata:
  name: ttywall-reader
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: ClusterRole, name: ttywall-reader}
subjects:
  - {kind: ServiceAccount, name: ttywall, namespace: monitoring}
```

No `secrets`, no `*`, no write verb, no `pods/exec`. Check it: `kubectl auth can-i get secrets --as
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
| `oom_window` | integer | `900` | **OOMKilled window.** (s) |
| `events` | boolean | `true` | **Show Warning events.** Recent Warning events become info items |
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
| PersistentVolumeClaim | `Lost` | crit (`pvc_lost`) |
| PodDisruptionBudget | Healthy pods below the required number | warn (`pdb`) |
| Warning event | Seen in the last 15 minutes (newest 30) | info (`event`) |

Completed pods are ignored, as are namespaces in `exclude_namespaces`. Pod, workload and event items exist only
while they are a problem; nodes always have an item. Item keys: `node/<name>`, `pod/<ns>/<name>`,
`workload/<kind>/<ns>/<name>`, `job/...`, `cronjob/...`, `pvc/...`, `pdb/...`, `event/...`.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `nodes` | Name, status (Ready, NotReady, SchedulingDisabled, maintenance), roles, kubelet version, age. | `max` |
| `workloads` | "N/M workloads fully ready" and the ones with missing replicas. | `max` |
| `summary` | Nodes ready, pods by phase, workloads, number of problems. | none |
| `problems` | This source's problem list. | `max` |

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
CPU and memory metrics (`metrics.k8s.io`) are not read.
