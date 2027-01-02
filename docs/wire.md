# ttywall display protocol

How a display client talks to the server. Design and reasons: `docs/architecture.md` 3.7.

There is one protocol, version 2: WebSocket over HTTPS, `GET /api/v1/display/ws`, authenticated by an API key
(`Authorization: Bearer`). It is built (milestone M8). Version 1 (framed mode over an SSH subsystem) is gone: the server
refuses every SSH subsystem. SSH remains only as an optional pty viewer for people (off by default, keys from the
`viewer_keys` table), which speaks no frames.

## 1. Enrollment (v2)

All requests and answers are JSON. Errors: `{"error": {"code": "...", "message": "..."}}`.

### 1.1 `POST /api/v1/pair/start`

No authentication. Accepted only while an administrator has a pairing window open.

Request:

```json
{"client": "ttywall-tty/0.2.0", "hostname": "desk-pi", "cols": 240, "rows": 67,
 "term": "linux", "caps": ["blank", "font", "rekey"]}
```

Answer `200`:

```json
{"pairing_id": "p_5f0c...", "poll_token": "<43 chars>", "code": "K7QF-3MXD",
 "expires_in": 600, "interval": 3}
```

| Status | Code | Meaning |
|---|---|---|
| 403 | `pairing_closed` | No pairing window is open. The client shows how to open one and retries every 10 s. |
| 403 | `plaintext_refused` | The request came over plain HTTP and the server does not allow that. |
| 429 | `rate_limited` | Too many requests from this address, or too many pending requests. `Retry-After` is set. |

The code uses the alphabet `ABCDEFGHJKLMNPQRSTUVWXYZ23456789` (no `0`, `O`, `1`, `I`). It is not a secret: it
lets a person match the request to a screen. The poll token is the secret.

### 1.2 `POST /api/v1/pair/poll`

Request: `{"pairing_id": "...", "poll_token": "..."}`. Poll every `interval` seconds.

| Answer | Body |
|---|---|
| waiting | `{"status": "pending"}` |
| approved | `{"status": "approved", "display": {"id": "desk-1", "name": "desk-1"}, "api_key": "ttw_81c2a0b7_..."}`. Given once; the request is then deleted. |
| refused | `{"status": "denied"}` |
| too late | `{"status": "expired"}`. Start again. |

### 1.3 Server identity

Checked by the client after the TLS handshake and before any request is sent.

| Stored trust | Check |
|---|---|
| `system` | Certificate chain against the system trust store, and the host name. |
| `sha256:<64 hex>` (pin) | SHA-256 of the server certificate in DER form equals the pin, or one of the extra pins received in a `C {"pin": ...}` frame. Chain and host name are not checked. |
| `none` | Plain HTTP. Only when the server allows it. |

At pairing, with no trust stored: the client first tries `system`; if the chain does not verify it records the
certificate's SHA-256 as the pin and shows the first 16 hex digits next to the pairing code. A pin given to the
installer (`--pin`) is used instead and must match. A mismatch at any later connection is final until a person
runs pairing again: the client shows "SERVER IDENTITY CHANGED" and sends nothing.

A key stored without pairing and without a pin (`--key-file`, no `--pin`): the first stream connection applies the
same rule (system trust store, else the certificate seen is pinned) and records it BEFORE the key is sent.

### 1.4 API key

`ttw_<8 hex: key id>_<43 base64url characters>`. One per display. Sent only as
`Authorization: Bearer <key>` on the WebSocket request. The server stores its SHA-256.

## 2. The stream

### 2.1 Opening (v2)

```
GET /api/v1/display/ws HTTP/1.1
Host: ttywall.example.com:8443
Upgrade: websocket
Connection: Upgrade
Sec-WebSocket-Key: <16 random bytes, base64>
Sec-WebSocket-Version: 13
Authorization: Bearer ttw_81c2a0b7_...
User-Agent: ttywall-tty/0.2.0
X-Ttywall-Protocol: 2
```

No `Sec-WebSocket-Extensions` and no `Sec-WebSocket-Protocol` header is sent. The client checks
`Sec-WebSocket-Accept` in the `101` answer.

| Status | Code | Client does |
|---|---|---|
| 101 | - | Sends `J`. |
| 401 | `key_unknown` | Treats the key as revoked: shows KEY REVOKED, deletes the key, goes to pairing. |
| 403 | `display_disabled`, `plaintext_refused` | Shows the reason, retries every 60 s. |
| 426 | `protocol_unsupported` | Shows "client too old for this server (or the reverse)", retries every 60 s. |
| 503 | - | Normal back-off. |

### 2.2 Framing

v2: every WebSocket **binary** message is one frame: 1 byte type, then the payload. Maximum message size
1 MiB. The server sends unfragmented messages; the client must still accept continuation frames (a proxy may
fragment). Text messages are a protocol error. WebSocket ping is answered with pong by both sides; the server
pings every 10 s.

A graphics picture larger than one message is split over several `P` messages (section 5), each under the limit.

An unknown type or an oversized payload drops the connection. The server answers `426 protocol_unsupported` when the
optional `X-Ttywall-Protocol` request header is present and is not `2`.

### 2.3 Frames

| Type | Direction | Payload |
|---|---|---|
| `J` hello | client -> server, first, within 5 s | JSON, see 2.4 |
| `D` data | server -> client | raw bytes for the tty |
| `H` heartbeat | server -> client, every 2 s | JSON `{"t": <epoch seconds>}` |
| `C` control | server -> client | JSON object with exactly one of the keys in 2.5 |
| `S` status | client -> server, every 30 s and on change | JSON object, see 2.6 |
| `R` repaint | client -> server | empty; asks for a full repaint |
| `K` key | client -> server | Only after the server asked for keys (section 4): JSON `{"k": "<name>"}`, at most 64 bytes, at most 20 a second |
| `G` graphics | server -> client | Only to a client with the `gfx` capability (section 5): JSON, switches graphics on or off |
| `P` pixels | server -> client | Binary: the changed rectangles of a picture (section 5) |
| `A` ack | client -> server | Binary `<IH`: `seq` and milliseconds of the picture just drawn (section 5) |

