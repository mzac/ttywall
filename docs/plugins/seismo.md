# Seismograph plugin (`seismo`)

The ground under the building as a moving line: footsteps, lorries, and now and then an earthquake from far away. For
schools, science centres, geology clubs and homes that own a [Raspberry Shake](https://raspberryshake.org/).

![The Seismograph page](../images/seismo.webp)

This is a recording, **never an earthquake warning**: the source has no severities. The only problem it can have is
that it hears nothing (`stale`). The device is a hobby instrument, and its maker says the data stream used here is not
meant for production use.

## The account to create

None: no account, no password and no permission. The device sends, ttywall listens.

## Request rate

ttywall asks for nothing. A device sends a few packets a second per channel; the source publishes once a second.

## Set up

1. In the device's settings, add a **datacast** (UDP) destination: the host that runs ttywall and a port (default
   8888).
2. Add a `seismo` source with that port. **Test** waits up to 8 seconds for a packet.
3. Add the page: "Seismograph page" under New page.

Whether the device keeps sending its datacast with cloud sharing turned off is not stated in its manual, and it has not
been tried on a device here.

The source only listens and never sends a packet. UDP is not authenticated: every packet is checked for length and
format, and `allow_from` drops packets from any other address. Two `seismo` sources need two ports.

### In a container

The device sends to the host, so the port has to be published:

- **Docker**: add `"8888:8888/udp"` to the `ports` of ttywall (on the host's network address the device can reach, not
  `127.0.0.1`), docs/docker.md.
- **Kubernetes**: the chart value `hostNetwork: true` (off by default; Pod Security `restricted` forbids it), or a
  UDP Service of your own, docs/kubernetes.md.
- **Home Assistant app**: publish the app's optional port 8888/udp (docs/home-assistant.md).
- **Through a relay**: `ttywall relay udp --listen 0.0.0.0:8888 --to <host>:<port>`. `allow_from` is then the relay's
  address.

Published ports may rewrite the sender's address (Docker with the userland proxy, a Kubernetes Service without
`externalTrafficPolicy: Local`): leave `allow_from` empty there.

## What is kept

The smallest and largest value of every 0.75 seconds for 24 hours (about 1 MB), the last minute in 0.1 second steps
and one sum per quarter hour, all in memory: **a restart starts an empty drum**. The runtime state holds one number per
hour of the last week, for "usual at this hour" (shown once three days have that hour).

The constant offset of the sensor is removed. With `filter: bandpass` only 0.7 to 10 Hz is kept.

## Units

The datacast carries raw counts. With `counts_per_um_s` (the sensitivity of your model's channel, from its station
metadata, in counts per µm/s) values are shown in µm/s; without it in counts. The conversion is a single factor, not a
full instrument correction.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `port` | integer | `8888` | **UDP port.** The port the device sends its datacast to |
| `bind` | string | `"0.0.0.0"` | **Bind address.** Address to listen on; 0.0.0.0 for every interface |
| `allow_from` | string |  | **Only from this address.** IP address of the device (or of a relay); other packets are dropped |
| `channel` | string |  | **Channel.** For example EHZ; empty takes the vertical one |
| `filter` | `none` / `bandpass` | `"none"` | **Filter.** bandpass: 0.7 to 10 Hz, less wind and electrical noise |
| `counts_per_um_s` | number |  | **Counts per µm/s.** Sensitivity of your model's geophone channel, from its station metadata; empty shows raw counts |
| `station` | string |  | **Station name.** Shown on the page; the data itself carries no name |
| `stale_after` | integer | `30` | **Silent after (s).** No packet for this long makes the source stale |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## Secrets

None.

## What counts as a problem

Nothing of its own. No packet for `stale_after` seconds (also when none ever arrived) makes the source stale.

## Widgets

Both render from 40x8.

| Widget | Shows |
|---|---|
| `trace` | The ground now and the last minutes (option `minutes`, 1 to 60, default 5) as a block trace with its peak |
| `activity` | One bar per quarter hour: how busy the ground was |

## The page

`graphics: {scene: seismo, source: <id>}`, or "Seismograph page" under New page. Text displays show `trace` and
`activity`.

| Option | Default | Meaning |
|---|---|---|
| `hours` | 12 | Hours on the drum: 6, 12 or 24. It always has 48 lines, of 7.5, 15 or 30 minutes |
| `gain` | `auto` | Or a fixed number of counts per line height. Loud minutes are clipped softly |
| `hazards` |  | Id of a [`hazards`](hazards.md) source: its earthquakes are marked on the drum |
| `title`, `tz`, `hour_format`, `alerts` |  | As on the other pages |

The marks come **only** from the `hazards` source (USGS list, with that source's own smallest magnitude and radius);
nothing is detected from the signal. A mark stands where the first waves are *due*, worked out from the distance with
a coarse average travel time (without a `location` in the `hazards` source: at the time of the quake). The four
strongest get a tag, the two strongest a card. A small or far quake may well not be visible in the trace.

## Facts

For value widgets and rules: `ground_now` (RMS of the last minute, in the page's unit), `peak_24h`, `unit`, `word`
(`quiet` or `busy`, against the same hour of the days before, else against the quieter part of the last day),
`channel`, `rate`, `last` (epoch of the newest sample), `station`, `packets`, `dropped`.
