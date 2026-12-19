"""Clock skew against the heartbeat round trip, and the client's time service (#391)."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import time
from pathlib import Path

from ttywall.transport.displayws import _clean_net, _clean_status, _round_trip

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
    assert _round_trip({"t": 100.0, "held": 0.5}, 101.3) == 0.8 or abs(_round_trip({"t": 100.0, "held": 0.5}, 101.3) - 0.8) < 1e-9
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
