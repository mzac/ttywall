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
   It also draws heavy (`━┃┏┓┗┛`), dashed (`╌╎`), rounded (`╭╮╰╯`) and double (`═║╔╗╚╝`) box lines, made from the
   font's own light lines; Terminus otherwise shows them all as light lines. The junctions of double lines
   (`╠╣╦╩╬`, used by big digits in the `double` style) fit the 6x12, 8x14 and 10x18 fonts only; with the others the
   server draws those digits with single lines. They take no character away: the slots come from
   pairs of characters that look the same (`o` and the Greek omicron), which then share one. A style that does not fit
   is not added, and such boxes keep a single border. A display gets them by updating the client only (the installer's
   upgrade or the Update client button); no packages, fonts or configuration change. Until then, and with an older
   server, the borders are single as before. (A server older than the rounded and double glyphs may show mismatched
   junctions in big `double` digits on a font without them.)
4. If the connection drops or no frame arrives for 10 s, it draws `DISCONNECTED since HH:MM` itself, then a small moving
   notice after `dim_after` seconds (burn-in protection), and reconnects with back-off.
   The full screen also shows `clock not synchronised` (systemd-timesyncd flag or the kernel, via `adjtimex`) in place of a
   wrong local time, and a `network` line: default gateway reachable (TCP connect to port 80, refused counts; on a
   timeout a completed entry in the neighbour table `/proc/net/arp` counts too, so a gateway that drops the port is not
   shown as FAILED) and the server name resolves. The `this display` line names the link: the default route's interface
   (else a physical one) with `ethernet` and its speed, or `wifi`, e.g. `eth0 up, ethernet 1000 Mb/s`.
   While connected the client sends these checks in its status frame (every 5 min); the Displays page shows them and Home
   Assistant gets per display "Clock check", "Gateway check", "DNS check" (problem sensors, on = failed) and "Network link"
   (unknown while the display is offline).
5. If the key is revoked, it shows `key revoked` within 2 s and goes back to pairing.
6. It feeds the systemd watchdog (`WatchdogSec=30`).

## Install

On the display, as root:

    curl -fsSk https://SERVER:8443/client/install.sh -o install.sh      # the page Displays > Add display shows the exact command
    sh install.sh --server https://SERVER:8443 --pin sha256:...

A planned certificate change does not need pairing again: stage the new certificate on the server first
(`POST /api/v1/tls/next` with `{}` for a new self-signed one, or `{"cert": "<PEM>", "key": "<PEM>"}`; Settings > Display connection shows it as
`tls_next` with the displays it was announced to). Connected displays store its pin as a second accepted pin, displays
that connect later get it at attach (also after a server restart). Once every display you care about is listed,
`POST /api/v1/tls/activate` switches without a restart (the old files stay as `tls/previous.*`). A certificate set with
`TTYWALL_TLS_CERT_FILE` is not switched by ttywall (409 `managed_by_env`): install the staged `tls/next.crt` and
`tls/next.key` from the data directory there and restart; the pin stays announced until then. A display that was
offline during the announcement must be paired again. The client keeps at most 2 extra pins and, after
the first connection to the new certificate, trusts only that one.

The pin is shown in the web interface (Settings > Display connection, and the pairing dialog). Compare it before you trust it: `-k` above only
fetches the script, and the script itself checks the certificate against the pin before anything else. The same file is a
release asset (`ttywall-client-install.sh`, built by `scripts/build-installer.py`) with `SHA256SUMS`, attached automatically by the release workflow after it checked the bytes equal what the image serves.

Modes: install (default, also repairs), `--upgrade`, `--pair`, `--status`, `--uninstall [--purge]`. `--dry-run` prints
what would change. `--root DIR` works on a copy of the file tree (tests). `--key-file F` stores a key made in the web
interface instead of pairing. Exit codes: 0 done, 2 usage, 3 unsupported system, 4 server unreachable or identity
mismatch, 5 pairing timed out or denied, 6 reboot required (`--non-interactive`).

CI runs the installer in Debian 12/13 and Ubuntu 22.04/24.04 containers on x86-64 and arm64 on every pull request (`scripts/installer-os-check.sh`: packages, `--dry-run`, install, upgrade, uninstall against a copy of the file tree). A second job does a real install (no `--root`) in a privileged container with systemd as PID 1 (`scripts/installer-systemd-check.sh`): the unit is enabled and started, getty is masked, `--firewall` loads the nftables table, and `--uninstall --purge` restores the system files. A container has no console, so the display itself is checked on a real device only.

The installer is idempotent. It records what it changes in `/var/lib/ttywall-install/manifest` (root only) and keeps
`*.ttywall-orig` copies of every file it edits, so `--uninstall` restores them byte for byte (a file changed since is left
alone). Releases up to 1.1.0 kept the record in `/var/lib/ttywall/`, which the `ttywall` user can write: the next
`--upgrade` or `--uninstall` moves it, and takes over only lines that name something the installer itself can have made.
Other lines are reported ("ignored a line") and never acted on. `--purge` always deletes `/var/lib/ttywall` and
`/etc/ttywall`. Run a newer installer's `--uninstall` on a device it installed: an older one does not find the record.

It sets up:

