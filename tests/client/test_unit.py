"""The display client without a server: codec, WebSocket, watchdog, back-off, configuration, screens, files."""

from __future__ import annotations

import ast
import asyncio
import os
import re
import socket
import struct
import sys
from pathlib import Path

import pytest

CLIENT = Path(__file__).resolve().parents[2] / "client"


# -- frames
def test_frame_roundtrip_and_errors(tt):
    msg = tt.encode_frame("D", b"hello")
    assert msg == b"Dhello" and tt.split_frame(msg) == (b"D", b"hello")
    assert tt.split_frame(tt.encode_json("S", {"a": 1}))[0] == b"S"
    for bad in (b"", b"X", b"Xabc"):
        with pytest.raises(tt.WireError):
            tt.split_frame(bad)
    with pytest.raises(ValueError):
        tt.encode_frame("Z", b"")


def test_watchdog_counts_any_frame_and_expires():
    tt = sys.modules["ttywall_tty"]
    now = [100.0]
    wd = tt.FrameWatchdog(10.0, lambda: now[0])
    now[0] = 109.9
    assert not wd.expired()
    wd.note_frame()
    now[0] = 119.0
    assert not wd.expired() and wd.frames == 1
    now[0] = 119.95
    assert wd.expired()
    wd.reset()
    assert not wd.expired() and wd.frames == 0


def test_backoff_sequence(tt):
    assert [tt.backoff_delay(n) for n in range(0, 8)] == [1, 1, 2, 3, 5, 5, 5, 5]


# -- WebSocket
def reader_of(data: bytes):
    r = asyncio.StreamReader()
    r.feed_data(data)
    r.feed_eof()
    return r


class Sink:
    def __init__(self):
        self.data = b""
        self.transport = self

    def write(self, d):
        self.data += d

    async def drain(self):
        pass

    def abort(self):
        pass


def srv_frame(op, payload=b"", fin=True, rsv=0, masked=False):
    n = len(payload)
    b0 = (0x80 if fin else 0) | rsv | op
    if n < 126:
        h = bytes([b0, (0x80 if masked else 0) | n])
    elif n < 65536:
        h = bytes([b0, (0x80 if masked else 0) | 126]) + struct.pack(">H", n)
    else:
        h = bytes([b0, (0x80 if masked else 0) | 127]) + struct.pack(">Q", n)
    return h + (b"\0\0\0\0" if masked else b"") + payload


async def read(tt, data, **kw):
    ws = tt.WebSocket(reader_of(data), Sink(), **kw)
    return await ws.read_message(), ws


async def test_ws_reads_binary_fragments_and_answers_ping(tt):
    data = srv_frame(9, b"p") + srv_frame(2, b"ab", fin=False) + srv_frame(10) + srv_frame(0, b"cd", fin=False) + srv_frame(0, b"ef")
    msg, ws = await read(tt, data)
    assert msg == b"abcdef"
    assert ws.writer.data[0] == 0x8A  # pong, masked, with our payload
    assert ws.writer.data[1] & 0x80


async def test_ws_extended_lengths(tt):
    big = os.urandom(70000)
    msg, _ = await read(tt, srv_frame(2, big))
    assert msg == big
    msg, _ = await read(tt, srv_frame(2, b"x" * 300))
    assert len(msg) == 300


@pytest.mark.parametrize("data, why", [
    (srv_frame(2, b"x", masked=True), "masked"),
    (srv_frame(2, b"x", rsv=0x40), "reserved"),
    (srv_frame(1, b"text"), "text"),
    (srv_frame(0, b"x"), "continuation"),
    (srv_frame(2, b"a", fin=False) + srv_frame(2, b"b"), "inside"),
    (srv_frame(9, b"x" * 200), "control"),
    (srv_frame(9, b"x", fin=False), "control"),
    (srv_frame(3, b"x"), "opcode"),
])
async def test_ws_protocol_violations(tt, data, why):
    with pytest.raises(tt.WsError):
        await read(tt, data)


async def test_ws_oversized_message_refused_before_it_is_read(tt):
    data = srv_frame(2, b"x" * 100)
    with pytest.raises(tt.WsError, match="too large"):
        await read(tt, data, max_message=50)
    # a fragmented message adds up
    data = srv_frame(2, b"x" * 40, fin=False) + srv_frame(0, b"x" * 40)
    with pytest.raises(tt.WsError, match="too large"):
        await read(tt, data, max_message=50)