A client that sees no frame for 10 s treats the connection as dead, closes it, and draws its own DISCONNECTED
screen. Reconnect back-off: 1, 2, 3, 5 s, then every 5 s, with one TCP connect a second during the wait that ends it early once the port answers again after it was seen closed (a port that answers all along, such as a reverse proxy's, does not shorten the wait). A second connection with the same key replaces the
first. The server closes sessions whose write buffer exceeds 256 kB.

### 2.4 `J` payload

```json
{"proto": 2, "client": "ttywall-tty/0.2.0", "cols": 240, "rows": 67, "term": "linux",
 "caps": ["blank", "font", "rekey"],
 "font": "Uni2-Terminus16", "fonts": ["Uni2-Terminus12x6", "Uni2-Terminus14", "Uni2-Terminus16", "..."],
 "hostname": "desk-pi"}
```

| Key | Version | Meaning |
|---|---|---|
| `proto` | 1, 2 | Protocol version. |
| `client` | 1, 2 | Client name and version. |
| `cols`, `rows` | 1, 2 | tty size. |
| `term` | 1, 2 | `linux` or an xterm name; selects the terminal profile. |
| `caps` | 1, 2 | What the client can do: `blank` (screen power), `font` (v2: change the console font), `rekey` (v2: store a replacement key), `gfx` (v2: draw pictures into the framebuffer, section 5), `bell` (v2: ring the console bell, 2.5), `vtlock` (v2: lock or unlock console switching, 2.5), `update` (v2: this device allows client updates, 2.5), `rotate` (v2: the console can be turned from the server, 2.5). The server sends `C {"bell"}` only to a client that lists `bell`. A `--view` client in a terminal window sends none. |
| `gfx` | 2 | Present with the `gfx` capability: the framebuffer, see section 5.1. A server that finds it unusable drops the capability and shows text. |
| `rotate` | 2 | 1, 2 or 3: the console is turned by that many quarter turns clockwise (fbcon `rotate`); `cols`/`rows` are those of the turned console. Absent: not turned. Also `gfx.rotate`: the server draws the upright picture at the turned size and rotates it clockwise by this much before encoding; `w`/`h` stay the framebuffer's. Pixel boxes (5.5) work on a turned console too. |
| `gfx_error` | 2 | Without the capability: why this client has none (no `/dev/fb0`, unsupported depth, `graphics = off`); a short printable text for the Displays page. |
| `font`, `fonts` | 2 | Console font in use and fonts available (file names without path or extension). Absent without the `font` capability. |
| `glyphs` | 2 | `blocks` when the loaded console font has the block elements (`▀ ▄ ▌ ▐ ▓ ▁`-`▇`; the client patches the device's own font to add them), `basic` otherwise. The server then draws with the `linux-blocks` or the stock-font `linux` glyph set. Also in `S` (the font can change). Absent without the `font` capability. |
| `borders` | 2 | List of the box border styles the loaded font draws with glyphs of their own: `heavy`, `dashed`, `rounded`, `double`, `joints` (the junctions `╠╣╦╩╬` of the double lines); the client patches them in. With `glyphs: blocks` the server adds `heavy` and `dashed` to the `linux-blocks` set (not listed: drawn as `single`). `rounded` and `double` are drawn either way (they look single without the glyphs); `double` without `joints` makes the server draw big digits in the `double` style with single lines. Also in `S`. Absent in older clients (all look `single`); older servers ignore it. Unknown entries are ignored. |
| `hostname` | 2 | For the Displays page. |
| `sha256` | 2 | SHA-256 (64 hex) of the client's own file, for update tracking (#154). Absent in older clients: the server shows "unknown (old client)". Compared with the file the server serves at `/client/ttywall-tty`; the server only reports, it never pushes code. |
| `build` | 2 | The installer's build id (`<version>+<12 hex of the client file's sha256>`), read from `<state dir>/build` that the installer writes. Absent when the client was not installed with the installer. |

`keys`: the client reads key presses from its terminal (section 4; built, M14).

`saver` (with `gfx`): the client can animate screensavers itself (2.5a); `savers` lists the styles it can draw.

### 2.5 `C` payloads

The set is closed. A client ignores (and logs) a `C` frame with a key it does not know.

| Payload | Version | Client does |
|---|---|---|
| `{"screen": "on"}` / `{"screen": "off"}` | 1, 2 | Unblanks / blanks the panel, then reports in `S`. |
| `{"identify": true}` | 1, 2 | Shows the display's name full-screen for 5 s, then sends `R`. |
| `{"reconnect": true}` | 1, 2 | Closes and reconnects at once. |
| `{"name": "desk-1"}` | 2 | Remembers the display's name (for its own screens). Sent at attach and on rename. |
| `{"font": {"file": "Uni2-Terminus24x12"}}` | 2 | If the name matches `^[A-Za-z0-9._-]{1,64}$` and exists in the system console font directory: loads it with `setfont`, re-reads the tty size, sends `S`. Otherwise sends `S` with `font_error`. |
| `{"rekey": {"api_key": "ttw_..."}}` | 2 | Stores the new key in place of the old one (atomic replace), then sends `S` with `key_id` set to the new key's id. |
| `{"pin": "sha256:<64 hex>"}` | 2 | Adds an accepted certificate pin (at most 2 extra; a pin used successfully replaces the others). Ignored when trust is `system`. The server sends it for a staged certificate (`POST /api/v1/tls/next`) to every connected display and again to each display that connects while it is staged. After the switch, the first successful connection that presented an extra pin makes it the pin and drops the rest. |
| `{"keys": {"send": [...]}}` | 2 | Section 4: the key names to send from now on; an empty list switches keys off. |
| `{"vt_lock": true}` | 2 | #272: refuse (`true`) or allow (`false`) switching away from the console (section 4.4), applied at once. Sent at attach and on every change of the display's effective setting, only to a client listing `vtlock` in `caps` (an older client would only log the unknown key). A `lock_vt` in `client.conf` wins; the client then reports `vt_lock_local: true` in `S`. `S` carries `vt_lock` (bool): what is in force. |
| `{"update": {"version": "1.2.0", "sha256": "<64 hex>"}}` | 2 | #279: a hint that the server has another client, sent when an administrator asks (also to a client without `update` in `caps`, which answers or ignores it). The client acts only if its own `client.conf` has `update = yes` and the installer's helper is there: it downloads `/client/ttywall-tty` and leaves a request for the root helper, which verifies and installs on its own (docs/display-device.md). No path, address or command is sent. Answered in `S` (`update`). |
| `{"rotate": 0}` | 2 | #543: turn the console by 0, 1, 2 or 3 quarter turns clockwise, sent only to a client with `rotate` in `caps` (run by its unit, whose root step `--apply-rotate` ran and can turn this console). The client stores the value in its state directory and restarts; the root step applies it. Any other value is ignored. It reconnects with the new `cols`/`rows` and `rotate`. |
| `{"saver": {...}}` / `{"saver": null}` | 2 | Starts, updates or ends a screensaver the client draws itself (2.5a). Only sent to a client listing `saver`. |
| `{"bell": {"count": 3}}` | 2 | Rings the console bell: writes BEL (`0x07`) to the tty `count` times (an integer 1 to 5, default 1, 0.3 s apart; the Linux console turns BEL into a beep). The client rings at most once per 2 s whatever it is sent and ignores `{"bell": true}`. The server decides when (see below); the client has no timers of its own and nothing to stop: an acknowledge or a mute just stops the server sending. |

**Bell (#135).** Display setting `bell` (`displays.<id>.bell`): `off` (default), `once` (one ring, `count` 3, when a problem
turns critical: a critical problem that is not acknowledged and was not open when the display attached) or `repeat` (also
every 60 s while a critical problem stays unacknowledged, at most 10 rings per episode). A display rings at most once per
10 s: a problem that turns critical sooner after the last ring (a flapping one) rings when the 10 s are over, if it is still
critical. Never while the wall is muted (with `once`, critical problems that start during a mute stay quiet after it ends;
with `repeat`, any critical problem still unacknowledged when it ends resumes the repeat). A server that does not know `bell` never sends it; a client without the `bell` capability is
never sent it.

**Bell, follow-ups (#256).** Quiet hours: `displays.<id>.bell_quiet: {from: "22:00", to: "07:00", mode: off|once}` (server
time zone; an end at or before the start runs into the next day). Inside the window the bell is `off` (default `mode`), or
at most `once` (a `repeat` display does not repeat; messages and timers still ring once). Triggers besides a critical
problem: a message posted with `bell: true` (docs/messages.md) rings the displays it is shown on, and a timer with
`bell: true` (docs/plugins/timer.md; quick timers ring) rings every display when it finishes. They use the same `C {"bell"}`
frame, the same 10 s gap, quiet hours and mute, and only displays whose `bell` is not `off`; what happened before the
display attached never rings. Pattern (#543): `displays.<id>.bell_pattern: {count: 1-5, every: 10-3600, max: 1-50}`
replaces the `count` 3, the 60 s and the 10 rings above per display (missing parts keep those defaults); messages and
timers ring with the same `count`. Not built: a buzzer on a GPIO pin (configured on the device, needs hardware).

### 2.5a Screensavers drawn by the client (#793)

The one exception to "the display writes what it receives" (docs/architecture.md D27). The server decides **when** a
saver runs and ends (problems, messages, keys, schedules, `with_problems`); the client only animates it. It is used when
the client's hello lists the capability `saver`, its `savers` holds the style, and the display's effective mode is
`graphics`. In every other case (an older client, text mode, another style) the saver is sent as ordinary `D` frames.

```json
{"saver": {"style": "starfield", "seed": 1766400000, "speed": "normal", "fps": 30, "t": 1766400000.0, "tz": 3600,
           "clock": "24h", "since": 1766396400, "crit": 0, "other": 0, "colours": ["000000", "...", "eeeeec"]}}
{"saver": null}
```

| Key | Meaning | Limits, checked by both sides |
|---|---|---|
| `style` | what to draw | one of `rain`, `starfield`, `wireframe`, `bounce`, `clock`, `fireworks`, `snow`, `life`, `pipes`, `maze`, `aquarium`, `flyby`, `boids`, `polylines`, `ant`, `sort`, `fire`, `plasma`, `scribe`, `orb` (and in the client's `savers`; the first seven are all a 1.1.0 client has) |
| `seed` | random seed | integer, 0 to 2^53 |
| `speed` | how fast things move | `slow`, `normal`, `fast` (0.5, 1, 2) |
| `fps` | frames per second at most | 1-60 on the client; the server sends 5-60, default 30 |
| `t` | the server's time now, seconds since the epoch | 0 to 1e11; the client counts on from it, its own clock is not used |
| `tz` | the server time zone's offset, seconds | -86400 to 86400 |
| `clock` | time format | `24h`, `12h` |
| `since` | all clear since (0: not known) | 0 to 1e11 |
| `crit`, `other` | open, unacknowledged problems | 0 to 100000 |
| `colours` | the display's theme, the 16 console colours as they look | exactly 16 `rrggbb` |

Rules:

1. The whole object is sent when the saver starts and again whenever something but `t` changes (a count, the colours, the
   offset). The same `style`, `seed` and `colours` keep the animation running.
2. The client draws into the framebuffer with its VT in `KD_GRAPHICS`. On a graphics or pixel-box page the server sends
   `C {"saver"}` first and `G {"on": false}` after it: while a saver runs, `G off` does not leave graphics mode. A
   `G {"on": true}` ends the saver.
3. To end it the server sends `D` (clear screen), `C {"saver": null}` and the page. The client fills the framebuffer
   black and returns to `KD_TEXT`, where the kernel repaints the console.
4. The client also drops it by itself on screen off, a new connection, disconnect (10 s without a frame, then
   DISCONNECTED) and exit; it pauses it while another VT shows, during identify and a font change. The server sends it
   again when it starts a saver anew.
5. A value outside the table, or a framebuffer that fails, ends the saver: the client sends `S` with `saver_error`, and
   the server sends text savers on that connection from then on.
6. Frames are drawn one at a time with a sleep between them, never more than half of the time spent drawing: a slow
   device gets fewer frames, and `H`, `C` and keys are served between two frames.

### 2.6 `S` payload

All keys optional except `screen`; unknown keys are ignored.

| Key | Type | Version | Meaning |
|---|---|---|---|
| `screen` | `"on"` \| `"off"` | 1, 2 | Panel state as the client applied it. |
| `cols`, `rows` | int | 1, 2 | tty size. v2: a change is a resize; the server lays out again and repaints in full. |
| `uptime` | int | 1, 2 | Seconds since the client started. |
| `link` | `"up"` \| `"down"` | 1, 2 | Network link state as the client sees it. |
| `temp_c` | float | 1, 2 | Device temperature in degrees Celsius, when the device reports one. |
| `throttled` | int | 1, 2 | Raspberry Pi only: raw bits of `vcgencmd get_throttled` (bit 0 = under-voltage now, bit 16 = under-voltage since boot). |
| `gfx` | bool | 2 | `true` while the client is showing pixels (its VT is in graphics mode). |
| `update` | object | 2 | #279, only after an update was asked for: `state` `updating`\|`updated`\|`refused`\|`failed`\|`rolled_back`; optional `reason` (`downloading`, `verifying`, `waiting`, `not_allowed`, `hash_mismatch`, `no_release`, `github_unreachable`, `download_failed`, `bad_file`, `bad_request`, `downgrade`, `no_connection`, `no_helper`, `read_only_root`, `replaced`, `helper_error`), `version`, `sha256`, `method` (`release`\|`server`), `time` (the device's seconds). Unknown values are dropped. |
| `saver_error` | string | 2 | Why the last `C {"saver"}` could not be drawn (2.5a), at most 100 printable characters. |
| `cpu_pct` | float | 2 | CPU busy share in percent since the previous `S` frame (`/proc/stat`); absent in the first frame. |
| `load1` | float | 2 | One-minute load average (`/proc/loadavg`). |
| `mem_pct` | float | 2 | Memory in use in percent, without caches: `1 - MemAvailable/MemTotal` (`/proc/meminfo`). |
| `disk_pct` | float | 2 | Root file system used, percent (`statvfs("/")`). |
| `host_uptime` | int | 2 | Seconds since the device booted (`/proc/uptime`); `uptime` is the client's. |
| `cores` | int | 2 | CPU cores (`os.cpu_count()`), for judging `load1`. |
| `health` | object | 2 | #16: more health, a fixed set of fields read from `/proc`, `/sys` and `statvfs` only (or partly from a loopback node_exporter with `health_source = node_exporter`, see the end of this document): numbers `load5`, `load15`, `mem_used_mb`, `mem_total_mb`, `swap_used_mb`, `swap_total_mb`, `disk_used_mb`, `disk_total_mb`, `state_disk_pct` (the state directory's file system, only when it is not the root one), `wifi_dbm` (`/proc/net/wireless`), `arm_mhz` (cpufreq); text `iface` (default route), `ip`, `os` (`PRETTY_NAME`), `kernel`, `model` (`/proc/device-tree/model`), `version` (client); bool `under_voltage_seen` (bit 16 of `throttled`). `temp_c` is the hottest thermal zone. The server keeps only these keys, numbers in range and text printable and cut to 16-60 characters; the rest is dropped. Sent with the other health keys (`report_health = no` stops it); an older client without it is simply not judged. |
| `font` | string | 2 | Console font in use. |
| `font_error` | string | 2 | Why the last font change was not applied. |
| `glyphs` | string | 2 | `blocks` or `basic`, as in `J`; a change makes the server repaint in full with the matching glyph set. |
| `borders` | list | 2 | As in `J`; a change also repaints in full. |
| `key_id` | string | 2 | Id of the key the client now holds (confirms a `rekey`). |
| `pins` | list of strings | 2 | The extra certificate pins (`sha256:<64 hex>`, at most 2) the client has stored from `C {"pin"}`; an empty list when it has none (so the server forgets an earlier confirmation), sent in every status frame and at once after each `C {"pin"}`. The server shows a staged certificate as confirmed by a display whose `pins` list it (#251). A client that does not send it is shown as announced to only. |
| `net` | object | 2 | #310: the client's own network checks, made at most every 5 minutes while connected (the same as on its DISCONNECTED screen): `clock` (bool, system clock synchronised), `clock_source` (text, the time service: `systemd-timesyncd`, `chrony` or `ntpd`, found from its files only, #391), `clock_synced_ago` (seconds since the last sync: timesyncd from its flag file, chrony and ntpd from their own answer), `clock_offset_ms` (#543, chrony and ntpd only: the service's estimate of the offset in ms, positive = this clock is behind; asked on localhost, chronyd's tracking request on UDP 323 and an ntpd mode 6 variable query on UDP 123, no extra rights and no subprocess; a service that answers is named in `clock_source` even without readable files), `gateway` (bool, default gateway answers), `dns` (bool, the server's name resolves), `link` (string up to 80 characters, e.g. `eth0 up, ethernet 1000 Mb/s`). A check that cannot be made is left out. The server keeps the booleans and a printable `link` and drops the rest; the Displays page shows them. Sent with the health keys (`report_health = no` stops it). |
| `time` | number | 2 | #278: the device's clock, seconds since the epoch (sent in every status frame). The server keeps only the difference to its own clock at receipt (`clock_skew`, device minus server), shows it on the Displays page from the `displays` source's `clock_warn` on (one minute by default; `clock_crit` when the warning is 0), raises a warn/crit problem through the `displays` source (`clock_warn`, `clock_crit`) and exports `ttywall_display_clock_skew_seconds`. A value that is not a number from 0 (1970, e.g. a Raspberry Pi without a real-time clock before its first NTP sync) to 1e11 is dropped. Not affected by `report_health`. |
| `hb` | object | 2 | #391: the echo of the last `H` frame: `{"t": <t of that H>, "held": <seconds since it arrived>}`. The server takes `now - t - held` as the round trip, takes half of it off the receipt time and keeps it as `rtt_ms` (stored status only); `clock_skew` is the offset of the sample with the shortest round trip among the last 8 status frames of the session (at most 5 minutes old), as NTP's clock filter does. Not credible values (negative, over a minute) are ignored; a client that sends no `hb` (older) gets the receipt time as before. |
| `blank_method` | string | 2 | Which blanking method works on this device (`tioclinux`, `fb`, `backlight`, `none`). |

The health keys (`cpu_pct`, `load1`, `cores`, `mem_pct`, `disk_pct`, `host_uptime`, with `temp_c` and `throttled`) are additive:
wire v2 is unchanged and a client that lacks them is simply not judged. The client reads only `/proc`, `/sys` and
`statvfs` (and `vcgencmd get_throttled` when present) and leaves out a key it cannot read; with `report_health = no`
in `client.conf` it sends none of them. The server checks each
one: a number in range (percent 0-100, `cores` an integer up to 4096, `temp_c` -50..200, `throttled` an unsigned
32-bit integer), otherwise the key
is dropped. The built-in `displays` source (docs/plugins/displays.md) turns them into problems and a table.

The Displays page (Settings dialog, Health), `GET /api/v1/displays` (`health_extra`), the widgets `displays.health` and
`displays.summary`, the MQTT diagnostic sensors (CPU, load, memory, disk, device uptime, Wi-Fi signal) and the metrics
`ttywall_display_{cpu_percent,memory_percent,disk_percent,load1,temperature_celsius,host_uptime_seconds,throttled_bits}{display}`
show them; the metrics and sensors disappear/turn unknown while the display is offline.

The MQTT bridge maps `temp_c` to the display's "Temperature" sensor and bit 0 of `throttled` to its
"Under-voltage" binary sensor.

### 2.7 Attach sequence

Right after the client's `J`, the server sends, in this order:

1. v2: `C {"name": ...}`.
2. v2, when the display's configured font differs from `J.font`, is listed in `J.fonts` and the client has the
   `font` capability: `C {"font": ...}`. The server then waits up to 2 s for an `S` frame with that font (or a
   `font_error`) and lays out for the size it carries.
3. `C {"screen": "on"|"off"}`: the desired state of that display, as kept on the server.
4. The first `D` frame: terminal reset, palette, hide cursor, wrap off, clear, full paint.

5. A graphics page (section 5.2) follows the first paint with `G on` and a key `P`.

A font setting changed during a session is sent the same way; the server then paints nothing for that display
until the `S` frame with the new font arrives (at most 2 s), followed by a full repaint at the new size. The
client remembers the last font it loaded (`<state dir>/font`) and loads it again at start, before it draws
anything, so its own screens have the dashboard's size; it then reports it as `J.font`.

The client keeps its screen state across reconnects and changes it only on a `C` frame. A client that is dark
and receives a `D` frame before any `C` frame in that session turns its screen on.

### 2.8 Closing (v2)

| WebSocket close code | Meaning | Client does |
|---|---|---|
| 1001 | Server shutting down | Normal back-off. |
| 4400 | Protocol error (bad frame, no hello in time) | Normal back-off; logs it. |
| 4401 | Key revoked or display deleted | Shows "key revoked", goes to pairing. |
| 4403 | Display disabled | Shows it, retries every 60 s. |
| 4409 | Replaced by a newer connection with the same key | Shows "another device is using this display's key", retries every 60 s. |
| 1013 | Server overloaded (the display's write queue passed 256 KiB) | Normal back-off. |
| 1002 | Protocol error at the WebSocket level (an unmasked client frame, RFC 6455 5.1) | Normal back-off. |
| 1009 | A message over 1 MiB | Normal back-off. |

The server checks the key against the database every 2 s while a stream is open, so a revocation made by the command line
(`ttywall config display revoke NAME`) also ends the stream with 4401 within about 2 s.

## 3. What a client must never do

- Send the key before the server's identity is checked (1.3).
- Act on anything outside the `C` set of 2.5. There is no frame for running a command or updating the client.
- Keep showing the last picture without heartbeats. Ten seconds of silence means DISCONNECTED (in text mode:
  a client in graphics mode leaves it first, section 5.4).
- Write to the framebuffer outside a graphics page, or draw over another virtual terminal (section 5.4).
- Planned with section 4: forward input as bytes, send a key the server did not ask for, act on a key itself
  (other than quitting in `--view`), or hand input to a shell or any other program.

## 4. Keyboard input (built, M14)

Design: `docs/architecture.md` 17.8 (decision D24, milestone M14). A client without the capability discards all
input, and a server answers a `K` frame from a client that did not offer `keys` by ignoring it. The protocol
version stays 2: everything here is switched on by a capability and a control frame, so the four combinations
of old and new client and server keep working.

| Client | Server | What happens |
|---|---|---|
| old | old | As today. |
| new | old | The client lists `keys` in `J.caps`; the server ignores the unknown capability and never sends `C {"keys"}`; the client therefore never sends `K`. |
| old | new | No `keys` capability, so the server never sends `C {"keys"}`. (An old client would ignore it anyway, 2.5.) The Displays page says the client is too old for keyboard support. |
| new | new | Below. |

### 4.1 Capability and switching on

- `J.caps` gains `keys`: the client can read keys from its terminal. A `--view` client lists it when its standard
  input is a terminal and `--no-keys` was not given.
- `C {"keys": {"send": ["left", "right", "?", ...]}}`, server -> client: the key names the server wants, at most
  64. Sent in the attach sequence right after `C {"name"}`, and again whenever the display's keyboard setting
  changes. An empty list means off. Names the client does not know are ignored.
- The client's key state is per connection: it starts as off at every connect and is set only by this frame.

### 4.2 `K` frame

Client -> server. Payload: JSON object `{"k": "<name>"}`, at most 64 bytes, one key press per frame. No key
release, no repeat flag, no modifiers, no timestamps.

Key names (the closed set; a client never sends anything else):

| Name | Key | Bytes recognised (`ESC` = 0x1B) |
|---|---|---|
| `left`, `right`, `up`, `down` | Arrows | `ESC [ D`, `C`, `A`, `B`; `ESC O D`, `C`, `A`, `B` |
| `pgup`, `pgdn` | Page Up, Page Down | `ESC [ 5 ~`, `ESC [ 6 ~` |
| `home`, `end` | Home, End | `ESC [ 1 ~`, `ESC [ 4 ~`; `ESC [ H`, `ESC [ F`; `ESC O H`, `ESC O F`; `ESC [ 7 ~`, `ESC [ 8 ~` |
| `sleft`, `sright`, `sup`, `sdown` | Shift+Left, Right, Up, Down | `ESC [ 1 ; 2 D`, `C`, `A`, `B` (xterm and most terminal emulators); `ESC [ d`, `c`, `a`, `b` (rxvt). The Linux console sends plain arrows for Shift+arrows by default, so these names never arrive from it |
| `tab`, `btab` | Tab, Shift-Tab | 0x09; `ESC [ Z` |
| `enter` | Enter | 0x0D or 0x0A |
| `esc` | Escape | 0x1B followed by no byte within 50 ms |
| `space` | Space | 0x20 |
| `f1`, `f5` | F1, F5 | `ESC [ [ A`, `ESC [ [ E` (Linux console); `ESC O P`, `ESC [ 1 1 ~`; `ESC [ 1 5 ~` |
| `f2`-`f4`, `f6`-`f12` | F2-F4, F6-F12 (custom keys, #155) | `ESC [ [ B`, `C`, `D` (Linux console F2-F4); `ESC O Q`, `R`, `S`, `ESC [ 1 2 ~`, `1 3 ~`, `1 4 ~` (xterm F2-F4); `ESC [ 1 7 ~`, `1 8 ~`, `1 9 ~`, `2 0 ~`, `2 1 ~` (F6-F10); `ESC [ 2 3 ~` (F11); `ESC [ 2 4 ~` (F12) |
| the character itself | `0`-`9`, `a`-`z`, `A`-`Z`, `?`, `+`, `-`, `=`, `<`, `>` | The single byte |

Shift-Tab on the Linux console depends on the console keymap (**VERIFY (M14)**: the default keymaps of the
supported distributions; where it sends a plain Tab, only `tab` is available).

Parsing rules for the client:

1. Input is read as bytes from the client's own terminal in raw mode (or no-echo, character-at-a-time mode in
   `--view`), into a buffer of at most 64 bytes; on overflow the buffer is emptied.
2. `ESC [` starts a control sequence: parameter bytes 0x30-0x3F, intermediate bytes 0x20-0x2F, one final byte
   0x40-0x7E. The Linux console's `ESC [ [ x` takes one more byte. `ESC O x` is three bytes. `ESC` followed
   by any other byte within 50 ms (Alt-key) is two bytes. A whole sequence is looked up in the table; one that
   is not there is dropped whole. A sequence longer than 16 bytes is dropped.
3. Outside a sequence: a byte in the table is its key; every other byte (control characters, 0x7F, 0x80-0xFF)
   is dropped.
4. A recognised key is sent only if its name is in the last `C {"keys"}` list of this connection.
5. At most 20 `K` frames a second; keys beyond that are dropped, not queued.
6. Keys are sent only while the stream is attached and the client is showing the server's picture. While the
   client draws a screen of its own (pairing, DISCONNECTED, identify, key revoked), input is discarded.

### 4.3 What the server does with it

| Case | Server |
|---|---|
| `K` with a name it asked for | Maps it to an action for that display (architecture 17.8). The answer is ordinary `D` frames (and `C {"screen"}` for a wake); there is no reply frame. |
| `K` with a well-formed name it did not ask for, or while the display's keyboard is off | Ignored and counted. Not an error: a setting change can cross a key press. |
| More than 30 `K` frames a second (burst 60) | The excess is dropped and counted. The connection stays open. |
| `K` whose payload is not `{"k": "<string of 1-8 characters>"}`, or is over 64 bytes | Protocol error, close 4400. |
| `K` before `J` | Protocol error, close 4400 (as for any frame before the hello). |

The server never logs or stores key names; it records the actions they cause (the audit actor is
`display <name> keyboard`; the counter `ttywall_display_keys_total{display, result}` counts `accepted`, `ignored` and
`rate_limited`). A key cannot name a command, a
path, a setting or text: the set above is all there is, and what each name means is decided on the server.

### 4.3a Any key ends a screensaver (#556)

While a screensaver shows (docs/screensavers.md) the server adds a field to the key frame it already sends:
`C {"keys": {"send": [...], "any": true}}`. `send` repeats the current list, because an older client reads only that
field and would otherwise clear its key set. While `any` is true the client sends `K {"k": "any"}` for a key press
that is not one of the names in `send` (an unknown key or sequence, a control character, an Esc not in `send`), at most
once per read from the terminal and inside the same 20 a second. While an escape sequence is unfinished it waits for its
end or the 50 ms Esc timeout, so a key split over two reads is reported once. The server ends the saver (as the keys of the key set do, honouring
`interrupt_on`) and answers with the ordinary `D` frames; `any` carries no other meaning. It works with the keyboard
setting `off` too. When the saver ends the server sends `any: false`; any other `C {"keys"}` without `any` also
switches it off, and a new connection starts with it off.

| Client | Server | What happens |
|---|---|---|
| old | new | No `keys` capability, or the client ignores `any`: the saver ends only on the display's key set, as before. |
| new | old | The server never sends `any`, so the client never sends `K "any"`. |
| any | new | `K "any"` while no saver shows is ignored and counted `ignored`. |

### 4.4 Console keys the kernel acts on (client and installer)

Not part of the stream, but part of what the client does with a keyboard: with the lock on (the display setting
`lock_vt`, off by default, sent as `C {"vt_lock": true|false}`, or `lock_vt = yes` in `client.conf`, which wins over the
server) the client takes its console in `VT_PROCESS` mode and answers every request to switch away with
"refused" (`VT_RELDISP` 0), so Alt-F2, Ctrl-Alt-Fn and `chvt` leave the dashboard where it is; with graphics on, the
same mode serves the picture's own switching rule (the lock refuses before it would go back to text). With every
heartbeat (`H`), and when a console write has waited a second, the client restarts console output (`tcflow`: `TCOOFF`,
then `TCOON`, which alone does not end a stop made by a key), so Scroll Lock cannot freeze the picture. The
installer closes SysRq, Ctrl-Alt-Del (also the seven-press burst) and the power, suspend and reboot keys
(`--keep-console-keys` leaves them). With the lock off (the default) Ctrl-Alt-F2 gives a login prompt as on any Linux
console and Ctrl-Alt-F1 returns to the dashboard: this is the way to a terminal at the device when the network is down.
Turning the lock off while a picture shows keeps the picture's `VT_PROCESS` mode and only stops refusing.

## 5. Graphics (D26, built)

Design: `docs/architecture.md` (D26). A page can be a graphics page: the server draws it as pixels and streams the
changed rectangles, the client copies them into the framebuffer (`/dev/fb0`). The protocol version stays 2; graphics
is switched on by a capability, like `keys`. Graphics is an option per display, never the default; text mode is the
default and the fallback everywhere (no framebuffer, an unusable one, `graphics = off`, the browser view, `--view`,
the pty viewer).

### 5.1 Capability

`J.caps` contains `gfx` and `J.gfx` describes the framebuffer, only when the client opened and mapped it and owns
its VT:

```json
{"gfx": {"w": 1920, "h": 1080, "bpp": 16, "fmt": "rgb565", "enc": ["idx8z", "rgb565z"], "scale": [1, 2], "fps": 20}}
```

`fmt` is `rgb565`, `xrgb8888` or `<bpp>:<r_off>/<r_len>,<g_off>/<g_len>,<b_off>/<b_len>` (bpp 16, 24 or 32, true
colour, 1 to 8 bits per channel); `fps` is the client's ceiling (`graphics_fps` in `client.conf`). A server that
does not understand the object, or finds a value out of range, ignores the capability (text); that is never an error.

| Case | Behaviour |
|---|---|
| old client, new server | No `gfx`: the server never sends `G` or `P`. |
| new client, old server | The server ignores the unknown capability and the `gfx` key; the client never sees `G`/`P` and draws text. |

### 5.2 Frames

| Type | Direction | Payload |
|---|---|---|
| `G` | server -> client | JSON. `{"on": true, "w": 1920, "h": 1080, "scale": 1, "pal": "<base64, 768 bytes RGB>"}` or `{"on": false}`. `scale` is 1 or 2 (the client doubles every pixel in both directions) and `w*scale`, `h*scale` must fit the framebuffer; a smaller picture is centred on black. Sent again with `on: true` to change the palette; a key picture follows every `G on`. |
| `P` | server -> client | `<IBBH` = `seq` u32, `flags` (1 = last message of this picture, 2 = key picture: covers everything), `enc` (1 = `idx8z`), `nrect` u16; then `nrect` x `<HHHH` (x, y, w, h in picture pixels); then ONE zlib stream with the rectangles' pixels concatenated, 1 byte per pixel = palette index. A picture over the message limit is split over several `P` messages with the same `seq` (own zlib stream each, `flags` bit 2 on all of a key picture, bit 1 only on the last). |
| `A` | client -> server | `<IH`: `seq` of the picture just written, milliseconds it took (inflate + convert + copy, clipped to 65535). One per picture, sent after the last message was drawn. A payload of another size is a protocol error; an ack nobody waits for is ignored. |

Why palette indices: one encoding serves 16, 24 and 32 bpp panels; the client converts with `bytes.translate`
(one 256-byte table per byte of a pixel) and copies rows into the mapped framebuffer.

**Client checks**, each a protocol error (the connection is dropped, text is restored, the usual back-off applies):
`G` with `w*scale` or `h*scale` over the framebuffer, an unknown scale, a palette that is not 768 bytes; `P` before
`G on` or after `G off`, an unknown `enc`, no rectangles, a rectangle empty or outside the picture, more than
`2*w*h` pixels, inflated data (bounded while inflating, so a bomb allocates nothing) not equal to the sum of the
rectangles, a damaged stream or trailing data.

**Backpressure: acks, never a queue.** The server keeps at most ONE unacknowledged picture per display. A tick that
finds the window full, or the session's write queue not empty, is skipped (and counted); the next tick renders
"now", and the differ compares with the last picture SENT. `P` messages bypass the 256 KiB write-queue rule (never
queued behind each other); the limit stays for `D`. If no ack arrives for 10 s and the queue is empty, the server
reopens the window with a key picture. The rate follows the measured render time and ack latency: halved down to
5 fps when a tick costs more than half a core or acks take longer than two frame periods, raised slowly again.

### 5.2.1 True-colour encodings (cameras, #150)

Camera pictures are not palette pictures. They go **in the client's own framebuffer format**, so the client only
inflates and copies (no conversion, no Pillow on the device):

| `enc` byte | name | pixel on the wire | offered by a client whose `fmt` is |
|---|---|---|---|
| 1 | `idx8z` | 1 byte palette index (above, unchanged: the radar) | any |
| 2 | `rgb565z` | 2 bytes, little-endian RGB565 | `rgb565` |
| 3 | `xrgb8888z` | 4 bytes B, G, R, X (the memory order of little-endian XRGB8888) | `xrgb8888` |

A client lists a true-colour name in `J.gfx.enc` only for its own format and only on a little-endian machine
(`["idx8z", "rgb565z"]`); `fmt`s with other layouts (24 bpp, odd channel orders) offer only `idx8z`, and such a display
shows camera pages as text. `G on` gets an optional `enc`: `{"on": true, "w": .., "h": .., "scale": 1, "enc": "rgb565z"}`
has **no `pal`**; without `enc` the frame means `idx8z` and needs `pal` as before. The server sends a true-colour `G`
only to a client that listed the name. `P` is unchanged but for the `enc` byte (2 or 3) and the pixel data: after the
rectangle table ONE zlib stream (level 1) with the rectangles' pixels concatenated, `Bpp` bytes per pixel. `scale` 2 works
as for `idx8z` (the client doubles every pixel). A message holds at most 900 000 raw bytes, so a 1080p key picture is
split over several messages.

Extra client checks (protocol errors like the others): `G.enc` not a name the client offered; `P.enc` different from the
`enc` of the last `G on`; inflated data not equal to the sum of the rectangles times `Bpp`.

The server's differ compares **4x4 block means** with a tolerance (display setting of the page: `tolerance`, default 8 of
255 per channel) for pages and boxes with camera pictures; drawn scenes (`exact`) are compared pixel by pixel. With the
tolerance sensor noise sends nothing, a small object or a brightness step does. What the client holds is tracked
exactly (a delta only updates the rectangles it sent), so slow drift adds up until it passes the tolerance. Costs (a
synthetic noisy 1080p picture, worst case): 3.6 MB per key picture at 1080p, 0.9 MB at 960x540, 0.4 MB at 640x360; the
client needs about 13 ms per full 1080p frame on a desktop CPU (about 65 ms estimated on a Raspberry Pi 4, owner
measurement 64 ms).

### 5.3 Sequences

- **Enter:** `G on`, then a key `P`. The client puts its VT into graphics mode (`KDSETMODE KD_GRAPHICS`) when the
  first key `P` is decoded, so the old text stays visible until the picture is there. The text paint keeps arriving
  as `D` while in graphics (the console keeps it in the VT's text buffer, invisibly).
- **Leave** (page change, rotation, overlay, graphics switched off): the server sends the next page's text paint as
  `D`, then `G off`; `KD_TEXT` makes the kernel show that text at once.
- **`R`** on a graphics page is answered with `G on` and a key picture (and, as always, a text repaint). The client
  sends `R` whenever it left graphics by itself: after identify, after its VT came back on screen, after a font
  change. Until the key picture arrives the client acknowledges and drops delta pictures.
- **Screen off** (`C {"screen": "off"}`): the client goes to text, then blanks as before; the server stops
  rendering for that display. **On:** `C screen on`, then `G on` and a key picture.
- **Identify:** the client goes to text for the five seconds, sends `R` afterwards, and ignores pictures meanwhile.
- **Font** (`C {"font"}`): the client leaves graphics first (the kernel refuses a font change outside text mode),
  applies the font, sends `S`, then `R`.
- **Reconnect:** a new session starts in text; the attach paint, then `G on` if the page is a graphics page.
- `K` frames are not affected: the keyboard stays in its text mode (the console's VT is in process mode, so that
  neither a key nor `chvt` can take the picture away, section 4.4).

### 5.4 Client duties

- Open `/dev/fb0` read-write, read the geometry with `FBIOGET_VSCREENINFO`/`FBIOGET_FSCREENINFO` (`line_length` is
  the stride; `xoffset`/`yoffset` honoured), map it. 16, 24 and 32 bpp true colour only; anything else, or any
  failure, means no `gfx` capability (and `gfx_error`).
- Always `KD_TEXT` at start, and after every exit path: `G off`, watchdog (10 s without a frame), identify, screen off,
  font, protocol error, any exception, SIGTERM/SIGINT/SIGHUP and `atexit`. The client's own screens (pairing,
  DISCONNECTED, identify, key revoked) are always text. After `kill -9` a small guard child (forked when graphics
  is set up, holding one end of a pipe) sets `VT_AUTO` + `KD_TEXT` and writes one line saying the client stopped; under
  the service `TTYReset=yes` does the same.
- VT switching: the kernel ignores every switch away from a VT in `KD_GRAPHICS` under `VT_AUTO` (`chvt` and
  Ctrl+Alt+Fn would hang while a picture shows). While graphics is set up the client holds its VT in `VT_PROCESS`
  mode (`VT_SETMODE`, release `SIGUSR1`, acquire `SIGUSR2`): on release it returns to `KD_TEXT` and allows the switch
  (`VT_RELDISP 1`), on acquire it acknowledges and sends `R`, so a key picture follows. A client that cannot set
  `VT_PROCESS` offers no `gfx`.
- Before each picture check `/sys/class/tty/tty0/active`: when the client's VT is not on screen it does not write
  (it still acknowledges), and sends `R` when the VT is active again.
- A write error on the framebuffer ends graphics for this run: text, `gfx_error` in the next hello, no `gfx`
  capability after the reconnect.
- The text size (`cols`, `rows`, font) and the picture size are independent; `S` is unchanged.

### 5.5 Pixel boxes (a layer over a text page, #149)

A graphics-mode display can show an ordinary **text page** in which some boxes are pixel boxes (a camera picture now,
the clock later): the console draws the text as always, the client writes the box pixels into the framebuffer on top.
The VT stays in `KD_TEXT`; nothing in 5.3 about entering graphics applies. True-colour encodings only (5.2.1).

**Capability.** `J.gfx` gains `"cell": [cw, ch]` (pixels per character cell, from `KDFONTOP` `KD_FONT_OP_GET`
with `data = NULL` and `width`/`height` set to a capacity of 64 x 128: the kernel answers `ENOSPC` when they are
smaller than the font, and `EINVAL` outside `KD_TEXT`, so the client keeps the size it read last while a full-screen
picture is shown) and
`"layer": 1`, and `S` carries `cell` too (it changes with the console font; `S` without `cell` means "no layer now").
The client offers them only when it offers a true-colour encoding, `cols * cw <= fb.w`, `rows * ch <= fb.h` (fbcon
puts cell (0,0) at pixel (0,0) of the turned picture; what is left to the right and below is a margin). On a console
turned by 90 or 270 degrees the grid is compared with the framebuffer's height and width swapped. `cell` is always the
font's own (upright) cell; `boxes` and `P` rectangles are always in framebuffer coordinates, so the server turns the
boxes (and the picture) it laid out upright. The server validates `cell` (4 to 64) and keeps `layer` only with a true-colour encoding.

**`G` for a layer:**

```json
{"on": true, "layer": true, "w": 1920, "h": 1080, "scale": 1, "enc": "rgb565z", "cell": [8, 16],
 "boxes": [[16, 32, 640, 352], [960, 32, 640, 352]]}
```

`w` and `h` equal the framebuffer, `scale` is 1, there are 1 to 16 boxes (`x, y, w, h` in pixels, inside the picture),
`enc` is an encoding the client offered. `P` rectangles each lie inside ONE box; the key picture covers every box.
A `cell` that is not the client's current one (the font changed while the frame was on the way) is **not an error**:
the client ignores the frame and the pictures that follow (it still acknowledges them), sends `S` and `R`, and the
server answers with a `G` for the new size.

**Client rules** (`class Layer` in `client/ttywall-tty`):

1. `G layer`: if the VT is in `KD_GRAPHICS`, `KD_TEXT` first. The same boxes as the running layer keep the shadow, other
   boxes drop it; either way pictures are dropped until the key picture arrives.
2. The client keeps a **shadow** (one buffer the size of the framebuffer in its pixel format, 4 MB at 1080p/16 bpp)
   while a layer is on. A `P` rectangle is written to the shadow and, when drawing is allowed, to the framebuffer.
3. Drawing is allowed when the screen is on, no local screen (identify) is showing and the VT is on screen. Pictures
   are always acknowledged; while another VT is on screen the shadow still follows them.
4. **After every `D` frame written to the tty the client copies every box from the shadow again** (`reblit`, row
   copies, about 1 ms per MB). The console's write is finished when `write` returns, so text never stays on top of a
   box, and the 5 minute full repaint is healed too.
5. Also reblit on VT acquire (`SIGUSR2`: the kernel redrew the text), then `R` as for any picture. A VT release keeps
   the layer (nothing to give back: the VT is in text mode).
6. Screen off, identify, a font change, a disconnect, `G off` and a non-layer `G on` end the layer (the shadow is
   freed). The client never clears box pixels itself: the **server sends a full text paint after every `G` that
   ends or changes a layer**, which writes blanks over the old pixels.
7. The text stream hides the cursor and addresses cells absolutely, so the console never scrolls and never draws a
   cursor into a box.

**Server rules** (`transport/viewers.py`):

- **S1.** A box is a pixel box only while the cells of its interior are blank in the final grid (after the keyboard's
  overlays). An overlay over a box takes the pixels away until it is gone.
- **S2.** On any change of the box list (page change, overlay, resize or font change, a box added or removed,
  leaving) the order is: `G` (the new layer, or `G off`) **first**, then a full text paint in the same render pass,
  then the key picture at the pump's next tick. Stale pixels therefore live for one network burst.
- **S3.** Full-screen graphics page to a text page with boxes: the layer pump replaces the full-screen pump (its `G`
  puts the client in `KD_TEXT`); the other way round the new `G on` ends the layer.
- **S4.** Screen off: the pump idles. On: `G` and a key picture.
- Only boxes whose widget implements `PixelBox` (`ttywall.plugin_api`) become pixel boxes; the others are text. The
  text mirror, `/view` and text displays always get the text version (placeholders).
- Differences are found per 16x16 tile and clipped to the boxes; a quiet page sends nothing. The pump runs at most
  10 pictures per second for a layer.

Compatibility: an old client never sends `layer` (text placeholders); an old server ignores `cell` and `layer`.

With `health_source = node_exporter` in `client.conf` (`node_exporter_url`, loopback only) the client fills the same fixed
fields from a local node_exporter instead of `/proc`; the frame does not change and the server cannot tell the difference.
