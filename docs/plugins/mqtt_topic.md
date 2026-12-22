# MQTT topic plugin (`mqtt_topic`)

Shows values and states from any MQTT topic: a temperature a sensor publishes, `online`/`offline` of a device, a
battery level inside a JSON document. It connects to a broker, subscribes and listens. It is **read-only**: it never
publishes (its MQTT client has no way to send a PUBLISH; it sends only CONNECT, SUBSCRIBE, ping, DISCONNECT and, for a QoS 1 delivery, the PUBACK the protocol requires), so it
cannot change anything on the topics it watches. Retained messages give each topic its start value.

## Which broker

Leave `host` empty and the source uses the broker ttywall itself is connected to (Settings > MQTT): its host, port,
TLS, user name and password. Name a `host` to read another broker; then `port`, `tls`, `username` and the `password`
secret are this source's own. When the Settings > MQTT broker changes, sources that use it reconnect.

## QoS and the protocol

The client speaks MQTT 3.1.1, which every broker understands (MQTT 5 is not implemented). Subscriptions ask for QoS 0
(`qos: 0`, the default) or QoS 1 (`qos: 1`): with QoS 1 the broker sends messages published at QoS 1 or 2 as QoS 1
and ttywall answers each with a PUBACK. The session is clean, so the broker keeps nothing for ttywall while it is
disconnected and does not resend after a reconnect; retained messages give the start values either way. QoS 1 is for
brokers or ACLs that expect it; for a status display QoS 0 is enough.

## Watching the broker itself (`$SYS`)

A wildcard in the first level does not match topics that begin with `$` (the standard), so `#` never shows Mosquitto's
statistics. Name them explicitly, e.g. `$SYS/broker/clients/connected title=Clients` or `$SYS/broker/load/+/1min`
(the second level onwards can use wildcards). The broker user needs read access to `$SYS/#` in its ACL.

## The account to create

Create a broker user with **read-only** access (subscribe, no publish) to just the topics listed here, for example
in Mosquitto's ACL file:

```
user ttywall-reader
topic read home/#
```