- the client, the `ttywall` user (groups `video`, `tty`) and `ttywall-display.service`;
- `getty@tty1` masked, so nothing else owns the display's console; `NAutoVTs=2` keeps one login console on tty2 for
  recovery (Ctrl-Alt-F2, back with Ctrl-Alt-F1, unless the display's console lock is on), `--no-login-console` sets
  `NAutoVTs=0` (no login prompt on any VT);
- the console font (console-setup, Terminus 8x16 by default);
- a quiet console: kernel arguments `quiet loglevel=3 consoleblank=0 vt.global_cursor_default=0` (Raspberry Pi
  `cmdline.txt`, or a GRUB drop-in), `console=tty1` moved to tty3;
- a udev rule so the service may blank the panel;
- low-write settings: volatile journal, `noatime`, and on a Pi the hardware watchdog.

It never changes `sshd` and never opens a port.

## Server and display on the same machine

One Raspberry Pi can run both: the server in Docker and the display client on its console. Measured on a **Raspberry Pi 4
(2 GB), 64-bit Debian 13**, ttywall 0.2.0 (December 2026), with a busy configuration (about ten sources including Home Assistant with thousands of
entities, an ADS-B receiver stream, UniFi, Kubernetes and cameras):

| What the screen shows | Server CPU | Client CPU | Server memory |
|---|---|---|---|
| Text dashboard with a pixel clock | ~30% of one core | under 1% | ~410 MB |
| Radar, sweep on | ~70% of one core | ~4% | ~410 MB |
| Radar, sweep off | ~30% of one core | under 1% | ~410 MB |
| Camera page, 2x2 | ~65% of one core | under 1% | ~390 MB |

The Pi stayed at 58-62 °C without throttling. Most of the "text" figure is the sources themselves (polling,
parsing); a smaller configuration costs less. What to expect:

- **Text pages, camera pages and the pixel clock** run fine.
- **The radar sweep is visibly slower** than with the server on a PC: a Pi core renders a sweep frame several times
  slower, so the beam updates less often. Turn the sweep off on that page (`sweep: false`, or `s` on the keyboard):
  blips are drawn steady, and the cost drops to that of a text page. A lower `fps` for the display helps too.
  The default radar look (`atc`) and the `tracker` look have no sweep at all, so they cost like "sweep off"; only the `phosphor` look sweeps.
- **Memory**: 2 GB is enough; 1 GB boards (Pi 3, Zero 2 W) are not tested.
- **Raspberry Pi 5**: not measured yet (it should have more headroom, especially for the radar sweep). Numbers from
  other boards are welcome in an issue.
- The detailed radar map is built once per area (minutes of downloads) and then read from the cache.

Steps:

1. Install Docker (Debian/Raspberry Pi OS: `apt install docker.io docker-compose`) and start the server as in
   [docker.md](docker.md). The defaults publish both ports on **127.0.0.1** only, which is exactly right here: the
   display connects locally and nothing is reachable from the network. To use the web interface from another computer,
   set `TTYWALL_WEB_BIND` to the Pi's address (or use an SSH tunnel, `ssh -L 8080:127.0.0.1:8080 pi`).
2. Install the client on the same Pi against the local server, with the pin from Settings > Display connection:

       curl -fsSk https://127.0.0.1:8443/client/install.sh -o install.sh
       sh install.sh --server https://127.0.0.1:8443 --pin sha256:...

The installer leaves Docker alone; both start at boot (the server container with `restart: unless-stopped`, the client
as `ttywall-display.service`, which keeps retrying until the server is up and shows `DISCONNECTED` meanwhile).

## Upgrading and tracking

The Displays page shows a badge per display: **up to date**, **update available** (the client file differs from the
one this server serves), **newer than server**, **unknown (old client)** (it does not report its hash) or **features
missing** (the client is current but lacks something the display's settings ask for: the keyboard while it is not
`off`, or in graphics mode a framebuffer, true colour or pixel boxes; the box says why, usually the device, so an
upgrade does not help). "Update available" and "unknown" have a "How to update" box with the build change and the
command, which uses this server's own URL and the checksum of the installer it serves:

```sh
curl -fsSLk -o ttywall-client-install.sh https://<server>:8443/client/install.sh
echo "<sha256 of the installer>  ttywall-client-install.sh" | sha256sum -c
# or verify the signature of the release assets (cosign keyless): docs/docker.md, "Verifying a download"
sudo sh ttywall-client-install.sh --upgrade
```

`--upgrade` keeps the configuration, key and pin. The server never runs anything on a display: you run the command, or
you allow the device to update itself (next section).
`curl -k` does not check the certificate; the checksum line, copied from the page you trust, verifies the file (the pin
under Settings > Display connection identifies the server). `sh ttywall-client-install.sh --status` shows the installed build next to the
installer's. Home Assistant gets an "Update available" binary sensor per display and Prometheus the gauge
`ttywall_display_client_outdated`.

## Updating from the web interface (off by default)

The server can **offer** a new client; the device decides, and checks it itself. Nothing happens on a device unless you
allowed it there:

```sh
sudo sh ttywall-client-install.sh --upgrade --allow-updates     # this device may update itself
sudo sh ttywall-client-install.sh --upgrade --no-updates        # no longer: the helper is removed
```

(`--allow-updates` also works on the first install. A later `--upgrade` keeps the choice.) Then the Displays page has
**Update client** (More menu, and Settings > Client update; an administrator only, audited), the API has
`POST /api/v1/displays/{id}/client-update`, and Home Assistant gets an "Update client" button and a "Client update"
sensor per display. Without the opt-in, or with a client older than this feature, the page says "updates not allowed on
this device".

What happens:

1. The server sends a hint: a version and a SHA-256. No command, path or address.
2. The client (user `ttywall`) downloads `/client/ttywall-tty` over its pinned connection into
   `/var/lib/ttywall/update/` and writes a request there.
3. `ttywall-update.path` starts the root helper `/usr/local/sbin/ttywall-update`, without arguments. It takes one copy of
   the file and installs it only if the SHA-256 of that copy is the one in `SHA256SUMS` of that version's release,
   fetched by the helper itself from GitHub over HTTPS with the system's certificate store. It never installs an older
   version. The old client is kept, the new one replaces it in one rename, and the display service restarts.
4. If the new client has not connected to the server within 5 minutes (`update_rollback_minutes` in `client.conf`, 1-60),
   the helper puts the old one back. A reboot during that time starts the wait again. A server that is down for those
   minutes therefore also causes a rollback: press the button again.

The result shows on the Displays page: updating, updated to X, or refused / failed with the reason (not allowed, hash
mismatch, no release found, GitHub unreachable, download failed, did not connect). On the device:
`journalctl -u ttywall-update`, `--status`, and `/var/lib/ttywall-update/status.json`.

**Trusting the server (a second opt-in, off by default).** `--update-trust-server` (`update_trust_server = yes`) lets the
helper install a file that no release vouches for, for development builds or a device without internet access. It means
what it says: **whoever controls the server, or has an administrator account on it, can run code on this device as
root** (the display unit runs the client once as root at every start to set the rotation). Leave it off unless you need
it. The helper still refuses older versions and files that are not a client, and still rolls back.

Limits:

- The check against the release is a hash from GitHub over HTTPS: it protects against a taken-over ttywall server, not
  against a taken-over GitHub account or release. Releases since 1.1.0 carry a sigstore signature of `SHA256SUMS`
  (`SHA256SUMS.sigstore.json`); checking it would need `cosign` (or a sigstore library) on the device and the expected
  signer (the publish workflow of `mzac/ttywall`, issuer `token.actions.githubusercontent.com`), and is not done.
- A release served unchanged by your server is what passes the check: a development build does not.
- Releases up to 1.1.0 do not have this feature; the helper's rollback would undo a client that cannot report that it
  connected.
- An update changes only `/usr/local/bin/ttywall-tty`. The helper, the units and the settings change only with the
  installer.
- A read-only root (overlay) is refused: the update would be gone at the next reboot.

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
| `health_source` | `proc` | `proc` reads `/proc` and `/sys`; `node_exporter` reads a local node_exporter's metrics page (`node_exporter_url`, default `http://127.0.0.1:9100/metrics`, loopback only, no redirects, no proxy; read in the background every 25 s) for the same fixed set of values and keeps the `/proc` ones when it does not answer. Text fields (OS, model, Wi-Fi, ...) always come from files |
| `report_health` | `yes` | Send the device's health (hottest thermal zone, under-voltage, CPU, load, memory, swap, disk, uptime, network interface, Wi-Fi signal, model, OS, kernel, client version; read from `/proc`, `/sys` and `statvfs`) in status frames, for the built-in `displays` source (docs/plugins/displays.md) |
| `update` | `no` | Act on the server's "new client" hint ("Updating from the web interface"); the helper reads this itself |
| `update_trust_server` | `no` | The helper also installs a file no release vouches for: the server can then run code as root here |
| `update_rollback_minutes` | `5` | How long the new client has to connect before the previous one is restored (1-60) |
| `graphics` | `auto` | `auto` or `off`. With `auto` the client offers the framebuffer (`/dev/fb0`, 16/24/32 bpp, the service user in group `video`) so a display can show graphics pages when the server is set up to; text stays the default and the fallback. `off` never touches the framebuffer. Wire: docs/wire.md section 5 |
| `graphics_fps` | `20` | Ceiling for pictures per second, sent in the hello (the server may ask for less) |
| `framebuffer` | `/dev/fb0` | Framebuffer device |
| `term` | `$TERM`, else `linux` | Terminal profile sent in the hello: `linux`, `kmscon`, `xterm`; see "kmscon" below |
| `rotate` | unset | Turn the console: `0`-`3` (quarter turns clockwise) or `0`/`90`/`180`/`270`. Unset leaves the console alone. See "Mounting the screen rotated" |

## Hardware and the operating system

What the installer does for you, and what stays your job. Items marked "by hand" are not done by the installer.

| Device | Status | Notes |
|---|---|---|
| Raspberry Pi 4, 5, Zero 2 W with Raspberry Pi OS Lite 64-bit | First target | Pi 4 measured; the Pi-specific parts are the next sections. |
| Mini PC or laptop, Debian 12+ or Ubuntu Server 22.04+ (amd64, arm64) | Supported | Kernel arguments go through GRUB, see "Mini PCs and laptops". |
| Another distribution with systemd, a virtual console, Python 3.9+ and `setfont` | Not tested | The installer stops with exit code 3 and says what is missing; do the steps of "Install" by hand. |
| A terminal window, tmux, a serial terminal | `ttywall-tty --view` | No blanking and no font control. |

### HDMI to DVI on a Raspberry Pi

- Use the Pi 4's **HDMI0** port (the micro-HDMI next to the USB-C power socket): the console is shown there.
- A passive HDMI-to-DVI-D cable or adapter is enough; 1920x1080 at 60 Hz fits single-link DVI. DVI carries no audio and
  no CEC, so the only way to switch the monitor off is to stop the video signal, after which the monitor goes to standby
  by itself ("Screen power"). VGA is not a good choice: HDMI to VGA needs an active converter and the picture is soft for
  small text.
- Current Raspberry Pi OS uses the KMS driver (`dtoverlay=vc4-kms-v3d`). Under KMS the firmware settings `hdmi_group`,
  `hdmi_mode` and `hdmi_drive` are ignored and `vcgencmd display_power` does nothing. The mode is set on the kernel
  command line, the single line in `/boot/firmware/cmdline.txt`:

      video=HDMI-A-1:1920x1080M@60D

  The `D` forces the digital output on even when hot-plug detection is missing (some adapters, a monitor that was off at
  boot). The installer adds this when you give `--video 1920x1080` (only if the line has no `video=` yet); without
  the flag it leaves the mode to the monitor's EDID. Check the connector and what the monitor reports with
  `cat /sys/class/drm/card*-HDMI-A-1/status /sys/class/drm/card*-HDMI-A-1/modes`.
- If the adapter hides the monitor's EDID (wrong or tiny resolution), the forced mode above is normally enough. The last
  resort, by hand, is an EDID file: put it in `/lib/firmware/edid/`, add `drm.edid_firmware=HDMI-A-1:edid/1920x1080.bin`
  to the command line and rebuild the initramfs. The installer does not do this.
- By hand, in `/boot/firmware/config.txt`, for a wired Pi: `dtparam=audio=off`, `dtoverlay=disable-wifi`,
  `dtoverlay=disable-bt`. The installer only adds `disable_splash=1` there (and the watchdog line below).

### A quiet console

The installer (unless `--no-boot-config`) adds these arguments to the same command line, or on other machines to a GRUB
drop-in:

    quiet loglevel=3 consoleblank=0 vt.global_cursor_default=0 logo.nologo systemd.show_status=0

and on a Pi changes `console=tty1` to `console=tty3` (`console=serial0,115200` stays). Effect: no automatic blanking (the
server decides when the screen sleeps), no blinking cursor, no boot logo, and kernel and systemd messages go to tty3 instead
of over the dashboard. `/etc/sysctl.d/ttywall.conf` sets `kernel.printk = 3 4 1 3`. A change to the boot files needs a
reboot; the installer says so (exit code 6 with `--non-interactive`). `--uninstall` puts the original lines back.

### Console font sizes

The installer writes `/etc/default/console-setup` for the display's console (`ACTIVE_CONSOLES`, `CHARMAP="UTF-8"`,
`CODESET="Uni2"`, `FONTFACE`, `FONTSIZE`); the default is `Terminus` `8x16`, change it with `--font FACE:SIZE`
(`Terminus` or `TerminusBold`, the heavier strokes are easier to read from a distance). That is the device's boot default;
afterwards the font is a setting of the display on the server (Displays > Settings), loaded with `setfont`. Grid at
1920x1080:

