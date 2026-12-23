#!/bin/sh
# A REAL install of the display-client installer (no --root) inside a container whose PID 1 is systemd (see the
# "Installer with systemd" job in .github/workflows/ci.yml). Complements installer-os-check.sh, which works on a copy of
# the file tree. Checks: the unit is installed, enabled and was started by systemd; getty@tty1 is masked; --firewall loads
# a real nftables table "ttywall" (when the kernel lets the container do that); --uninstall --purge removes it all and
# the system files are back to their start, byte for byte.
# Local use (privileged container, throwaway):
#   docker run -d --name sd --privileged --cgroupns=host -v "$PWD:/src:ro" debian:trixie /sbin/init
#   docker exec sd sh /src/scripts/installer-systemd-check.sh /src/.dev/tmp/install.sh
set -eu
export TTYWALL_INSTALL_IGNORE_OVERLAY=1  # the container root is an overlay; this is not a Pi
INST=${1:?usage: installer-systemd-check.sh INSTALLER}
SERVER=https://192.0.2.10:8443
PIN=sha256:$(printf 'a%.0s' $(seq 1 64))
COMMON="--no-pair --yes --server $SERVER --pin $PIN"
fail() { echo "FAIL: $*" >&2; exit 1; }

[ "$(cat /proc/1/comm)" = systemd ] || fail "PID 1 is not systemd"
# wait for systemd to be up (degraded is fine in a container)
i=0; while :; do
  s=$(systemctl is-system-running 2>/dev/null || true)
  case "$s" in running|degraded) break ;; esac
  i=$((i + 1)); [ "$i" -lt 60 ] || fail "systemd did not come up (state: $s)"; sleep 1
done
. /etc/os-release
echo "== $PRETTY_NAME ($(uname -m)), systemd $s"

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends python3 kbd console-setup nftables >/dev/null

# the service may hang without a console: do not wait the default 90 s (a runtime drop-in is not part of the snapshot)
mkdir -p /run/systemd/system/ttywall-display.service.d
printf "[Service]\nTimeoutStartSec=15\n" > /run/systemd/system/ttywall-display.service.d/t.conf
systemctl daemon-reload

snap() { (find /etc/systemd/system /etc/default /usr/local/bin /usr/local/sbin /etc/ttywall* /etc/sysctl.d /etc/udev -mindepth 0 2>/dev/null \
  | LC_ALL=C sort | while read -r f; do
  if [ -L "$f" ]; then echo "$f -> $(readlink "$f")"; elif [ -f "$f" ]; then echo "$f $(sha256sum "$f" | cut -d' ' -f1)"; else echo "$f dir"; fi
done); }
snap > /tmp/before
getty_before=$(systemctl is-enabled getty@tty1.service 2>/dev/null || true)
echo "getty@tty1 before the install: $getty_before"

# shellcheck disable=SC2086
sh "$INST" $COMMON --firewall --no-login-console >/tmp/install.log 2>&1 || { cat /tmp/install.log >&2; fail "install"; }
[ -x /usr/local/bin/ttywall-tty ] || fail "client not installed"
systemctl cat ttywall-display.service >/dev/null || fail "unit not loaded"
systemctl is-enabled --quiet ttywall-display.service || fail "unit not enabled"
# there is no real console in a container, so the service may fail or restart: it must have been started
st=$(systemctl show -p ActiveState --value ttywall-display.service)
case "$st" in active|activating|failed|deactivating) ;; *) fail "the service was never started (state: $st)" ;; esac
[ "$(systemctl is-enabled getty@tty1.service 2>/dev/null || true)" = masked ] || fail "getty@tty1 is not masked"
readlink /etc/systemd/system/getty@tty1.service | grep -q /dev/null || fail "getty@tty1 mask link"

if nft list table inet ttywall >/tmp/nft.out 2>&1; then
  grep -q "dport 22" /tmp/nft.out || fail "firewall: SSH not allowed"
  grep -q "dport 8443" /tmp/nft.out || fail "firewall: server port not allowed"
  systemctl is-enabled --quiet ttywall-firewall.service || fail "firewall unit not enabled"
  echo "firewall: table loaded"
else
  cat /tmp/nft.out >&2
  echo "WARNING: nftables could not load in this container; checking the rules file only" >&2
  grep -q "table inet ttywall" /etc/ttywall-firewall.nft || fail "firewall rules file"
fi

# a second run changes nothing
snap > /tmp/after
# shellcheck disable=SC2086
sh "$INST" $COMMON --firewall --no-login-console >/dev/null 2>&1 || fail "second run"
snap > /tmp/second; cmp -s /tmp/after /tmp/second || { diff /tmp/after /tmp/second >&2; fail "a second run changed files"; }

