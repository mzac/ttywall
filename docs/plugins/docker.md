# Docker plugin (`docker`)

Shows what a Docker Engine reports about its containers: containers that crash-loop, are unhealthy, are stopped
although they should run, and the host (Docker version, CPUs, memory, images). It covers hosts that are not part of
a Kubernetes cluster. Read-only: it only issues `GET /info`, `GET /containers/json?all=1` and
`GET /containers/<id>/json` (inspect, for the restart policy and the restart count). It never creates, starts, stops,
restarts, removes or executes anything, and it never reads logs.

## The account to create: a read-only socket proxy (never the raw socket)

The Docker socket is root on the host: whoever can write to it owns the machine. Do not mount `/var/run/docker.sock`
into ttywall. Run a socket proxy next to the engine that only lets the GET requests above through, and point `url` at
the proxy. Example with [tecnativa/docker-socket-proxy](https://github.com/Tecnativa/docker-socket-proxy) (the socket
is mounted read-only into the proxy only, the proxy is not published beyond the network ttywall can reach):

```yaml
services:
  docker-proxy:
    image: tecnativa/docker-socket-proxy
    environment:
      CONTAINERS: 1   # /containers/json and /containers/<id>/json
      INFO: 1         # /info
      IMAGES: 1       # optional; the image count comes from /info
      POST: 0         # the default: no write request is ever forwarded
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
    ports:
      - "192.0.2.10:2375:2375"   # a private address ttywall can reach, never 0.0.0.0
    restart: unless-stopped
```

Then `url: http://docker-proxy.example.net:2375`. Keep everything else (`EXEC`, `SERVICES`, `SECRETS`, `VOLUMES`,
`NETWORKS`, `SWARM`, `BUILD`, `COMMIT`, ...) at its default `0`. Be aware that `CONTAINERS=1` also lets a client read
container logs and inspect output, which contains each container's environment variables; the proxy is a trust
boundary, so bind it to a private network segment and firewall it to ttywall's address. ttywall reads only the state, health,
restart policy and restart count from the inspect answer and never stores the rest. A proxy that answers 403 (for
example `CONTAINERS` is 0) shows as `auth failed`, not as a failing connection.

### Or: an engine's TCP endpoint with TLS client certificates

An engine started with `--tlsverify` (port 2376) can be read directly with a client certificate. Be aware that such a
client can also change things (that is what a Docker client certificate is for), so prefer the proxy; ttywall itself
still issues only the GET requests above. Set `url: https://node1.example.net:2376`, `ca_file` (the engine's CA),
`client_cert` and `client_key` (PEM files on the ttywall server, for example mounted from a Kubernetes Secret or a
Docker secret). The key is read from the path, it is not pasted into the settings. A `fingerprint` cannot be combined
with a client certificate. In the web interface the two certificate options are under "advanced".

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `url` * | string (uri) |  | **Endpoint.** Base URL of a read-only Docker socket proxy (http://docker-proxy.example.net:2375) or of an engine's TCP endpoint with TLS (https://node1.example.net:2376). Never the raw socket |
| `client_cert` | string |  | **Client certificate file.** PEM file of the TLS client certificate (with the CA file option for the engine's CA) *Advanced.* |
| `client_key` | string |  | **Client key file.** PEM file of the client certificate's private key (a path on the server, not the key itself) *Advanced.* |
| `ignore` | list of text |  | **Ignore containers.** One per line: container name patterns (* and ? work) that never raise a problem |
| `restart_warn` | integer | `3` | **Warn at restarts.** Warning when a running container has restarted this many times and started within the restart window. 0: never |
| `restart_window` | integer | `3600` | **Restart window.** A restart count only counts while the container started less than this long ago (s) |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| Container restarting (a crash loop) | crit |
| Container `dead` | crit |
| Container exited or never started, with a restart policy (`always`, `unless-stopped`, `on-failure` with a non-zero exit) | crit |
| Running container whose health check says `unhealthy` | warn |
| Paused container | warn |
| Running container that restarted `restart_warn` times or more and started within `restart_window` (flapping) | warn |
| Exited with a non-zero code and no restart policy | info |
| Exited with code 0 and no restart policy; running healthy | ok |
| The proxy or engine is not reachable or answers garbage | the source is `failed`: an unknown problem, last data stays with its age |
| The proxy refuses the requests (403) | `auth failed`, not retried quickly |

An `unless-stopped` container that you stopped by hand looks the same as one that died (Docker keeps the policy and
an exit code); list it under `ignore` (container name patterns, `*` and `?`) or remove it. Restart counts reset when a
container is recreated.

## Widgets

`summary` (running, unhealthy, restarting, stopped and a host line), `containers` (all containers, worst first;
options `max`, `problems_only`), `problems`.

## Request rate

Every `interval` (30 s by default): `/info`, one container list, and one inspect per container (at most 200, four at a
time). The events stream (`/events`) is not used.