async def test_ws_close_and_truncation(tt):
    with pytest.raises(tt.WsClosed) as e:
        await read(tt, srv_frame(8, struct.pack(">H", 4401) + b"revoked"))
    assert e.value.code == 4401 and e.value.reason == "revoked"
    with pytest.raises(tt.WsClosed):
        await read(tt, srv_frame(2, b"abcdef")[:4])


def test_client_frames_are_masked(tt):
    f = tt.ws_frame(2, b"hi", mask=b"\x01\x02\x03\x04")
    assert f[1] & 0x80 and f[2:6] == b"\x01\x02\x03\x04" and f[6:] == bytes([ord("h") ^ 1, ord("i") ^ 2])
    assert tt.ws_frame(2, b"x")[2:6] != tt.ws_frame(2, b"x")[2:6]  # a fresh mask each time
    assert tt.ws_accept_value("dGhlIHNhbXBsZSBub25jZQ==") == "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="  # RFC 6455 section 1.3


# -- configuration
def test_parse_conf_and_pins(tt):
    c = tt.parse_conf('# c\nserver = https://192.0.2.10:8443\npin="sha256:' + "a" * 64 + '"\nblank-method = black\nbad line\n')
    assert c == {"server": "https://192.0.2.10:8443", "pin": "sha256:" + "a" * 64, "blank_method": "black"}
    assert tt.normalize_pin("A" * 64) == "sha256:" + "a" * 64
    with pytest.raises(ValueError):
        tt.normalize_pin("sha256:12")


def test_settings_precedence_flags_win(tt, tmp_path):
    f = tmp_path / "c.conf"
    f.write_text("server = https://192.0.2.10:8443\ntty = /dev/tty2\ndim_after = 60\n")
    s, _ = tt.load_settings(["--config", str(f), "--tty", "/dev/tty9"])
    assert s.server == "https://192.0.2.10:8443" and s.tty == "/dev/tty9" and s.dim_after == 60
    with pytest.raises(SystemExit):
        tt.load_settings(["--config", str(tmp_path / "none")])  # no server
    with pytest.raises(SystemExit):
        tt.load_settings(["--config", str(f), "--pin", "nonsense"])


def test_parse_server(tt):
    t = tt.parse_server("https://192.0.2.10:8443/")
    assert (t.scheme, t.host, t.port, t.secure) == ("https", "192.0.2.10", 8443, True)
    assert tt.parse_server("https://example.com").port == 443
    assert tt.parse_server("https://[2001:db8::1]:8443").host_header == "[2001:db8::1]:8443"
    for bad in ("ssh://x", "example.com:8443", "https://"):
        with pytest.raises(ValueError):
            tt.parse_server(bad)


def test_credentials_are_written_0600_atomically(tt, tmp_path):
    c = tt.Credentials(api_key="ttw_" + "0" * 8 + "_" + "A" * 43, key_id="0" * 8, name="desk-1")
    tt.save_credentials(str(tmp_path / "s"), c)
    p = tmp_path / "s" / "credentials.json"
    assert oct(p.stat().st_mode & 0o777) == "0o600"
    assert tt.load_credentials(str(tmp_path / "s")).api_key == c.api_key
    assert tt.load_credentials(str(tmp_path / "other")).api_key == ""
    p.write_text("{not json")
    assert tt.load_credentials(str(tmp_path / "s")).api_key == ""  # a damaged file means "not paired", not a crash


# -- screens
def plain(b: bytes) -> str:
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", b.decode())


def test_screens_fit_and_never_carry_control_characters(tt):
    evil = "x\x1b[31m\x07\r\ny"
    for cols, rows in ((80, 24), (40, 12), (240, 67)):
        for out in (tt.render_connecting(cols, rows), tt.render_identify(evil, cols, rows),
                    tt.render_notice("T", [evil, "b"], cols, rows),
                    tt.render_pairing("ABCD-EFGH", "https://192.0.2.10:8443", "ab" * 32, cols, rows, evil)):
            text = out.decode()
            assert "\x07" not in text and "\r" not in text and "31mxy" not in text.replace("\x1b[", "")
            assert "\x1b[31m" not in text
    assert "DISCONNECTED" in plain(tt.render_disconnected(tt.DisconnectInfo(since=0.0), 5.0, 80, 24)).replace(" ", "")


