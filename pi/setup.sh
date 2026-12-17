#!/bin/sh
# Idempotent installer for the ttywall display client on a Raspberry Pi OS Lite.
# Usage: sudo ./setup.sh --host ttywall.example.com [--port 2222] [--display-id desk-1]
set -eu

HOST=""; PORT=2222; DISPLAY_ID="$(hostname)"; USER_NAME=""
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
CONF_DIR=/etc/ttywall

while [ $# -gt 0 ]; do
  case "$1" in
    --host) HOST="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --display-id) DISPLAY_ID="$2"; shift 2 ;;
    -h|--help) sed -n '2,3p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done
USER_NAME="$DISPLAY_ID"

[ "$(id -u)" -eq 0 ] || { echo "run as root (sudo)" >&2; exit 1; }
[ -n "$HOST" ] || { echo "--host is required" >&2; exit 2; }

command -v ssh >/dev/null 2>&1 || { apt-get update && apt-get install -y --no-install-recommends openssh-client; }
command -v python3 >/dev/null 2>&1 || apt-get install -y --no-install-recommends python3

id ttywall >/dev/null 2>&1 || useradd --system --home-dir /nonexistent --shell /usr/sbin/nologin ttywall
usermod -aG video,tty ttywall

install -m 0755 "$SRC_DIR/ttywall-tty" /usr/local/bin/ttywall-tty
install -d -m 0750 -o root -g ttywall "$CONF_DIR"

# Client key: one per display, created once, never overwritten.
if [ ! -f "$CONF_DIR/id_ed25519" ]; then
  ssh-keygen -q -t ed25519 -N "" -C "$DISPLAY_ID" -f "$CONF_DIR/id_ed25519"
fi
chown root:ttywall "$CONF_DIR/id_ed25519" "$CONF_DIR/id_ed25519.pub"
chmod 0640 "$CONF_DIR/id_ed25519"; chmod 0644 "$CONF_DIR/id_ed25519.pub"

# Pin the server host key (trust on first use, done here once, by you, on purpose).
if [ ! -s "$CONF_DIR/known_hosts" ]; then
  if ssh-keyscan -p "$PORT" -t ed25519 "$HOST" > "$CONF_DIR/known_hosts.new" 2>/dev/null && [ -s "$CONF_DIR/known_hosts.new" ]; then
    mv "$CONF_DIR/known_hosts.new" "$CONF_DIR/known_hosts"
    echo "Server host key fingerprint (compare with the server's):"
    ssh-keygen -lf "$CONF_DIR/known_hosts"
  else
    rm -f "$CONF_DIR/known_hosts.new"
    echo "WARNING: could not fetch the host key from $HOST:$PORT; create $CONF_DIR/known_hosts by hand." >&2
    : > "$CONF_DIR/known_hosts"
  fi
fi
chown root:ttywall "$CONF_DIR/known_hosts"; chmod 0644 "$CONF_DIR/known_hosts"

# Config: only written when missing, so local edits survive a re-run.
if [ ! -f "$CONF_DIR/tty.conf" ]; then
  cat > "$CONF_DIR/tty.conf" <<CONF
host = $HOST
port = $PORT
user = $USER_NAME
display_id = $DISPLAY_ID
key = $CONF_DIR/id_ed25519
known_hosts = $CONF_DIR/known_hosts
tty = /dev/tty1
blank_method = auto
dim_after = 1800
CONF
  chown root:ttywall "$CONF_DIR/tty.conf"; chmod 0640 "$CONF_DIR/tty.conf"
fi

# Console: no getty on tty1, no login prompts on other VTs.
install -d /etc/systemd/logind.conf.d
cat > /etc/systemd/logind.conf.d/ttywall.conf <<'CONF'
[Login]
NAutoVTs=0
ReserveVT=0
CONF
install -m 0644 "$SRC_DIR/ttywall-display.service" /etc/systemd/system/ttywall-display.service
systemctl daemon-reload
systemctl disable --now getty@tty1.service 2>/dev/null || true
systemctl mask getty@tty1.service
systemctl enable ttywall-display.service

echo
echo "Add this public key to the server config under displays.$DISPLAY_ID.public_key:"
cat "$CONF_DIR/id_ed25519.pub"
echo
echo "Then start the client with:  systemctl restart ttywall-display"
