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
helm install ttywall charts/ttywall -n ttywall \
  --set secretKey.existingSecret=ttywall-key --set adminPasswordSecret.existingSecret=ttywall-admin
```

Both `existingSecret` values are **required**: the chart refuses to render without them. Defaults worth knowing:

| Value | Default | |
|---|---|---|
| `persistence.enabled` | `true` | PVC `ttywall` (100Mi, ReadWriteOnce) on `/data`: the database lives there. Block or local storage, **not NFS/SMB**. `false` = emptyDir, for trying it out only |
| `service.display` | `LoadBalancer` 8443 | Displays connect here (TLS, WebSocket, pairing, `/client/install.sh`) |
| `service.http` | `ClusterIP` 8080 | The web interface |
| `ingress.enabled` | `false` | With `hosts`, `tls`, `className`. `ingress.websocket: true` adds the ingress-nginx timeouts that live updates need; Traefik, Envoy and HAProxy need nothing |
| `trustedProxies` | `[]` | CIDRs of the ingress controller, so `X-Forwarded-*` headers are believed (`TTYWALL_TRUSTED_PROXIES`) |
| `config` | `{}` | Optional bootstrap file (`/config/ttywall.yaml`); objects in it are locked in the web interface. A changed ConfigMap is picked up by ttywall within about a minute (kubelet sync) plus a few seconds, without a pod restart. `existingConfigMap` uses your own |
| `secrets.<id>.existingSecret` | none | Mounted at `/secrets/<id>/` (no subPath, so rotation works); reference it from the bootstrap file as `token_file: /secrets/<id>/token` |
| `sshHostKey.existingSecret` | none | Turns on the optional SSH pty viewer Service (also set `ssh.listen` in `config.server`) |

The `ttywall-reader` ClusterRole is read-only (get/list/watch), has no Secrets and no wildcards; CI renders the chart and fails otherwise.

## Plain manifests (kustomize)

```sh
kubectl apply -k deploy/kubernetes
```

The same objects without Helm: namespace (with the `restricted` label), ServiceAccount, ClusterRole + binding, PVC,
Deployment, the two Services. `ingress.yaml` and `service-ssh.yaml` are optional (uncomment them in `kustomization.yaml`
after editing). Change the image tag in `kustomization.yaml`.

## Notes

- Probes: `/livez` (event loop and render loop), `/readyz`.
- The first administrator exists only while the database has no user; changing the Secret later does not change the password.
- Update: a new image tag; the database migrates at start. Back up the PVC (volume snapshot) with the Secret's key.
- Talos support needs the `talosctl` binary and its credential Secret; see `docs/plugins/talos.md`.
