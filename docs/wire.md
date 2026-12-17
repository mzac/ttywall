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

A client that sees no frame for 10 s treats the connection as dead, closes it, and draws its own DISCONNECTED
screen. Reconnect back-off: 1, 2, 5, 10 s, then every 10 s. A second connection with the same key replaces the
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
| `caps` | 1, 2 | What the client can do: `blank` (screen power), `font` (v2: change the console font), `rekey` (v2: store a replacement key). A `--view` client in a terminal window sends none. |
| `font`, `fonts` | 2 | Console font in use and fonts available (file names without path or extension). Absent without the `font` capability. |
| `glyphs` | 2 | `blocks` when the loaded console font has the block elements (`▀ ▄ ▌ ▐ ▓ ▁`-`▇`; the client patches the device's own font to add them), `basic` otherwise. The server then draws with the `linux-blocks` or the stock-font `linux` glyph set. Also in `S` (the font can change). Absent without the `font` capability. |
| `hostname` | 2 | For the Displays page. |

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
| `{"pin": "sha256:<64 hex>"}` | 2 | Adds an accepted certificate pin (at most 2 extra; a pin used successfully replaces the others). Ignored when trust is `system`. |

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
| `font` | string | 2 | Console font in use. |
| `font_error` | string | 2 | Why the last font change was not applied. |
| `glyphs` | string | 2 | `blocks` or `basic`, as in `J`; a change makes the server repaint in full with the matching glyph set. |
| `key_id` | string | 2 | Id of the key the client now holds (confirms a `rekey`). |
| `blank_method` | string | 2 | Which blanking method works on this device (`tioclinux`, `fb`, `backlight`, `none`). |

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
- Keep showing the last picture without heartbeats. Ten seconds of silence means DISCONNECTED.
