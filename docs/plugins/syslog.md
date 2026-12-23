# Syslog receiver (`syslog`)

Point a router, a switch, a firewall or a Linux host at ttywall and watch its log scroll on the wall. The server
receives syslog on **UDP and TCP** (RFC 5424, RFC 3164 and the broken variants of both) and shows it in a tail that
filters with regular expressions. It is the one source that **listens** instead of asking.

**Receive only:** nothing is ever sent, relayed or forwarded. **Memory only:** see below. It is not a log server: for
search and history use one, and read it with [`logql`](logql.md).

## Privacy: where the lines are, and where they are not

Log lines regularly hold secrets and personal data. These are rules of the plugin, not options:

- Lines live only in a bounded **in-memory** ring per instance. They are never written to the settings database, the
  runtime state, history, audit, backups, YAML exports, `/metrics`, `/api/state`, MQTT or ttywall's own log. The
  source publishes counters and its own warnings only.
- **After a restart the tail is empty.** So it is after a settings change that restarts the source, and after an
  upgrade. Rates and counters start at zero too.
- Lines do appear where the dashboard appears: on the displays, in the web interface's text mirror, in `/view` and in
  page previews. **Anyone who may see the dashboard sees the lines.**
- Escape sequences, control characters, bidirectional overrides and zero-width characters are removed on arrival, so
  a log line can never move the cursor or recolour a screen.
- **Redaction** happens on arrival, before a line is stored. `redact` chooses the built-in sets: `tokens` (bearer and
  JWT-like tokens, well-known key prefixes, passwords in URLs), `secrets` (`password=...`, `token: ...`, `--password ...`, whole
  `Cookie:` and `Authorization:` values), `email`,
  `ip`, `mac`. `tokens` and `secrets` are on by default. `redact_patterns` adds your own expressions. Redaction is
  **best effort**: it cannot know every way a program prints a secret. If a redaction pattern is too slow, whole lines
  are replaced by `[redacted]` rather than shown unredacted. The address a message **came from** is never redacted: the
  `senders` widget shows it, and the tail does for a message without a host name.

## The account to create

None at any source. The senders are limited instead:

