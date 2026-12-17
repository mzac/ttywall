import pytest


def test_encode_layout(tt):
    assert tt.encode_frame("D", b"abc") == b"D\x00\x00\x00\x03abc"
    assert tt.encode_frame(b"R") == b"R\x00\x00\x00\x00"
    assert tt.encode_json("S", {"a": 1}) == b'S\x00\x00\x00\x07{"a":1}'


def test_encode_rejects_bad_type(tt):
    with pytest.raises(ValueError):
        tt.encode_frame("X")


def test_decoder_split_and_coalesced(tt):
    blob = tt.encode_frame("D", b"hello") + tt.encode_frame("H", b"{}") + tt.encode_frame("R")
    dec = tt.FrameDecoder()
    got = []
    for i in range(len(blob)):  # one byte at a time
        got += dec.feed(blob[i : i + 1])
    assert got == [(b"D", b"hello"), (b"H", b"{}"), (b"R", b"")]
    assert tt.FrameDecoder().feed(blob) == got


def test_decoder_errors(tt):
    with pytest.raises(tt.WireError):
        tt.FrameDecoder().feed(b"Z\x00\x00\x00\x00")
    with pytest.raises(tt.WireError):
        tt.FrameDecoder().feed(b"D\xff\xff\xff\xff")


def test_watchdog(tt):
    t = [100.0]
    wd = tt.FrameWatchdog(10.0, lambda: t[0])
    t[0] += 9.9
    assert not wd.expired()
    t[0] += 0.2
    assert wd.expired()
    wd.note_frame()
    assert not wd.expired() and wd.frames == 1
    t[0] += 10.5
    assert wd.expired()
    wd.reset()
    assert not wd.expired() and wd.frames == 0


def test_backoff(tt):
    assert [tt.backoff_delay(n) for n in range(1, 8)] == [1, 2, 5, 10, 10, 10, 10]


def test_ssh_argv(tt):
    s = tt.Settings(host="h.example.com", port=2222, user="desk-1", key="/k")
    a = tt.ssh_argv(s)
    assert a[0] == "ssh" and a[-2:] == ["desk-1@h.example.com", "ttywall"]
    for opt in ("ServerAliveInterval=5", "ServerAliveCountMax=2", "ConnectTimeout=5", "BatchMode=yes",
                "StrictHostKeyChecking=yes"):
        assert opt in a
    assert "-T" in a and "-s" in a


def test_conf_parse_and_cli_override(tt, tmp_path):
    f = tmp_path / "tty.conf"
    f.write_text('# c\nhost = example.com\nport=2200\nuser="desk-1"\ndisplay-id=desk-1\n')
    s = tt.load_settings(["--config", str(f), "--port", "2300", "--tty", "/dev/pts/9"])
    assert (s.host, s.port, s.user, s.tty, s.display_id) == ("example.com", 2300, "desk-1", "/dev/pts/9", "desk-1")


def test_render_disconnected(tt):
    info = tt.DisconnectInfo(server="example.com:2222", last_error="No route", last_frame=1e9, retry=3,
                             next_in=5, display_id="desk-1", ip="192.0.2.50", link="eth0 up", since=1e9)
    out = tt.render_disconnected(info, 1e9 + 125, 120, 40).decode()
    for needle in ("D I S C O N N E C T E D", "2 min 5 s ago", "No route", "retry    #3, next in 5 s", "desk-1"):
        assert needle in out
    small = tt.render_disconnected(info, 1e9, 120, 40, notice_only=True).decode()
    assert "disconnected since" in small and "D I S C" not in small


def test_render_identify(tt):
    out = tt.render_identify("desk-1", 120, 40).decode()
    assert "\u2588" in out
    assert tt.render_identify("a-very-long-display-id-name", 20, 10)  # falls back, no crash


def test_throttled_decode(tt):
    r = tt.read_throttled(lambda argv: "throttled=0x50005\n")
    assert r["under_voltage"] and r["throttled"] and r["under_voltage_seen"] and not r["freq_capped"]
    assert tt.read_throttled(lambda argv: "garbage") is None
