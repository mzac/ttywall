# CloudNativePG plugin (`cnpg`)

Shows the [CloudNativePG](https://cloudnative-pg.io) PostgreSQL clusters of a Kubernetes cluster: phase, ready
instances, primary and WAL archiving. It reads the `Cluster` objects (`postgresql.cnpg.io/v1`) through the
Kubernetes API every 30 seconds, so it needs no database login. Read-only: it only sends `GET` requests to the list
URL of the `clusters` resource, never touches Secrets or pods, and never changes a cluster, starts a backup or a
switchover. It polls instead of watching.

The connection works as in the [kubernetes plugin](kubernetes.md): inside the cluster the ServiceAccount of ttywall
is used; otherwise paste a kubeconfig (secret `kubeconfig_data`), give a `kubeconfig` file path, or set `api_server`
with the `token` secret.

## The permission to grant

`get` and `list` on `clusters` in the API group `postgresql.cnpg.io`. Helm: `rbac.extraResources: [{apiGroups:
[postgresql.cnpg.io], resources: [clusters]}]`. Kustomize: add `rbac-cnpg.yaml` to
`deploy/kubernetes/kustomization.yaml`. Both stay read-only (the CI RBAC check applies).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `kubeconfig` | string |  | **Kubeconfig file.** Path of a kubeconfig file on the server; or paste one above |
| `context` | string |  | **Kubeconfig context.** Of the pasted kubeconfig or the file; empty: its current-context |
| `api_server` | string (uri) |  | **API server URL.** https://host:6443; needs the token secret. Empty: in-cluster |
| `namespace` | string | `""` | **Namespace.** Where the Cluster objects live; empty: all namespaces |
| `ignore_clusters` | list of text |  | **Ignore clusters.** Patterns (* and ?) of the name or namespace/name: not published, so never a problem |
| `grace` | integer | `600` | **Grace.** Seconds a cluster may be in a transitional phase, miss an instance or have no primary (failover, rolling update) before it is a problem; until then info (s) |
| `severity` | group |  | **Severity mapping.** no_primary, degraded and phase apply after the grace time *Advanced.* |
| `severity.unrecoverable` | `ok` / `info` / `warn` / `crit` | `"crit"` |  |
| `severity.down` | `ok` / `info` / `warn` / `crit` | `"crit"` |  |
| `severity.no_primary` | `ok` / `info` / `warn` / `crit` | `"crit"` |  |
| `severity.degraded` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.phase` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.archiving` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token (only with api_server; in a cluster the ServiceAccount token is used) | `token_file: /path` or `token_env: VARIABLE` |
| `kubeconfig_data` | Pasted kubeconfig (YAML; replaces the in-cluster default) | `kubeconfig_data_file: /path` or `kubeconfig_data_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

One item per cluster (`cluster/<namespace>/<name>`), with the worst of these conditions:

| Condition | Severity (key in `severity`) |
|---|---|
| Phase contains `Unrecoverable` | crit (`unrecoverable`) |
| No instance ready | crit (`down`) |
| No `currentPrimary` | crit (`no_primary`); after `grace`, `info` before |
| Fewer ready instances than `spec.instances` | warn (`degraded`); after `grace`, `info` before |
| Phase other than `Cluster in healthy state` (rolling update, switchover, creating a replica...) | warn (`phase`); after `grace`, `info` before |
| Condition `ContinuousArchiving` is false | warn (`archiving`) |
| Hibernated cluster (`cnpg.io/hibernation: "on"`) | ok |
| API server not reachable, or CloudNativePG not installed | the source is `failed`: an unknown problem, the last data stays with its age |
| Wrong token, or no permission for clusters | `auth failed`, not retried quickly |

A failover, a rolling update or a scale-up is normal for a few minutes, so the conditions that happen during one
only turn into their severity once they last longer than `grace` (default 10 minutes). `namespace` is empty by
default (all namespaces; names are then shown as `namespace/name`); clusters that should never show can be listed
in `ignore_clusters` (patterns with `*` and `?` matched against `name` and `namespace/name`).

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: clusters (healthy or unhealthy), instances ready of desired, clusters without a primary. Renders from 40x8 |
| `clusters` | A table of clusters, the worst first: ready/desired instances, primary pod, phase (or, when the phase is healthy, what is wrong, such as `WAL archiving failing`) |
| `problems` | The problems this source raises |

## Not built

No watch (the list is polled), no backup/WAL age or replication lag (those come from the pods or the Prometheus
metrics; use the `promql` source for them), no pooler or scheduled-backup objects.

## Request rate

One list request per poll (500 objects per page, at most 20 pages), every 30 seconds by default.