def test_read_throttled_decodes_flags_and_never_raises(tt):
    r = tt.read_throttled(lambda argv: "throttled=0x50005\n")
    assert r["under_voltage"] and r["throttled"] and r["under_voltage_seen"] and not r["freq_capped"]
    assert tt.read_throttled(lambda argv: "garbage") is None

    def boom(argv):
        raise FileNotFoundError

    assert tt.read_throttled(boom) is None


# -- the file itself
def test_client_is_standard_library_only_and_old_python_safe():
    src = (CLIENT / "ttywall-tty").read_text()
    tree = ast.parse(src)
    mods = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods |= {a.name.split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom) and n.level == 0:
            mods.add(n.module.split(".")[0])
        assert not isinstance(n, ast.Match), "match needs Python 3.10"
    assert mods <= set(sys.stdlib_module_names), mods - set(sys.stdlib_module_names)
    assert "asyncio.timeout(" not in src and "from __future__ import annotations" in src
    assert os.access(CLIENT / "ttywall-tty", os.X_OK)
    ast.parse(src, feature_version=(3, 9))


def test_unit_file_fields():
    unit = (CLIENT / "ttywall-display.service").read_text()
    for line in ("ExecStart=/usr/local/bin/ttywall-tty --config /etc/ttywall/client.conf", "Conflicts=getty@tty1.service",
                 "TTYPath=/dev/tty1", "User=ttywall", "StateDirectory=ttywall", "StateDirectoryMode=0700",
                 "WatchdogSec=30", "Restart=always", "NoNewPrivileges=yes", "ProtectSystem=strict"):
        assert line in unit, line
    assert "ssh" not in unit.lower()


def test_read_health_from_proc_files(tt, tmp_path):
    (tmp_path / "stat").write_text("cpu  100 0 100 700 100 0 0 0 0 0\ncpu0 1 1 1 1\n")
    (tmp_path / "loadavg").write_text("0.52 0.40 0.30 1/200 999\n")
    (tmp_path / "meminfo").write_text("MemTotal:       1000000 kB\nMemFree: 1 kB\nMemAvailable:    250000 kB\n")
    (tmp_path / "uptime").write_text("12345.67 9999.0\n")
    first, cpu = tt.read_health(None, str(tmp_path), str(tmp_path))
    assert "cpu_pct" not in first  # needs two readings
    assert first["load1"] == 0.52 and first["mem_pct"] == 75.0 and first["host_uptime"] == 12345
    assert 0 <= first["disk_pct"] <= 100 and first["cores"] >= 1
    (tmp_path / "stat").write_text("cpu  200 0 200 800 100 0 0 0 0 0\n")  # +200 busy, +100 idle
    second, _ = tt.read_health(cpu, str(tmp_path), str(tmp_path))
    assert second["cpu_pct"] == pytest.approx(66.7, abs=0.1)


def test_read_health_never_raises_and_leaves_out_what_it_cannot_read(tt, tmp_path):
    out, cpu = tt.read_health(None, str(tmp_path / "missing"), str(tmp_path / "nodir"))
    out.pop("cores", None)  # os.cpu_count(), not read from /proc
    assert out == {} and cpu is None
    (tmp_path / "meminfo").write_text("garbage")
    (tmp_path / "loadavg").write_text("x")
    out, _ = tt.read_health(None, str(tmp_path), str(tmp_path / "nodir"))
    out.pop("cores", None)
    assert out == {}


def test_report_health_off_sends_no_health(tt, tmp_path, monkeypatch):
    f = tmp_path / "c.conf"
    f.write_text("server = https://192.0.2.10:8443\nreport_health = no\n")
    s, _ = tt.load_settings(["--config", str(f)])
    assert s.report_health is False
    assert tt.load_settings(["--config", str(f), "--report-health", "yes"])[0].report_health is True
    monkeypatch.setattr(tt, "read_temp", lambda *a: 50.0)
    monkeypatch.setattr(tt, "read_throttled", lambda *a: {"raw": "0x1"})
    keys = ("temp_c", "throttled", "cpu_pct", "mem_pct", "disk_pct", "load1", "cores", "host_uptime")
    pty = tmp_path / "tty"
    pty.write_text("")
    c = tt.Client(s, tt.Tty(str(pty), "black"))
    assert not any(k in c.status() for k in keys)
    s.report_health = True
    st = c.status()
    assert st["temp_c"] == 50.0 and st["throttled"] == 1 and st["cores"] >= 1


