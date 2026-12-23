"""The generated installer, run without root against a copy of the file tree (--root)."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from ttywall.web.clientpack import build_installer

REPO = Path(__file__).resolve().parents[2]
PIN = "sha256:" + "a" * 64
SERVER = "https://192.0.2.10:8443"
COMMON = ["--no-pair", "--no-packages", "--yes", "--server", SERVER, "--pin", PIN]


@pytest.fixture(scope="session")
def script(tmp_path_factory):
    p = REPO / ".dev" / "tmp" / "install-under-test.sh"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(build_installer(REPO / "client"))
    return p


def make_root(base: Path, pi: bool = True) -> Path:
    r = base / "root"
    (r / "etc/default").mkdir(parents=True)
    (r / "etc/os-release").write_text("ID=debian\nID_LIKE=debian\n")
    (r / "etc/fstab").write_text("# static\nUUID=x / ext4 defaults 0 1\nUUID=y /data ext4 defaults 0 2\n")
    (r / "etc/default/console-setup").write_text('FONTFACE="Fixed"\nFONTSIZE="8x16"\n')
    if pi:
        (r / "boot/firmware").mkdir(parents=True)
        (r / "boot/firmware/cmdline.txt").write_text("console=serial0,115200 console=tty1 root=PARTUUID=x rootfstype=ext4 rootwait\n")
        (r / "boot/firmware/config.txt").write_text("[all]\ndtparam=audio=on\n")
    else:
        (r / "etc/default/grub").write_text('GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n')
    return r


def sh(script, root, *args, check=True, env=None):
    e = dict(os.environ, TMPDIR=str(REPO / ".dev" / "tmp"))
    e.update(env or {})
    (REPO / ".dev" / "tmp").mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["sh", str(script), "--root", str(root), *args], capture_output=True, text=True, env=e, timeout=60)
    if check:
        assert r.returncode == 0, r.stdout + r.stderr
    return r


def snapshot(root: Path) -> dict[str, str]:
    out = {}
    for p in sorted(root.rglob("*")):
        rel = str(p.relative_to(root))
        if p.is_symlink():
            out[rel] = "-> " + os.readlink(p)
        elif p.is_file():
            out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
        else:
            out[rel] = "dir"
    return out


def test_script_is_valid_posix_sh_and_self_contained(script):
    for shell in ("sh", "dash"):
        if shutil.which(shell):
            assert subprocess.run([shell, "-n", str(script)]).returncode == 0
    text = script.read_text()
    assert "@@" not in text.replace("@@", "", 0) or "@@FILE" not in text and "@@VERSION" not in text
    assert (REPO / "client" / "ttywall-tty").read_text().rstrip("\n") in text  # the client is embedded
    assert text.rstrip("\n").endswith('ttywall_install_main "$@"')  # nothing runs before the last line
    assert "bash" not in text.splitlines()[0]


def test_served_installer_equals_generated_one(script):
    from ttywall.web.clientpack import ClientPack

    served = ClientPack(REPO / "client").files()["install.sh"]
    assert hashlib.sha256(served[0] if isinstance(served, tuple) else served).hexdigest() == hashlib.sha256(script.read_bytes()).hexdigest()


def test_usage_errors_exit_2(script, tmp_path):
    r = make_root(tmp_path)
    assert sh(script, r, "--non-interactive", "--no-packages", check=False).returncode == 2  # no --server
    assert sh(script, r, "--server", "ftp://x", check=False).returncode == 2
    assert sh(script, r, "--server", SERVER, "--pin", "sha256:12", check=False).returncode == 2
    assert sh(script, r, "--server", "http://192.0.2.10:8080", check=False).returncode == 2  # plain http needs a switch
    assert sh(script, r, "--bogus", check=False).returncode == 2
    k = sh(script, r, "--key", "ttw_secret", check=False)
    assert k.returncode == 2 and "ttw_secret" not in k.stdout + k.stderr
    assert sh(script, r, "--server", SERVER, "--key-file", str(tmp_path / "nope"), check=False).returncode == 2
    assert sh(script, r, "--upgrade", check=False).returncode == 2  # nothing installed
    assert snapshot(r) == snapshot(make_root(tmp_path / "again"))  # failures changed nothing


def test_unsupported_system_exit_3(script, tmp_path):
    r = tmp_path / "root"
    (r / "etc").mkdir(parents=True)
    (r / "etc/os-release").write_text("ID=alpine\n")
    res = sh(script, r, *COMMON, check=False)
    assert res.returncode == 3 and "By hand" in res.stderr


def test_dry_run_changes_nothing(script, tmp_path):
    r = make_root(tmp_path)
    before = snapshot(r)
    res = sh(script, r, *COMMON, "--dry-run")
    assert snapshot(r) == before
    assert "would write" in res.stdout and "dry run" in res.stdout


def test_install_idempotent_and_uninstall_restores_every_byte(script, tmp_path):
    r = make_root(tmp_path)
    before = snapshot(r)
    res = sh(script, r, *COMMON)
    assert "reboot" in res.stdout.lower()
    after = snapshot(r)
    assert after != before
    # the pieces
    assert (r / "usr/local/bin/ttywall-tty").read_bytes() == (REPO / "client" / "ttywall-tty").read_bytes()
    assert os.access(r / "usr/local/bin/ttywall-tty", os.X_OK)
    conf = (r / "etc/ttywall/client.conf").read_text()
    assert f"server = {SERVER}" in conf and f"pin = {PIN}" in conf
    assert os.readlink(r / "etc/systemd/system/getty@tty1.service") == "/dev/null"
    unit = (r / "etc/systemd/system/ttywall-display.service").read_text()
    assert "ExecStart=/usr/local/bin/ttywall-tty --config /etc/ttywall/client.conf" in unit
    cmd = (r / "boot/firmware/cmdline.txt").read_text()
    assert cmd.count("\n") == 1 and "console=tty3" in cmd and "console=tty1" not in cmd
    for arg in ("quiet", "loglevel=3", "consoleblank=0", "vt.global_cursor_default=0"):
        assert arg in cmd.split()
    assert "FONTFACE=\"Terminus\"" in (r / "etc/default/console-setup").read_text()
    fstab = (r / "etc/fstab").read_text()
    assert "# static" in fstab and "UUID=x / ext4 defaults,noatime 0 1" in fstab and "UUID=y /data ext4 defaults 0 2" in fstab
    assert (r / "etc/systemd/journald.conf.d/ttywall.conf").read_text().strip().endswith("Storage=volatile")
    assert (r / "var/lib/ttywall-install/manifest").exists()
    assert oct((r / "var/lib/ttywall").stat().st_mode & 0o777) == "0o700"
    from ttywall.web.clientpack import build_id
    assert (r / "var/lib/ttywall/build").read_text().strip() == build_id(REPO / "client")   # #154: reported in the hello
    # the installed file hashes to what the server compares a hello with: an installed client is "up to date"
    import hashlib
    from ttywall.web.clientpack import ClientPack
    assert hashlib.sha256((r / "usr/local/bin/ttywall-tty").read_bytes()).hexdigest() == ClientPack(REPO / "client").info()["sha256"]

    # a second run changes nothing at all
    res2 = sh(script, r, *COMMON)
    assert snapshot(r) == after
    assert "wrote" not in res2.stdout

    # status changes nothing and reports what is there
    st = sh(script, r, "--status")
    assert snapshot(r) == after and "installed client" in st.stdout and SERVER in st.stdout and "not paired" in st.stdout

    # uninstall: kernel arguments, getty, fstab, font byte for byte; configuration kept without --purge
    sh(script, r, "--uninstall")
    assert (r / "boot/firmware/cmdline.txt").read_text() == "console=serial0,115200 console=tty1 root=PARTUUID=x rootfstype=ext4 rootwait\n"
    assert not os.path.lexists(r / "etc/systemd/system/getty@tty1.service")
    assert not (r / "usr/local/bin/ttywall-tty").exists()
    assert (r / "etc/ttywall/client.conf").exists()
    sh(script, r, "--uninstall", "--purge")
    assert snapshot(r) == before
    assert sh(script, r, "--uninstall").stdout.startswith("Nothing is installed")


def test_upgrade_keeps_configuration(script, tmp_path):
    r = make_root(tmp_path)
    sh(script, r, *COMMON)
    conf = r / "etc/ttywall/client.conf"
    conf.write_text(conf.read_text() + "dim_after = 60\n")
    (r / "usr/local/bin/ttywall-tty").write_text("old\n")
    sh(script, r, "--upgrade", "--no-packages", "--yes", "--no-pair")
    assert (r / "usr/local/bin/ttywall-tty").read_bytes() == (REPO / "client" / "ttywall-tty").read_bytes()
    assert "dim_after = 60" in conf.read_text() and PIN in conf.read_text()


def test_grub_machine(script, tmp_path):
    r = make_root(tmp_path, pi=False)
    before = snapshot(r)
    sh(script, r, *COMMON)
    drop = (r / "etc/default/grub.d/ttywall.cfg").read_text()
    assert "quiet loglevel=3 consoleblank=0 vt.global_cursor_default=0" in drop
    assert (r / "etc/default/grub").read_text() == 'GRUB_CMDLINE_LINUX_DEFAULT="quiet"\n'  # the distribution's file is untouched
    sh(script, r, "--uninstall", "--purge")
    assert snapshot(r) == before


def test_user_modified_file_is_not_overwritten_on_uninstall(script, tmp_path):
    r = make_root(tmp_path)
    sh(script, r, *COMMON)
    cmd = r / "boot/firmware/cmdline.txt"
    cmd.write_text(cmd.read_text().strip() + " mine=1\n")
    res = sh(script, r, "--uninstall", "--purge")
    assert "mine=1" in cmd.read_text() and "was changed after the installation" in res.stderr


def test_key_is_read_from_a_file_only(script, tmp_path):
    r = make_root(tmp_path)
    keyfile = tmp_path / "k"
    keyfile.write_text("ttw_" + "0" * 8 + "_" + "A" * 43 + "\n")
    res = sh(script, r, "--server", SERVER, "--pin", PIN, "--no-packages", "--yes", "--key-file", str(keyfile), "--no-start")
    assert "A" * 43 not in res.stdout + res.stderr
    creds = r / "var/lib/ttywall/credentials.json"
    assert creds.exists() and oct(creds.stat().st_mode & 0o777) == "0o600"


KEYS_FILES = ("etc/sysctl.d/ttywall-keys.conf", "etc/systemd/system.conf.d/ttywall-keys.conf",
              "etc/systemd/logind.conf.d/ttywall-keys.conf")


def test_console_keys_are_closed_by_default_and_reported(script, tmp_path):
    r = make_root(tmp_path)
    sh(script, r, *COMMON)
    assert "kernel.sysrq = 0" in (r / KEYS_FILES[0]).read_text()
    assert "CtrlAltDelBurstAction=none" in (r / KEYS_FILES[1]).read_text()
    logind = (r / KEYS_FILES[2]).read_text()
    for k in ("HandlePowerKey", "HandleSuspendKey", "HandleRebootKey"):
        assert f"{k}=ignore" in logind
    assert os.readlink(r / "etc/systemd/system/ctrl-alt-del.target") == "/dev/null"
    st = sh(script, r, "--status").stdout
    for line in ("SysRq off", "Ctrl-Alt-Del masked", "burst (7 presses) ignored", "power, suspend and reboot keys ignored",
                 "VT switching allowed unless the server"):
        assert line in st
    after = snapshot(r)
    assert "wrote" not in sh(script, r, *COMMON).stdout and snapshot(r) == after  # idempotent


LOGIND = "etc/systemd/logind.conf.d/ttywall.conf"


def test_login_console_on_tty2_by_default(script, tmp_path):
    r = make_root(tmp_path)
    out = sh(script, r, *COMMON).stdout
    conf = (r / LOGIND).read_text()
    assert "NAutoVTs=2" in conf and "ReserveVT=0" in conf
    assert "login console      tty2" in out


def test_no_login_console_and_other_tty(script, tmp_path):
    r = make_root(tmp_path)
    assert "--no-login-console" in sh(script, r, *COMMON, "--no-login-console").stdout
    assert "NAutoVTs=0" in (r / LOGIND).read_text()
    r2 = make_root(tmp_path / "b")
    sh(script, r2, *COMMON, "--tty", "/dev/tty2")
    assert "NAutoVTs=0" in (r2 / LOGIND).read_text()  # tty2 is the display itself: no login console


def test_keep_console_keys_changes_none_of_them(script, tmp_path):
    r = make_root(tmp_path)
    res = sh(script, r, *COMMON, "--keep-console-keys")
    assert "left as they are" in res.stdout
    for f in KEYS_FILES:
        assert not (r / f).exists()
    assert not os.path.lexists(r / "etc/systemd/system/ctrl-alt-del.target")
    st = sh(script, r, "--status").stdout
    assert "SysRq not closed" in st and "Ctrl-Alt-Del not masked" in st


def test_dry_run_shows_the_console_key_steps_and_writes_nothing(script, tmp_path):
    r = make_root(tmp_path)
    before = snapshot(r)
    res = sh(script, r, *COMMON, "--dry-run")
    assert "ttywall-keys.conf" in res.stdout and "ctrl-alt-del.target" in res.stdout
    assert snapshot(r) == before


def test_uninstall_restores_the_console_keys_byte_for_byte(script, tmp_path):
    r = make_root(tmp_path)
    (r / "etc/sysctl.d").mkdir(parents=True)
    (r / "etc/sysctl.d/99-local.conf").write_text("kernel.sysrq = 1\n")  # not ours: stays
    before = snapshot(r)
    sh(script, r, *COMMON)
    assert (r / KEYS_FILES[0]).exists()
    sh(script, r, "--uninstall", "--purge")
    for f in KEYS_FILES:
        assert not (r / f).exists()
    assert not os.path.lexists(r / "etc/systemd/system/ctrl-alt-del.target")
    assert snapshot(r) == before
    assert (r / "etc/sysctl.d/99-local.conf").read_text() == "kernel.sysrq = 1\n"


def test_an_existing_ctrl_alt_del_unit_is_left_alone_with_a_warning(script, tmp_path):
    r = make_root(tmp_path)
    (r / "etc/systemd/system").mkdir(parents=True)
    (r / "etc/systemd/system/ctrl-alt-del.target").symlink_to("/lib/systemd/system/reboot.target")
    res = sh(script, r, *COMMON)
    assert "left alone" in res.stderr
    assert os.readlink(r / "etc/systemd/system/ctrl-alt-del.target") == "/lib/systemd/system/reboot.target"
    sh(script, r, "--uninstall", "--purge")
    assert os.readlink(r / "etc/systemd/system/ctrl-alt-del.target") == "/lib/systemd/system/reboot.target"


def test_usage_lists_the_option(script, tmp_path):
    assert "--keep-console-keys" in sh(script, make_root(tmp_path), "--help").stdout


def test_rotate_pi_cmdline_and_conf_and_uninstall(script, tmp_path):
    r = make_root(tmp_path)
    before = snapshot(r)
    sh(script, r, *COMMON, "--rotate", "90")
    assert "rotate = 1" in (r / "etc/ttywall/client.conf").read_text()
    assert "fbcon=rotate:1" in (r / "boot/firmware/cmdline.txt").read_text().split()
    assert "--apply-rotate" in (r / "etc/systemd/system/ttywall-display.service").read_text()
    sh(script, r, *COMMON, "--rotate", "3")                       # changed later: replaced, not added twice
    words = (r / "boot/firmware/cmdline.txt").read_text().split()
    assert [w for w in words if w.startswith("fbcon=")] == ["fbcon=rotate:3"]
    sh(script, r, "--upgrade", "--no-pair", "--no-packages", "--yes")   # no --rotate: what the configuration says stays
    assert "fbcon=rotate:3" in (r / "boot/firmware/cmdline.txt").read_text()
    sh(script, r, *COMMON, "--rotate", "0")
    assert "fbcon=" not in (r / "boot/firmware/cmdline.txt").read_text()
    sh(script, r, *COMMON, "--rotate", "2")
    sh(script, r, "--uninstall", "--purge")
    assert snapshot(r) == before                                  # the original command line is back byte for byte


def test_rotate_grub_and_validation(script, tmp_path):
    r = make_root(tmp_path, pi=False)
    sh(script, r, *COMMON, "--rotate", "2")
    assert "fbcon=rotate:2" in (r / "etc/default/grub.d/ttywall.cfg").read_text()
    bad = sh(script, r, *COMMON, "--rotate", "7", check=False)
    assert bad.returncode == 2 and "--rotate" in bad.stderr


def test_rotate_option_replaces_a_rotation_asked_for_by_the_server(script, tmp_path):
    r = make_root(tmp_path)
    sh(script, r, *COMMON)
    asked = r / "var/lib/ttywall/rotate"
    asked.write_text("2")
    sh(script, r, "--upgrade", "--no-pair", "--no-packages", "--yes")
    assert asked.read_text() == "2"                               # an upgrade keeps it
    sh(script, r, *COMMON, "--rotate", "1")
    assert not asked.exists()


def test_no_rotate_leaves_cmdline_and_conf_alone(script, tmp_path):
    r = make_root(tmp_path)
    sh(script, r, *COMMON)
    assert "fbcon" not in (r / "boot/firmware/cmdline.txt").read_text()
    assert "rotate" not in (r / "etc/ttywall/client.conf").read_text()


def test_rotate_replaces_every_fbcon_rotate_already_there(script, tmp_path):
    r = make_root(tmp_path)
    cl = r / "boot/firmware/cmdline.txt"
    cl.write_text(cl.read_text().rstrip("\n") + " fbcon=rotate:1 fbcon=rotate:2\n")
    sh(script, r, *COMMON, "--rotate", "270")
    assert [w for w in cl.read_text().split() if w.startswith("fbcon=")] == ["fbcon=rotate:3"]


SLEEP_UNITS = ("sleep.target", "suspend.target", "hibernate.target", "hybrid-sleep.target")
LID = "etc/systemd/logind.conf.d/ttywall-lid.conf"
FW = "etc/ttywall-firewall.nft"
FWUNIT = "etc/systemd/system/ttywall-firewall.service"
FWLINK = "etc/systemd/system/multi-user.target.wants/ttywall-firewall.service"


def test_sleep_and_lid_are_closed_by_default_and_reported(script, tmp_path):
    r = make_root(tmp_path)
    sh(script, r, *COMMON)
    for u in SLEEP_UNITS:
        assert os.readlink(r / "etc/systemd/system" / u) == "/dev/null"
    assert "HandleLidSwitch=ignore" in (r / LID).read_text()
    st = sh(script, r, "--status").stdout
    assert "suspend and hibernate masked" in st and "lid switch          ignored" in st
    after = snapshot(r)
    assert "wrote" not in sh(script, r, *COMMON).stdout and snapshot(r) == after


def test_keep_sleep_and_keep_lid_switch(script, tmp_path):
    r = make_root(tmp_path)
    out = sh(script, r, *COMMON, "--keep-sleep", "--keep-lid-switch").stdout
    assert "--keep-sleep" in out and "--keep-lid-switch" in out
    for u in SLEEP_UNITS:
        assert not os.path.lexists(r / "etc/systemd/system" / u)
    assert not (r / LID).exists()


def test_sleep_lid_uninstall_restores_every_byte(script, tmp_path):
    r = make_root(tmp_path)
    before = snapshot(r)
    sh(script, r, *COMMON)
    sh(script, r, "--uninstall", "--purge")
    assert snapshot(r) == before


def test_an_existing_sleep_unit_is_left_alone(script, tmp_path):
    r = make_root(tmp_path)
    (r / "etc/systemd/system").mkdir(parents=True)
    (r / "etc/systemd/system/suspend.target").symlink_to("/lib/systemd/system/suspend.target")
    assert "left alone" in sh(script, r, *COMMON).stderr
    sh(script, r, "--uninstall", "--purge")
    assert os.readlink(r / "etc/systemd/system/suspend.target") == "/lib/systemd/system/suspend.target"


def test_no_firewall_by_default(script, tmp_path):
    r = make_root(tmp_path)
    sh(script, r, *COMMON)
    assert not (r / FW).exists() and not (r / FWUNIT).exists()
    assert "firewall            none" in sh(script, r, "--status").stdout


def test_firewall_rules_unit_and_status(script, tmp_path):
    r = make_root(tmp_path)
    sh(script, r, *COMMON, "--firewall")
    rules = (r / FW).read_text()
    assert "policy drop" in rules and "tcp dport 22 accept" in rules
    assert "tcp dport 8443 accept" in rules  # the server's port
    assert "udp dport { 53, 123 } accept" in rules
    assert "delete table inet ttywall" in rules and "flush ruleset" not in rules
    unit = (r / FWUNIT).read_text()
    assert "nft delete table inet ttywall" in unit
    assert os.readlink(r / FWLINK) == "/etc/systemd/system/ttywall-firewall.service"
    assert "nftables rules installed" in sh(script, r, "--status").stdout
    after = snapshot(r)
    assert "wrote" not in sh(script, r, *COMMON, "--firewall").stdout and snapshot(r) == after


def test_firewall_ssh_from_and_default_port(script, tmp_path):
    r = make_root(tmp_path)
    sh(script, r, "--no-pair", "--no-packages", "--yes", "--server", "https://node1.example.com", "--pin", PIN,
       "--firewall", "--ssh-from", "192.0.2.0/24,2001:db8::/32")
    rules = (r / FW).read_text()
    assert "ip saddr { 192.0.2.0/24 } tcp dport 22 accept" in rules
    assert "ip6 saddr { 2001:db8::/32 } tcp dport 22 accept" in rules
    assert "tcp dport 443 accept" in rules


def test_firewall_uninstall_restores_every_byte(script, tmp_path):
    r = make_root(tmp_path)
    before = snapshot(r)
    sh(script, r, *COMMON, "--firewall", "--ssh-from", "192.0.2.0/24")
    assert "ttywall-firewall.service" in (r / "var/lib/ttywall-install/manifest").read_text()
    sh(script, r, "--uninstall", "--purge")
    assert snapshot(r) == before


def test_firewall_dry_run_changes_nothing(script, tmp_path):
    r = make_root(tmp_path)
    before = snapshot(r)
    out = sh(script, r, *COMMON, "--firewall", "--dry-run").stdout
    assert "ttywall-firewall.nft" in out
    assert snapshot(r) == before


def test_firewall_option_errors(script, tmp_path):
    r = make_root(tmp_path)
    assert sh(script, r, *COMMON, "--ssh-from", "192.0.2.0/24", check=False).returncode == 2
    assert sh(script, r, *COMMON, "--firewall", "--ssh-from", "bad net", check=False).returncode == 2
    assert sh(script, r, *COMMON, "--firewall", "--ssh-from", "192.0.2.0/24,,x", check=False).returncode == 2


def test_nft_accepts_the_generated_rules_when_available(script, tmp_path):
    nft = shutil.which("nft")
    if not nft:
        pytest.skip("nft not installed")
    r = make_root(tmp_path)
    sh(script, r, *COMMON, "--firewall", "--ssh-from", "192.0.2.0/24,2001:db8::/32")
    res = subprocess.run([nft, "-c", "-f", str(r / FW)], capture_output=True, text=True)
    if "Operation not permitted" in res.stderr:
        pytest.skip("nft needs privileges")
    assert res.returncode == 0, res.stderr


SERVICES = {"wpa_supplicant.service": "--keep-wifi", "bluetooth.service": "--keep-bluetooth",
            "avahi-daemon.service": "--keep-avahi", "avahi-daemon.socket": "--keep-avahi",
            "triggerhappy.service": "--keep-triggerhappy", "ModemManager.service": "--keep-modemmanager"}


def add_units(r, names):
    d = r / "lib/systemd/system"
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        (d / n).write_text("[Unit]\nDescription=x\n")


def add_link(r, name, state="up", wireless=False):
    d = r / "sys/class/net" / name
    (d / "device").mkdir(parents=True)
    if wireless:
        (d / "wireless").mkdir()
    (d / "operstate").write_text(state + "\n")


def test_services_masked_only_when_present_and_reversible(script, tmp_path):
    r = make_root(tmp_path)
    add_units(r, ["bluetooth.service", "avahi-daemon.service", "avahi-daemon.socket", "ModemManager.service"])
    before = snapshot(r)
    sh(script, r, *COMMON)
    for u in ("bluetooth.service", "avahi-daemon.service", "avahi-daemon.socket", "ModemManager.service"):
        assert os.readlink(r / "etc/systemd/system" / u) == "/dev/null"
    for u in ("wpa_supplicant.service", "triggerhappy.service", "hciuart.service"):
        assert not os.path.lexists(r / "etc/systemd/system" / u)
    st = sh(script, r, "--status").stdout
    assert "services            masked:" in st and "bluetooth.service" in st
    after = snapshot(r)
    assert sh(script, r, *COMMON).returncode == 0 and snapshot(r) == after
    sh(script, r, "--uninstall", "--purge")
    assert snapshot(r) == before


@pytest.mark.parametrize("unit,flag", list(SERVICES.items()))
def test_keep_flags_leave_services(script, tmp_path, unit, flag):
    r = make_root(tmp_path)
    add_units(r, list(SERVICES))
    add_link(r, "eth0")
    out = sh(script, r, *COMMON, flag).stdout
    assert flag in out
    assert not os.path.lexists(r / "etc/systemd/system" / unit)
    others = [u for u, f in SERVICES.items() if f != flag]
    assert all(os.path.islink(r / "etc/systemd/system" / u) for u in others)


def test_wifi_in_use_is_not_switched_off(script, tmp_path):
    r = make_root(tmp_path)
    add_units(r, ["wpa_supplicant.service"])
    add_link(r, "eth0")
    add_link(r, "wlan0", wireless=True)
    res = sh(script, r, *COMMON)
    assert not os.path.lexists(r / "etc/systemd/system/wpa_supplicant.service")
    assert "Wi-Fi is left on" in res.stdout + res.stderr


@pytest.mark.parametrize("eth", [None, "down"])
def test_wifi_kept_without_a_wired_link(script, tmp_path, eth):
    r = make_root(tmp_path)
    add_units(r, ["wpa_supplicant.service"])
    add_link(r, "wlan0", state="dormant", wireless=True)
    add_link(r, "lo0")
    shutil.rmtree(r / "sys/class/net/lo0/device")  # a link without a device (virtual) does not count as wired
    if eth:
        add_link(r, "eth0", state=eth)
    res = sh(script, r, *COMMON)
    assert not os.path.lexists(r / "etc/systemd/system/wpa_supplicant.service")
    assert "no wired link is up" in res.stdout + res.stderr


def test_wifi_masked_on_a_wired_display(script, tmp_path):
    r = make_root(tmp_path)
    add_units(r, ["wpa_supplicant.service"])
    add_link(r, "eth0")
    add_link(r, "wlan0", state="down", wireless=True)
    sh(script, r, *COMMON)
    assert os.readlink(r / "etc/systemd/system/wpa_supplicant.service") == "/dev/null"


def test_avahi_kept_for_a_local_server(script, tmp_path):
    r = make_root(tmp_path)
    add_units(r, ["avahi-daemon.service", "avahi-daemon.socket"])
    args = [a.replace("192.0.2.10", "ttywall.local") if a.startswith("https://") else a for a in COMMON]
    out = sh(script, r, *args).stdout
    assert "avahi is kept" in out
    assert not os.path.lexists(r / "etc/systemd/system/avahi-daemon.service")
    assert not os.path.lexists(r / "etc/systemd/system/avahi-daemon.socket")


def test_services_dry_run_changes_nothing(script, tmp_path):
    r = make_root(tmp_path)
    add_units(r, ["bluetooth.service"])
    before = snapshot(r)
    out = sh(script, r, *COMMON, "--dry-run").stdout
    assert "would mask bluetooth.service" in out and snapshot(r) == before


def test_usage_lists_the_hardening_options(script, tmp_path):
    h = sh(script, make_root(tmp_path), "--help").stdout
    for o in ("--firewall", "--ssh-from", "--keep-sleep", "--keep-lid-switch", "--keep-wifi", "--keep-bluetooth", "--keep-avahi",
              "--keep-triggerhappy", "--keep-modemmanager"):
        assert o in h


def test_firewall_follows_sshd_ports_and_mdns_server(script, tmp_path):
    r = make_root(tmp_path)
    (r / "etc/ssh/sshd_config.d").mkdir(parents=True)
    (r / "etc/ssh/sshd_config").write_text("# Port 2200\nPort 2222\n")
    (r / "etc/ssh/sshd_config.d/extra.conf").write_text("Port 22\n")
    sh(script, r, "--no-pair", "--no-packages", "--yes", "--server", "https://node1.local:8443", "--pin", PIN,
       "--firewall", "--ssh-from", "192.0.2.0/24")
    rules = (r / FW).read_text()
    assert "ip saddr { 192.0.2.0/24 } tcp dport { 2222, 22 } accept" in rules
    assert rules.count("udp dport 5353 accept") == 2
    r2 = make_root(tmp_path / "b")
    sh(script, r2, *COMMON, "--firewall")
    assert "5353" not in (r2 / FW).read_text()


def test_upgrade_without_firewall_warns_about_a_stale_server_port(script, tmp_path):
    r = make_root(tmp_path)
    sh(script, r, *COMMON, "--firewall")
    assert "does not allow" not in sh(script, r, *COMMON).stderr
    other = [a if a != SERVER else "https://192.0.2.10:9443" for a in COMMON]
    assert "does not allow the server's port 9443" in sh(script, r, *other).stderr


def test_ssh_from_rejects_a_name(script, tmp_path):
    r = make_root(tmp_path)
    assert sh(script, r, *COMMON, "--firewall", "--ssh-from", "192.0.2.0/24,abc", check=False).returncode == 2
    assert sh(script, r, *COMMON, "--firewall", "--ssh-from", "192.0.2.0/", check=False).returncode == 2


# ---- read-only root (overlay), issue #85

def _paired(root: Path) -> None:
    d = root / "var/lib/ttywall"
    d.mkdir(parents=True, exist_ok=True)
    (d / "credentials.json").write_text('{"api_key": "ttw_abc_secret"}\n')


def test_readonly_root_refused_without_a_mechanism(script, tmp_path):
    r = make_root(tmp_path, pi=False)
    res = sh(script, r, *COMMON, "--readonly-root", check=False)
    assert res.returncode == 3
    assert "overlayroot" in res.stderr
    assert not (r / "etc/ttywall").exists()  # refused before anything changed


def test_readonly_root_on_a_pi_uses_raspi_config(script, tmp_path):
    r = make_root(tmp_path)
    _paired(r)
    out = sh(script, r, *COMMON, "--readonly-root").stdout
    assert "raspi-config nonint enable_overlayfs" in out and "raspi-config nonint enable_bootro" in out
    assert "reboot" in out.lower()
    assert "overlay\traspi" in (r / "var/lib/ttywall-install/manifest").read_text()
    # dry run changes nothing and still shows the commands
    r2 = make_root(tmp_path / "b")
    before = snapshot(r2)
    d = sh(script, r2, *COMMON, "--readonly-root", "--dry-run").stdout
    assert "enable_overlayfs" in d and snapshot(r2) == before


def test_readonly_root_with_overlayroot_and_uninstall_restores(script, tmp_path):
    r = make_root(tmp_path, pi=False)
    (r / "etc/overlayroot.conf").write_text('overlayroot=""\n')
    (r / "etc/overlayroot.local.conf").write_text('overlayroot=""\n')
    _paired(r)
    sh(script, r, *COMMON, "--readonly-root")
    assert 'overlayroot="tmpfs:recurse=0"' in (r / "etc/overlayroot.local.conf").read_text()
    assert "at next boot        on" in sh(script, r, "--overlay", "status").stdout
    sh(script, r, "--overlay", "off")
    assert 'overlayroot=""' in (r / "etc/overlayroot.local.conf").read_text()
    assert "at next boot        off" in sh(script, r, "--overlay", "status").stdout
    sh(script, r, "--overlay", "on")
    sh(script, r, "--uninstall")
    assert (r / "etc/overlayroot.local.conf").read_text() == 'overlayroot=""\n'


def test_overlay_maintenance_on_a_pi(script, tmp_path):
    r = make_root(tmp_path)
    _paired(r)
    sh(script, r, *COMMON)
    off = sh(script, r, "--overlay", "off").stdout
    assert "disable_overlayfs" in off and "disable_bootro" in off
    assert sh(script, r, "--overlay", "on").stdout.count("raspi-config nonint enable_") == 2
    assert sh(script, r, "--overlay", "bogus", check=False).returncode == 2
    assert "read-only root" in sh(script, r, "--status").stdout


def test_changes_are_refused_while_the_overlay_is_active(script, tmp_path):
    r = make_root(tmp_path)
    _paired(r)
    sh(script, r, *COMMON)
    (r / "proc").mkdir()
    (r / "proc/mounts").write_text("overlayroot / overlay rw 0 0\n")
    for args in (["--upgrade"], ["--pair"], ["--uninstall"], [*COMMON]):
        res = sh(script, r, *args, check=False)
        assert res.returncode == 1 and "--overlay off" in res.stderr, args
    assert "active now" in sh(script, r, "--overlay", "status").stdout


def test_usage_lists_the_overlay_options(script, tmp_path):
    h = sh(script, make_root(tmp_path), "--help").stdout
    assert "--readonly-root" in h and "--overlay" in h


def test_readonly_root_with_no_pair_and_no_key_is_refused_first(script, tmp_path):
    r = make_root(tmp_path)
    before = snapshot(r)
    res = sh(script, r, *COMMON, "--readonly-root", "--no-pair", check=False)
    assert res.returncode == 2 and "paired" in res.stderr
    assert snapshot(r) == before


def test_overlay_off_while_active_on_a_pi(script, tmp_path):
    # raspi-config cannot change fstab under an active overlay: only cmdline.txt (boot partition) is switched
    r = make_root(tmp_path)
    _paired(r)
    sh(script, r, *COMMON)
    (r / "proc").mkdir()
    (r / "proc/mounts").write_text("overlayroot / overlay rw 0 0\n/dev/mmcblk0p1 /boot/firmware vfat ro,relatime 0 0\n")
    off = sh(script, r, "--overlay", "off").stdout
    assert "disable_overlayfs" in off and "disable_bootro" not in off and "once more" in off
    # after the reboot: no overlay, boot still read-only -> upgrade refuses, a second off makes it writable
    (r / "proc/mounts").write_text("/dev/mmcblk0p2 / ext4 rw 0 0\n/dev/mmcblk0p1 /boot/firmware vfat ro,relatime 0 0\n")
    st = sh(script, r, "--overlay", "status").stdout
    assert "not active now" in st and "read-only" in st
    res = sh(script, r, "--upgrade", check=False)
    assert res.returncode == 1 and "boot partition is read-only" in res.stderr
    assert "disable_bootro" in sh(script, r, "--overlay", "off").stdout


def test_overlay_on_while_active_but_switched_off_switches_it_back(script, tmp_path):
    r = make_root(tmp_path)
    _paired(r)
    sh(script, r, *COMMON)
    (r / "proc").mkdir()
    (r / "proc/mounts").write_text("overlayroot / overlay rw 0 0\n")
    on = sh(script, r, "--overlay", "on").stdout  # cmdline.txt has no overlayroot=: next boot would be off
    assert "enable_overlayfs" in on and "enable_bootro" not in on and "Already" not in on
    cmd = r / "boot/firmware/cmdline.txt"
    cmd.write_text(cmd.read_text().strip() + " overlayroot=tmpfs\n")
    assert "Already active" in sh(script, r, "--overlay", "on").stdout


def test_overlayroot_off_while_active_writes_the_real_root(script, tmp_path):
    r = make_root(tmp_path, pi=False)
    (r / "etc/overlayroot.conf").write_text('overlayroot=""\n')
    _paired(r)
    sh(script, r, *COMMON, "--readonly-root")
    (r / "proc").mkdir()
    (r / "proc/mounts").write_text("overlayroot / overlay rw 0 0\n")
    out = sh(script, r, "--overlay", "off").stdout
    assert "overlayroot-chroot" in out  # not the overlay's own /etc (lost at reboot)
    assert 'overlayroot="tmpfs:recurse=0"' in (r / "etc/overlayroot.local.conf").read_text()


def test_discover_and_auto_report_nothing_found(script, tmp_path):
    root = make_root(tmp_path)
    r = sh(script, root, "--discover", check=False)
    assert r.returncode in (3, 4) and "ttywall-client-install" in r.stderr
    r = sh(script, root, "--no-pair", "--no-packages", "--yes", "--server", "auto", "--dry-run", check=False)
    assert r.returncode in (3, 4)


# -- client updates (#279) ---------------------------------------------------------------------------------------

UPDATE_FILES = ("usr/local/sbin/ttywall-update", "etc/systemd/system/ttywall-update.service",
                "etc/systemd/system/ttywall-update.path", "etc/systemd/system/multi-user.target.wants/ttywall-update.path")


def _conf(root: Path) -> str:
    return (root / "etc/ttywall/client.conf").read_text()


def test_updates_are_off_by_default(script, tmp_path):
    r = make_root(tmp_path)
    out = sh(script, r, *COMMON).stdout
    assert "--allow-updates" in out
    assert not any(os.path.lexists(r / f) for f in UPDATE_FILES) and not (r / "var/lib/ttywall-update").exists()
    assert "update" not in _conf(r)
    assert "not allowed (--allow-updates)" in sh(script, r, "--status").stdout


def test_allow_updates_installs_the_helper_upgrade_keeps_it_no_updates_removes_it(script, tmp_path):
    r = make_root(tmp_path)
    out = sh(script, r, *COMMON, "--allow-updates")
    assert all(os.path.lexists(r / f) for f in UPDATE_FILES)
    assert (r / "usr/local/sbin/ttywall-update").read_text().rstrip("\n") == (REPO / "client/ttywall-update").read_text().rstrip("\n")
    assert os.access(r / "usr/local/sbin/ttywall-update", os.X_OK)
    assert "update = yes" in _conf(r) and "update_trust_server" not in _conf(r) and "TRUST" not in out.stderr
    unit = (r / "etc/systemd/system/ttywall-update.service").read_text()
    assert "ExecStart=/usr/local/sbin/ttywall-update\n" in unit  # no arguments
    assert "unchanged" in sh(script, r, "--upgrade", "--no-packages", "--no-pair").stdout
    assert all(os.path.lexists(r / f) for f in UPDATE_FILES)
    assert "TRUST THE SERVER" in sh(script, r, "--upgrade", "--no-packages", "--no-pair", "--update-trust-server").stderr
    assert "update_trust_server = yes" in _conf(r)
    assert "TRUSTS THE SERVER" in sh(script, r, "--status").stdout
    sh(script, r, "--upgrade", "--no-packages", "--no-pair", "--no-updates")
    assert not any(os.path.lexists(r / f) for f in UPDATE_FILES) and not (r / "var/lib/ttywall-update").exists()
    assert "update = no" in _conf(r) and "update_trust_server = no" in _conf(r)


def test_uninstall_after_allow_updates_restores_every_byte(script, tmp_path):
    r = make_root(tmp_path)
    before = snapshot(r)
    sh(script, r, *COMMON, "--allow-updates")
    (r / "var/lib/ttywall-update/status.json").write_text("{}")
    (r / "var/lib/ttywall-update/previous").write_text("x")
    sh(script, r, "--uninstall", "--purge")
    assert snapshot(r) == before


def test_upgrade_does_not_write_the_build_id_through_a_link(script, tmp_path):
    r = make_root(tmp_path)
    sh(script, r, *COMMON)
    victim = tmp_path / "victim"
    victim.write_text("keep")
    build = r / "var/lib/ttywall/build"
    build.unlink()
    build.symlink_to(victim)
    sh(script, r, "--upgrade", "--no-packages", "--no-pair")
    assert victim.read_text() == "keep" and not build.is_symlink()


# -- the install record and the ttywall user's directory (#877) ---------------------------------------------------

RECORD = "var/lib/ttywall-install/manifest"
OLD_RECORD = "var/lib/ttywall/install-manifest"


def _as_old_install(r: Path) -> None:
    """Put the record where 1.0.0 and 1.1.0 kept it (with the build line they wrote): an installed old device."""
    text = (r / RECORD).read_text()
    state = r / "var/lib/ttywall"
    text = "".join(ln for ln in text.splitlines(True) if "ttywall-install" not in ln)
    text += f"created\t{state}/build\n"
    (r / OLD_RECORD).write_text(text)
    shutil.rmtree(r / "var/lib/ttywall-install")


def test_the_record_is_outside_the_state_directory(script, tmp_path):
    r = make_root(tmp_path)
    res = sh(script, r, *COMMON, "--firewall", "--allow-updates")
    assert (r / RECORD).is_file() and not (r / OLD_RECORD).exists()
    assert (r / RECORD).parent.stat().st_mode & 0o777 == 0o700 and (r / RECORD).stat().st_mode & 0o777 == 0o600
    assert "ignored" not in res.stderr
    # every line an install writes is one the uninstall accepts
    out = sh(script, r, "--uninstall")
    assert "install record" not in out.stderr


@pytest.mark.parametrize("extra", [[], ["--firewall"], ["--allow-updates"], ["--rotate", "1"]])
@pytest.mark.parametrize("then", ["upgrade", "uninstall"])
def test_an_old_install_upgrades_and_uninstalls_byte_for_byte(script, tmp_path, extra, then):
    r = make_root(tmp_path)
    add_units(r, ["bluetooth.service"])
    before = snapshot(r)
    sh(script, r, *COMMON, *extra)
    _as_old_install(r)
    if then == "upgrade":
        res = sh(script, r, "--upgrade", "--no-pair", "--no-packages", "--yes")
        assert "moved      the install record" in res.stdout and "ignored" not in res.stderr
        assert (r / RECORD).is_file() and not (r / OLD_RECORD).exists()
    res = sh(script, r, "--uninstall", "--purge")
    assert "ignored" not in res.stderr
    assert snapshot(r) == before


def test_old_install_uninstall_without_purge_then_purge(script, tmp_path):
    r = make_root(tmp_path)
    before = snapshot(r)
    sh(script, r, *COMMON)
    _as_old_install(r)
    sh(script, r, "--uninstall")
    assert (r / RECORD).is_file() and (r / "etc/ttywall/client.conf").exists() and not (r / OLD_RECORD).exists()
    sh(script, r, "--uninstall", "--purge")
    assert snapshot(r) == before


def test_dry_run_of_an_old_install_changes_nothing(script, tmp_path):
    r = make_root(tmp_path)
    sh(script, r, *COMMON)
    _as_old_install(r)
    before = snapshot(r)
    assert "would remove" in sh(script, r, "--uninstall", "--purge", "--dry-run").stdout
    sh(script, r, "--upgrade", "--no-pair", "--no-packages", "--yes", "--dry-run")
    assert snapshot(r) == before


def _victims(r: Path) -> dict[str, Path]:
    (r / "home/node1/.ssh").mkdir(parents=True)
    out = {"file": r / "etc/shadow", "nested": r / "home/node1/.ssh/authorized_keys",
           "unit": r / "etc/systemd/system/ssh.service", "orig": r / "etc/sudoers"}
    for name, p in out.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"victim {name}\n")
    (r / "etc/sudoers.ttywall-orig").write_text("planted\n")
    (r / "etc/systemd/system/sshd-alias.service").symlink_to("/dev/null")
    return out


def _planted(r: Path) -> str:
    lines = [f"created\t{r}/etc/shadow", f"modified\t{r}/etc/sudoers", f"keep\t{r}/home/node1", f"keep\t{r}/etc",
             f"keep\t{r}", "keep\t/", f"keep\t{r}/var/lib/ttywall/../../../etc", f"created\t{r}/etc/ttywall/../shadow",
             f"created\t{r}/var/lib/ttywall/../../../etc/shadow", f"created\t{r}//etc/shadow", "created\t../../etc/shadow",
             f"link\t{r}/etc/systemd/system/sshd-alias.service", f"link\t{r}/etc/systemd/system/getty@tty1/../x.service",
             f"dir\t{r}/home/node1/.ssh", f"created\t{r}/home/node1/.ssh/authorized_keys", f"created\t{r}/etc/fstab",
             f"created\t{r}/boot/firmware/cmdline.txt", "user\troot", "user\tnode1", "getty-enabled\tssh.service",
             "overlay\tother", f"purge\t{r}/etc", f"created\t{r}/etc/shadow\textra", f"created\t\t{r}/etc/shadow",
             f"sha\t{r}/etc/shadow\tabc", "created\t*", f"created\t{r}/*", "rm -rf /", f"keep\t{r}/var/lib/ttywall\t{r}/etc"]
    return "\n".join(lines)  # no newline at the end: the last line counts too


@pytest.mark.parametrize("where", ["old", "new"])
@pytest.mark.parametrize("purge", [[], ["--purge"]])
def test_planted_record_lines_are_reported_and_never_acted_on(script, tmp_path, where, purge):
    r = make_root(tmp_path)
    victims = _victims(r)
    sh(script, r, *COMMON)
    if where == "old":
        _as_old_install(r)
        f = r / OLD_RECORD
    else:
        f = r / RECORD
    f.write_text(f.read_text() + _planted(r))
    fstab = (r / "etc/fstab").read_text()
    res = sh(script, r, "--uninstall", *purge)
    assert res.stderr.count("ignored a line") >= 20 and "lines ignored in all" in res.stderr
    for name, p in victims.items():
        assert p.read_text() == f"victim {name}\n"
    assert os.path.islink(r / "etc/systemd/system/sshd-alias.service")
    assert fstab != (r / "etc/fstab").read_text()  # restored, not deleted
    assert (r / "boot/firmware/cmdline.txt").exists() and not (r / "usr/local/bin/ttywall-tty").exists()
    if not purge:
        assert "/home/" not in (r / RECORD).read_text() and "shadow" not in (r / RECORD).read_text()


def test_record_that_is_a_link_is_not_read(script, tmp_path):
    r = make_root(tmp_path)
    secret = tmp_path / "secret"
    secret.write_text("root:hash-of-a-password\n")
    before = snapshot(r)
    sh(script, r, *COMMON)
    _as_old_install(r)
    (r / OLD_RECORD).unlink()
    (r / OLD_RECORD).symlink_to(secret)
    res = sh(script, r, "--uninstall", "--purge")
    assert "hash-of-a-password" not in res.stdout + res.stderr and "not a plain file" in res.stderr
    assert secret.read_text() == "root:hash-of-a-password\n"
    # the client and unit go anyway, and --purge deletes the key and configuration without a record of them
    assert not (r / "usr/local/bin/ttywall-tty").exists() and not (r / "var/lib/ttywall").exists()
    assert not (r / "etc/ttywall").exists() and snapshot(r) != before


def test_a_record_planted_after_the_move_is_dropped(script, tmp_path):
    r = make_root(tmp_path)
    victims = _victims(r)
    sh(script, r, *COMMON)
    (r / OLD_RECORD).write_text(f"created\t{r}/etc/default/console-setup\n")
    sh(script, r, "--upgrade", "--no-pair", "--no-packages", "--yes")
    assert not (r / OLD_RECORD).exists()
    sh(script, r, "--uninstall", "--purge")
    assert (r / "etc/default/console-setup").exists() and victims["file"].exists()


def test_links_planted_in_the_state_directory_are_never_followed(script, tmp_path):
    r = make_root(tmp_path)
    victim = tmp_path / "victim"
    victim.write_text('"pin": "\x1b]0;owned\x07"\n')
    state = r / "var/lib/ttywall"
    sh(script, r, *COMMON)
    _as_old_install(r)
    with (r / OLD_RECORD).open("a") as fh:
        fh.write(f"modified\t{state}/build\n")
    for name in ("build", "build.ttywall-orig", "credentials.json"):
        (state / name).unlink(missing_ok=True)
    (state / "build").symlink_to(victim)
    (state / "build.ttywall-orig").write_text("planted\n")
    (state / "credentials.json").symlink_to(victim)
    st = sh(script, r, "--status").stdout
    assert "owned" not in st and "\x1b" not in st and "installed build     unknown" in st
    sh(script, r, "--upgrade", "--no-pair", "--no-packages", "--yes")
    assert not (state / "build").is_symlink() and (state / "build").is_file()
    (state / "build").unlink()
    (state / "build").symlink_to(victim)
    sh(script, r, "--uninstall", "--purge")
    assert victim.read_text() == '"pin": "\x1b]0;owned\x07"\n' and not state.exists()


def test_purge_removes_links_and_not_their_targets(script, tmp_path):
    r = make_root(tmp_path)
    keep = tmp_path / "keep"
    (keep / "sub").mkdir(parents=True)
    (keep / "sub/f").write_text("x")
    sh(script, r, *COMMON)
    (r / "var/lib/ttywall/fonts").symlink_to(keep)
    (r / "var/lib/ttywall/deep").mkdir()
    (r / "var/lib/ttywall/deep/up").symlink_to("../../../../etc")
    sh(script, r, "--uninstall", "--purge")
    assert (keep / "sub/f").read_text() == "x" and (r / "etc/os-release").exists()
    assert not (r / "var/lib/ttywall").exists()


def test_a_record_directory_that_is_a_link_is_refused(script, tmp_path):
    r = make_root(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    (r / "var/lib").mkdir(parents=True)
    (r / "var/lib/ttywall-install").symlink_to(tmp_path / "elsewhere")
    res = sh(script, r, *COMMON, check=False)
    assert res.returncode == 1 and "is a link" in res.stderr and not list((tmp_path / "elsewhere").iterdir())


def test_another_console_is_unmasked_again(script, tmp_path):
    r = make_root(tmp_path)
    before = snapshot(r)
    sh(script, r, *COMMON, "--tty", "/dev/tty12")
    assert os.path.islink(r / "etc/systemd/system/getty@tty12.service")
    res = sh(script, r, "--uninstall", "--purge")
    assert "ignored" not in res.stderr and snapshot(r) == before
