"""Clock skew against the heartbeat round trip, and the client's time service (#391)."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import math
import os
import socket
import struct
import threading
import time
from pathlib import Path

import pytest

from ttywall.transport import displayws
from ttywall.transport.displayws import DisplaySession, _clean_net, _clean_status, _round_trip

ROOT = Path(__file__).resolve().parents[2]


def _client():
    loader = importlib.machinery.SourceFileLoader("ttywall_tty_391", str(ROOT / "client" / "ttywall-tty"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    import sys
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    return mod


def test_round_trip_from_the_echo():
    assert abs(_round_trip({"t": 100.0, "held": 0.5}, 101.3) - 0.8) < 1e-9
    assert _round_trip({"t": 100.0, "held": -5.0}, 101.3) is None   # a negative hold time is not credible
    assert _round_trip(None, 100.0) is None            # an older client
    assert _round_trip({"t": 100.0, "held": 0.0}, 99.0) is None    # from the future
    assert _round_trip({"t": 100.0, "held": 0.0}, 400.0) is None   # a minute old


def test_clean_status_checks_the_echo():
    assert _clean_status({"hb": {"t": 1.0, "held": 0.2}})["hb"] == {"t": 1.0, "held": 0.2}
    assert "hb" not in _clean_status({"hb": {"t": "x", "held": 0.2}})
    assert "hb" not in _clean_status({"hb": 5})
    assert "rtt_ms" not in _clean_status({"rtt_ms": 5})


def test_clean_net_clock_source():
    n = _clean_net({"clock": True, "clock_source": "chrony", "clock_synced_ago": 30})
    assert n == {"clock": True, "clock_source": "chrony", "clock_synced_ago": 30}
    assert _clean_net({"clock_source": 3, "clock_synced_ago": -1}) is None


def test_client_clock_source(tmp_path):
    c = _client()
    assert c.clock_source(str(tmp_path)) == {}
    (tmp_path / "run/chrony").mkdir(parents=True)
    (tmp_path / "run/chrony/chronyd.pid").write_text("1")
    assert c.clock_source(str(tmp_path)) == {"source": "chrony"}
    ts = tmp_path / "run/systemd/timesync"
    ts.mkdir(parents=True)
    f = ts / "synchronized"
    f.write_text("")
    os.utime(f, (time.time() - 120, time.time() - 120))
    r = c.clock_source(str(tmp_path))
    assert r["source"] == "systemd-timesyncd" and 119 <= r["synced_ago"] <= 125


def test_clean_net_clock_offset():
    assert _clean_net({"clock_offset_ms": -0.12345}) == {"clock_offset_ms": -0.123}
    for bad in ("1", True, float("nan"), float("inf"), 1e12):
        assert _clean_net({"clock_offset_ms": bad}) is None


def _serve(answer):
    """A one-shot UDP service on localhost: ``answer(request)`` -> packets."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    s.settimeout(5)

    def run():
        with s:
            req, peer = s.recvfrom(4096)
            for pkt in answer(req):
                s.sendto(pkt, peer)
    threading.Thread(target=run, daemon=True).start()
    return s.getsockname()


def _tracking_reply(req, leap=0, ref=1000.0, correction=0.0015):
    assert len(req) == 104 and req[:2] == b"\x06\x01" and req[4:6] == b"\x00\x21"
    exp = math.frexp(correction)[1] + 1 if correction else 0    # chrony's float: value = coef * 2**(exp - 25)
    coef = round(correction * 2.0 ** (25 - exp))
    packed = ((exp & 0x7F) << 25) | (coef & 0x1FFFFFF)
    head = struct.pack(">BBBBHHH6xIII", 6, 2, 0, 0, 33, 5, 0, struct.unpack_from(">I", req, 8)[0], 0, 0)
    data = bytes(24) + struct.pack(">HHIIII", 3, leap, 0, int(ref), 0, packed) + bytes(32)
    return [head + data]


@pytest.mark.parametrize("correction", [0.0015, -0.25, 0.0, -1e-7])
def test_client_chrony_tracking(correction):
    c = _client()
    addr = _serve(lambda r: _tracking_reply(r, correction=correction))
    got = c.chrony_tracking(addr, now=1060.0)
    assert got["synced_ago"] == 60 and got["offset_ms"] == pytest.approx(correction * 1000, abs=0.001)
    assert correction != -1e-7 or str(got["offset_ms"]) == "0.0"


def test_client_chrony_unsynchronised_or_absent():
    c = _client()
    assert c.chrony_tracking(_serve(lambda r: _tracking_reply(r, leap=3))) == {}
    assert c.chrony_tracking(_serve(lambda r: [b"nonsense"]), timeout=0.2) is None
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    assert c.chrony_tracking(("127.0.0.1", port), timeout=0.2) is None


def _ntp_reply(req, text, status=0, split=0):
    seq = struct.unpack_from(">H", req, 2)[0]
    parts = [(0, text[:split], 0x20), (split, text[split:], 0)] if split else [(0, text, 0)]
    return [struct.pack(">BBHHHHH", 0x16, 0x82 | more, seq, status, 0, off, len(t)) + t for off, t, more in parts]


def test_client_ntpd_variables_in_fragments():
    c = _client()
    text = b'version="ntpd 4.2.8", leap=0,\r\nreftime=0x%08x.80000000, offset=-1.25, sys_jitter=0.1\r\n' % (2208988800 + 1000)
    addr = _serve(lambda r: _ntp_reply(r, text, split=20)[::-1])  # out of order
    assert c.ntpd_variables(addr, now=1090.0) == {"offset_ms": -1.25, "synced_ago": 90}
    never = b"reftime=0x00000000.00000000, offset=0.000000"
    assert c.ntpd_variables(_serve(lambda r: _ntp_reply(r, never, status=0xC016))) == {}


def test_client_time_service(tmp_path, monkeypatch):
    c = _client()
    monkeypatch.setattr(c, "chrony_tracking", lambda: None)
    monkeypatch.setattr(c, "ntpd_variables", lambda: {"offset_ms": 2.0, "synced_ago": 5})
    assert c.time_service(str(tmp_path)) == {"source": "ntpd", "offset_ms": 2.0, "synced_ago": 5}
    (tmp_path / "run/systemd/timesync").mkdir(parents=True)
    (tmp_path / "run/systemd/timesync/synchronized").write_text("")
    assert c.time_service(str(tmp_path))["source"] == "systemd-timesyncd"   # nothing is asked


def test_clock_filter_keeps_the_shortest_round_trip(monkeypatch):
    """Display node1, real offset 0.1 s, on a congested link: a sample that queued for seconds does not move the skew."""
    ses = object.__new__(DisplaySession)
    ses._clock_samples = []
    mono = [1000.0]
    monkeypatch.setattr(displayws.time, "monotonic", lambda: mono[0])
    assert ses._clock_filter(0.1, 0.05) == 0.1
    mono[0] += 30
    assert ses._clock_filter(1.9, 3.6) == 0.1           # queued frame: long round trip, ignored
    mono[0] += 30
    assert ses._clock_filter(0.12, 0.04) == 0.12        # a better sample wins
    for _ in range(displayws.CLOCK_SAMPLES):             # old samples leave the window
        mono[0] += 30
        r = ses._clock_filter(5.0, 0.5)
    assert r == 5.0 and len(ses._clock_samples) == displayws.CLOCK_SAMPLES
    mono[0] += displayws.CLOCK_SAMPLE_AGE + 1            # a long gap: only the new sample counts
    assert ses._clock_filter(-2.0, 1.0) == -2.0 and len(ses._clock_samples) == 1