def test_identity_reports_the_file_hash_and_the_installers_build_id(tt, tmp_path, monkeypatch):
    import hashlib

    sha = hashlib.sha256((CLIENT / "ttywall-tty").read_bytes()).hexdigest()
    (tmp_path / "build").write_text(f"0.2.0+{sha[:12]}\n")
    monkeypatch.setattr(tt, "_IDENT", None)
    assert tt.identity(str(tmp_path)) == {"sha256": sha, "build": f"0.2.0+{sha[:12]}"}
    monkeypatch.setattr(tt, "_IDENT", None)
    (tmp_path / "build").write_text("0.2.0+0123456789ab\n")   # of another file: the client was updated since (#279)
    assert tt.identity(str(tmp_path)) == {"sha256": sha, "build": f"{tt.VERSION}+{sha[:12]}"}
    monkeypatch.setattr(tt, "_IDENT", None)
    (tmp_path / "build").write_text("<b>\n")   # not a build id: left out
    assert "build" not in tt.identity(str(tmp_path))
    monkeypatch.setattr(tt, "_IDENT", None)
    assert "build" not in tt.identity(str(tmp_path / "none"))
    monkeypatch.setattr(tt, "_IDENT", None)


def test_net_checks_and_disconnected_lines(tt, tmp_path, monkeypatch):
    assert tt.clock_synced(str(tmp_path)) is True  # the flag exists
    route = tmp_path / "route"
    route.write_text("Iface\tDestination\tGateway\tFlags\n"
                     "eth0\t00000000\t010200C0\t0003\n")
    assert tt.default_gateway(str(route)) == "192.0.2.1"
    assert tt.default_gateway(str(tmp_path / "none")) == ""
    assert tt.gateway_ok("") is None
    assert tt.dns_ok("192.0.2.1") is None and tt.dns_ok("") is None
    def no_dns(*a, **k):
        raise socket.gaierror("no name")
    monkeypatch.setattr(tt.socket, "getaddrinfo", no_dns)  # no real lookup in tests
    assert tt.dns_ok("ttywall.example.com") is False
    info = tt.DisconnectInfo(since=0.0, net={"clock": False, "gateway": True, "dns": False})
    text = plain(tt.render_disconnected(info, 5.0, 100, 30))
    assert "clock not synchronised" in text and "gateway ok" in text and "dns FAILED" in text
    assert "1970" not in text
    ok = plain(tt.render_disconnected(tt.DisconnectInfo(since=0.0, net={"clock": True}), 5.0, 100, 30))
    assert "1970" in ok and "network" not in ok
    for cols, rows in ((40, 8), (160, 45), (240, 67)):  # text stays inside the screen
        out = tt.render_disconnected(info, 5.0, cols, rows).decode()
        for m in re.finditer(r"\x1b\[(\d+);(\d+)H([^\x1b]*)", out):
            r, c, txt = int(m.group(1)), int(m.group(2)), m.group(3)
            assert 1 <= r <= rows and c >= 1 and c - 1 + len(txt) <= cols