| Font size | Grid | Use |
|---|---|---|
| 6x12 | 320 x 90 | maximum density, small on a 24 inch panel |
| 8x14 | 240 x 77 | dense |
| **8x16** | **240 x 67** | default |
| 10x20 | 192 x 54 | comfortable |
| 12x24 | 160 x 45 | readable from 2 m |
| 16x32 | 120 x 33 | wall display across a room |

Check the result with `stty size < /dev/tty1` (rows and columns: `67 240` for the default). The server lays every page out
for the grid the client reports, so another panel size or font simply gives another grid (columns = width / font width,
rows = height / font height). Other PSF fonts work the same way; check that they have the block elements (see "What runs").

### Why a service on tty1

Three ways to start something on the console at boot were considered:

| Way | Verdict |
|---|---|
| mgetty | A getty for modems and serial lines; it has no role on a virtual console. |
| `getty@tty1` with autologin, client started from the user's `~/.profile` | Works, but a login shell sits behind the display: a crash of the client or Ctrl-C leaves a prompt with a logged-in user when a keyboard is plugged in; restart logic lives in shell loops and the logs are scattered. |
| **A systemd service bound to tty1** (`ttywall-display.service`, `TTYPath=/dev/tty1`, `getty@tty1` masked) | Used. No shell and no login session, systemd restarts it (`Restart=always`), the logs are in one place (`journalctl -u ttywall-display`), it is ordered after the network, and it feeds the systemd watchdog. |

### Power cuts, updates and the SD card

The display holds nothing worth keeping, so the aim is only to wear the card little and to recover alone.

- **Done by the installer** (unless `--no-low-write`): `Storage=volatile` for journald (logs in RAM, so read them with
  `journalctl -u ttywall-display` while the device runs), `noatime` on an ext2/3/4 root in `/etc/fstab`, and on a Pi the
  hardware watchdog: `dtparam=watchdog=on` in `config.txt` and `RuntimeWatchdogSec=15s`, `RebootWatchdogSec=2min` for
  systemd. A hung kernel reboots the Pi; a hung client is restarted by the unit's `WatchdogSec=30`. The client itself
  writes only small files in `/var/lib/ttywall`: the key at pairing and at key rotation, the font when it changes.
- **By hand: no swap file and `/tmp` on tmpfs.** Raspberry Pi OS Lite can have `dphys-swapfile` disabled; recent Debian
  mounts `/tmp` on tmpfs.
- **By hand: security updates.** Use `unattended-upgrades` (security and the Raspberry Pi archive) with an automatic
  reboot at a quiet hour, or whatever already patches your machines.
- **Optional: read-only root** (`--readonly-root`, off by default). The root file system becomes an overlay in RAM
  (and, on a Pi, the boot partition read-only), so a power cut cannot corrupt the card. The installer turns it on as its
  last step, only when the display is already paired, and refuses with a message (exit 3, nothing changed) on a system
  without a mechanism: Raspberry Pi OS uses `raspi-config nonint enable_overlayfs` and `enable_bootro`; other
  Debian/Ubuntu systems need the `overlayroot` package (`apt install overlayroot`; the installer sets `overlayroot="tmpfs:recurse=0"`
  in `/etc/overlayroot.local.conf`). It takes effect at the next reboot.
  - **What survives.** The key, pin and font stored in `/var/lib/ttywall` before the overlay was switched on are in the
    real root, so they survive every reboot. Anything written afterwards is lost at reboot: a key rotation done by the
    server (the device then has a revoked key and must be paired again), the font memory, and every package update. So
    **pair, rotate keys and upgrade with the overlay off.**
  - **Maintenance.** `sh ttywall-client-install.sh --overlay off`, reboot, `--upgrade` (and `apt upgrade`), then
    `--overlay on`, reboot. On a Pi the boot partition cannot be made writable while the overlay is active (`raspi-config`
    keeps that flag in `/etc/fstab`), so run `--overlay off` once more after the first reboot; `--upgrade` says so if
    it is forgotten. With `overlayroot`, `--overlay off` on an active overlay writes the setting into the real root
    with `overlayroot-chroot`. `--overlay status` shows whether it is active now and at the next boot (and, on a Pi,
    whether the boot partition is read-only); `--status` shows it too. While the overlay is active, install, `--upgrade`,
    `--pair` and `--uninstall` refuse with that advice, since the change would vanish at reboot. `--readonly-root`
    with `--no-pair` and no stored key is refused before anything changes.
  - **Uninstall** switches an overlay the installer enabled off again (reboot to apply it); the `overlayroot` file is
    restored like the other files.
  - It conflicts with unattended upgrades. The default recommendation stays no overlay (the low-write settings and a good
    card or a USB SSD last years); switch it on if a card is ever found corrupted, and then patch monthly. The device is
    disposable either way: after a dead card, flash again, run the installer and pair again (about 10 minutes).
- **Time.** `systemd-timesyncd` keeps the clock. A Pi 4 has no real-time clock, so right after a power cut with no
  network the client shows `clock not synchronised` instead of a wrong time (see "What runs").
- **Power supply.** Use the official 5.1 V 3 A supply. Under-voltage shows in `vcgencmd get_throttled`; the client
  reports it in its health values and the server shows it (Displays page, the `displays` source).

### Hardening

The display sits on a desk, so the installer keeps it small:

- Nothing listens on the device and `sshd` is not changed. Administer it over SSH with keys only
  (`PasswordAuthentication no`); `--status` warns when password login is on. There is no getty on tty1 and none on other
  VTs except the recovery console on tty2 (see "Install"; `--no-login-console` removes it).
- The service user `ttywall` has no password, no sudo and no shell, and owns `/var/lib/ttywall/credentials.json` (0600).
  Its API key can do one thing: open this display's stream and receive pictures.
- Root does not trust that user's directory: the installer's record lives elsewhere, the files root writes there replace
  what is in place without following links, and a client started as root (pairing, `--key-file`, `--status`) becomes the
  `ttywall` user before it reads or writes anything in it.
- The server cannot make the device do anything outside the closed control set (`docs/wire.md`). It never pushes or runs
  code: an upgrade is a person, or their automation, running the installer, or, where the device was set up for it, the
  device's own helper installing a release file ("Updating from the web interface").
- **A lost or stolen device: revoke its key.** In the web interface open Displays, the display, and revoke the key
  (API: `DELETE /api/v1/displays/{id}/key`). The live session closes at once and the key never works again; a device that
  is still running shows `key revoked`, forgets the key and goes back to pairing, so to reuse the hardware approve its
  new code (or delete the display and add it again).
- A plugged-in keyboard reaches no shell. The installer closes SysRq, Ctrl-Alt-Del (also seven presses within two
  seconds) and the power, suspend and reboot keys (`--keep-console-keys` skips this); what a keyboard may do on the
  dashboard is described under "Keyboard".
- By hand, if you want it: an nftables policy that allows inbound SSH from your management network only and outbound
  DNS, NTP, the server's port and the package mirrors (the installer has no firewall option yet); disable what the device
  does not need (`avahi-daemon`, `triggerhappy`, `ModemManager`, Wi-Fi and Bluetooth when wired); disable USB boot in the
  Pi's bootloader EEPROM (`BOOT_ORDER`) when physical tampering is a concern.
- A client-type VLAN is enough: the device needs to reach one TCP port of the server (8443 by default), plus DNS and NTP.

### Mini PCs and laptops

