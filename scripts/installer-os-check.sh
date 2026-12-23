#!/bin/sh
# Runs the generated display-client installer on the operating system it is started on (a container in CI, see the
# "Installer on each OS" job in .github/workflows/ci.yml). Needs the installer path as the argument.
#
# A container has no systemd and no virtual console, so a real install is not possible there. What this checks on each
# OS image: the packages the installer asks apt for exist and install (python3, kbd, console-setup), python3 is at
# least 3.9 and the installer accepts the real /etc/os-release; then --dry-run, install, second run, upgrade and
# uninstall --purge against a copy of the file tree (--root), the tree being back to its start byte for byte.
# Local use:  docker run --rm -v "$PWD:/src:ro" debian:trixie sh /src/scripts/installer-os-check.sh /src/.dev/tmp/install.sh
set -eu
INST=${1:?usage: installer-os-check.sh INSTALLER}
SERVER=https://192.0.2.10:8443
PIN=sha256:$(printf 'a%.0s' $(seq 1 64))
COMMON="--no-pair --no-packages --yes --server $SERVER --pin $PIN"
fail() { echo "FAIL: $*" >&2; exit 1; }

. /etc/os-release
echo "== $PRETTY_NAME ($(uname -m))"

export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq --no-install-recommends python3 kbd console-setup >/dev/null
python3 -c 'import sys; assert sys.version_info >= (3, 9), sys.version'
command -v setfont >/dev/null || fail "setfont is missing after installing kbd"

# a fake root made like a Pi / mini PC, with this image's real os-release
R=$(mktemp -d)
mkdir -p "$R/etc/default" "$R/boot/firmware"
cp /etc/os-release "$R/etc/os-release"
printf '# static\nUUID=x / ext4 defaults 0 1\n' > "$R/etc/fstab"
printf 'FONTFACE="Fixed"\nFONTSIZE="8x16"\n' > "$R/etc/default/console-setup"
printf 'console=serial0,115200 console=tty1 root=PARTUUID=x rootfstype=ext4 rootwait\n' > "$R/boot/firmware/cmdline.txt"
printf '[all]\ndtparam=audio=on\n' > "$R/boot/firmware/config.txt"
snap() { (cd "$R" && find . -mindepth 1 | LC_ALL=C sort | while read -r f; do
  if [ -L "$f" ]; then echo "$f -> $(readlink "$f")"; elif [ -f "$f" ]; then echo "$f $(sha256sum "$f" | cut -d' ' -f1)"; else echo "$f dir"; fi
done); }
snap > "$R.before"

# shellcheck disable=SC2086
sh "$INST" --root "$R" --dry-run $COMMON >/dev/null || fail "--dry-run"
snap > "$R.after"; cmp -s "$R.before" "$R.after" || fail "--dry-run changed files"

# shellcheck disable=SC2086
sh "$INST" --root "$R" $COMMON >/dev/null || fail "install"
snap > "$R.after"; cmp -s "$R.before" "$R.after" && fail "install changed nothing"
[ -x "$R/usr/local/bin/ttywall-tty" ] || fail "client not installed"
python3 "$R/usr/local/bin/ttywall-tty" --help >/dev/null || fail "the installed client does not start on this python"
grep -q "console=tty3" "$R/boot/firmware/cmdline.txt" || fail "kernel arguments"
grep -q "ttywall-tty" "$R/etc/systemd/system/ttywall-display.service" || fail "unit"

# shellcheck disable=SC2086
sh "$INST" --root "$R" $COMMON >/dev/null || fail "second run"
snap > "$R.second"; cmp -s "$R.after" "$R.second" || fail "a second run changed files"
sh "$INST" --root "$R" --upgrade --no-pair --no-packages --yes >/dev/null || fail "upgrade"
snap > "$R.second"; cmp -s "$R.after" "$R.second" || fail "an upgrade changed files"
sh "$INST" --root "$R" --status | grep -q "installed client" || fail "status"

sh "$INST" --root "$R" --uninstall --purge --yes >/dev/null || fail "uninstall"
snap > "$R.after"; cmp -s "$R.before" "$R.after" || { diff "$R.before" "$R.after" >&2; fail "uninstall left a difference"; }

# an install of an older release kept its record in the directory of the ttywall user (#877): upgrade moves it, lines the
# installer cannot have written are reported and not acted on, and uninstall still puts everything back
printf 'victim\n' > "$R/etc/shadow"
snap > "$R.before"
# shellcheck disable=SC2086
sh "$INST" --root "$R" $COMMON >/dev/null || fail "install again"
grep -v ttywall-install "$R/var/lib/ttywall-install/manifest" > "$R/var/lib/ttywall/install-manifest"
rm -rf "$R/var/lib/ttywall-install"
printf 'created\t%s/etc/shadow\nkeep\t%s/etc\n' "$R" "$R" >> "$R/var/lib/ttywall/install-manifest"
sh "$INST" --root "$R" --upgrade --no-pair --no-packages --yes >/dev/null 2>"$R.err" || fail "upgrade of an old record"
[ "$(grep -c 'ignored a line' "$R.err")" = 2 ] || { cat "$R.err" >&2; fail "planted lines were not reported"; }
[ ! -e "$R/var/lib/ttywall/install-manifest" ] || fail "the old record is still there"
sh "$INST" --root "$R" --uninstall --purge --yes >/dev/null || fail "uninstall of an old install"
snap > "$R.after"; cmp -s "$R.before" "$R.after" || { diff "$R.before" "$R.after" >&2; fail "uninstall left a difference (old install)"; }
echo "OK: $PRETTY_NAME"
