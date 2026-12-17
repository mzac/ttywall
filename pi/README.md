# ttywall display client (Raspberry Pi)

The Pi holds no data worth keeping. If the SD card dies, re-flash and run `setup.sh` again (about 10 minutes).

## What runs here

`ttywall-tty` is one Python 3 file that uses only the standard library. A systemd unit starts it on tty1, with no
getty and no login session. It does the following:

1. It reads the size of tty1 and draws `connecting...`.
2. It starts `ssh -T -s -p PORT -i KEY ... user@host ttywall` and sends a `J` hello frame. The hello carries the
   tty size, `TERM` and capabilities.
3. It writes the server's `D` frames to tty1 unchanged.
4. It runs `C` control frames: screen on or off, identify (the display id in large letters for 5 s) and reconnect.
5. It sends an `S` status frame every 30 s and whenever the screen state changes. The frame has the screen state,
   size, client uptime, Pi temperature (`/sys/class/thermal`) and throttle flags (`vcgencmd get_throttled`,
   when it exists).
6. It sends an `R` frame after it has drawn something itself, such as the identify screen.
7. If the connection drops, or no frame arrives for 10 s (heartbeats count), it kills ssh and draws its own
   `DISCONNECTED since HH:MM` screen. That screen is static and has a local clock. It reconnects with back-off
   (1, 2, 5, 10 s, then every 10 s for ever). After `dim_after` seconds (default 30 min) the screen turns into a
   small moving one-line notice, to avoid burn-in.
8. It feeds the systemd watchdog (`WatchdogSec=30`).

The wire format is in `docs/wire.md` (frame: 1 byte type, 4 bytes big-endian length, payload).

## Install

On a fresh Raspberry Pi OS Lite, with this directory copied to the Pi:

    sudo ./setup.sh --host ttywall.example.com --port 2222 --display-id desk-1

The script is idempotent. It does the following:

- installs `/usr/local/bin/ttywall-tty` and `openssh-client`;
- creates the `ttywall` system user (groups `video`, `tty`);
- generates `/etc/ttywall/id_ed25519` once (it never overwrites it);
- pins the server host key into `/etc/ttywall/known_hosts` (compare the fingerprint it prints with the
  server's);
- writes `/etc/ttywall/tty.conf` if missing;
- installs the unit, masks `getty@tty1` and sets `NAutoVTs=0` and `ReserveVT=0`.

It prints the public key. Add it to the server config:

    displays:
      desk-1:
        public_key: "ssh-ed25519 AAAA... desk-1"

Then run `sudo systemctl restart ttywall-display`. Logs: `journalctl -u ttywall-display`.

## Configuration

`/etc/ttywall/tty.conf` holds `key = value` lines. Every key can also be a command-line flag (`--host`, `--port`,
`--user`, `--key`, `--known-hosts`, `--display-id`, `--tty`, `--ssh`, `--blank-method`, `--dim-after`, `--term`).
Flags win.

| Key | Default | Meaning |
|---|---|---|
| `host` | (required) | Server name or address |
| `port` | `2222` | Server SSH port |
| `user` | `ttywall` | SSH login name. The server identifies the display by its key, not by this name |
| `display_id` | the user | Shown on the identify and disconnected screens |
| `key` | `/etc/ttywall/id_ed25519` | Private key of this display |
| `known_hosts` | system default | Pinned server key file |
| `tty` | `/dev/tty1` | Output terminal. Any pty works, which is how the tests run |
| `blank_method` | `auto` | `auto` tries `ioctl`, `setterm`, then `fb`. `black` only fills the screen with black |
| `dim_after` | `1800` | Seconds disconnected before the small moving notice |

## Screen power

`blank_method = auto` tries these in order and keeps the first that works:

1. The `TIOCLINUX` ioctl, which is what `setterm --blank force` and `--blank poke` do, after
   `setterm --powersave powerdown`.
2. The `setterm` binary.
3. `/sys/class/graphics/fb0/blank` (write `4` or `0`). This needs write access for group `video`, for example
   through a `tmpfiles.d` entry.

If none of them makes the monitor sleep, `blank_method = black` still blanks the picture, but the panel stays lit.
Verify on the real Pi and monitor (milestone M0). `vcgencmd display_power` does not work with KMS, and HDMI-CEC
does not exist over DVI.

## Testing without a Pi

    python3 pi/ttywall-tty --host 127.0.0.1 --port 2222 --user desk-1 --key .dev/desk-1 \
        --known-hosts .dev/known_hosts --tty /dev/pts/N --blank-method black

Unit tests: `pytest tests/pi`. They use a fake `ssh` script and a pty.