| Topic | What to know |
|---|---|
| Console | The same framebuffer console (`fbcon` on the DRM driver); font sizes and grids as above. |
| Boot arguments | The installer writes `/etc/default/grub.d/ttywall.cfg` (the quiet arguments, `GRUB_TIMEOUT=0`, `GRUB_GFXPAYLOAD_LINUX` with `--video`) and runs `update-grub`. No `cmdline.txt`, no Pi firmware settings. Without `/etc/default/grub` (another boot loader) it changes nothing and prints the arguments to set yourself. |
| Resolution | Usually right from the monitor's EDID. If not, add `video=<connector>:<mode>` to the kernel arguments by hand (connector names in `/sys/class/drm/`). |
| Blanking | DPMS through the console usually works on desktop monitors; laptops use the backlight (`blank_method = backlight`; the udev rule covers `bl_power`). |
| By hand: lid and suspend | Set `HandleLidSwitch=ignore` and `HandleLidSwitchExternalPower=ignore` in a file in `/etc/systemd/logind.conf.d/`, and `systemctl mask sleep.target suspend.target hibernate.target`: a display that suspends looks dead. The battery then works as a small UPS. Plymouth can be removed or disabled by hand to cut boot noise. |
| Missing values | No `vcgencmd`, so no under-voltage flag; the temperature comes from `/sys/class/thermal` when present. Missing values are simply absent from the status. |
| Low-write settings | Only the journald and `noatime` parts apply; there are no Pi watchdog settings. |

### Not yet verified on real hardware

The forced HDMI mode, the EDID fallback and the blanking order on a real DVI monitor are written from the design and the
installer's code, and not confirmed on every device. If a step above does not match yours, open an issue with the model,
the OS and what `--status` prints.

## kmscon

