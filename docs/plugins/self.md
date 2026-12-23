# ttywall health plugin (`self`)

Shows ttywall's own health: a **collector table** (every configured source with its state, time since the last
success, how long the last poll took, its interval and its last error), the number of attached viewers and the
MQTT connection. Nothing is fetched and nothing is written: it reads what the server already holds. There is no
account to create and nothing to reach.

One instance with the id `self` exists on every installation without a step (nothing is stored for it: it is not in
exports or backups; the Sources page shows it as a read-only row marked "built-in", with a Disable button (and Enable on the greyed row once it is off) and a "Make editable" button that stores a `self` instance with the same id and options). Put its widgets on a detail page (or any page); the page editor offers them like any other source's. The built-in instance raises no
problems: its MQTT item stays `ok` and only shows "not connected". To get the MQTT warning, or `slow_after`, add your own
instance (type `self`); the built-in one then steps aside, as it does when a source with the id `self` already exists.
To remove it, press Disable on its row under Sources (`general.self_source: false`, kept with the
other general settings). Widgets that name the source `self` then show no data. The footer's "sources N/M fresh"
counts the same states.

## Broker state (`sys_topics`, optional)

Off by default. With `sys_topics: true` the source keeps one long-lived, read-only subscription (a background task, reconnecting with
back-off) to a fixed list of the broker's `$SYS` topics and shows what the broker says about itself: clients connected, broker
uptime, messages per second (the 1-minute received and sent load, divided by 60) and the version. The broker is the one
ttywall uses (Settings > MQTT, with its port, TLS and login); `host`, `port`, `tls`, `username` and a `password`
(encrypted, or `password_file` / `password_env`) name another one. Nothing is ever published. Each poll only reads the
latest values, so a slow or dead broker never delays the collector table (only the first poll after a start waits, two
seconds at most). The item turns `warn` while the connection is lost (the task reconnects after 1 s, doubling to 60 s)
and when the connection is up but no `$SYS` message has arrived for `sys_stale` seconds (default 90; 0 = never; counted from the connect; not when the broker refused every `$SYS` topic, which shows as "not readable"; Mosquitto sends them every
`sys_interval`, 10 seconds by default; with `sys_interval 0` the values go stale after that time). The task stops with
the source or when its settings change.

The topics read depend on the broker; whatever exists is mapped onto the same four values, and the item shows only what arrived.
The topic names are taken from each broker's documentation and source (EMQX: `emqx_sys.erl`); they are not yet checked
against a running broker of each kind.

| Broker | Topics | Notes |
|---|---|---|
| Mosquitto | `$SYS/broker/version`, `uptime`, `clients/connected` (or `clients/active`), `load/messages/received/1min`, `load/messages/sent/1min` | The rate is the two 1-minute loads divided by 60 |
| EMQX | `$SYS/brokers/<node>/version`, `uptime`, `stats/connections/count`, `metrics/messages/received`, `metrics/messages/sent` | One set per node: clients are summed, the uptime is the youngest node's, the version the first node's. A node that stays silent for 5 minutes while another still publishes is taken to have left, and its values are dropped. The uptime is milliseconds (EMQX 5) or text such as "1 days, 2 hours, 3 minutes, 4 seconds" (EMQX 4). The message counts are totals, so messages per second is derived from the last minute or so of samples and shows after the second one (at least 5 seconds later, and restarted after a reconnect; EMQX sends them every `sys_msg_interval`, 1 minute by default) |
| NanoMQ | none | NanoMQ publishes only client connect/disconnect events under `$SYS/brokers/...`, no periodic values. The item shows "reachable, no $SYS values"; set `sys_stale` to 0, or it turns `warn` after that time |
| HiveMQ | none | HiveMQ has no `$SYS` tree of its own (its state is in the Control Center and Prometheus metrics). An extension that publishes Mosquitto-style `$SYS/broker/...` topics is read like Mosquitto; without one, treat it like NanoMQ (`sys_stale: 0`) |

The MQTT user needs read access to the `$SYS` topics (Mosquitto ACL `topic read $SYS/broker/#`, EMQX an ACL rule allowing subscribe on
`$SYS/brokers/#`), which is why the option is off by default. A broker that accepts the login but refuses
`$SYS` stays `ok` and says "reachable, $SYS not readable".