A subscription the broker refuses is counted (`refused` in the source's facts); if it refuses all of them the source
fails. MQTT is not encrypted unless `tls` is on: keep it on a trusted network or use TLS (`ca_file` and `verify` from
the common options apply).

## The topics option

One entry per line: a topic or filter first (`+` is one level, `#` the rest; each matching topic becomes one item),
then optional `key=value` pairs (quote a value with spaces):

| Key | Meaning |
|---|---|
| `title` | Name of the item. For a wildcard: a prefix, followed by the part of the topic after the fixed beginning |
| `path` | Take a value from a JSON payload: `value`, `sensor.temp`, `list[0].v` |
| `regex` | Applied to the payload (or the `path` value); the first group, else the whole match, is the value |
| `unit` | Text after the number (`C`, `%`) |
| `scale` | Multiply a number by this (`0.001`: mV to V) |
| `decimals` | Digits after the point (0-6) |
| `warn`, `crit`, `dir` | Numbers: warn/critical at or above (`dir=above`, the default) or at or below (`dir=below`) |
| `map` | Value to severity table, comma separated, case-insensitive: `online:ok,offline:crit,*:warn` (`*` is everything else; severities `ok`, `info`, `warn`, `crit`, `unknown`). Checked before `warn`/`crit` |
| `stale` | Seconds without a message after which the topic is unknown (overrides `stale_after`) |

Example: `home/+/temperature path=value unit=C warn=26 crit=30 title=Temp` and `devices/+/status map=online:ok,offline:crit`.
A first matching line wins when topics overlap. An empty (retained) message removes the topic. At most 50 lines, 200
topics per source (more are ignored and counted as `ignored`), and only the first 4096 characters of a payload are looked at.
Payload text is untrusted: only printable characters are shown.

## Weather pages from MQTT (`weather`)

The `weather` option fills the [weather data contract](../weather-contract.md), so the weather pages and weather
widgets work with a station that publishes to MQTT. One field per line: the field name, one topic (no `+` or `#`),
then optionally `path`, `regex`, `unit`, `scale`, `decimals` and `stale`. Several lines may read the same JSON topic.

```
temperature station/outdoor path=temp unit=C
humidity station/outdoor path=hum
pressure station/outdoor path=baro unit=hPa
wind station/wind path=speed unit=m/s stale=600
wind_dir station/wind path=dir
condition_code station/outdoor path=sky
```

- Fields: the single values of the contract (`temperature`, `feels_like`, `dew_point`, `humidity`, `pressure`,
  `pressure_station`, `pressure_trend`, `wind`, `wind_gust`, `wind_dir`, `rain_rate`, `rain_today`, `uv`, `solar`,
  `lightning_count`, `visibility`, `aqi`, `condition`, `condition_code`, `sunrise_ts`, ...). Lists, histories and
  forecasts cannot be mapped (use a forecast source as the page's `forecast`).
- A value with a unit needs `unit=`: temperature `C` or `F`; wind `km/h`, `m/s`, `mph`, `kn`; pressure `hPa`, `mbar`,
  `inHg`; rain `mm`, `in`; distance `km`, `mi`. All lines of one kind must use the same unit. Nothing is converted
  except by your `scale` (a pressure in Pa: `scale=0.01 unit=hPa`).
- Times (`observed_ts`, `sunrise_ts`, ...) are epoch seconds; for a topic in milliseconds use `scale=0.001`.
- `condition_code` takes a contract code, a WMO weather code (a number) or a Home Assistant weather state.
- A field is left blank until its topic has sent a value that fits, and again after `stale` / `stale_after` seconds
  without a message. With neither (the default) the last value stays, so set `stale` for a sensor that can die.
- The mapping raises no problems of its own. To be warned, list the topic under `topics` too.

`topics` may be empty when `weather` is set.

## Options

<!-- BEGIN GENERATED:options -->
| Option | Type | Default | Description |
|---|---|---|---|
| `topics` | list of text |  | **Topics.** One per line: a topic or filter (+ and # work), then optional key=value pairs: title, path (JSON, a.b[0]), regex, unit, warn, crit, dir=above/below, map=offline:crit,online:ok, stale (seconds), scale, decimals. Example: home/+/temperature path=value unit=C warn=26 crit=30 |
| `weather` | list of text |  | **Weather values.** Fills the weather pages. One per line: a weather field (temperature, humidity, pressure, wind, wind_dir, rain_today ...), one topic, then path, regex, unit, scale, decimals, stale. Values with a unit need unit=. Example: temperature station/outdoor path=temp unit=C |
| `host` | string |  | **Broker.** Host name of another MQTT broker, e.g. mqtt.example.net. Empty: the broker ttywall uses (Settings > MQTT), with its port, TLS and login |
| `port` | integer |  | **Port.** Default 1883, or 8883 with TLS |
| `tls` | boolean |  | **TLS.** Connect with TLS (verified like every source: the common options ca_file and verify apply) |
| `username` | string |  | **User name.** Only when the broker needs a login to read |
| `stale_after` | number | `0` | **Stale after.** A topic with no message for this long becomes unknown. 0: never (a per-topic stale= wins) (s) |
| `qos` | `0` / `1` | `0` | **QoS.** Subscription quality of service: 0 (at most once) or 1 (each message is acknowledged; the session is clean, so nothing is kept for ttywall while it is disconnected) |

`*` required. Common to every plugin (owned by the runtime): `id`, `interval`, `verify`, `ca_file`, `fingerprint`, `timeout`.

Secrets (write-only in the web interface; in a bootstrap file give `<name>_file` or `<name>_env`):

| Secret | Description | Bootstrap file |
|---|---|---|
| `password` | Password of the MQTT user (optional; leave empty to use the server's own MQTT password when no broker is named) | `password_file: /path` or `password_env: VARIABLE` |
<!-- END GENERATED:options -->

## What counts as a problem

| Condition | Severity |
|---|---|
| A number at or beyond `warn` / `crit`, or a value the `map` table maps to warn or crit | warn / crit |
| The payload does not fit the rule (not JSON, `path` missing, `regex` does not match) | unknown |
| No message for `stale` / `stale_after` seconds (and a fixed topic that never spoke, after that time) | unknown |
| Wrong user or password | `auth failed`, not retried quickly |
| Broker unreachable, connection lost, or every subscription refused | the source is `failed` (reconnects with back-off); the last data stays on screen with its age |

`stale_after` is 0 (never) by default: many devices publish only when something changes.

## Widgets

| Widget | Shows |
|---|---|
| `list` | One row per topic: name, value, state, age; worst first. Renders from 40x8 |
| `tile` | KPI blocks, one per topic, with a trend line. Box option `topic: <name or topic>` shows one |
| `big` | One value in big digits: box option `topic`, else the worst topic |
| `station_plot`, `metar_line`, `wind_components` | With the `weather` option: the professional weather panels, see [docs/weather-pro.md](../weather-pro.md) |

## Request rate

One long-lived TCP connection with a keep-alive ping every 15 s. The source publishes to the display at most once a
second after messages arrive, and at least every half interval (at most 15 s).