def test_gateway_neighbour_fallback_and_link_detail(tt, tmp_path, monkeypatch):
    arp = tmp_path / "arp"
    arp.write_text("IP address  HW type  Flags  HW address  Mask  Device\n"
                   "192.0.2.1  0x1  0x2  02:00:00:00:00:01  *  eth0\n"
                   "192.0.2.9  0x1  0x0  00:00:00:00:00:00  *  eth0\n")
    assert tt.neighbour_reachable("192.0.2.1", str(arp)) is True
    assert tt.neighbour_reachable("192.0.2.9", str(arp)) is False
    assert tt.neighbour_reachable("192.0.2.1", str(tmp_path / "none")) is False

    def drop(*a, **k):
        raise socket.timeout("dropped")
    monkeypatch.setattr(tt.socket, "create_connection", drop)
    assert tt.gateway_ok("192.0.2.1", arp=str(arp)) is True
    assert tt.gateway_ok("192.0.2.9", arp=str(arp)) is False

    net = tmp_path / "net"
    noroute = str(tmp_path / "none")
    for name, extra in (("lo", None), ("docker0", None), ("eth0", "1000"), ("wlan0", None)):
        (net / name).mkdir(parents=True)
        (net / name / "operstate").write_text("down\n" if name in ("lo", "wlan0") else "up\n")
        if name in ("eth0", "wlan0"):
            (net / name / "device").mkdir()
        if extra:
            (net / name / "speed").write_text(extra + "\n")
    # docker0 sorts first but is a bridge: the physical interface is taken
    assert tt.link_state(str(net), noroute) == "eth0 up, ethernet 1000 Mb/s"
    route = tmp_path / "route"
    route.write_text("Iface\tDestination\tGateway\tFlags\n"
                     "docker0\t00000000\t010200C0\t0003\n")
    assert tt.default_route_iface(str(route)) == "docker0"
    assert tt.link_state(str(net), str(route)) == "docker0 up"  # the default route's interface wins
    (net / "eth0" / "operstate").write_text("down\n")
    (net / "docker0" / "operstate").write_text("down\n")
    (net / "wlan0" / "operstate").write_text("up\n")
    (net / "wlan0" / "wireless").mkdir()
    assert tt.link_state(str(net), noroute) == "wlan0 up, wifi"
    (net / "wlan0" / "operstate").write_text("down\n")
    assert tt.link_state(str(net), noroute) == "no link"


def test_ioctl_blank_pokes_before_blanking(monkeypatch):
    """#380: after a restart the kernel may think the console is still blanked while the output is lit;
    unblanking first makes 'blank now' power the monitor down again."""
    tt = sys.modules["ttywall_tty"]
    calls = []
    monkeypatch.setattr(tt.fcntl, "ioctl", lambda fd, req, arg: calls.append(bytes(arg)))
    t = tt.Tty.__new__(tt.Tty)
    t.fd, t.owned, t.blank_method = 99, True, "ioctl"
    assert t.set_screen(False) == "ioctl"
    assert calls == [bytes([10, 3]), bytes([4]), bytes([14])]
    calls.clear()
    assert t.set_screen(True) == "ioctl"
    assert calls == [bytes([4])]


def test_rotate_setting_and_apply(tt, tmp_path):
    f = tmp_path / "c.conf"
    f.write_text("server = https://192.0.2.10:8443\nrotate = 90\n")
    s, _ = tt.load_settings(["--config", str(f)])
    assert s.rotate == 1
    f.write_text("server = https://192.0.2.10:8443\n")
    assert tt.load_settings(["--config", str(f)])[0].rotate is None
    f.write_text("server = https://192.0.2.10:8443\nrotate = 5\n")
    with pytest.raises(SystemExit):
        tt.load_settings(["--config", str(f)])
    # --apply-rotate needs no server and writes rotate_all; without a rotate key it writes nothing
    sysfs = tmp_path / "rotate_all"
    f.write_text("rotate = 3\n")
    s, a = tt.load_settings(["--config", str(f), "--apply-rotate"])
    assert a.apply_rotate and tt.apply_rotate(s, str(sysfs)) == 0 and sysfs.read_text() == "3"
    sysfs.unlink()
    f.write_text("tty = /dev/tty1\n")
    s, _ = tt.load_settings(["--config", str(f), "--apply-rotate"])
    tt.apply_rotate(s, str(sysfs))
    assert not sysfs.exists()
    s.rotate = 2
    assert tt.apply_rotate(s, str(tmp_path / "no" / "such")) == 0    # never fatal


def test_console_rotation_reads_sysfs(tt, tmp_path):
    p = tmp_path / "rotate"
    assert tt.console_rotation(str(p)) == 0
    p.write_text("1\n")
    assert tt.console_rotation(str(p)) == 1
    p.write_text("junk")
    assert tt.console_rotation(str(p)) == 0


def test_unit_applies_rotation_as_root():
    unit = (CLIENT / "ttywall-display.service").read_text()
    assert "ExecStartPre=-+/usr/local/bin/ttywall-tty --config /etc/ttywall/client.conf --apply-rotate" in unit


