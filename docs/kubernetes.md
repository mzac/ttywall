# ttywall on Kubernetes

One replica (`strategy: Recreate`), uid 10001 from the start, read-only root file system, all capabilities dropped,
`seccompProfile: RuntimeDefault`: it runs in a namespace with Pod Security `restricted`. Two ways to install; both need
the same two Secrets, which you create by hand (neither the chart nor the manifests contain a Secret, and a plain
`kubectl apply` of a manifest with data would leave the values in the last-applied annotation):

```sh
kubectl create namespace ttywall
kubectl -n ttywall create secret generic ttywall-key   --from-literal=key="$(openssl rand -base64 32)"
kubectl -n ttywall create secret generic ttywall-admin --from-literal=password='choose at least 10 characters'
```

`ttywall-key` is the master key for secrets stored in the database (keep a copy elsewhere; a lost key means re-entering
credentials, nothing else). `ttywall-admin` presets the first administrator (there is no `admin`/`admin` here).

## Helm

```sh
helm install ttywall oci://ghcr.io/mzac/charts/ttywall --version X.Y.Z -n ttywall \
  --set secretKey.existingSecret=ttywall-key --set adminPasswordSecret.existingSecret=ttywall-admin
```

The chart is pushed to `oci://ghcr.io/mzac/charts/ttywall` by every release tag `vX.Y.Z`, with chart version and
`appVersion` equal to the release (Helm 3.8 or later); the first chart in the registry is that of the release after
1.0.0. `helm show values oci://ghcr.io/mzac/charts/ttywall --version X.Y.Z`
lists the values; `helm upgrade ttywall oci://ghcr.io/mzac/charts/ttywall --version X.Y.Z -n ttywall --reuse-values`
moves to another release. From a clone of the repository, `helm install ttywall charts/ttywall -n ttywall ...` (same
`--set` flags) installs the chart of that checkout instead, for example from `main` between releases.
The image the chart runs is signed with cosign (keyless; `cosign verify` in [docker.md](docker.md#verifying-a-download)); the
chart itself is not signed yet.

Both `existingSecret` values are **required**: the chart refuses to render without them. Defaults worth knowing:

| Value | Default | |
|---|---|---|
| `persistence.enabled` | `true` | PVC `ttywall` (100Mi, ReadWriteOnce) on `/data`: the database lives there. Block or local storage, **not NFS/SMB**. `false` = emptyDir, for trying it out only |
| `service.display` | `LoadBalancer` 8443 | Displays connect here (TLS, WebSocket, pairing, `/client/install.sh`) |
| `service.http` | `ClusterIP` 8080 | The web interface |
| `ingress.enabled` | `false` | With `hosts`, `tls`, `className`. `ingress.websocket: true` adds the ingress-nginx timeouts that live updates need; Traefik, Envoy and HAProxy need nothing |
| `httpRoute.enabled` | `false` | Gateway API `HTTPRoute` for the web interface instead of an Ingress (needs the CRDs and a Gateway). Set `parentRefs` (required), `hostnames`, `path`, optional `timeouts` (live updates and the display WebSocket are long-lived: `{request: 0s}` where the Gateway supports it). Displays can connect through it as `https://<hostname>` with the Gateway's public certificate (no pin, system trust store), or to `service.display`. Add the Gateway's addresses to `trustedProxies` |
| `logFormat` | `text` | `json`: one JSON object per log line (`TTYWALL_LOG_FORMAT`) |
| `trustedProxies` | `[]` | CIDRs of the ingress controller, so `X-Forwarded-*` headers are believed (`TTYWALL_TRUSTED_PROXIES`) |
| `config` | `{}` | Optional bootstrap file (`/config/ttywall.yaml`); objects in it are locked in the web interface. A changed ConfigMap is picked up by ttywall within about a minute (kubelet sync) plus a few seconds, without a pod restart. `existingConfigMap` uses your own |
| `secrets.<id>.existingSecret` | none | Mounted at `/secrets/<id>/` (no subPath, so rotation works); reference it from the bootstrap file as `token_file: /secrets/<id>/token` |
| `sshHostKey.existingSecret` | none | Turns on the optional SSH pty viewer Service (also set `ssh.listen` in `config.server`) |

The `ttywall-reader` ClusterRole is read-only (get/list/watch), has no Secrets and no wildcards; CI renders the chart and fails otherwise. It includes `get`/`list` on `metrics.k8s.io` nodes and pods (CPU and memory of the usage widgets; harmless without metrics-server). `rbac.kubeletStats: true` (default `false`) adds `get` on `nodes/proxy` for node disk, network and uptime: that permission reaches the whole kubelet API, exec included, so it is opt-in (kustomize: add `rbac-kubelet-stats.yaml`); see [the kubernetes plugin page](plugins/kubernetes.md#what-each-widget-needs).

The [longhorn plugin](plugins/longhorn.md) needs read access to the `longhorn.io` resources: add `rbac.extraResources: [{apiGroups: [longhorn.io], resources: [volumes, nodes, engines, backups, backupvolumes]}]` (kustomize: add `rbac-longhorn.yaml`). Still get/list/watch only, no Secrets.

The [certs plugin](plugins/certs.md) reads cert-manager `Certificates` with its option `certmanager`: add `rbac.extraResources: [{apiGroups: [cert-manager.io], resources: [certificates]}]` (kustomize: add `rbac-certmanager.yaml`). Still get/list/watch only, no Secrets (the plugin reads the `Certificate` resource, never the Secret that holds the key pair).

## Plain manifests (kustomize)

```sh
kubectl apply -k deploy/kubernetes
```

The same objects without Helm: namespace (with the `restricted` label), ServiceAccount, ClusterRole + binding, PVC,
Deployment, the two Services. `ingress.yaml` and `service-ssh.yaml` are optional (uncomment them in `kustomization.yaml`
after editing). Change the image tag in `kustomization.yaml`.

`httproute.yaml` is the Gateway API alternative to `ingress.yaml` (the same route as the chart's `httpRoute`; needs the
Gateway API CRDs and a Gateway): set the Gateway in `parentRefs` and the host name, then uncomment it in
`kustomization.yaml`. It turns the request timeout off (`timeouts: {request: 0s}`) for live updates and the display
WebSocket; remove that block if your Gateway does not support timeouts. Add the Gateway's addresses to
`TTYWALL_TRUSTED_PROXIES`.

## Pulling backups with a CronJob

Besides volume snapshots, a job can copy the newest backup (manual or scheduled, made in Settings > Backup) out of the
pod with an API token. The endpoint needs a token with scope `admin` (a backup holds the whole configuration), and it
answers only tokens, never a browser session. Create the token in Users > API tokens, or in the pod:

```sh
kubectl -n ttywall exec deploy/ttywall -- ttywall tokens create backup-job --scope admin --expires-days 365
kubectl -n ttywall create secret generic ttywall-backup-token --from-literal=token='ttwa_...'
```

```yaml
apiVersion: batch/v1
kind: CronJob
metadata: {name: ttywall-backup-pull, namespace: ttywall}
spec:
  schedule: "30 3 * * *"
  concurrencyPolicy: Forbid
  jobTemplate:
    spec:
      backoffLimit: 2
      template:
        spec:
          restartPolicy: Never
          securityContext: {runAsNonRoot: true, runAsUser: 10001, seccompProfile: {type: RuntimeDefault}}
          containers:
            - name: pull
              image: curlimages/curl:8.11.1
              securityContext: {allowPrivilegeEscalation: false, readOnlyRootFilesystem: true, capabilities: {drop: [ALL]}}
              env:
                - name: TOKEN
                  valueFrom: {secretKeyRef: {name: ttywall-backup-token, key: token}}
              command: [sh, -c]
              args:
                - >-
                  curl -fsS -H "Authorization: Bearer $TOKEN"
                  -o "/backups/ttywall-$(date +%Y%m%d).zip"
                  http://ttywall-http.ttywall.svc:8080/api/v1/system/backups/latest
              volumeMounts: [{name: backups, mountPath: /backups}]
          volumes:
            - name: backups
              persistentVolumeClaim: {claimName: ttywall-backups}  # your own claim, or another destination
```

The service name is `<release>-http` with Helm (`ttywall-http` for the release `ttywall`). Without a key inside the
archive (the default), restoring needs the same master key (`ttywall-key`). Revoke the token in Users > API tokens or
with `ttywall tokens revoke backup-job`.

## Notes

- Probes: `/livez` (event loop and render loop), `/readyz`.
- The first administrator exists only while the database has no user; changing the Secret later does not change the password.
- Update: a new image tag; the database migrates at start. Back up the PVC (volume snapshot) with the Secret's key.
- Sources that listen for LAN broadcasts (`weatherflow`, UDP 50222) do not receive anything in the pod network. Set
  `hostNetwork: true` (chart value, off by default; it also sets `dnsPolicy: ClusterFirstWithHostNet`). Pod Security
  `restricted` and `baseline` forbid host networking, so the namespace must be labelled `privileged`, and ports 8080
  and 8443 are then taken on the node (pin the pod to the node that is on the weather station's network with
  `nodeSelector`). The alternative that needs no host network: a UDP relay (`ttywall relay udp --listen 0.0.0.0:50222 --to <service>:50222`, docs/docker.md) on a LAN host that forwards the broadcasts
  to the pod (a Service of type `LoadBalancer`/`NodePort` for UDP) and the source's `port` set to the relay's port. A Raspberry Shake (`seismo`, UDP 8888) sends unicast: point it at such a
  Service directly, no relay needed.
- Talos support needs the `talosctl` binary and its credential Secret; see `docs/plugins/talos.md`. To keep the
  credential out of the ttywall container, enable the sidecar: `talos.sidecar.enabled: true` and
  `talos.sidecar.existingSecret: <the Secret Talos writes for the ServiceAccount>` (empty with
  `talos.serviceAccount.create: true`: that ServiceAccount's Secret; `key`, default `config`; optional
  `nodes`, `endpoint`, `interval`, `commandTimeout`, `resources`). The chart adds a second container from the same image
  (`ttywall talos-sidecar`, same Pod Security `restricted` settings) that mounts the Secret and writes
  `/run/talos/summary.json` to an `emptyDir`, which the ttywall container mounts read-only; set the `talos` source's
  `summary_path` to that path. Do not also list the Secret under `secrets:`. Off by default.

## Metrics

`/metrics` is open by default, like `/livez` and `/readyz`. To require a token, either set one under Settings > API tokens ("Token for /metrics"; it is stored encrypted and never shown again) or, for GitOps, create a Secret (`kubectl create secret generic ttywall-metrics --from-literal=token="$(openssl rand -hex 24)"`) and set `metricsAuth.existingSecret` (`metricsAuth.key`, default `token`). The chart then gives the token to the server as `TTYWALL_METRICS_TOKEN` (it wins over a token stored in the web interface) and to the `ServiceMonitor` (`authorization`) and `VMServiceScrape` (`bearerTokenSecret`) from the same Secret; the chart never creates or looks up the Secret. The probes stay open either way. The optional `PrometheusRule` (`prometheusRule.enabled`) includes `TtywallBackupStale`, which fires when `ttywall_backup_last_success_timestamp_seconds` is older than `prometheusRule.backupMaxAgeSeconds` (default two days); the series exists once a manual or scheduled backup was made. It also includes `TtywallDisplayClockOff` (a display's `ttywall_display_clock_skew_seconds` is more than `prometheusRule.clockSkewSeconds`, default 60, away from zero for 10 minutes; 0 leaves the alert out). It also includes `TtywallBackupMissing`, which fires when this release (job `<fullname>-http` in its namespace, as the chart's `ServiceMonitor`/`VMServiceScrape` scrape it) is up and was already scraped one `backupMaxAgeSeconds` window ago, but has had no `ttywall_backup_last_success_timestamp_seconds` series for that whole window, that is when no backup was made at all (a fresh install alerts after that window, not at once). Set `prometheusRule.backupExpected: false` if you do not want backups. With another scrape configuration (a different `job` label) the selector does not match and the alert stays silent.