# client updates (#279): a request in the state directory starts the root helper, which answers in its status file. The
# request asks for a file that is not there; in a container with an overlay root the helper refuses before that.
[ ! -e /usr/local/sbin/ttywall-update ] || fail "the update helper is installed without --allow-updates"
sh "$INST" --upgrade --no-packages --no-pair --yes --allow-updates >/tmp/update.log 2>&1 || { cat /tmp/update.log >&2; fail "--allow-updates"; }
systemctl is-active --quiet ttywall-update.path || fail "ttywall-update.path is not active"
systemctl is-enabled --quiet ttywall-update.path || fail "ttywall-update.path is not enabled"
UPD=/var/lib/ttywall/update
chown ttywall:ttywall /var/lib/ttywall   # what StateDirectory= does when the display service really starts
install -d -o ttywall -g ttywall -m 0700 "$UPD"
printf '{"id": "ab12", "version": "1.2.0", "sha256": "%s"}' "$(printf 'a%.0s' $(seq 1 64))" > "$UPD/request.tmp"
chown ttywall:ttywall "$UPD/request.tmp"; mv "$UPD/request.tmp" "$UPD/request"
i=0; while ! grep -q '"id": "ab12"' /var/lib/ttywall-update/status.json 2>/dev/null; do
  i=$((i + 1)); [ "$i" -lt 30 ] || { journalctl -u ttywall-update --no-pager >&2; fail "the update helper did not answer"; }; sleep 1
done
grep -Eq '"(read_only_root|download_failed)"' /var/lib/ttywall-update/status.json || { cat /var/lib/ttywall-update/status.json >&2; fail "update helper answer"; }
[ ! -e "$UPD/request" ] || fail "the update request was not taken"
sh "$INST" --upgrade --no-packages --no-pair --yes --no-updates >/dev/null 2>&1 || fail "--no-updates"
[ ! -e /usr/local/sbin/ttywall-update ] || fail "the update helper is still installed"
systemctl cat ttywall-update.path >/dev/null 2>&1 && fail "ttywall-update.path still known"
echo "client updates: the helper answered"

# the state directory is the ttywall user's (#877): what it puts there is never used with root's rights
printf 'victim\n' > /etc/victim-877
ST=/var/lib/ttywall
as_user() { runuser -u ttywall -- "$@"; }
as_user rm -f "$ST/build" "$ST/credentials.json"
as_user ln -s /etc/victim-877 "$ST/build"
as_user ln -s /etc/victim-877 "$ST/credentials.json.tmp"
as_user sh -c "printf 'created\t/etc/victim-877\nkeep\t/etc\n' > $ST/install-manifest"
key=ttw_00000000_$(printf 'A%.0s' $(seq 1 43))
if printf '%s\n' "$key" | sh "$INST" --upgrade --no-packages --yes --key-file - >/tmp/key.log 2>&1; then
  fail "the key was written through a planted link"
fi
[ "$(cat /etc/victim-877)" = victim ] || fail "a file outside the state directory was written"
[ ! -L "$ST/build" ] || fail "the build id is still a link"
[ ! -e "$ST/install-manifest" ] || fail "a planted record was left"
as_user rm -f "$ST/credentials.json.tmp"
printf '%s\n' "$key" | sh "$INST" --upgrade --no-packages --yes --key-file - >/tmp/key.log 2>&1 || { cat /tmp/key.log >&2; fail "--key-file"; }
[ "$(stat -c %U:%a "$ST/credentials.json")" = ttywall:600 ] || fail "the key does not belong to the ttywall user"
# kept by an uninstall, then the user was made again with another id: the key must stay readable for the service
chown -R 54321:54321 "$ST"
sh "$INST" --upgrade --no-packages --no-pair --yes >/dev/null 2>&1 || fail "upgrade with another owner"
[ "$(stat -c %U:%a "$ST/credentials.json")" = ttywall:600 ] || fail "the kept key does not belong to the ttywall user"
sh "$INST" --status 2>&1 | grep -q "installed client" || fail "status"
sh "$INST" --uninstall --purge --yes >/dev/null 2>&1 || fail "uninstall"
if nft list table inet ttywall >/dev/null 2>&1; then fail "firewall table still loaded after uninstall"; fi
[ ! -e /usr/local/bin/ttywall-tty ] || fail "client still installed"
systemctl cat ttywall-display.service >/dev/null 2>&1 && fail "unit still known"
snap > /tmp/after; cmp -s /tmp/before /tmp/after || { diff /tmp/before /tmp/after >&2; fail "uninstall left a difference"; }
getty_after=$(systemctl is-enabled getty@tty1.service 2>/dev/null || true)
[ "$getty_after" = "$getty_before" ] || fail "getty@tty1 is $getty_after after uninstall (was $getty_before)"
echo "OK: $PRETTY_NAME"
