# ttywall framed protocol

Used by the SSH subsystem `ttywall` (`ssh -T -s -p 2222 <user>@host ttywall`).
The key identifies the display; the login name is ignored.

Every frame: 1 byte type, 4 bytes big-endian payload length, payload.
Maximum payload 1 MiB. An unknown type or an oversized length drops the connection.

| Type | Direction | Payload |
|---|---|---|
| `J` hello | client -> server, first, within 5 s | JSON `{"proto":1,"client":"...","cols":240,"rows":67,"term":"linux","caps":["blank"]}` |
| `D` data | server -> client | raw bytes for the tty |
| `H` heartbeat | server -> client, every 2 s | JSON `{"t": <epoch seconds>}` |
| `C` control | server -> client | JSON `{"screen":"off"\|"on"}`, `{"identify":true}` or `{"reconnect":true}` |
| `S` status | client -> server, every 30 s and on change | JSON object, see below |
| `R` repaint | client -> server | empty; asks for a full repaint |

A client that sees no frame for 10 s treats the connection as dead. A second login
with the same key replaces the first session. The server closes sessions whose
write buffer exceeds 256 kB.

## Screen state on attach

Right after a framed client's `J`, the server sends `C {"screen":"on"|"off"}` (the
persisted state of that display) and only then the first `D` frame. The client keeps
its screen state across reconnects and changes it only on a `C` frame. A client that
is dark and receives a `D` frame before any `C` frame in that session (an older server)
turns its screen on.

## `S` payload

All keys optional except `screen`; unknown keys are ignored.

| Key | Type | Meaning |
|---|---|---|
| `screen` | `"on"` \| `"off"` | panel state as the client applied it |
| `cols`, `rows` | int | tty size |
| `uptime` | int | seconds since the client started |
| `link` | `"up"` \| `"down"` | session state as the client sees it |
| `temp_c` | float | SoC temperature in degrees Celsius |
| `throttled` | int | raw bits of `vcgencmd get_throttled` (bit 0 = under-voltage now, bit 16 = under-voltage since boot) |

The MQTT bridge maps `temp_c` to the display's "Pi temperature" sensor and bit 0 of
`throttled` to its "Under-voltage" binary sensor.