kmscon is a userspace console with full Unicode fonts. Run on `tty1` it can show the dashboard with the Unicode glyph
set (box drawing, half blocks, arrows) and no font patching. It sets `TERM=xterm-256color`, which would select the
xterm profile, so say `term = kmscon` in `client.conf` (or `--term kmscon`). The profile lays out like xterm but never
sends a palette: kmscon has no palette escape, so the colours come from kmscon's own configuration (`palette=`); set
the 16 colours there if the default ones do not suit (a theme's palette is not sent either; its line style still applies). Console font changes (`setfont`), rotation and the framebuffer
graphics mode belong to the kernel console and do not apply under kmscon; use `graphics = off`. Not run on real hardware.

## Mounting the screen rotated

For a screen mounted in portrait, upside down or turned the other way, turn the console (installer `--rotate N`, or
`rotate = N` in `client.conf`):

| `rotate` | Console turned | Console size at 1080p |
|---|---|---|
| `0` | not turned | 240x67 |
| `1` | 90 degrees clockwise | 135x120 |
| `2` | 180 degrees | 240x67 |
| `3` | 270 degrees clockwise | 135x120 |

- The unit runs `ttywall-tty --apply-rotate` as root before the client starts (`ExecStartPre=-+...`; the service
  user cannot write sysfs) and it writes the value to `/sys/class/graphics/fbcon/rotate_all`. Nothing is written
  while `rotate` is unset and the server has not asked for a rotation, and a console without fbcon rotation just stays
  as it is.
- With `--rotate` the installer also adds `fbcon=rotate:N` to the kernel command line (Raspberry Pi `cmdline.txt`,
  the GRUB drop-in), so the first boot messages are turned too. `--rotate 0` removes it again. Uninstall restores
  the original command line. `--no-boot-config` leaves the command line alone (the unit still sets the rotation).
- The columns and rows change (portrait: fewer columns, more rows); the client reports its new size, so every page is
  laid out again. Pages with a percentage grid adapt by themselves; check the page editor's preview at its portrait
  sizes 135x120 and 67x60.
- The client reports the rotation the kernel says is in force (`rotate` in the hello, and `gfx.rotate`); the Displays
  page shows it beside the console size ("135x120 · portrait (turned 90°)").
- Graphics pages: the framebuffer itself is not turned by fbcon. The server draws the upright picture at the turned
  size (1080x1920 for a 1080p panel in portrait) and rotates it before encoding, so the differ and the encoders
  work on the picture the framebuffer holds. Pictures inside text pages (pixel boxes) work the same way: the server
  draws them upright and turns their places into framebuffer coordinates. The browser view (`/view`) and the text
  mirror show a turned display upright.
- Alternative where it works: rotate at the display driver (Raspberry Pi KMS `video=HDMI-A-1:1080x1920M@60,rotate=90`
  or `panel_orientation`, a compositor setting). That turns text and graphics alike and needs no `rotate` here.

**From the web interface or Home Assistant.** Displays > Control > Screen rotation (also the MQTT select "Screen
rotation", `POST /api/v1/displays/{id}/command` with `console_rotate`, and the MCP tool `display_command`) turns a
connected display without signing in to it. The server can only name one of the four values. The client stores it in
`/var/lib/ttywall/rotate` and ends; systemd starts the unit again and the root step before the client turns the
console (`rotate` in that file wins over `client.conf`; the root step reads nothing but the digit 0-3 and follows no
link). The screen is back after a few seconds, and two turns are at least about 15 seconds apart. `--rotate N` on the
installer removes the stored value again. The kernel command line (boot messages) is not changed by this.

It needs the client run by its systemd unit, with the unit's `ExecStartPre ... --apply-rotate` step (in every unit
since rotation exists) and this client version or newer (Update client, or `--upgrade`), on a console fbcon can rotate.
Otherwise the display says **not supported by this device**. With the read-only root (overlay) the stored value is lost
at the next reboot. Not run on real hardware.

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
select "Display mode", or for now only in Displays > Control > Mode ("as assigned" goes back to the setting).

The console is only in graphics while a graphics page is shown, or while a [screensaver drawn in pixels](screensavers.md#drawn-in-pixels) runs: the client animates that one itself, and the same rules apply (text mode and a black framebuffer when it ends, on another VT, on screen off, disconnect and exit). On a page change the server first sends the next text
page (the console keeps it invisibly), then `G off`: no black frame, no stale text. If the connection drops, the client
returns the console to text and draws `DISCONNECTED` as always; it also restores text when it is killed or restarted
(even `kill -9`: a small guard process puts the console back in text mode and says the client stopped). With the keyboard lock on
(display setting "Lock console switching" or `lock_vt = yes`, see Console keys) switching consoles is refused; otherwise (the default) switching (`chvt`,
Ctrl+Alt+Fn) works while a picture shows and the picture comes back when you return.

**Camera pictures (#150).** A page with `graphics: {scene: cameras}` shows pictures of cameras (Home Assistant
`camera.*` entities, snapshot URLs, RTSP, UniFi Protect; see `docs/plugins/camera.md`) in true colour. This needs a
client whose framebuffer is **RGB565 or XRGB8888 (16 or 32 bpp, little endian)**: it offers the encoding `rgb565z` or
`xrgb8888z`, and any other framebuffer shows the page as text. The picture is sent in the framebuffer's own format, so
the device only inflates (zlib) and copies rows: about 65 ms per full 1080p frame on a Raspberry Pi 4 (measured by the
owner: 64 ms), a quarter of that with `resolution: half`. Only the part of the picture that changed is sent (noise
below `tolerance` is ignored). A camera picture is much bigger than a radar frame: **a full 1080p picture of a busy
scene is 1 to 3.6 MB**, so for one camera at full resolution every 2 seconds set the display's bandwidth to 2000 kB/s or
more; with the default 500 kB/s the page picks half resolution by itself (`resolution: auto`) and pictures arrive later
rather than queueing. Pictures are never stored on the device or the server (memory only) and anyone who can see the
display sees them. On a display with a keyboard a camera page also has Up/Down (highlight a tile), Enter (full
screen), Esc (back), Up/Down in full screen (previous/next camera); `?` lists them. A photo page has its own keys
(next, back, pause, details, whole or filled: [photo pages](photos.md#keys-on-a-photo-page)). The pages are set up in the web
interface (Pages > New page > Camera page) and a camera can be shown on any page by command (`docs/plugins/camera.md`).

**Pixel boxes on text pages (#149).** A text page can contain boxes that are pixels (a camera box, `<source>.camera`, in
a page's `boxes`). The kernel console still draws the text and the client writes the pixels of the boxes into the
framebuffer over it; the VT never leaves text mode. The client offers this (`layer`, with the console font's cell size)
only when it has a true-colour framebuffer, the text grid fits inside it (`cols x cell width <= width`, same for the
height: the margin is to the right and below; on a console turned by 90 or 270 degrees, with width and height
swapped).
It keeps a copy of the box pixels (4 to 8 MB) and puts them back after every text frame. Other displays, text-mode
displays, the web mirror and `/view` show a text line in the box (`[camera Driveway] 12:03:04 640x360`). Nothing is sent
while a box's picture does not change. Details: docs/wire.md 5.5. **What to check on the device** (not yet run on
hardware): the box appears after the page is shown and again after a screen off/on, a font change and `chvt` away and
back; no flicker or leftover text inside a box; text outside a box is never covered; kernel messages on the console can
cover a box until the next text frame; the 5 minute full repaint does not flash the box visibly.
The core `qr` box is a pixel box too (#367): the code in whole pixels, as large as the box allows (`pixels: off` keeps the text). What to check: a phone scans it from across the room.
The `clock` widget is a pixel box too (#157): large anti-aliased digits or an analog dial in the theme's colours, once per second (`pixels: off` keeps the text clock). What to check: the seconds tick without tearing and the box stays quiet between seconds.

**Weather scene (#599).** A page with `graphics: {scene: weather}` is a full-screen weather page in true colour (same framebuffer
requirement as the camera pages; any other client shows the page's text boxes): style `dashboard` or `pro`, drawn like the design mockups.
What to check on the device: the whole picture fits (it keeps 16:9 and is centred), the windsock sways without tearing and stands
still with `motion: off`, the frames between data changes cost nothing. Options and data: `docs/weather.md`.

**Departure board (#742).** A page with `graphics: {scene: transit}` is a full-screen departure board of a `transit`
source (same framebuffer requirement as the camera pages; any other client shows the text boxes). It is still: a new
picture only when a minute, a delay or an alert changes. What to check on the device: the minutes are readable from
across the room. Options: `docs/plugins/transit.md`.

**Energy page (#743).** A page with `graphics: {scene: energy}` shows the power flow, today's energy and the day's curve
of an `energy`, `enphase`, `fronius`, `p1`, `shelly_em`, `solaredge` or `victron` source (same framebuffer requirement; any other client shows the text
boxes), and the `flow` box is a pixel box. Both are still. What to check on the device: the ribbons' arrow gaps are
visible from across the room. Options: `docs/plugins/energy.md`.

**Starlink page (#746).** A page with `graphics: {scene: starlink}` shows a `starlink` source full screen (same
framebuffer requirement as the camera pages; any other client shows the text boxes). It is still: a new picture at most
once per poll. What to check on the device: the state word and the numbers are readable from across the room, and the
thin history lines survive the framebuffer. Options: `docs/plugins/starlink.md`.

**Observatory (#802).** A page with `graphics: {scene: observatory}` shows an `observatory` source full screen: where
the telescope points, guiding and the equipment (same framebuffer requirement; any other client shows the text boxes).
Read only. Options: `docs/plugins/observatory.md`.

**Photo page (#905).** A page with `graphics: {scene: photos}` shows the photos of a source full screen, one at a
time ([docs](photos.md)). Each photo is one large picture (2 to 4 MB on a 1080p RGB565 framebuffer).

**Tonight page (#800).** A page with `graphics: {scene: tonight}` is a planning page for astronomy: time to darkness,
the Moon, the night chart, the sky forecast and the targets (same framebuffer requirement; any other client shows the
text boxes). It is still: the "now" line and the countdown move once a minute. What to check on the device: the
countdown and the "worth it" bar are readable from across the room. Options: `docs/plugins/sky.md`.

**Satellites (#744).** A page with `graphics: {scene: satellites}` is a full-screen sky plot, pass table and world map
of a `satellites` source (same framebuffer requirement as the camera pages; any other client shows the text boxes).
During a pass only the countdown changes each second; positions move every 10 s. What to check on the device: the
countdown ticks evenly and the map is readable. Options: `docs/plugins/satellites.md`.

**HF propagation (#745).** A page with `graphics: {scene: hfprop}` shows an `hfprop` source full screen: band
conditions, K index, X-ray class, solar figures, VHF phenomena and the grey-line map (same requirement; any other client
shows the text boxes). Options: `docs/plugins/hfprop.md`.

**Earthquake map (#540).** A page with `graphics: {scene: quakes}` shows the recent earthquakes of a `hazards` source on a
map of the region chosen on the page (same framebuffer requirement; any other client shows the text box). It is still: a
new picture at most once a minute. What to check on the device: the small marks and the list are readable from across the
room. Options: `docs/plugins/hazards.md`.

**Studio clock (#164).** A page with `graphics: {scene: clock}` is a full-screen studio clock in true colour (same
framebuffer requirement as the camera pages; any other client shows the text version): a face with a ring of 60 radial LED
ticks for the seconds, twelve hour markers, big slanted seven-segment `HH:MM` with a softly breathing colon, small seconds
digits, the date, up to four zones (`zones: [{label, tz}]`), up to four indicator lamps and an optional countdown. It is
fluid: the leading tick fades in over its second (the scene runs at the display's `fps`, so 10 fps gives about eight
brightness steps), the elapsed ticks stay lit, and at the top of the minute the ring sweeps clear in half a second.
Generic broadcast look; nothing in it is a vendor's. Options (all optional; the whole list with defaults is in
`examples/config.example.yaml`):

| Option | Values | Meaning |
|---|---|---|
| `style` | `studio` (default), `analog` | Digits, or a dial with hour and minute hands and a sweeping second hand (small digital time under the centre) |
| `face` | `round` (default), `square` | The ring and the hour markers on a circle, or on a rounded square |
| `colour` | `red` (default), `amber`, `green`, `blue`, `white` | Preset: sets every colour below at once |
| `digits`, `seconds_ring`, `hour_markers`, `seconds_digits`, `unlit`, `background`, `ampm` | a name (`red amber orange yellow green cyan blue magenta white grey black`) or `#rrggbb` / `#rgb` | Override one part of the preset. `unlit` is the dim tick that is not lit yet (it follows `seconds_ring` when only that is set); `seconds_digits: off` hides them |
| `seconds` | `ring` (default), `hand`, `off` | Ticks fill clockwise; `hand`: all ticks dark and a bright mark glides round the ring; `off`: no seconds at all |
| `ghost` | `true`, `false` (default) | Show the unlit segments faintly, like a real LED display |
| `glow` | `true` (default), `false` | The soft glow of lit parts |
| `date` | `true` (default), `false` | The date under the seconds |
| `tz_label` | `true` (default), `false` | The time zone on its own line under the date, short: `EST UTC-5`, `CEST UTC+2`, `UTC+3` when the zone has no letters |
| `ampm` | colour (default green; amber with the green preset) | The `AM / PM` indicator above the digits when `hour_format` is `12h`: the current one lit, the other dim |
| `tz`, `hour_format` | an IANA zone; `inherit` (default, follows `general.time_format`), `24h`, `12h` | |
| `zones` | up to 4 `{label, tz}` | Small clocks: in a column at the right on a wide screen (16:9 and wider), in a row inside the face otherwise |
| `lamps` | up to 4 `{label, source, fact` or `item, on, colour}` | Lit when the fact of the source equals `on` (default `true`; `on`, `yes`, `open` count as true), or when the item has severity `on` or worse (default `warn`). Left of the face on a wide screen, in a strip below it otherwise. A lamp whose source is stale or missing is shown unknown (dim). Read-only: it only reads |
| `countdown` | `{to: top-of-hour or an ISO time, label}` | `-mm:ss` to the time, `+mm:ss` after it |
| `alerts` | `true` (default) | A thin border in the alert colour while there are unacknowledged crit or warn problems |

Example colours of the classic broadcast look: `colour: blue`, `seconds_ring: red`, `seconds_digits: red`. An NTP lock
lamp is `{label: NTP LOCK, source: ntp, fact: lock, on: locked, colour: green}` (source type `ntp`, docs/plugins/ntp.md). An
`ON AIR` lamp from Home Assistant reads the entity's state fact: `{label: ON AIR, source: ha, fact:
"entity/input_boolean.on_air/state", on: "on", colour: red}`; for a `binary_sensor` with a device class that fact is the
word the source shows (`Open`, `Detected`, ...), so set `on` to that word.
In the web interface, **Pages > New page > Clock page** (or a clock page's Edit) has a clock form: style, face,
seconds, date and the other switches, the preset and a colour picker per part (picking a colour gives that part its own;
unticking it follows the preset again), and a picture of the clock as a graphics display shows it now. Zones, lamps and the
countdown are set in the YAML (Settings > Import/Export) or the API; the form keeps them as they are. The text version (text displays, the mirror, `/view`) is generated when the
page has no boxes: big digits (`render/bignum.py`), a seconds bar, the date, the zones, the countdown and the lamps as
coloured labels (`[NTP LOCK]`, dim when off); give the page boxes to replace it. Keys on the clock picture: page change,
pause, mute and help only. **Cost** (measured by the tests' bench, 10 fps, a Pi is slower): at 1920x1080 about 10 kB/s on an
RGB565 framebuffer and 26 kB/s on XRGB8888 (1 to 4 kB per frame: the leading tick, the colon, the seconds digits; the
minute change and the ring sweep are the only bigger moments, about 60 kB over half a second on XRGB8888), 1280x720 about
two thirds of that; about 0.3 ms to draw and 2 ms to encode a frame on a desktop CPU. The analog dial redraws its hands
every frame (a sweep in tenths of a second): about 38 kB/s (RGB565) / 93 kB/s (XRGB8888) at 1080p, 4 ms to draw;
`seconds: hand` about 16 / 43 kB/s. The static face is drawn once and
every moving part is a cached sprite. **What to check on the device** (not yet run on hardware): the leading tick fades
without tearing, the colon breathes, the sweep at :00 looks like a wipe, the lamps follow their facts.

**Bandwidth.** A picture costs what changes: the radar at 1080p sends about 30 kB per picture, **about 450 kB/s at 15
fps, which is about 38 GB a day per display while the radar shows** (nothing is sent while a text page shows, and a text
page costs next to nothing). Limits per display (Displays > Settings, or `fps` and `bandwidth` in `displays.<id>`):

| Setting | Default | Range | Effect |
|---|---|---|---|
| `mode` | `text` | `text`, `graphics` | `graphics` only with a client that offered a framebuffer |
| `fps` | 15 | 5 to 20 | Ceiling for pictures per second (the client's `graphics_fps` is a second ceiling) |
| `bandwidth` | 500 | 50 and up (kB/s) | Pictures are skipped while the cap is spent; the cost is a lower frame rate, never a queue |
| `motion` | `true` | `true`, `false` | Pixel boxes that ask for it (plugin API 1.12 `pixel_motion`) animate; `false` shows still frames. Also an MQTT switch "Pixel motion" |

### Burn-in: `jitter`

`jitter: true` in `displays.<id>` (Displays > Settings > Screen > Burn-in, or the API `PUT /displays/{id}/assignment`)
moves the text picture one cell each hour, in the cycle none, right, right and down, down, so static borders and boxes
do not sit on the same LCD pixels all day. The last column and row that fall off are hidden for that hour; the first
column or row left free is blank in the colours next to it. Off by default; graphics pictures and pages with pixel
boxes are not moved.

The server also lowers the rate by itself when a picture takes too long to render or the client acknowledges slowly
(down to 5 fps) and recovers slowly. While the server spends more than a fifth of a core on the pictures, delta pictures are compressed at zlib level 1 (about 2.3 times faster, about a third more bytes; the picture is the same), a sweeping radar fades its afterglow in 256 angle steps instead of 65536 (about 1.4 degrees per step, and no dither, about 3.4 to 2.2 ms per 1080p frame on a PC; the picture differs slightly, less than 0.2 % of the pixels by more than a few ramp steps, and the exact afterglow is back once the load has dropped well below that limit), and a sweeping radar that has to slow down for lack of CPU logs a hint and says so on the Displays page: turn the sweep off (`s` on the display, or `sweep: false` on the radar page) or lower the display's `fps`. The beam angle always follows the clock: a slow server moves it in larger steps, never slower. Animation of pixel boxes stops first (full, then half, then still frames) before the rate is lowered, and comes back after a minute of calm (`ttywall_gfx_motion`, 1, 0.5 or 0). `GET /metrics` has `ttywall_gfx_frames_total`, `ttywall_gfx_skipped_total`,
`ttywall_gfx_bytes_total`, `ttywall_gfx_render_seconds_total`, `ttywall_gfx_fps` (the rate the pump aims for now) and `ttywall_gfx_active` per display; the Displays page
shows the live numbers. Rendering uses at most one core of the server (a worker thread shared by all displays), about
10 to 15 ms per 1080p picture on a desktop CPU, and several times that on a Raspberry Pi: a server on a Pi 4 should
use a lower `fps` or a smaller picture.

## Keyboard

A keyboard plugged into the device controls that display. What it may do is a per-display setting made by an
administrator (Displays > Settings > Keyboard, or `displays.<id>.keyboard` in the bootstrap file); the default is
`navigate`.

| Mode | A person at the keyboard can |
|---|---|
| `off` | Nothing: the client discards input, no `K` frame ever leaves the device. |
| `navigate` (default) | Change page (Left/Right, `<`/`>`, `p`/`n`, `1`-`9`), focus a box (Tab), select rows (Up/Down, PgUp/PgDn, Home/End), open details (Enter) and help (`?` or F1; it also names the display and the server and gives the address of the web interface, the one the display connected to; never a secret), pause rotation (Space), repaint (F5), turn the screen off (`b`; any key turns it back on). Esc or `q` closes, then clears the selection, then the focus. `d` opens the dashboard chooser when more than one dashboard is allowed for this keyboard. `G` (Shift+g) opens a list of all the dashboard's pages: Up/Down and Enter, or type the number (`1` then `2` is page 12) to reach page 10 and up; the digits `1`-`9` outside the list jump at once as before. |
| `operate` | The above, plus `a` acknowledge the selected problem, `A` acknowledge all (Enter confirms), `m` mute / unmute. On a page with a scoreboard, an order counter, a school day or a household its keys come first ([scoreboards](plugins/board.md#scoreboards), [order counters](plugins/board.md#order-counters), [school day](plugins/schoolday.md#changing-today), [household](plugins/household.md#operating-it)). |

The hint bar is at the bottom right of the footer: the key in bright bold, its label in normal grey, with real arrows
(`← → ↑ ↓`) where the glyph set has them (a terminal with Unicode, or the console with the client's patched font:
`glyphs: blocks`) and `< > ^ v` on the stock console font. On narrow screens footer fields yield first, then the least
important hints; `? help` stays longest. On a graphics page (a radar picture) the hints are a key bar at the bottom of the picture
(below), with a `PAUSED` / `HOLD m:ss` note. Selection, boxes, details, acknowledging (`a`, `A`) and the dashboard
chooser need the text layer, so those keys answer "text pages only" on a graphics page, and a details window left
open from a text page is closed there (the go-to page list `G` is drawn by the picture like the help). The studio clock
draws the same bar as a strip over the bottom edge of its picture while the hints are shown (the clock itself does not
move; the strip covers the lowest part of the face).

On a **camera page** (graphics) Up / Down highlight a tile in reading order (an amber frame; the first press picks
tile 1), **Enter** shows it full screen (refreshed at the camera's own interval, else every second; the footer shows
`FULL SCREEN` and the page does not rotate away), Up / Down there step to the previous / next camera of the page, and
Enter or Esc goes back to the grid (Esc again clears the highlight). Left / Right, `<` `>`, `p` `n` and `1`-`9` still
change the page; the view is gone on page change and after the keyboard's idle time. While a camera is shown by
command (`CAMERA` in the footer) Esc ends it. Navigate mode is enough for all of them.

On a radar picture the arrows behave as on every page (Left / Right change the page) until you press **Enter**, which
takes **radar control** (the key bar and the footer show `RADAR CONTROL`; zoom, pan and sweep belong to this display and the page and are remembered until reset with `0` (or
Esc outside control, or the Reset radar view command: a button on the Displays page under More, the API command `reset_radar_view` and an MQTT button; the Displays page shows each remembered view), also across idle time, page changes, reconnects and server restarts; control, the selection and a follow end after 2 minutes without a key and on page change). `+` or `=` zoom in,
`-` zoom out (steps of 10, 25, 50, 100, 150, 200, 300, 400 km, or 5 to 250 NM with aviation units), `0` recentres on the
receiver and `s` switches the sweep off and on; these four also work outside control (they clash with nothing). In
control the focus starts on the map and **Tab** (or Shift+Tab) switches it between the map and the flight list, shown by a thin
frame round the scope or the list. Map focus: all four arrows pan by a quarter of the range (also Shift+arrows and PgUp / PgDn);
list focus: Up / Down select a flight, PgUp / PgDn page through the list. Enter follows the selected flight (close range, kept centred), and **Esc steps back one level per press**: it clears
the follow (the view returns to where it was), then the selection, then leaves radar control; the footer reads
`RADAR CONTROL`, or `FOLLOW <callsign>` while following (a selection and a follow also end after 2 minutes without a
key, or when the aircraft disappears, with a short `lost <callsign>` note). **F2-F4 and F6-F11** follow flight 1-9 of the list without taking radar control (F5 stays repaint): the number is the
row as the list shows it now (emergencies first, then nearest; a scrolled list counts from its top row, a scope too
small for a list counts in the same order). Following zooms in, so the list then holds the flights near the followed one. The same key again releases it (also when its row now holds another flight), and so does **Esc** (the view returns to
where it was; in radar control Esc steps back as above). The footer reads `FOLLOW <callsign>`, the 2 minute idle time
applies, and on a video wall the wall follows as one. A custom key on the same F-key wins. `<` and `>` (or `p`, `n`)
change page
everywhere, `?` opens the key list in the picture. A strip at the bottom of the picture (full width, outside the scope)
shows `Enter radar control  left/right page  +/- zoom  F2-F11 follow n  Space pause  ? help` outside control, and in control
`Tab list  arrows pan  +/- zoom  0 reset  Esc back  s sweep  < > page  Space pause  ? help` on the map and
`Tab map  up/down select  Esc back  +/- zoom ...` in the list (with a flight selected it adds `Enter follow` and `Esc clear`; `F2-F11 follow n` is dropped first on a narrow picture)
under the same `hints` setting and idle time; with `hints: off` or `mode: off` the scope uses the strip.

The console's keyboard layout decides which character a key sends: ttywall sees `?`, `<` or `+` only where the
device's layout puts them (the Canadian French `ca` layout, for example, puts `?` on Shift+6). Set the layout to
match the keyboard in `/etc/default/keyboard` (`XKBLAYOUT="us"`), run `setupcon -k --force` and restart
`ttywall-display`. F1 opens the help with any layout.

Settings: `hints` (`auto` shows the hint bar from the first key until `idle`, `always`, `off`), `idle` (10 s to 10 min,
default 60 s: back to the plain dashboard), `hold` (a key holds the page for this long, default 5 min; Space pauses
until pressed again, at most 60 min), `wake` and `wake_for` (any key wakes a dark screen, whoever turned it off, and it stays on; with `wake_for`
set it goes off again that long after the last key, but not if Home Assistant, the web interface or a schedule said anything about the screen meanwhile),
`dashboards` (which dashboards the chooser offers besides the display's own), `goto_key` (another key for the go-to page list, a letter or F2-F4, F6-F12; `G` always works; a dashboard can set it too, the display's wins; the help writes it as `g  G`, and the hint bars name it when there are more than nine pages). The help (`?` or F1) also lists the pages of the dashboard (number, custom key, title, a marker on the page shown, `(too small)` for pages this display cannot show). A page command from anywhere else wins
over a hold. While the keyboard is in use a new critical problem does not pull the page away; the header and footer
signal still show it. The MQTT entity "Keyboard active" is on from a key until idle. Acknowledge, mute, screen and
dashboard actions are audited as `display <name> keyboard`; navigation is not.

**Messages** (#130, docs/messages.md): while a message banner is on screen, `x` or Esc puts it away on this display (the next
one shows) and a page change by key puts all of them away; nothing is deleted and the rotation does not dismiss. `x` is a
built-in key, so it cannot be a custom key. Navigate mode is enough. The client needs nothing new: the banner is text on a
text page and part of the picture on a radar or camera page.

**Night look** (#799): `N` (Shift+n; `n` is the next page) switches the red night look on and off, see "Night look and brightness". A custom key on `N` replaces it.

**Default F-keys** (#282): F12 identifies the display; on a radar picture F2-F4 and F6-F11 follow flight 1-9 of the list (see above); on a camera page F2-F4 pick camera 1-3 and F6-F11 camera 4-9 (F5 stays repaint; again: full screen; a camera the grid has no tile for goes straight to full screen). A custom key on the same F-key replaces the default. A client older than the F-key support does not send F2-F12.

**Custom keys** (#155): an administrator can bind a letter or F2-F4, F6-F12 to a page, a dashboard, the screen, rotation or
identify, in the dashboard editor or in the display's Keyboard settings; `keys: {k: kubernetes, h: {dashboard: home}}` in
the bootstrap file (`dashboards.<id>.keys`, `displays.<id>.keyboard.keys`, the display wins per key). Built-in keys
cannot be bound (the settings say which: `n is built in (next page)`). The hint bar shows them after the built-in ones
and `?` lists them under "Custom keys". They work in `navigate` and `operate`; each press is audited. A client older
than this change does not know F2-F12: letters work, update the client for the function keys.

The client sends only the keys the server asked for (the `navigate` list has no `a` or `m`), at most 20 a second, and
never forwards bytes. `keys = no` in `client.conf` or `--no-keys` makes a client passive. `--view` uses the same keys
in a terminal window (`q` and Ctrl-C quit and the terminal is restored).

### Sleep, lid and firewall

The installer also masks `sleep.target`, `suspend.target`, `hibernate.target` and `hybrid-sleep.target` (a display that
suspends looks dead; `--keep-sleep` skips it) and sets `HandleLidSwitch`, `HandleLidSwitchExternalPower` and
`HandleLidSwitchDocked` to `ignore` for laptops (`/etc/systemd/logind.conf.d/ttywall-lid.conf`; `--keep-lid-switch`
skips it). `--status` reports both.

It also masks, only when the unit is present, the services a display does not need: Wi-Fi (`wpa_supplicant.service`),
Bluetooth (`bluetooth.service`, `hciuart.service`), avahi (`avahi-daemon.service` and `.socket`), triggerhappy
(`triggerhappy.service` and `.socket`) and ModemManager. Each has an opt-out (`--keep-wifi`, `--keep-bluetooth`,
`--keep-avahi`, `--keep-triggerhappy`, `--keep-modemmanager`). Wi-Fi is switched off only on a wired display: when no
wired link is up, or a wireless interface is up (it may be the way to the server), the installer warns and leaves it;
run it again once the device is wired. A server given as a `NAME.local` address is resolved through avahi, so avahi is
then kept. A mask is a link to `/dev/null` in `/etc/systemd/system`, listed in the manifest, shown by `--status` and
removed by `--uninstall`; it acts after the next reboot. An existing file of that name is left alone.

`--firewall` (off by default) installs an nftables table `inet ttywall` of its own (other rules are not touched): inbound
only SSH (all addresses, or `--ssh-from 192.0.2.0/24,2001:db8::/32`; on the ports in sshd's `Port` lines, else 22) plus
replies, ping and DHCP; outbound only DNS, NTP, DHCP, TCP to the server's port (from `--server`) and TCP 80/443 for
package mirrors (multicast DNS too when the server is a `NAME.local` address). The server port is written when the
installer runs: after moving the server to another port, run the installer again with `--firewall` (an upgrade without
it warns when the rules no longer allow the server's port). The rules are in
`/etc/ttywall-firewall.nft` and loaded by the unit `ttywall-firewall.service` at boot, after a syntax check (`nft -c`);
if nft refuses them nothing is loaded. `--uninstall` stops the unit, deletes the table and removes the files. Everything
is listed in the install manifest and removed by `--uninstall`.

### Console keys

Whatever the setting, a keyboard can press keys the kernel or systemd act on. The installer closes them (and
`--status` reports each): `kernel.sysrq = 0` (`/etc/sysctl.d/ttywall-keys.conf`), `ctrl-alt-del.target` masked and
`CtrlAltDelBurstAction=none` (`/etc/systemd/system.conf.d/ttywall-keys.conf`), `HandlePowerKey`, `HandleSuspendKey`,
`HandleHibernateKey` and `HandleRebootKey` set to `ignore` (`/etc/systemd/logind.conf.d/ttywall-keys.conf`);
`--keep-console-keys` skips all of it, `--uninstall` removes every file. SysRq and Ctrl-Alt-Del are closed at once; the power keys after the next reboot (or `systemctl restart systemd-logind`), and after `--uninstall` the running system keeps SysRq off until it reboots. **Console switching** is allowed by
default: Ctrl-Alt-F2 gives a login prompt (the installer keeps one login console on tty2, `NAutoVTs=2`;
`--no-login-console` turns it off) and Ctrl-Alt-F1 brings the dashboard back, so a device whose network is down
can still be recovered at the keyboard (there is no special key combination). To refuse switching on a kiosk, turn on
"lock console switching" in Displays > Settings, section "Keyboard on the device" (or the MQTT switch "Lock console switching"); it applies at once, without a
restart. `lock_vt = yes|no` in `/etc/ttywall/client.conf` is the device owner's choice and wins over the server;
`--status` and the Displays page show what is in force. The client also restarts console output with every heartbeat, and when a write to the console has waited a second (Scroll Lock). What stays open is what physical
access always gives: the power plug, the SD card, the network cable.

**Checklist on the device** (these cannot be tested without hardware; tick them on the reference Pi with a real USB
keyboard in each mode):

- [ ] Default (lock off): Ctrl-Alt-F2 shows a login prompt, Ctrl-Alt-F1 brings the dashboard back (also from graphics
      mode); turning "Lock console switching" on in the web interface or MQTT takes effect without a restart.
- [ ] With the lock on: Alt-F2, Alt-F3, Alt-Left/Right and Ctrl-Alt-F2: the dashboard stays and keeps updating (also in graphics mode);
      no login prompt appears on any VT; `sudo chvt 2` from ssh is refused.
- [ ] Ctrl-Alt-Del once and seven times within two seconds: nothing happens.
- [ ] Alt-SysRq-B (and -S, -O): nothing happens; `cat /proc/sys/kernel/sysrq` says 0.
- [ ] Scroll Lock: the picture keeps updating (output restarts within 2 s).
- [ ] A power key, sleep key and reboot key of a multimedia keyboard: nothing happens.
- [ ] Hold an arrow key for 30 s: the display stays connected, heartbeats continue (`journalctl -u ttywall-display`).
- [ ] Screen off by schedule: a key wakes it with no visible flash of the old picture, and it goes dark again 10 min
      after the last key.
- [ ] Typing a password blind in `navigate` mode: nothing leaves the device but the bound letters; nothing is acted on.
- [ ] Shift-Tab: on the Linux console it depends on the keymap; if it sends a plain Tab, only Tab works.

## Night look and brightness

For a bedroom, an observatory or anywhere a bright screen hurts night vision, each display has two settings (both off /
100 by default), independent of its theme:

| Setting | Values | Effect |
|---|---|---|
| `night` | `off`, `red` | `red` sends only red light: every text page (the palette), every graphics page, camera pictures and pixel boxes |
| `brightness` | 10 to 100 (%) | Scales the colours that are sent |

![The energy page in the red night look, synthetic data](images/night-red.webp)

Where to set them: Displays > Settings > Screen (the setting) or Displays > Control (at once); a schedule
(`set: {night: red, brightness: 40}`, back to the setting at the window's end); the Home Assistant entities "Night look"
(select) and "Brightness" (number); the API commands `{"command": "night", "night": "red"}` and
`{"command": "brightness", "brightness": 40}` (`null` drops the command); and `N` (Shift+n) on the display's keyboard in
`navigate` or `operate` mode, which switches the red look. The latest command wins, as for every display command, and
changing the setting drops the command.

```yaml
displays:
  observatory: {night: red, brightness: 60}
schedules:
  dusk:
    start: "21:00"
    end: "06:30"
    displays: [bedroom]
    set: {night: red, brightness: 40}
```

- **Text**: in `red` the palette becomes the built-in theme `red` ("Red monochrome (night)", which can also be chosen as an
  ordinary theme). Severity stays readable by its words and marks; dim labels are lifted so they can still be read.
- **Graphics**: the finished picture is filtered just before it is sent (the red of each pixel is its own brightness, mid
  tones lifted). Switching repaints once; afterwards an indexed picture costs the same bandwidth as before, because only its
  palette changed. Series that a page tells apart by colour get a second cue (the house line of the energy chart is dashed),
  and the radar does not colour by altitude while the look is on. On graphics pages the alert border is solid for a
  critical problem and dashed for anything less, since both are the same red.
- **Screensavers** follow both settings, also those the client draws itself: it uses only the colours the server sends.
- **Not covered**: the client's own screens (disconnected, pairing), the console before the client starts, and a device
  running kmscon (no palette escape, so text keeps its colours; graphics pages are not available there either).
- **It is not the backlight.** An LCD leaks light at any colour, black included. For real dark adaptation, a red film over
  the panel or turning the backlight down does far more than software can.

## Screen power

`blank_method = auto` tries, in order, the console ioctl behind `setterm --blank force`, the `setterm` binary, the framebuffer
`/sys/class/graphics/fb0/blank`, and a backlight. `black` only paints the screen black, the panel stays lit. Check on the real
monitor: `vcgencmd display_power` does not work with KMS, and HDMI-CEC does not exist over DVI.

## Without a display

    python3 client/ttywall-tty --view --server https://127.0.0.1:18443 --state-dir .dev/view

`--view` draws the display stream on your own terminal with a key issued by `ttywall config display add`. Tests: `pytest tests/client tests/installer`.

## Display settings sections

Displays > Settings has a menu on the left (tabs on a phone) with the sections Content, Screen, Header, Screensaver, Messages and bell and Keyboard. Everything there is saved, with one Save for all sections. A dot in the menu marks unsaved changes, a red mark an error. The last section is remembered, and `/displays#display=<id>&section=keyboard` opens a display straight at a section (`content`, `screen`, `header`, `screensaver`, `messages`, `keyboard`).

### Control: what a display does now

Displays > Control (also on the Overview, for administrators) changes one display at once: screen on or off, identify, dashboard, page, previous and next page, rotation, theme, mode, night look, brightness, screensaver, a camera on a graphics display, and dropping a quiet-hours override. Nothing there is saved as a setting and there is no Save button; each step says whether it worked. The dialog shows the state as it is and follows changes from the keyboard, MQTT and schedules. "As assigned" takes a command back. While a display is offline, dashboard, theme, mode, night look, brightness and screensaver can still be set and apply when it connects; the other controls are off and say why. It also shows the health the device reports. The buttons use `POST /api/v1/displays/{id}/command`, so they work when the configuration is read-only too.

## Page preview as a graphics display shows it

The page editor (Pages > Edit) has **Preview: Text | Graphics**. Text is the default: the cells a text display
shows. Graphics is the picture a graphics display shows, drawn by the server with the code the display gets: the pixel
boxes (clock, camera, graphs) over the console font, or the page's scene (radar, cameras, studio clock, weather,
departure board, energy, Starlink, satellites, HF propagation, earthquake map). A page or box that cannot be drawn in pixels shows as
text, as on the display. Choose the screen under **Screen**: a display that reported a framebuffer (its own size, cell
size and font) or 1920x1080, 1280x720 or 800x480 with the 8x16 font. Choosing a graphics display under **Size** switches
to Graphics. Boxes are dragged and resized on the picture as on the text preview. The picture is still (no animation,
no alert flashing over time) and is redrawn after a change or with **Refresh preview**. Camera pictures are placeholders
unless **Live camera pictures** is ticked (administrators only, never stored). Characters of a console font the server
does not have are approximated (see below). Map tiles of a radar page are waited for up to 3 s; what comes later shows on the
next refresh.

## Console font preview

Display settings > Console font shows a sample dashboard on the cell grid of the selected font (1:1 or 2:1), the grid each
font gives at 1920x1080 and 1280x720, and "Compare all fonts". `GET /api/v1/fonts/<name>/preview.png?theme=<theme>`
(read scope, cached) draws it on the server. The console-setup Terminus fonts (`Uni2-Terminus*` and `Uni2-TerminusBold*`,
Terminus Font under OFL-1.1, `src/ttywall/render/fonts/console/` with its licence) are bundled, and their preview is drawn
pixel-exact from the PSF bitmaps, including the glyphs the client patches into the font on the device (half blocks, `▓`,
its own `▼ ▶`) and the font's own stand-ins (Terminus draws `▲` as `↑`). Any other font (`Uni2-VGA16`, `Uni2-Fixed16`, ...)
is not on the server: its preview keeps the exact cell size, grid and palette, but the letters come from the bundled
DejaVu Sans Mono (an approximation, labelled as such in the page).

## Bell on critical

An audible alert for a critical problem (issue #135). Off by default. Set Displays > Settings > "Bell on critical"
(`displays.<id>.bell`, or the MQTT select "Bell on critical", which overrides the setting): `once` rings when a problem turns
critical, `repeat` rings again every minute (at most 10 times) until the problem is acknowledged. The server sends
`C {"bell": {"count": 3}}` (docs/wire.md 2.5) and the client writes BEL three times to its console, so the sound is what the
device's console beep gives: the Linux console beep (PC speaker, or the sound the machine's driver maps to it) works on
most mini PCs; a Raspberry Pi without a speaker is silent. The bell never rings while the wall is muted, and never for
problems that were already open when the display connected. The client must be new enough to list `bell` in its hello (the
Displays page shows "update available" when it is not).

Pattern (#543, Displays > Settings > Messages and bell, "BELs per ring", "Repeat every", "At most", or `displays.<id>.bell_pattern: {count: 3, every: 60, max: 10}`, also `PUT /displays/{id}/assignment`): BELs per ring (1-5, default 3, also used for messages and timers), seconds between repeats in mode `repeat` (10-3600, default 60) and rings per episode (1-50, default 10); empty fields or missing parts keep the defaults.

Quiet hours (Displays > Settings > Messages and bell, "Quiet hours", `displays.<id>.bell_quiet: {from: "22:00", to: "07:00", mode: off|once}`, in
the server's time zone): inside the window the bell is off, or with `mode: once` it rings once and does not repeat. A
message posted with "Bell: ring once" and a timer with "Ring the bell when finished" also ring the console of displays whose
bell is not `off` (never in the quiet window with `mode: off`, never while muted). Home Assistant `timer.*` rows shown through
`from:` ring too when the `homeassistant` source has `timer_bell: true` (only the timers listed in `timer_bell_entities` when that is set; a timer that runs out, not one that is cancelled).
Quiet hours can be changed from Home Assistant: per display the MQTT `text` entities "Bell quiet from" and "Bell quiet to"
(`HH:MM`; empty goes back to the configured value; the same time in both switches the quiet hours off) and the select "Bell in
quiet hours" (`off` | `once`) override the setting, like the select "Bell on critical" does; saving the quiet hours in the
web interface drops these overrides.
