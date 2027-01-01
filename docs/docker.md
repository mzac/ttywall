# ttywall under Docker

```sh
export TTYWALL_SECRET_KEY=$(openssl rand -base64 32)     # keep it OUT of the data volume (a password manager, a .env file with mode 0600)
export TTYWALL_ADMIN_PASSWORD='choose at least 10 characters'
docker compose up -d                                      # uses ghcr.io/mzac/ttywall:latest, or `docker compose up -d --build`
```

Open `http://127.0.0.1:8080`, sign in as `admin` with that password, and add sources and displays. Displays connect to
`https://<this host>:8443` (self-signed certificate made at first start; its pin is under Settings > Display connection).

## What `compose.yml` does

- One service, one **named volume** `ttywall-data` on `/data` (database, certificate, backups). Never an NFS/SMB bind mount (SQLite needs real locking).
- Ports 8080 (web) and 8443 (displays) are bound to **127.0.0.1** by default. Let displays on the LAN in with
  `TTYWALL_DISPLAY_BIND=0.0.0.0`; put a reverse proxy with TLS in front of the web interface instead of publishing 8080
  (then set `TTYWALL_TRUSTED_PROXIES` to the proxy's address). `TTYWALL_WEB_PORT` / `TTYWALL_DISPLAY_PORT` change the host ports.
- `TTYWALL_SECRET_KEY` is the master key for stored secrets (AES-256-GCM). Without it a key is generated in the
  volume next to the database, which only protects against a leak of the database file alone.
  `TTYWALL_SECRET_KEY_FILE` (a Docker secret) works too. `ttywall secrets rekey` changes it.
- `TTYWALL_METRICS_TOKEN` or `TTYWALL_METRICS_TOKEN_FILE` (a Docker secret; or `general.metrics_token_file` in the bootstrap file) closes `/metrics` to anyone without `Authorization: Bearer <token>`, without using the web interface. It wins over a token set under Settings > API tokens; an unreadable file keeps `/metrics` closed.
- `TTYWALL_LOG_FORMAT=json` writes one JSON object per log line (`time`, `level`, `logger`, `message`, `source` = the plugin instance id on lines from a plugin task, `exc` = exception type only, no traceback); credentials in the message are redacted as in the log tail;
  `TTYWALL_LOG_LEVEL` sets the level.
- `TTYWALL_ADMIN_PASSWORD[_FILE]` presets the first administrator. Without it the first sign-in is `admin` / `admin`
  and must be changed at once; pairing and the API stay off until then. Only an IP address or `localhost` may sign in
  with the default password (DNS rebinding guard); `TTYWALL_ALLOWED_HOSTS` lists host names to allow.
- `user: "10001:10001"`, read-only root file system, `tmpfs` on `/tmp`, all capabilities dropped, `no-new-privileges`.
- Optional bootstrap file: uncomment the `/config/ttywall.yaml` bind mount. Objects it declares are locked in the web interface. ttywall notices when the file changes (checked every few seconds; same as sending SIGHUP) and applies it without a restart; an invalid file is logged once and the old configuration stays.
- `TZ` (default UTC): the time zone used until one is chosen under Settings > General (an IANA name such as
  `Europe/Berlin`).

## The syslog receiver

The `syslog` source listens on port 5514 (UDP and TCP, and 6514 with TLS) once you add it: set its `listen` to
`0.0.0.0` and its `allow` list, and publish the port (`"514:5514/udp"`, `"514:5514/tcp"`, `"6514:6514/tcp"`, commented
out in `compose.yml`). See
`docs/plugins/syslog.md`, also for what happens to the sender's address behind Docker's proxy.

## Sources that listen for broadcasts (weatherflow)

The `weatherflow` source receives the hub's UDP broadcasts on port 50222. A broadcast does not cross into the default
bridge network, and `ports: ["50222:50222/udp"]` does not help (the packets are sent to the broadcast address, not to
the host). Run the container with `network_mode: host` (then `ports:` is ignored; the web interface listens on the
host's 8080 and 8443), or attach it to a macvlan/ipvlan network on the LAN. Without either, the source says "no packets
received on UDP 50222" and shows the hint. A relay on the host that forwards the packets to a unicast port of the
container works as well (set the source's `port`). See `docs/plugins/weatherflow.md`.

**Built-in relay, no host networking for ttywall.** The image carries a UDP relay: `ttywall relay udp --listen
0.0.0.0:50222 --to 127.0.0.1:50223` receives datagrams and sends each one unchanged to the target (larger than 8 KiB are dropped,
`--max-size` changes that; no parsing, only counts in the log, never sends a packet back to itself, stops cleanly on
SIGTERM; started as root it drops to uid 10001 before it opens the socket; a target name is resolved at start and
every minute, not per packet). `deploy/docker/compose.weatherflow.yml` runs it as a second service `tempest-relay` (same image,
`network_mode: host`) and makes ttywall publish `127.0.0.1:50223:50222/udp`:

```
docker compose -f compose.yml -f deploy/docker/compose.weatherflow.yml up -d
```

Leave the source's `port` at 50222 (the port inside the container). The relay only listens and forwards to the
loopback port; the web interface keeps its normal bridge-network ports.

A Raspberry Shake ([`seismo`](plugins/seismo.md)) sends unicast to an address you enter on the device, so it needs no
relay: publish `"8888:8888/udp"` on an address the device can reach.

## Layer 2 services (broadcast and multicast)

Broadcasts (the Tempest hub) and multicast (mDNS 224.0.0.251 / ff02::fb port 5353, SSDP 239.255.255.250 port 1900)
stay on the LAN segment and never enter a bridge network. One relay sidecar covers all of them:
`ttywall relay forward` runs several rules in one process. Each rule is `SOURCE>host:port[,option=value]`:

| Source | Receives |
| --- | --- |
| `udp:[HOST:]PORT` | plain UDP or broadcast (`udp:50222`) |
| `mdns` | joins 224.0.0.251 and ff02::fb on port 5353 (the IPv6 group is skipped on a host without IPv6) |
| `ssdp` | joins 239.255.255.250 on port 1900 |
| `mcast:GROUP:PORT` | any multicast group, e.g. `mcast:239.1.2.3:4000` or `mcast:[ff02::fb]:5353` |

Options: `iface=NAME` (the interface the group is joined on, by name or by one of its IPv4 addresses; or
`--iface` / `TTYWALL_RELAY_IFACE` for every rule; set it on a host with several interfaces, the kernel's pick is
otherwise the default route; an IPv6 group is bound on that one interface, so without `iface` the relay needs an IPv6 default route), `sender=1` and `max-size=N`. Each socket is bound to its group address, not to every address of the host. Give rules as repeated `--forward` flags or in
`TTYWALL_RELAY_FORWARDS` (separated by `;` or newlines). The relay only receives: the target must be a unicast
address (a multicast or broadcast target is refused), and its sockets never send onto the LAN (the only packets
the host sends are the kernel's own IGMP/MLD membership reports for the joined groups). A datagram that comes from
the relay's own send port is dropped, so two rules pointing at each other cannot loop. `relay udp` keeps working as
before.

By default the datagram is forwarded byte for byte, which is what the weatherflow source expects. With `sender=1`
each datagram is prefixed with the original sender so a source can tell devices apart: `TTYRLY` `0x01`, one byte
4 or 6, the sender's port (2 bytes, big endian), the address (4 or 16 bytes), then the payload
(`ttywall.relay.unwrap_sender` decodes it). Use it only for a source that expects the prefix. No built-in source
reads mDNS or SSDP yet: these rules are for an external plugin (or a later source) that listens on the target port.
`deploy/docker/compose.relay.yml` is a complete example (relay with `network_mode: host`, the ports ttywall publishes
on loopback).

## The entrypoint

The image has no `USER` line. `python -m ttywall` checks its uid:

- **root** (plain `docker run`, Home Assistant): creates `/data`, chowns what is not owned by 10001, then drops
  (`setgroups`, `setgid`, `setuid`) to 10001 before opening any socket. It needs `CHOWN`, `SETUID`, `SETGID` (plus
  `DAC_OVERRIDE`, `FOWNER` for directories that are not already 10001's) if you drop capabilities.
- **non-root** (`user:`, `--user`, Kubernetes `runAsNonRoot`, rootless Docker): just runs. Any uid works as long as it
  can write `/data` (`chown 12345 /path` for a bind mount). If `/data` is not writable the server says so and keeps
  its settings in memory only.

## Development stack

`scripts/dev.sh up` = `compose.yml` + `deploy/dev/compose.dev.yml` (a throwaway MQTT broker and the development bootstrap
file; MQTT is not in it: enter host `mosquitto`, port 1883 under Settings > MQTT) + your git-ignored `compose.override.yml` if any. Never expose that broker.

## Verifying a download

Images and release assets are signed keyless with [cosign](https://docs.sigstore.dev/cosign/) from the release workflow
(no key to manage: the signature names the workflow and tag that built it). Signing started after release 1.0.0:
that release has no signatures. The workflow signs with cosign 3 (Sigstore
bundle format), so verify with cosign 3 or later. Verify a release image (use the digest
from `docker buildx imagetools inspect` to pin it):

```bash
cosign verify ghcr.io/mzac/ttywall:X.Y.Z \
  --certificate-identity "https://github.com/mzac/ttywall/.github/workflows/publish.yml@refs/tags/vX.Y.Z" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

`:edge` images are signed by the same workflow from `refs/heads/main`. The installer and `SHA256SUMS` on the release
come with `.sigstore.json` bundles:

```bash
cosign verify-blob --bundle SHA256SUMS.sigstore.json SHA256SUMS \
  --certificate-identity "https://github.com/mzac/ttywall/.github/workflows/publish.yml@refs/tags/vX.Y.Z" \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
sha256sum -c --ignore-missing SHA256SUMS
```

The Helm chart is pushed to the registry but not signed yet.

## Upgrading, backup

Pull the new tag and `docker compose up -d`. A schema migration runs at start. Back up the volume while the container is
stopped (`docker run --rm -v ttywall-data:/data -v $PWD:/b alpine tar czf /b/ttywall-data.tgz -C /data .`) and keep
`TTYWALL_SECRET_KEY` separately.

## MQTT

On a standard install (`compose.yml`, no bootstrap file) MQTT is an ordinary web setting: Settings > MQTT. A section
declared in the optional bootstrap file (`/config/ttywall.yaml`) is file-managed: the web interface shows it locked
and writes answer 409 `managed_by_file`. To release it, delete the `mqtt:` section from the file (it is picked up within seconds);
the file-managed copy is removed and the form unlocks (enter the broker again). The same holds for `general`.