def test_read_health_extra_from_files(tt, tmp_path):
    proc, sysd = tmp_path / "proc", tmp_path / "sys"
    (proc / "net").mkdir(parents=True)
    (proc / "sys/kernel").mkdir(parents=True)
    (proc / "loadavg").write_text("0.50 0.75 1.25 1/100 5\n")
    (proc / "meminfo").write_text("MemTotal: 2048000 kB\nMemAvailable: 1024000 kB\nSwapTotal: 102400 kB\nSwapFree: 51200 kB\n")
    (proc / "net/wireless").write_text("hdr\nhdr\n wlan0: 0000   60.  -52.  -256 0 0 0 0 0 0\n")
    (proc / "net/route").write_text("Iface\tDestination\tGateway\tFlags\nwlan0\t00000000\t0102A8C0\t0003\n")
    (proc / "sys/kernel/osrelease").write_text("6.1.0\n")
    (proc / "device-tree").mkdir()
    (proc / "device-tree/model").write_text("Raspberry Pi 4 Model B\0")
    (sysd / "devices/system/cpu/cpu0/cpufreq").mkdir(parents=True)
    (sysd / "devices/system/cpu/cpu0/cpufreq/scaling_cur_freq").write_text("1500000\n")
    root = tmp_path / "root"
    (root / "etc").mkdir(parents=True)
    (root / "etc/os-release").write_text('PRETTY_NAME="Example OS 1"\n')
    h = tt.read_health_extra(str(proc), str(sysd), str(root), ip="192.0.2.7", throttled=0x10001)
    assert h["load5"] == 0.75 and h["load15"] == 1.25
    assert h["mem_total_mb"] == 2000 and h["mem_used_mb"] == 1000 and h["swap_used_mb"] == 50
    assert h["wifi_dbm"] == -52 and h["arm_mhz"] == 1500 and h["iface"] == "wlan0" and h["ip"] == "192.0.2.7"
    assert h["model"] == "Raspberry Pi 4 Model B" and h["kernel"] == "6.1.0" and h["os"] == "Example OS 1"
    assert h["under_voltage_seen"] is True and h["version"] == tt.VERSION
    assert tt.read_health_extra(str(tmp_path / "none"), str(tmp_path / "none"), str(tmp_path / "none")) == {"version": tt.VERSION}


def test_read_temp_max_takes_the_hottest_zone(tt, tmp_path):
    for i, v in enumerate(("41000", "67500", "junk")):
        (tmp_path / f"thermal_zone{i}").mkdir()
        (tmp_path / f"thermal_zone{i}/temp").write_text(v)
    assert tt.read_temp_max(str(tmp_path)) == 67.5
    assert tt.read_temp_max(str(tmp_path / "none")) is None


NODE_EXPORTER = """# HELP x y
node_load1 0.5
node_load5 0.4
node_load15 0.3
node_memory_MemTotal_bytes 4.194304e+09
node_memory_MemAvailable_bytes 1.048576e+09
node_memory_SwapTotal_bytes 0
node_filesystem_size_bytes{device="/dev/sda1",mountpoint="/"} 1e+10
node_filesystem_avail_bytes{device="/dev/sda1",mountpoint="/"} 4e+09
node_filesystem_size_bytes{device="tmpfs",mountpoint="/run"} 1e+6
node_boot_time_seconds 1000
node_time_seconds 4600
node_hwmon_temp_celsius{chip="x",sensor="temp1"} 51.5
node_hwmon_temp_celsius{chip="y",sensor="temp1"} 60
node_cpu_seconds_total{cpu="0",mode="idle"} %d
node_cpu_seconds_total{cpu="0",mode="user"} %d
node_cpu_seconds_total{cpu="1",mode="idle"} %d
node_cpu_seconds_total{cpu="1",mode="user"} %d
"""


def test_node_exporter_values_and_loopback_only(tt):
    flat, extra, cpu = tt.parse_node_exporter(NODE_EXPORTER % (100, 10, 100, 10))
    assert flat["load1"] == 0.5 and flat["mem_pct"] == 75.0 and flat["disk_pct"] == 60.0
    assert flat["host_uptime"] == 3600 and flat["temp_c"] == 60 and flat["cores"] == 2 and "cpu_pct" not in flat
    assert extra["load15"] == 0.3 and extra["mem_total_mb"] == 4000 and extra["disk_total_mb"] == 9536
    assert "swap_total_mb" not in extra
    flat, _, _ = tt.parse_node_exporter(NODE_EXPORTER % (150, 60, 150, 60), cpu)
    assert flat["cpu_pct"] == 50.0
    assert tt.check_node_exporter_url("http://127.0.0.1:9100/metrics")
    for bad in ("http://192.0.2.5:9100/metrics", "file:///etc/passwd", "http://localhost.example.com/"):
        with pytest.raises(ValueError):
            tt.check_node_exporter_url(bad)


