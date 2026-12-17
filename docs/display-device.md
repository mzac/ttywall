# ttywall display device

A display is any Linux machine with a screen: a Raspberry Pi 4 or Zero 2 W on Raspberry Pi OS Lite 64-bit, a thin client, a
mini PC on Debian or Ubuntu Server. It holds nothing worth keeping: if the disk dies, re-flash and run the installer again.

## What runs

`ttywall-tty` is one Python 3 file (3.9 or newer) that uses only the standard library. A systemd unit starts it on tty1, with no
getty and no login. It connects to the ttywall server over TLS and a WebSocket (`/api/v1/display/ws`, protocol in
`docs/wire.md`), and does the following.

1. It checks the server's certificate against a SHA-256 pin (or the system trust store) before it sends anything, including
   its API key. A changed certificate is refused and shown on the screen as `identity changed`.
2. Without a key it asks to pair and shows a code (`XXXX-XXXX`) on the console. An administrator approves the code in the
   web interface (Displays). The key is stored in `/var/lib/ttywall/credentials.json` (0600); the server keeps only its hash.
3. It writes the server's `D` frames to the console unchanged, answers `C` control frames (screen on or off, identify,
   reconnect, name, font, key rotation, pin), and sends `S` status and `R` repaint frames. The console font the server
   chose (Displays > Assign) is loaded with `setfont`, remembered in `/var/lib/ttywall/font` and loaded again at start.
   Stock console fonts (Terminus Uni2 and the other console-setup sets) lack the block elements used for sparklines,
   meters and big digits (measured on a Raspberry Pi with Debian 13), so the client loads a copy of the font made on
   the device, in `/var/lib/ttywall/fonts/`, in which about a dozen unused DOS symbols (`☺ ☻ ↕ ⌂ ...`) are redrawn
   as `▀ ▄ ▌ ▐ ▓ ▁`-`▇`. It reports `glyphs: blocks` when that worked; otherwise the server draws with the stock
   glyphs (bars `░█`, three-shade sparklines). With no font chosen it patches the console-setup font.
4. If the connection drops or no frame arrives for 10 s, it draws `DISCONNECTED since HH:MM` itself, then a small moving
   notice after `dim_after` seconds (burn-in protection), and reconnects with back-off.
5. If the key is revoked, it shows `key revoked` within 2 s and goes back to pairing.
6. It feeds the systemd watchdog (`WatchdogSec=30`).

## Install

On the display, as root:

    curl -fsSk https://SERVER:8443/client/install.sh -o install.sh      # the page Displays > Add display shows the exact command
    sh install.sh --server https://SERVER:8443 --pin sha256:...

The pin is shown in the web interface (About, and the pairing dialog). Compare it before you trust it: `-k` above only
fetches the script, and the script itself checks the certificate against the pin before anything else. The same file is a
release asset (`ttywall-client-install.sh`, built by `scripts/build-installer.py`) with `SHA256SUMS`.

Modes: install (default, also repairs), `--upgrade`, `--pair`, `--status`, `--uninstall [--purge]`. `--dry-run` prints
what would change. `--root DIR` works on a copy of the file tree (tests). `--key-file F` stores a key made in the web
interface instead of pairing. Exit codes: 0 done, 2 usage, 3 unsupported system, 4 server unreachable or identity
mismatch, 5 pairing timed out or denied, 6 reboot required (`--non-interactive`).

The installer is idempotent. It records what it changes in `/var/lib/ttywall/install-manifest` and keeps `*.ttywall-orig`
copies of every file it edits, so `--uninstall` restores them byte for byte (a file changed since is left alone). It sets up:

- the client, the `ttywall` user (groups `video`, `tty`) and `ttywall-display.service`;
- `getty@tty1` masked and `NAutoVTs=0`, so nothing else owns the console;
- the console font (console-setup, Terminus 8x16 by default);
- a quiet console: kernel arguments `quiet loglevel=3 consoleblank=0 vt.global_cursor_default=0` (Raspberry Pi
  `cmdline.txt`, or a GRUB drop-in), `console=tty1` moved to tty3;
- a udev rule so the service may blank the panel;
- low-write settings: volatile journal, `noatime`, and on a Pi the hardware watchdog.

It never changes `sshd` and never opens a port.

## Configuration

`/etc/ttywall/client.conf` holds `key = value` lines; every key is also a flag. Flags win.

