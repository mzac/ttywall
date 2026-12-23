# Finding the server (mDNS)

The server can announce itself on the local network, so that a new display can find it without typing the address.
It is **off by default**. The announcement carries the service `_ttywall._tcp`, the HTTPS port for displays and the
server's IPv4 addresses (it also answers queries for its own `<name>.local` address). It does not carry the certificate pin or any secret: multicast is not authenticated, so
the display still pins the certificate when it pairs and an administrator still approves the pairing.

## Server

```yaml
server:
  mdns:
    enabled: true
    name: wall        # optional: the instance and host label, default the host name
    interface: 192.0.2.10   # optional: the address of the interface to use (also the address announced)
```

The setting is read at start. It needs the TLS listener (`server.https`). Multicast must reach the network: use the
host network (Docker `network_mode: host`, Kubernetes `hostNetwork`); in a bridged container the responder starts
but nobody hears it. If the multicast socket cannot be opened the server logs a warning and carries on without it.
UDP port 5353 is used (shared with other mDNS responders such as Avahi).

## Display

```sh
sh ttywall-client-install.sh --discover                  # list the servers found, change nothing
sh ttywall-client-install.sh --server auto --yes         # install against the one server found
ttywall-tty --discover                                    # the same, from the installed client
```

`--server auto` (also `server=auto` in `client.conf`) works only when exactly one server answers; with none or
several it stops and asks for `--server URL`. Discovery uses Python's standard library only and sends one query
a second for three seconds; servers answer it by unicast.

Anyone on the network can answer an mDNS query. Without `--pin`, compare the certificate fingerprint the installer
prints with the one in the web interface (Settings > Display connection, or Displays > Add display) before approving the pairing. The
installer writes the URL it found into `client.conf`, so later starts do not depend on discovery. With the
installer's `--firewall` the device drops the answers, so `ttywall-tty --discover` finds nothing on such a device.

## Not built

Nothing in this document is open. The kmscon profile is in docs/display-device.md.