## The account to create

Nothing for ttywall's own state. For `sys_topics`: an MQTT user with read-only access to `$SYS/broker/#` (no write
rights). The server's own MQTT user works when its ACL allows that read. A refused login is a `warn` on the `MQTT broker`
item, not `auth_failed`: the rest of the source (collectors, viewers) keeps working.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `sys_topics` | boolean | `false` | **Broker $SYS topics.** Read the MQTT broker's own state (clients, uptime, messages per second, version) from its $SYS topics; read-only. Off by default: the broker's access rules must let this user read $SYS/broker/# (EMQX: $SYS/brokers/#). A broker that cannot be reached is a warning |
| `host` | string |  | **Broker.** Only with $SYS topics: another broker's host name. Empty: the broker ttywall uses (Settings > MQTT), with its port, TLS and login *Advanced.* |
| `mqtt_alert` | boolean | `true` | **MQTT warning.** Raise a warning while MQTT is configured but not connected (off: the item stays ok and shows the state; the built-in instance has it off) *Advanced.* |
| `port` | integer |  | **Port.** Default 1883, or 8883 with TLS *Advanced.* |
| `slow_after` | number | `0` | **Slow poll.** Warning on a source whose last poll took longer than this many seconds (0 = off) (s) *Advanced.* |
| `sys_stale` | number | `90` | **$SYS stale after.** Only with $SYS topics: warn when no $SYS message arrived for this many seconds (0 = never: for a broker without periodic $SYS values, such as NanoMQ or HiveMQ). Raise it for a broker that sends them rarely (s) *Advanced.* |
| `tls` | boolean |  | **TLS.** Connect with TLS (ca_file and verify apply) *Advanced.* |
| `username` | string |  | **User name.** Only when the broker needs a login to read $SYS *Advanced.* |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password of the MQTT user for $SYS (optional; empty uses the server's own MQTT password when no broker is named) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## Items

| Item | Severity |
|---|---|
| One per other source (the instance itself is left out), named like the source | `ok`, with the state and the last error as detail. A stale or failed source already raises its own `unknown` problem, so it is not announced twice. With `slow_after` set, `warn` when the last poll took longer |
| `Viewers` | `ok`, "N attached" |
| `MQTT broker` (only with `sys_topics`) | `ok` with clients, uptime, msg/s and version as detail; `warn` when the connection is lost, the login is refused, no broker is configured or no `$SYS` update arrived for `sys_stale` seconds |
| `MQTT` (only when MQTT is configured) | `ok` when connected, `warn` when not (with the last connection error); always `ok` with `mqtt_alert: false` (the built-in instance) |

Facts: `count`, `fresh`, `stale`, `failed`, `viewers`, `mqtt` (`up`, `down`, `off`), `uptime` (seconds), `version`; with `sys_topics`: `broker` (`up`, `down`), `broker_clients`, `broker_uptime`, `broker_rate` (messages per second), `broker_version`.

## What counts as a problem

Only the MQTT broker being unreachable (`sys_topics` on, always `warn`) and, with the options set, a slow poll or
ttywall's own MQTT connection being down (`mqtt_alert`). A stale or failed source raises its own `unknown` problem.

## Widgets

| Widget | Shows |
|---|---|
| `collectors` | One row per source, failed first: SOURCE, STATE, LAST OK, TOOK, EVERY, TYPE, LAST ERROR. Renders from 40x8 (narrow boxes drop TYPE, EVERY and TOOK first, so the last error still shows at 40 columns) |
| `summary` | A KPI block: sources fresh, failed, stale, viewers, MQTT, the broker rows (with `sys_topics`), uptime, version. From 24x5 |
| `problems` | The problems of this source |

## What is never shown

Errors are the ones the scheduler already redacted (secret values removed). They are cut again here: credentials in
URLs (`user:pw@host`) and `token=`/`key=`/`password=` query values become `***`, and an error is shortened to 200
characters. Option values and URLs of a source are never listed. "TOOK" is measured for sources that poll; a source
that streams shows `-`.

## Request rate

None towards a source: it reads the server's own state once per poll (default every 10 seconds). With `sys_topics` one MQTT connection stays open to the broker (a few hundred bytes per `$SYS` update, a keep-alive ping every 15 seconds); it is opened once, not per poll, and shows once in the broker's log.