| Key | Default | Meaning |
|---|---|---|
| `server` | (required) | `https://HOST:8443` |
| `pin` | none | `sha256:<hex>` of the server certificate; without it the system trust store applies, else the certificate seen on first use |
| `name` | none | Name asked for when pairing |
| `tty` | `/dev/tty1` | Output terminal; any pty works, which is how the tests run |
| `blank_method` | `auto` | `auto`, `ioctl`, `setterm`, `fb`, `backlight`, `black` |
| `dim_after` | `1800` | Seconds disconnected before the small moving notice |
| `allow_plaintext` | `no` | Allow `http://` (the server must also allow it) |
| `report_health` | `yes` | Send the device's health (temperature, under-voltage, CPU, memory, disk, load, uptime; read from `/proc`, `/sys` and `statvfs`) in status frames, for the built-in `displays` source (docs/plugins/displays.md) |
| `graphics` | `auto` | `auto` or `off`. With `auto` the client offers the framebuffer (`/dev/fb0`, 16/24/32 bpp, the service user in group `video`) so a display can show graphics pages when the server is set up to; text stays the default and the fallback. `off` never touches the framebuffer. Wire: docs/wire.md section 5 |
| `graphics_fps` | `20` | Ceiling for pictures per second, sent in the hello (the server may ask for less) |
| `framebuffer` | `/dev/fb0` | Framebuffer device |

## Graphics mode (optional)

Text is the default and the fallback; graphics is an option you switch on per display. A display whose mode is `graphics`
shows a page that has a `graphics` option (the ADS-B radar scope is the first) as pixels: the server draws the picture
with Pillow and streams the changed rectangles, the client copies them into `/dev/fb0`. Everything else (browser view,
text mirror, a display without a framebuffer, a server without Pillow) shows the page's text layout. There is no X11,
Wayland or browser on the device, and the server never runs anything on it.

Requirements on the device: `/dev/fb0` writable by the service user (group `video`, which the installer sets up), a
16, 24 or 32 bits per pixel true-colour framebuffer, and `graphics = auto` in `client.conf` (the default). On a Raspberry
Pi with KMS the framebuffer is the console's. `journalctl -u ttywall-display` and the Displays page say why a device did
not offer graphics (`gfx_error`). The mode is set in Displays > Settings (with `fps` and the bandwidth cap), by the MQTT
select "Display mode", or for now only in Displays > Settings > "Right now" (the override goes back to the setting).

The console is only in graphics while a graphics page is shown. On a page change the server first sends the next text
page (the console keeps it invisibly), then `G off`: no black frame, no stale text. If the connection drops, the client
returns the console to text and draws `DISCONNECTED` as always; it also restores text when it is killed or restarted
(even `kill -9`: a small guard process puts the console back in text mode and says the client stopped). Switching
consoles (`chvt`, Ctrl+Alt+Fn) works while a picture shows; the picture comes back when you return.

**Bandwidth.** A picture costs what changes: the radar at 1080p sends about 30 kB per picture, **about 450 kB/s at 15
fps, which is about 38 GB a day per display while the radar shows** (nothing is sent while a text page shows, and a text
page costs next to nothing). Limits per display (Displays > Settings, or `fps` and `bandwidth` in `displays.<id>`):

| Setting | Default | Range | Effect |
|---|---|---|---|
| `mode` | `text` | `text`, `graphics` | `graphics` only with a client that offered a framebuffer |
| `fps` | 15 | 5 to 20 | Ceiling for pictures per second (the client's `graphics_fps` is a second ceiling) |
| `bandwidth` | 500 | 50 and up (kB/s) | Pictures are skipped while the cap is spent; the cost is a lower frame rate, never a queue |

The server also lowers the rate by itself when a picture takes too long to render or the client acknowledges slowly
(down to 5 fps) and recovers slowly. `GET /metrics` has `ttywall_gfx_frames_total`, `ttywall_gfx_skipped_total`,
`ttywall_gfx_bytes_total`, `ttywall_gfx_render_seconds_total` and `ttywall_gfx_active` per display; the Displays page
shows the live numbers. Rendering uses at most one core of the server (a worker thread shared by all displays), about
10 to 15 ms per 1080p picture on a desktop CPU, and several times that on a Raspberry Pi: a server on a Pi 4 should
use a lower `fps` or a smaller picture.

## Screen power

`blank_method = auto` tries, in order, the console ioctl behind `setterm --blank force`, the `setterm` binary, the framebuffer
`/sys/class/graphics/fb0/blank`, and a backlight. `black` only paints the screen black, the panel stays lit. Check on the real
monitor: `vcgencmd display_power` does not work with KMS, and HDMI-CEC does not exist over DVI.

## Without a display

    python3 client/ttywall-tty --view --server https://127.0.0.1:18443 --state-dir .dev/view

`--view` draws the display stream on your own terminal with a key issued by `ttywall config display add`. Tests: `pytest tests/client tests/installer`.
