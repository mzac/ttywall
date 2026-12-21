# Talos plugin (`talos`)

Shows node stage, system services, etcd membership, Talos version drift, system volumes and the control plane VIP of
a Talos Linux cluster. It runs `talosctl` as a subprocess; the plugin is **read-only by construction**.

## The account to create

Create a **Talos ServiceAccount** (CRD `talos.dev/v1alpha1`) with the role **`os:reader`**. Talos writes a Secret
holding a talosconfig and renews it in place; mount that Secret into the ttywall container **without `subPath`** (so the
renewals arrive) and give the path of the file as `talosconfig_path`, **or paste the talosconfig** into the source form
(write-only secret `talosconfig`, stored encrypted, never shown, exported or put in an unencrypted backup). The
cluster's machine config must allow the namespace and role (`KubeTalosAPIAccessConfig`: `allowedRoles:
[os:reader]`, `allowedKubernetesNamespaces: [...]`).

- **Pasted talosconfig.** ttywall parses it only for its context names and the `nodes` / `endpoints` of the chosen
  context. The form's drop-down is filled by "Read contexts" (`POST /api/v1/plugin-types/talos/contexts`: names
  only). `nodes` and `endpoints` taken from the file can be overridden in the form. For every `talosctl` call the
  text is written to a private temporary file (directory 0700, file 0600) that is removed right after the call; the
  chosen context becomes the file's default context in that copy (no extra `talosctl` flag, the allow-list is
  unchanged). Test runs one allowed read (`get machinestatus`) on the first node.
- With a **file path** the credential is the file: ttywall never reads it; only `talosctl` does, and its
  content is never logged. An expired or rejected talosconfig, or a role that cannot read a resource, shows
  `auth failed` (retried slowly).
- `os:reader` is still sensitive (it can read service logs, though this plugin never asks for them): keep this
  credential in **one container only**. With the sidecar (next section) that is not the ttywall container.
- `talosctl` must be on the server's `PATH` (or set `binary`); the container image of ttywall must ship it.
- **The allow-list.** Every command line is `talosctl --talosconfig <file> --nodes <node> [--endpoints <ep>] get
  <resource> -o json` with `<resource>` one of exactly: `machinestatus`, `services`, `members`, `etcdmembers`,
  `addressstatus`, `volumestatus`, `extensions`. The line is checked right before it runs
  (`check_argv`); `reboot`, `reset`, `apply-config`, `upgrade`, `bootstrap`, `get secrets`, `get machineconfig`,
  other flags, other resources, anything, is refused and never executed. A test enforces that every other
  command is rejected. The `binary` option can only be `talosctl` or an absolute path ending
  in `/talosctl` (schema pattern, and checked again before every run): which program runs is not something the web
  interface can choose.
- `talosctl` runs with an empty environment (only `PATH`), no stdin, a timeout (`command_timeout`, 20 s) after which it
  is killed, at most two at a time. Its error text is never copied into ttywall (it is classified, not quoted).

## Sidecar: the credential outside the ttywall container (Kubernetes)

Optional. A second container of the same pod, from the same image, holds the talosconfig and runs `talosctl`:
`ttywall talos-sidecar --talosconfig /secrets/talos/config --out /run/talos/summary.json [--nodes a,b] [--endpoint e]
[--interval 30] [--timeout 20] [--once]`. Every round it makes the same allow-listed read calls as above (the same code)
and writes the raw resource documents (machine status, services, members, etcd members, volumes, addresses,
extensions: no machine config, no secrets, no logs) as one JSON file, atomically, into a directory shared through an
`emptyDir`. A failed round is written as an error (`auth` or `failed`) so that the source shows `auth failed` or
`failed` exactly as without the sidecar. The sidecar listens on no port and has no ttywall data, key or API.

In the ttywall container the source uses that file and runs **no** `talosctl`: set `summary_path:
/run/talos/summary.json` (leave `talosconfig_path` and the pasted `talosconfig` empty). `nodes` limits the nodes shown
(default: all in the file), `vip`, `volume_warn` and the severities still apply here. The source fails when the file is
missing, unreadable, from another format version, reports an error, or is older than `summary_max_age` (120 s: a stuck
sidecar is not shown as healthy). The ttywall container mounts the directory read-only.

With the Helm chart: `talos.sidecar.enabled: true` and `talos.sidecar.existingSecret` (the Secret Talos writes for the
ServiceAccount, key `config` by default; left empty with `talos.serviceAccount.create: true`, the chart uses the Secret of
that ServiceAccount); see docs/kubernetes.md. Off by default. Both containers keep the Pod Security
`restricted` settings (non-root, read-only root file system, no capabilities). The sidecar uses the talosconfig's default context.
The sidecar still polls; the watch below is for the direct mode (no sidecar).

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `talosconfig_path` | string |  | **talosconfig file.** Path of a mounted talosconfig (a Kubernetes Secret volume, without subPath so that renewals arrive); only talosctl reads it. Or paste one above |
| `context` | string |  | **talosconfig context.** Of the pasted talosconfig; empty: its own default context |
| `nodes` | list of text |  | **Nodes.** One per line: node IP addresses or host names, as talosctl --nodes takes them. Empty: the pasted talosconfig's nodes (else its endpoints) |
| `endpoints` | list of text |  | **Endpoint.** Optional single endpoint to talk through (default: the talosconfig's; overrides the file) *Advanced.* |
| `binary` | string | `"talosctl"` | **talosctl binary.** talosctl, or an absolute path ending in /talosctl (no other program can be chosen here: which executables run is not something the web interface decides) *Advanced.* |
| `summary_max_age` | integer | `120` | **Summary maximum age.** Older than this the source fails (the sidecar is stuck or gone) (s) *Advanced.* |
| `summary_path` | string |  | **Sidecar summary file.** Absolute path of the JSON summary written by the `ttywall talos-sidecar` container (shared emptyDir, /run/talos/summary.json). When set, no talosctl runs here and no credential is needed in this container *Advanced.* |
| `vip` | string |  | **API virtual IP.** Control plane VIP (192.0.2.10); a problem if no control plane node holds it |
| `volume_warn` | number | `85` | **Volume usage warning.** (%) |
| `command_timeout` | integer | `20` | **Command timeout.** (s) *Advanced.* |
| `watch` | boolean | `false` | **Watch for changes.** Also stream machine status, services and volumes with talosctl get --watch (read only): a change polls at once; the regular poll stays as the fallback. One long talosctl per node and resource; ignored with a sidecar summary *Advanced.* |
| `slow_every` | integer | `10` | **Slow resources every.** Extensions change rarely: read them every N polls *Advanced.* |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.node_unreachable` | `ok` / `info` / `warn` / `crit` | `"crit"` | **node unreachable.** |
| `severity.stage` | `ok` / `info` / `warn` / `crit` | `"warn"` | **stage.** |
| `severity.not_ready` | `ok` / `info` / `warn` / `crit` | `"warn"` | **not ready.** |
| `severity.service` | `ok` / `info` / `warn` / `crit` | `"warn"` | **service.** |
| `severity.etcd_member` | `ok` / `info` / `warn` / `crit` | `"crit"` | **etcd member.** |
| `severity.drift` | `ok` / `info` / `warn` / `crit` | `"warn"` | **drift.** |
| `severity.volume` | `ok` / `info` / `warn` / `crit` | `"warn"` | **volume.** |
| `severity.vip` | `ok` / `info` / `warn` / `crit` | `"crit"` | **vip.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `talosconfig` | Pasted talosconfig (YAML; or give the path of a mounted file) | `talosconfig_file: /path` or `talosconfig_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Object | Condition | Severity (key in `severity`) |
|---|---|---|
| Node | `talosctl` cannot reach it (the other nodes are still shown) | crit (`node_unreachable`) |
| Node | `machinestatus` stage is not `running` (booting, installing, upgrading, rebooting, ...) | warn (`stage`) |
| Node | Stage `running` but not ready (unmet conditions are named) | warn (`not_ready`) |
| Service | Not running (and not finished), or running and unhealthy, on any node | warn (`service`) |
| etcd | A configured node that runs etcd (an `etcd` service, or the control plane role in `members`) answers but has no local etcd member (`etcdmembers` is a per-node resource: id `local`, `spec.memberID`) | crit (`etcd_member`) |
| Version | A node runs a Talos version other than the majority (a tie flags all of them) | warn (`drift`) |
| Extensions | A node's extension set (name and version) differs from the majority: this stands in for "install image differs", because the installer image decides the extensions | warn (`drift`) |
| Volume | `volumestatus` phase `failed` or `missing`, or used share at or above `volume_warn` (85 %) | warn (`volume`) |
| API VIP | `vip` is set and no node that answered holds it as an address; unknown (not crit) while a node is unreachable | crit (`vip`) |

All nodes unreachable fails the source (`failed`; the box shows the age of the old data); a rolling upgrade shows
warnings (`stage`, `drift`) while it runs, by design. Item keys: `node/<n>`, `service/<n>/<id>`, `volume/<n>/<id>`,
`version/<n>`, `extensions/<n>`, `etcd/<host>` (host name from `members`, else the node entry), `vip/api`, with `<n>`
the node entry you configured. Only the nodes you list are asked: list every control plane node.

**Not implemented (yet): etcd "no leader" and etcd alarms.** They need `talosctl etcd status` and `etcd alarm list`,
which are not COSI resources and have no `-o json` output on the versions we know of; adding them means widening the
allow-list and was left out on purpose. **VERIFY** volume usage: the `used` and `size` fields of the `volumestatus` spec
differ between Talos versions; when they are absent only the phase is checked.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `nodes` | One row per node: stage, role, unhealthy services, Talos version (UNREACHABLE when it does not answer). | `max` |
| `summary` | Nodes answering, etcd members, VIP holder, problems. | none |
| `problems` | This source's problem list. | `max` |

## Request rate

Per poll (30 s) and node: `machinestatus`, `services`, `volumestatus` (+ `addressstatus` when `vip` is set), plus
`members` once from the first node that answers, `etcdmembers` on each node that runs etcd; `extensions` only every `slow_every`-th poll (10).
That is about 3 to 4 `talosctl` runs per node, at most 2 at a time, each a short gRPC call. Not a stream unless `watch` is on: then one long
`talosctl get <resource> --watch -o json` runs per node for `machinestatus`, `services` and `volumestatus` (read-only, same
allow-list check, nothing else can be streamed); any change after the initial documents polls at once (changes within 1 s
are collected into one poll), a stream that ended is started again after 10 s (doubling up to 5 min while it keeps ending within a minute, e.g. a node that is down), and the regular poll stays as the fallback. With a pasted talosconfig, the temporary copy a stream needs is deleted as soon as talosctl answers. Ignored with `summary_path`. `Test` reads `machinestatus` of the first node.
