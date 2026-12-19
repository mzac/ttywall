# Ping plugin (`ping`)

Checks that the hosts you list are reachable and how fast they answer: round-trip time (average, min, max, jitter), loss,
a few hours of history for sparklines, and a problem when a host is slow, lossy or down. Typical setup: the router, the
NAS, the access points, a host on the internet.

Every poll (default **30 seconds**) sends `count` probes (default 3) to each target, 0.2 seconds apart, and at most 16
targets are probed at the same time. Start times inside a poll are spread over half a second, so many targets do not burst.

## The account to create

None: pinging needs no login. The ttywall host must be allowed to reach the targets. Which probe is used:

| Method | What is sent | What it needs |
|---|---|---|
| `icmp` (default) | ICMP echo requests (IPv4 and IPv6) on an *unprivileged ICMP datagram socket* | The group of the ttywall process must be inside the kernel setting `net.ipv4.ping_group_range` |
| `tcp` | A TCP connect to `port` (default 443, then 80), closed again at once; nothing is sent | Nothing special. A refused connection counts as no answer here (the service is down) |

If the kernel does not allow ICMP sockets, a target with method `icmp` **falls back to TCP** on its own and says so
(the list shows `tcp` in the `VIA` column, the summary names the reason, the log says it once). In that case a target
without `port` tries 443 and 80, and a TCP reset counts as "the host is up" (it answered, only the port is closed); give a
`port` to have a closed port count as down. A TCP connect time is the handshake time, close to but not the same as an ICMP round trip.

### Allowing ICMP sockets

`ping_group_range` is a kernel (per network namespace) setting; the default on many distributions is `1 0` (nobody).

| Where | How |
|---|---|
| Docker / compose | Docker 20.10 and later already set `0 2147483647` in every container with its own network, so ICMP usually just works. Older Docker, Podman or a host-network container: `sysctls: ["net.ipv4.ping_group_range=0 2147483647"]` on the service (a namespaced sysctl, no privileges needed; not allowed with `network_mode: host`). The container runs as uid/gid 10001, so the range must include it |
| Kubernetes | `net.ipv4.ping_group_range` is one of the *safe* sysctls since Kubernetes 1.18, so a pod may set it without kubelet flags and Pod Security `baseline`/`restricted` accept it: `securityContext.sysctls: [{name: net.ipv4.ping_group_range, value: "0 2147483647"}]`. Where a policy engine refuses it, use method `tcp` |
| Home Assistant app | The app cannot set sysctls. The Supervisor runs it under Docker, which usually allows ICMP already (see above); where it does not, the plugin falls back to TCP on its own. Or set `method=tcp` with the port of a service |
| Plain Linux host | `sysctl -w net.ipv4.ping_group_range="0 2147483647"` (persist it under `/etc/sysctl.d/`). IPv6 uses the same range |

`CAP_NET_RAW` would also work for the kernel, but ttywall never needs it and never asks for it.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `targets` * | list of text |  | **Targets.** One per line: 'host' or 'name=host', then optional key=value pairs: method=icmp/tcp, port=443, warn_ms=100, crit_ms=500, loss_warn=20, loss_crit=50. Example: router=192.0.2.1 warn_ms=20 |
| `count` | integer | `3` | **Probes per poll.** Echo requests (or connects) per target and poll; loss and jitter come from them |
| `fail_after` | integer | `3` | **Failed polls in a row.** A target that answers nothing this many polls in a row is down |
| `warn_ms` | number |  | **Slow above (default).** Average round trip that is a warning. Empty: latency is not judged (ms) |
| `crit_ms` | number |  | **Very slow above (default).** Average round trip that is critical. Empty: not judged (ms) |
| `loss_warn` | number | `20` | **Loss warning.** Share of lost probes in one poll that is a warning (%) |
| `loss_crit` | number | `60` | **Loss critical.** Share of lost probes in one poll that is critical (still some answers) (%) |
| `severity` | group |  | **Severity mapping.** What each condition means here *Advanced.* |
| `severity.down` | `ok` / `info` / `warn` / `crit` | `"crit"` | **down.** |
| `severity.slow` | `ok` / `info` / `warn` / `crit` | `"warn"` | **slow.** |
| `severity.loss` | `ok` / `info` / `warn` / `crit` | `"warn"` | **loss.** |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

A target is one line: `host` or `name=host`, optionally followed by `key=value` pairs separated by spaces:

```
router=192.0.2.1 warn_ms=20 crit_ms=100
nas=nas.example.net
web=www.example.com method=tcp port=443 warn_ms=300
v6=2001:db8::1 loss_warn=10
```

Per-target `warn_ms`, `crit_ms`, `loss_warn` and `loss_crit` override the source defaults. Names must be unique, at most 50
targets. A name with spaces is quoted: `"back office AP"=192.0.2.9`. Latency is only judged where `warn_ms` / `crit_ms` is
set (a link to a satellite should not warn at 600 ms unless you say so).

## What counts as a problem

| Condition | Severity (key in `severity`) |
|---|---|
| No probe answered, or the name did not resolve, for `fail_after` polls in a row (default 3) | crit (`down`) |
| The same, fewer polls in a row than that | info, not a problem yet ("no reply (1 of 3)", "cannot resolve the name (1 of 3)") |
| Loss in one poll at or above `loss_crit` (default 60%), or average round trip at or above `crit_ms` | crit |
| Loss at or above `loss_warn` (default 20%) | warn (`loss`) |
| Average round trip at or above `warn_ms` | warn (`slow`) |
| Bad option (an unknown key, a duplicate name, too many targets) | the source is `failed` with the reason |

One item per target (`target/<name>`), cleared by the next good poll.

## Strip text

The source publishes the fact `strip` for the core `strip` widget, such as `2/2 14 ms` (targets up of all, average round trip).

## Widgets

| Widget | Shows |
|---|---|
| `list` | One row per target, worst first: state (`UP`, `SLOW`, `BAD`, `DOWN`), round trip, loss, jitter, the method when ICMP and TCP are mixed, and a sparkline of the latest polls. Columns that have nothing to show (no loss anywhere, no jitter) are left out. Renders from 40x8. A lost poll draws at the top of the sparkline, so it reads as a spike |
| `summary` | "12/12 up, avg 3 ms", then the targets that are not fine |
| `tiles` | A grid of tiles, worst first: the name, the state with the round trip (`UP 3.0 ms`, `DOWN`), and the loss or `via tcp` under it; `+N` when not all fit |
| `problems` | The problems of this source |

## Request rate

`count` probes per target per poll: 10 targets at the defaults send 30 small packets (64 bytes) every 30 seconds. ICMP echo
is allowed to be rate-limited by routers; keep `count` low and the interval at 30 seconds or more for far-away hosts.
