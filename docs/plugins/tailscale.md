# Tailscale plugin (`tailscale`)

Watches the devices of your tailnet that you mark as infrastructure (routers, servers). Phones and laptops are counted
but are never problems. Two ways to read them:

- **Cloud API** (the default): an OAuth client of your tailnet. Needs outbound internet access from the ttywall server.
  Sees every device.
- **Local node** (option `socket_path`): the LocalAPI of a `tailscaled` on its Unix socket, see
  [below](#reading-a-local-node-localapi). No OAuth client and no secret; sees less.

## The account to create (cloud API)

In the Tailscale admin console (Settings, OAuth clients) create an **OAuth client** with the single read-only scope
**`devices:core:read`** (add a routes read scope only if you want route approval shown and your tailnet offers it
as a separate scope; the device list already carries advertised and enabled routes). Enter the client ID as the `client_id` option and
the client secret as the `client_secret` secret. No API key and no write scope are needed or used.

- The plugin exchanges the client credentials for an access token (`POST /api/v2/oauth/token`, form
  `grant_type=client_credentials`); this is the **only** non-`GET` request, and it changes nothing at Tailscale. The
  access token lasts an hour; the plugin keeps it in memory only, replaces it two minutes before it expires and once
  after a `401`. The client secret is read from ttywall's secret store at each exchange, never logged.
- A rejected client (wrong secret, revoked) shows `auth failed`; a missing scope shows `auth failed` with the scope
  named. Neither is retried quickly.

## Reading a local node (LocalAPI)

Set `socket_path` to the Unix socket of a `tailscaled`; `client_id`, `client_secret`, `tailnet` and `api_base` are then
not used. ttywall sends one request, `GET /localapi/v0/status`, with the Host header `local-tailscaled.sock`. That path
is a closed list in the code and there is no other request method, so ttywall cannot log out, change preferences or
routes, or send files.

**Run ttywall as a user that the daemon treats as read-only.** On Linux the socket is world-writable and `tailscaled`
decides by the caller's user ID: root, the user `tailscaled` itself runs as, members of its admin group and the
configured operator (`tailscale set --operator`) may write; everyone else may only read. The ttywall container runs as
uid 10001, so keep that uid out of those four. ttywall itself never writes, but the daemon then refuses writes from a
compromised ttywall too.

What differs from the cloud API:

- Only the node itself and the peers that the tailnet's access rules let it see are listed. A device hidden by the
  rules is simply absent, not a problem: check the device count and allow the node to reach what you want to watch.
- Exit nodes of the Mullvad add-on and nodes of users this node is shared with are left out, as in `tailscale status`.
- No "advertised but not approved" routes and no "client update available": the status does not carry them. The client
  version is shown only for the node itself.
- A watched route is served when an online node lists it in `PrimaryRoutes` or `AllowedIPs`. With several routers for
  one route the count may show only the one in use.
- When `tailscaled` is not running, is logged out or has lost the control server, the source fails (old data with its
  age, one `unknown` problem) instead of showing what the daemon remembers.

### Docker

A `tailscaled` on the Docker host: mount its **directory** (the socket file is recreated when the daemon restarts) and
set `socket_path: /var/run/tailscale/tailscaled.sock`.

```yaml
services:
  ttywall:
    volumes:
      - /var/run/tailscale:/var/run/tailscale:ro     # read-only still allows connecting to the socket
```

Or a container of its own, which is one more device in your tailnet (give the auth key once; the state stays in the
volume):

```yaml
services:
  tailscale:
    image: tailscale/tailscale:stable
    hostname: ttywall-status
    environment:
      TS_AUTHKEY: ${TS_AUTHKEY}
      TS_STATE_DIR: /var/lib/tailscale
      TS_SOCKET: /var/run/tailscale/tailscaled.sock
      TS_USERSPACE: "true"          # no TUN device and no NET_ADMIN needed
    volumes:
      - ts-state:/var/lib/tailscale
      - ts-sock:/var/run/tailscale
  ttywall:
    volumes:
      - ts-sock:/var/run/tailscale
volumes:
  ts-state: {}
  ts-sock: {}
```

### Kubernetes sidecar

A second container in the ttywall pod, sharing the socket through an `emptyDir`. The Helm chart has no setting for
extra containers, so patch the rendered Deployment (kustomize, on top of `deploy/kubernetes`):

```yaml
# patch-tailscale.yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: ttywall
spec:
  template:
    spec:
      containers:
        - name: tailscale
          image: tailscale/tailscale:stable
          env:
            - name: TS_AUTHKEY
              valueFrom: {secretKeyRef: {name: ttywall-tailscale, key: authkey}}
            - {name: TS_KUBE_SECRET, value: ""}          # no Kubernetes Secret, so no extra RBAC
            - {name: TS_STATE_DIR, value: /var/lib/tailscale}
            - {name: TS_SOCKET, value: /var/run/tailscale/tailscaled.sock}
            - {name: TS_USERSPACE, value: "true"}
          securityContext:
            runAsUser: 1000                               # NOT 10001: the same uid as tailscaled could write
            runAsGroup: 1000
            runAsNonRoot: true
            allowPrivilegeEscalation: false
            capabilities: {drop: [ALL]}
          volumeMounts:
            - {name: ts-sock, mountPath: /var/run/tailscale}
            - {name: ts-state, mountPath: /var/lib/tailscale}
            - {name: ts-tmp, mountPath: /tmp}
        - name: ttywall
          volumeMounts:
            - {name: ts-sock, mountPath: /var/run/tailscale}
      volumes:
        - {name: ts-sock, emptyDir: {}}
        - {name: ts-state, emptyDir: {}}
        - {name: ts-tmp, emptyDir: {}}
```

With the state in an `emptyDir` every new pod joins the tailnet again: use a reusable, ephemeral, tagged auth key, or
give `ts-state` a volume claim. A NetworkPolicy must let the pod reach Tailscale.

### Home Assistant app

**The local mode does not work in the Home Assistant app.** The app is its own container and mounts no folder in which
another app's `tailscaled` socket could appear, and it starts no `tailscaled` of its own. Use the cloud API there.

### What was checked

The path, the Host header, the permission rule, the socket mode and the field names were read in Tailscale's source at
release `v1.106.7` (`ipn/localapi/localapi.go`, `ipn/ipnserver/`, `ipn/ipnauth/ipnauth.go`, `ipn/ipnstate/ipnstate.go`,
`ipn/ipnlocal/local.go`, `safesocket/unixsocket.go`, `cmd/containerboot/settings.go`). Tailscale does not promise that
the LocalAPI stays stable. **Not tried against a real `tailscaled`**, and neither are the Docker and Kubernetes examples
above (tests use a fake daemon with synthetic answers). Not verified either: how peers of a highly available route are
reported.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `client_id` | string |  | **OAuth client ID.** ID of the OAuth client (the client secret is a secret option). Needed unless a tailscaled socket is given |
| `tailnet` | string | `"-"` | **Tailnet.** Tailnet name, or - for the one the OAuth client belongs to |
| `api_base` | string (uri) | `"https://api.tailscale.com"` | **API base URL.** Only changes for a self-hosted control server or a test *Advanced.* |
| `socket_path` | string |  | **tailscaled socket.** Path of a tailscaled Unix socket, e.g. /var/run/tailscale/tailscaled.sock. Set: read this node's LocalAPI, not the cloud API (no OAuth client) |
| `infra_tags` | list of text |  | **Infrastructure tags.** One per line, e.g. tag:infra. Devices with one of these tags are watched |
| `infra_names` | list of text |  | **Infrastructure names.** One per line, host names or * globs (router*). Also watched |
| `watch_routes` | list of text |  | **Watched routes.** Subnets (192.0.2.0/24) that must have an online router with the route approved |
| `offline_after` | integer | `300` | **Offline after.** Seconds a watched device may be offline before it is a problem (s) |
| `key_expiry_warn_days` | integer | `14` | **Key expiry warning.** Days before a node key expires at which to warn (d) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.offline` | `ok` / `info` / `warn` / `crit` | `"crit"` | **offline.** |
| `severity.key_expiring` | `ok` / `info` / `warn` / `crit` | `"warn"` | **key expiring.** |
| `severity.key_expired` | `ok` / `info` / `warn` / `crit` | `"crit"` | **key expired.** |
| `severity.route_unapproved` | `ok` / `info` / `warn` / `crit` | `"warn"` | **route unapproved.** |
| `severity.no_router` | `ok` / `info` / `warn` / `crit` | `"crit"` | **no router.** |
| `severity.update` | `ok` / `info` / `warn` / `crit` | `"info"` | **update.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `client_secret` | Secret of an OAuth client with the read-only scope devices:core:read | `client_secret_file: /path` or `client_secret_env: VARIABLE` |
<!-- END GENERATED:options -->

Choose the watched devices with `infra_tags` (ACL tags such as `tag:infra`) and `infra_names` (host names, `*` globs).
A device matching either is watched; with neither set nothing is watched and the box only shows counts.

## What counts as a problem

Only for watched devices:

| Condition | Severity (key in `severity`) |
|---|---|
| Offline for longer than `offline_after` (default 5 minutes; shorter outages are `info`) | crit (`offline`) |
| Node key expires in less than `key_expiry_warn_days` (default 14); devices with key expiry disabled are skipped | warn (`key_expiring`) |
| Node key already expired | crit (`key_expired`) |
| Subnet route advertised but not approved | warn (`route_unapproved`) |
| A route in `watch_routes` that no online device has approved | crit (`no_router`) |
| Client update available | info (`update`) |

"Online" is `connectedToControl`; the offline time is counted from `lastSeen`. A watched route is served when any
online device of the tailnet (watched or not) has it among its enabled routes. `<host>` is the first label of the
device's MagicDNS name, which is unique in the tailnet (an old entry of a reinstalled machine that kept its OS host name
is its own item, `router1-1`); `infra_names` matches that name or the OS host name. Item keys: `device/<host>`,
`key/<host>`, `routes/<host>`, `update/<host>`, `route/<cidr>`. Nothing is acknowledgeable upstream: Tailscale has no
acknowledgement concept.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `devices` | Watched devices: state, time offline, days until key expiry, client version. | `max` |
| `summary` | Devices online, watched devices online, watched routes served, problems. | none |
| `problems` | This source's problem list. | `max` |

## Request rate

Cloud API: one `GET /api/v2/tailnet/<tailnet>/devices?fields=all` every 60 seconds, plus one token exchange per hour.
There is no stream (webhooks need a public endpoint). `Test` lists the devices once.

With `socket_path`: one `GET /localapi/v0/status` on the local socket per interval (60 seconds by default; it is local,
so a shorter `interval` costs little). The status is polled, there is no stream.
