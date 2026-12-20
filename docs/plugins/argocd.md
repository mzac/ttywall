# Argo CD plugin (`argocd`)

Shows the [Argo CD](https://argo-cd.readthedocs.io) applications of a Kubernetes cluster: health, sync status and
failed syncs. It reads the `Application` objects (`argoproj.io/v1alpha1`) through the Kubernetes API every 30
seconds, so it needs no Argo CD token or account. Read-only: it only sends `GET` requests to the list URL of the
`applications` resource, never touches Secrets, and never syncs, refreshes or changes an application. It polls
instead of watching.

The connection works as in the [kubernetes plugin](kubernetes.md): inside the cluster the ServiceAccount of ttywall
is used; otherwise paste a kubeconfig (secret `kubeconfig_data`), give a `kubeconfig` file path, or set `api_server`
with the `token` secret.

## The permission to grant

`get` and `list` on `applications` in the API group `argoproj.io`. Helm: `rbac.extraResources: [{apiGroups:
[argoproj.io], resources: [applications]}]`. Kustomize: add `rbac-argocd.yaml` to
`deploy/kubernetes/kustomization.yaml`. Both stay read-only (the CI RBAC check applies).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `kubeconfig` | string |  | **Kubeconfig file.** Path of a kubeconfig file on the server; or paste one above |
| `context` | string |  | **Kubeconfig context.** Of the pasted kubeconfig or the file; empty: its current-context |
| `api_server` | string (uri) |  | **API server URL.** https://host:6443; needs the token secret. Empty: in-cluster |
| `namespace` | string | `"argocd"` | **Argo CD namespace.** Where the Application objects live; empty: all namespaces |
| `ignore_apps` | list of text |  | **Ignore applications.** Patterns (* and ?) of the name, namespace/name or project/name: not published, so never a problem |
| `grace` | integer | `600` | **Grace.** Seconds an application may be out of sync or progressing before it is a problem; until then it is info (s) |
| `severity` | group |  | **Severity mapping.** out_of_sync and progressing apply after the grace time; out_of_sync is info by default (manual sync): set warn where every app syncs itself *Advanced.* |
| `severity.degraded` | `ok` / `info` / `warn` / `crit` | `"crit"` |  |
| `severity.missing` | `ok` / `info` / `warn` / `crit` | `"crit"` |  |
| `severity.sync_failed` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.out_of_sync` | `ok` / `info` / `warn` / `crit` | `"info"` |  |
| `severity.progressing` | `ok` / `info` / `warn` / `crit` | `"warn"` |  |
| `severity.unknown` | `ok` / `info` / `warn` / `crit` | `"info"` |  |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `token` | Bearer token (only with api_server; in a cluster the ServiceAccount token is used) | `token_file: /path` or `token_env: VARIABLE` |
| `kubeconfig_data` | Pasted kubeconfig (YAML; replaces the in-cluster default) | `kubeconfig_data_file: /path` or `kubeconfig_data_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

One item per application (`app/<namespace>/<name>`), with the worst of these conditions:

| Condition | Severity (key in `severity`) |
|---|---|
| Health `Degraded` | crit (`degraded`) |
| Health `Missing` | crit (`missing`) |
| The last sync operation failed (`Failed` or `Error`) and the application is not synced since | warn (`sync_failed`) |
| Sync status `OutOfSync` | info (`out_of_sync`); when set higher, it applies only after `grace` (default 10 minutes), before that `info` |
| Health `Progressing` for longer than `grace` | warn (`progressing`); before that `info` |
| Health or sync status `Unknown` | info (`unknown`) |
| Health `Suspended`, or healthy and synced | ok |
| API server not reachable, or Argo CD not installed | the source is `failed`: an unknown problem, the last data stays with its age |
| Wrong token, or no permission for applications | `auth failed`, not retried quickly |

Clusters with manual sync are often `OutOfSync` on purpose, so `OutOfSync` alone is info by default. Where every
application syncs itself, set `severity.out_of_sync` to `warn`; applications that should never show can be listed
in `ignore_apps` (patterns with `*` and `?` matched against `name`, `namespace/name` and
`project/name`). `namespace` defaults to `argocd`; empty reads the applications of all namespaces (then names are
shown as `namespace/name`).

## Widgets

| Widget | Shows |
|---|---|
| `summary` | KPI blocks: applications (healthy or unhealthy), progressing, out of sync, sync failed. Renders from 40x8 |
| `apps` | A table of applications, the worst first: health, sync status (`failed` after a failed sync), project |
| `problems` | The problems this source raises |

## Not built

The Argo CD REST API (with a read-only token) is not used; the Kubernetes API carries the same status.

## Request rate

One list request per poll (500 objects per page, at most 20 pages), every 30 seconds by default.