- `allow` lists the addresses and networks that may send, one per line (`192.0.2.0/24`). **Empty accepts nothing.**
  "Choose from the list" offers the networks this server is directly connected to (in a container: the container's).
- A UDP sender address can be forged: the list is a filter, not authentication. Keep the port off untrusted networks.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `listen` | string | `"127.0.0.1"` | **Listen address.** The address to receive on. The default, 127.0.0.1, accepts only this machine. In a container set 0.0.0.0 (or :: for IPv4 and IPv6) and publish the port |
| `allow` | list of text |  | **Allowed senders.** IP addresses or networks, one per line (192.0.2.0/24). Everything else is dropped. Empty accepts nothing |
| `udp` | boolean | `true` | **UDP.** |
| `udp_port` | integer | `5514` | **UDP port.** Port 514 cannot be bound; map 514 to this one outside |
| `tcp` | boolean | `true` | **TCP.** |
| `tcp_port` | integer | `5514` | **TCP port.** |
| `severity` | `emerg` / `alert` / `crit` / `err` / `warning` / `notice` / `info` / `debug` | `"debug"` | **Keep severity.** Keep messages of this severity and worse |
| `facilities` | list of text |  | **Keep facilities.** Names or patterns such as auth or local*; empty = all |
| `hosts` | list of text |  | **Keep hosts.** Host names or patterns such as sw-*; empty = all |
| `apps` | list of text |  | **Keep programs.** Program names or patterns such as sshd; empty = all |
| `include` | list of text |  | **Keep matching.** Regular expressions: keep only messages that match one; empty = all |
| `exclude` | list of text |  | **Drop matching.** Regular expressions: drop messages that match one |
| `highlights` | list of text |  | **Highlights.** One per line: colour then a regular expression, e.g. red Failed password. Colours: red green yellow blue magenta cyan grey white |
| `redact` | list of text | `["tokens", "secrets"]` | **Redact.** Replaced with [redacted] on arrival (best effort), one per line: tokens, secrets (password=...), email, ip, mac |
| `redact_patterns` | list of text |  | **Also redact.** Regular expressions; what matches is replaced on arrival |
| `expect_every` | string |  | **Expect a message every.** e.g. 10m: a warning when no sender says anything for this long |
| `lines` | integer | `2000` | **Lines kept.** In memory only *Advanced.* |
| `buffer_kib` | integer | `4096` | **Memory for lines (KiB).** *Advanced.* |
| `keep_for` | string |  | **Forget lines after.** e.g. 30m; empty = only the limits above *Advanced.* |
| `rate` | integer | `200` | **Messages per second per sender.** *Advanced.* |
| `burst` | integer | `1000` | **Burst per sender.** *Advanced.* |
| `max_rate` | integer | `2000` | **Messages per second in total.** *Advanced.* |
| `updates` | number | `2` | **Screen updates per second.** *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.
<!-- END GENERATED:options -->

## Where it listens

Nothing listens until a `syslog` source is configured. The default `listen` address is **127.0.0.1**, which only the
machine itself (inside a container: only the container) can reach. To receive from the network set `listen` to
`0.0.0.0` (IPv4), `::` (IPv4 and IPv6) or one address of the host, and set `allow`.

The default port is 5514 for UDP and TCP: the server runs without privileges and cannot bind 514, so map 514 to it
outside. Two sources need two different ports (the second one fails with "cannot listen").

```yaml
plugins:
  - {id: syslog, type: syslog, listen: 0.0.0.0, allow: [192.0.2.0/24], expect_every: 10m,
     highlights: ["red Failed password", "yellow link (up|down)"]}
pages:
  logs:
    boxes:
      - {widget: syslog.tail, x: 0, y: 0, w: 240, h: 50}
      - {widget: syslog.rate, x: 0, y: 50, w: 80, h: 10}
      - {widget: syslog.top, x: 80, y: 50, w: 80, h: 10}
      - {widget: syslog.senders, x: 160, y: 50, w: 80, h: 10}
```

### Docker and compose

Set `listen: 0.0.0.0` and publish the port (the lines are commented out in `compose.yml`):

```yaml
    ports:
      - "514:5514/udp"
      - "514:5514/tcp"
```

With Docker's userland proxy, or rootless Docker, the container can see the bridge gateway instead of the real sender,
which breaks `allow` and the per-sender limits (the `senders` widget shows the address that arrives). Use
`network_mode: host`, or switch the userland proxy off.

### Kubernetes

Set `listen: 0.0.0.0` and add a Service of your own for the port (the chart does not make one):

```yaml
apiVersion: v1
kind: Service
metadata: {name: ttywall-syslog}
spec:
  type: LoadBalancer
  externalTrafficPolicy: Local      # keeps the sender's address, which `allow` needs
  selector: {app.kubernetes.io/name: ttywall}
  ports:
    - {name: syslog-udp, protocol: UDP, port: 514, targetPort: 5514}
    - {name: syslog-tcp, protocol: TCP, port: 514, targetPort: 5514}
```

UDP and TCP on one LoadBalancer need a load balancer that supports mixed protocols. An Ingress does not carry syslog.
A NetworkPolicy that limits incoming traffic must also allow these ports.

### Home Assistant app

Set `listen: 0.0.0.0` in the source, and give the ports `5514/udp` and `5514/tcp` a host port in the app's network
settings (they are not published until you do).

## Sending

```
logger -n ttywall.example.com -P 5514 -d 'hello over UDP'
logger -n ttywall.example.com -P 5514 -T 'hello over TCP'
```

rsyslog: `*.* @ttywall.example.com:5514` (UDP) or `*.* @@ttywall.example.com:5514` (TCP). The source's **Test** button
checks that the ports can be bound (they are busy while the source runs).

## Limits

Everything is bounded; what is over a limit is dropped and counted, never queued.

| What | Limit |
|---|---|
| Senders | `allow`, checked before anything else is read |
| Rate | `rate` 200 messages/s per sender with a `burst` of 1000, `max_rate` 2000/s in total |
| Message size | 8 KiB accepted, 2048 characters kept |
| TCP | 4 connections per sender, 64 in total, closed after 10 minutes of silence; a frame over 8 KiB or a bad octet count closes the connection |
| Buffer | `lines` 2000 (at most 20000), `buffer_kib` 4 MiB, `keep_for` (optional age) |
| Patterns | 256 characters, 32 per list; fixed repeats such as `x{500}` multiply to at most 100000; each match has a time limit |

The facts `rate`, `rate_error`, `rate_warning`, `accepted_udp`, `accepted_tcp`, `buffered`, `senders`, `seq` and
`dropped_not_allowed`, `dropped_rate_sender`, `dropped_rate_total`, `dropped_filtered`, `dropped_too_big`,
`dropped_invalid`, `dropped_connections` are numbers only; use them in a `value` box.

TCP accepts both framings of RFC 6587 (a length before each message, or one message per line), chosen by the first
byte of a connection. TLS (RFC 5425) is not built yet.

## Filters and highlights

The source's options decide what **enters** the buffer; a widget's options decide what **one box** shows, so one
listener can feed a "firewall drops" box and an "errors only" box.

- `severity` (this and worse), `facilities`, `hosts`, `apps` (exact names or patterns like `sw-*`).
- `include` and `exclude`: regular expressions matched against the **message** (not the host or program name).
- `highlights`: `colour expression`, first match wins; otherwise the colour is the severity's.

The expressions use the [`regex`](https://pypi.org/project/regex/) package (the syntax of Python's `re`) with a time
limit on every match. A pattern that runs too long three times, or that uses too much of every second, is switched off
until the source restarts. An `include` or `highlights` pattern then matches nothing, an `exclude` pattern drops
nothing, and a redaction pattern redacts every line. For a pattern in the source's options the source also shows a
warning (a pattern in a widget's options is switched off without one).

## What counts as a problem

A log line is never a problem by itself. The source raises:

| Object | Condition | Severity |
|---|---|---|
| `quiet` | `expect_every` is set and no allowed sender has said anything for that long (messages the filters drop count as heard) | warn |
| `pattern/<name>` | A pattern was switched off for being too slow | warn |
| `senders` | `allow` is empty, so nothing is accepted | info |

Silence does not make the source stale: it is fresh while its sockets are open. A port that is taken or an address that
does not exist makes it `failed` (with the usual back-off). Rules that turn matching lines into problems are not built
yet.

## Widgets

| Widget | Shows | Options |
|---|---|---|
| `tail` | The newest lines at the bottom, coloured by severity; time, host and program columns when the box is wide enough. `+N more` when more arrived than fit. | `severity`, `facilities`, `hosts`, `apps`, `include`, `exclude`, `highlights`, `time`, `host`, `app`, `wrap` |
| `rate` | Messages per second by severity with a sparkline; dropped and filtered counts. | `minutes` (1-10) |
| `top` | Hosts or programs with the most lines in the buffer. | `by`: `host`, `app` |
| `senders` | Every address that sends: accepted, dropped, last seen; refused addresses in yellow. Answers "is my device sending?". | |
| `problems` | This source's problem list. | `max` |

## Request rate and screen updates

No requests: the source sends nothing. The screen is updated at most `updates` times per second (default 2, at most 5)
however fast messages arrive. A scrolling tail changes every row of its box, about 1 to 2 kB per update for an 80x20
box; lower `updates` on a slow link.