def test_node_exporter_fetch_reads_loopback_and_refuses_redirects(tt, monkeypatch):
    import http.server
    import threading

    body = (NODE_EXPORTER % (100, 10, 100, 10)).encode()

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path == "/moved":
                self.send_response(302)
                self.send_header("Location", "http://192.0.2.5/metrics")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("http_proxy", "http://192.0.2.9:3128")  # never used for the loopback page
    try:
        port = srv.server_address[1]
        flat, extra, cpu = tt.fetch_node_exporter(f"http://127.0.0.1:{port}/metrics", None)
        assert flat["load1"] == 0.5 and cpu is not None
        with pytest.raises(Exception):
            tt.fetch_node_exporter(f"http://127.0.0.1:{port}/moved", None)
    finally:
        srv.shutdown()


# -- reconnect after a server restart (#657): fake clock, no real waiting
def _reconnect_run(tt, tmp_path, monkeypatch, back_at):
    """Simulate the client's wait loop; the server's port answers from `back_at` seconds. Returns when it retried."""
    s, _ = tt.load_settings(["--server", "https://192.0.2.10:8443", "--tty", str(tmp_path / "tty")])
    (tmp_path / "tty").write_text("")
    now = [0.0]
    probes = []

    async def probe(target):
        probes.append(now[0])
        return now[0] >= back_at

    c = tt.Client(s, tt.Tty(str(tmp_path / "tty"), "black"), probes=False, clock=lambda: now[0], tcp_probe=probe)

    async def fake_sleep(seconds):
        now[0] += seconds

    async def no_draw(data):
        pass

    monkeypatch.setattr(c, "_sleep", fake_sleep)
    monkeypatch.setattr(c, "_draw", no_draw)
    monkeypatch.setattr(tt, "sd_notify", lambda *a: None)

    async def go():
        attempt = 0
        while True:
            attempt += 1
            await c.disconnected(tt.backoff_delay(attempt))
            if now[0] >= back_at:
                return now[0], probes
    return asyncio.run(go())


@pytest.mark.parametrize("back_at", [7, 12, 30])
def test_server_back_is_reconnected_within_the_target(tt, tmp_path, monkeypatch, back_at):
    t, probes = _reconnect_run(tt, tmp_path, monkeypatch, back_at)
    assert back_at <= t <= back_at + 1.01 and t - back_at < 10
    assert all(b - a >= 1.0 for a, b in zip(probes, probes[1:]))   # one probe a second at most: no tight loop


def test_wait_never_exceeds_five_seconds(tt):
    assert max(tt.backoff_delay(n) for n in range(1, 40)) == 5


def test_port_that_answers_all_along_does_not_shorten_the_wait(tt, tmp_path, monkeypatch):
    """A reverse proxy in front, or a server that refuses this display: the port answers, but the full wait runs."""
    s, _ = tt.load_settings(["--server", "https://192.0.2.10:8443", "--tty", str(tmp_path / "tty")])
    (tmp_path / "tty").write_text("")
    now = [0.0]
    up = [True]

    async def probe(target):
        return up[0]

    c = tt.Client(s, tt.Tty(str(tmp_path / "tty"), "black"), probes=False, clock=lambda: now[0], tcp_probe=probe)

    async def fake_sleep(seconds):
        now[0] += seconds

    async def no_draw(data):
        pass

    monkeypatch.setattr(c, "_sleep", fake_sleep)
    monkeypatch.setattr(c, "_draw", no_draw)
    monkeypatch.setattr(tt, "sd_notify", lambda *a: None)
    asyncio.run(c.disconnected(5))
    assert now[0] == 5
    up[0] = False                      # port closes during the next wait, then answers again: retried at once
    asyncio.run(c.disconnected(5))
    assert now[0] == 10
    up[0] = True
    asyncio.run(c.disconnected(5))
    assert now[0] == 11
