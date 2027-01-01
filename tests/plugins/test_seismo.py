"""Source ``seismo`` (#826): synthetic Raspberry Shake datacast packets, the envelopes, the facts and text widgets.
Listeners bind to port 0 (chosen by the system), so tests cannot collide. There are no credentials (no AuthError
path): an unreachable sensor is a silent one (stale), a malformed datagram is dropped, and the only problem, the
stale source, appears and clears."""
from __future__ import annotations

import asyncio
import logging
import math
import socket

import pytest

from tests.plugins.harness import SIZES, Harness, check_golden, render, view_of
from tests.render.gfx import seismo_data as D
from ttywall.core.state import SourceState
from ttywall.plugins import _shake as sh
from ttywall.plugins.base import validate_options
from ttywall.plugins.seismo import SeismoPlugin
from ttywall.render import seismomodel as M
from ttywall.render.term import LINUX

T = 1_800_000_000.0
GOLDEN_SIZES = (*SIZES, ("160x45", 160, 45, (LINUX,)))


def packet(channel: str, t: float, samples: list[int]) -> bytes:
    return f"{{'{channel}', {t:.3f}, {', '.join(str(v) for v in samples)}}}".encode()


def wave(n: int, k: int, offset: int = -700, amp: int = 100) -> list[int]:
    """25 samples of a 5 Hz sine at 100 sps on an offset, packet ``k``."""
    return [offset + round(amp * math.sin(2 * math.pi * 5 * (k * n + i) / 100)) for i in range(n)]


def test_parses_a_datacast_packet():
    assert sh.parse_packet(b"{'EHZ', 1507760059.300, 614, -620, 7}") == ("EHZ", 1507760059.3, [614, -620, 7])
    assert sh.parse_packet(b"{'ENZ',1507760059,5}\n")[2] == [5]


@pytest.mark.parametrize("data", [
    b"", b"{}", b"{'EHZ', 1507760059.3}", b"{'EHZ', 1.0, 5}", b"{'EHZ', 1507760059.3, 1.5}", b"{'EHZ', 1507760059.3, x}",
    b"{'toolong', 1507760059.3, 5}", b'{"type": "obs_st"}', b"{'EHZ', 1507760059.3, 9999999999}",
    b"{'EHZ', 1507760059.3, 5} extra", b"{'EHZ', 1507760059.3, " + b"1, " * 1000 + b"1}",
    b"{'EHZ', 1507760059.3, " + b"1" * 9000 + b"}", b"\xff\xfe",
])
def test_refuses_anything_else(data):
    with pytest.raises(ValueError):
        sh.parse_packet(data)


def feed(rec: sh.Recorder, channel: str, start: float, packets: int, **kw) -> None:
    for k in range(packets):
        rec.add(channel, start + k * 0.25, wave(25, k, **kw))


def test_one_channel_offset_removed_and_rate_derived():
    rec = sh.Recorder()
    feed(rec, "EHZ", T, 400, offset=3_800_000)            # 100 s on a large constant offset
    assert (rec.channel, rec.rate, rec.packets) == ("EHZ", 100.0, 400)
    assert rec.rms_now() == pytest.approx(100 / math.sqrt(2), rel=0.03)
    cols = M.columns(rec.drum(), T, T + 100, 50)
    assert all(c is not None and -110 < c[0] < -85 and 85 < c[1] < 110 for c in cols)
    live = M.columns([rec.live()], T + 40, T + 100, 60)
    assert all(c is not None and c[1] > 80 for c in live)


def test_a_lost_packet_does_not_change_the_rate():
    rec, rates = sh.Recorder(), set()
    for k in range(200):
        if k % 7 != 6:
            rec.add("EHZ", T + k * 0.25, wave(25, k))
            rates.add(rec.rate)
    assert rates == {100.0}
    slow = sh.Recorder()
    for k in range(20):
        slow.add("EHZ", T + k * 0.5, wave(25, k))
    assert slow.rate == 50.0


def test_three_channels_take_the_vertical_one():
    rec = sh.Recorder()
    for k in range(40):
        for ch, amp in (("ENE", 5000), ("ENZ", 3000), ("EHZ", 100), ("ENN", 5000)):
            rec.add(ch, T + k * 0.25, wave(25, k, amp=amp))
    assert rec.channel == "EHZ"                            # preferred over the accelerometer's ENZ seen first
    assert max(c[1] for c in M.columns(rec.drum(), T, T + 10, 10) if c) < 120
    named = sh.Recorder("ENE")
    assert not named.add("EHZ", T, [1, 2]) and named.add("ENE", T, [1, 2])
    assert not sh.Recorder().add("ENN", T, [1, 2])         # no vertical channel yet: a horizontal one is not taken


def test_a_gap_stays_a_gap_and_late_packets_are_dropped():
    rec = sh.Recorder()
    feed(rec, "EHZ", T, 40)
    feed(rec, "EHZ", T + 30, 40)
    cols = M.columns(rec.drum(), T, T + 40, 40)
    assert cols[5] is not None and cols[15:29] == [None] * 14 and cols[35] is not None
    assert max(abs(v) for c in cols if c for v in c) < 130          # no step into the filter after the silence
    n = rec.packets
    assert not rec.add("EHZ", T + 30 + 39 * 0.25, [0] * 25) and rec.packets == n     # repeated
    assert not rec.add("EHZ", T - 3000, [0] * 25)


def test_memory_holds_24_hours_of_envelopes():
    rec = sh.Recorder()
    for k in range(0, 26 * 3600, 60):
        rec.add("EHZ", T + k, [0, 50])
    drum = rec.drum()
    assert len(drum) <= sh.CHUNKS_KEPT and drum[-1].t0 - drum[0].t0 <= 24 * 3600
    assert len(rec._open) <= 2 and len(rec.quarters) <= 97
    assert rec.drum()[0] is drum[0]                        # an unchanged chunk is the same object


def harness(config=None, clock=None):
    clock = clock or [T]
    plugin = SeismoPlugin(now=lambda: clock[0])
    return Harness(plugin, {"port": 0, "bind": "127.0.0.1", **(config or {})}), plugin, clock


def send(plugin: SeismoPlugin, datagrams: list[bytes]) -> None:
    port = plugin.listener.transport.get_extra_info("sockname")[1]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for d in datagrams:
            s.sendto(d, ("127.0.0.1", port))


async def test_listens_publishes_and_goes_stale_without_any_severity():
    h, plugin, clock = harness({"counts_per_um_s": 400, "station": "R0000", "stale_after": 5})
    h.start()
    await h.until(lambda: plugin.listener is not None)
    send(plugin, [b"nonsense", *(packet("EHZ", T - 10 + k * 0.25, wave(25, k)) for k in range(40))])
    await h.until(lambda: h.snaps and h.last.facts["packets"] == 40, 8)
    f = h.last.facts
    assert h.last.items == () and (f["channel"], f["station"], f["unit"], f["dropped"]) == ("EHZ", "R0000", "µm/s", 1)
    assert f["ground_now"] == pytest.approx(100 / math.sqrt(2) / 400, abs=0.02)
    assert isinstance(f["drum"][0], M.Trace) and len(repr(f["drum"][0])) < 80
    clock[0] = T + 20
    await h.until(lambda: h.statuses and h.statuses[-1][0] == SourceState.STALE, 4)
    assert h.statuses[-1][0] == SourceState.STALE and "no data from the sensor" in h.statuses[-1][1]
    await h.stop()


async def test_never_sends_anything_and_logs_no_packet_content(caplog):
    caplog.set_level(logging.DEBUG)
    h, plugin, clock = harness({"stale_after": 5})
    h.start()
    await h.until(lambda: plugin.listener is not None)
    violations: list[bytes] = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        s.setblocking(False)
        to = ("127.0.0.1", plugin.listener.transport.get_extra_info("sockname")[1])
        s.sendto(b"marker-826 not a packet", to)
        s.sendto(packet("EHZ", T - 1, wave(25, 0)), to)
        await h.until(lambda: h.snaps, 4)
        clock[0] = T + 20
        await h.until(lambda: h.statuses and h.statuses[-1][0] == SourceState.STALE, 4)
        send(plugin, [packet("EHZ", T + 20, wave(25, 1))])       # heard again: a new publish clears the stale state
        await h.until(lambda: len(h.snaps) > 1, 4)
        await asyncio.sleep(0.05)
        try:
            violations.append(s.recv(100))
        except BlockingIOError:
            pass
    await h.stop()
    assert violations == []
    assert "marker-826" not in caplog.text and "marker-826" not in repr(h.snaps)


def test_allow_from_and_a_wrong_device_clock():
    h, plugin, _ = harness({"allow_from": "192.0.2.10"})
    plugin.configure(h.ctx)
    plugin.on_datagram(packet("EHZ", T, [1, 2]), ("192.0.2.99", 5000))
    assert (plugin.dropped, plugin.recorder.packets) == (1, 0)
    plugin.on_datagram(packet("EHZ", T - 86400, [1, 2]), ("::ffff:192.0.2.10", 5000))
    assert plugin.recorder.packets == 1 and abs(plugin.recorder.last - T) < 1
    assert SeismoPlugin.check_config({"allow_from": "the device"}) == (["allow_from"], "an IP address")
    assert validate_options(SeismoPlugin, {"port": 8888, "filter": "bandpass", "channel": "EHZ"}) is None


def test_wrong_device_clock_and_uneven_arrivals_keep_the_timing():
    h, plugin, clock = harness()
    plugin.configure(h.ctx)
    for k in range(40):
        clock[0] = T + k * 0.25 + (0.2 if k % 3 else 0.0)        # the network delays two of three
        plugin.on_datagram(packet("EHZ", T - 86400 + k * 0.25, wave(25, k)))
    assert (plugin.recorder.packets, plugin.recorder.rate) == (40, 100.0)
    assert abs(plugin.recorder.last - T - 9.75) < 0.01


def test_stale_after_decides_when_it_is_silent():
    h, plugin, clock = harness({"stale_after": 60})
    plugin.configure(h.ctx)
    plugin.on_datagram(packet("EHZ", T, [1, 2]))
    plugin.step(h.ctx, T)
    for at, want in ((40, SourceState.FRESH), (61, SourceState.STALE)):     # kept alive past 3 x interval
        clock[0] = T + at
        plugin.step(h.ctx, T)
        assert h.statuses[-1][0] == want


def test_never_received_is_stale_with_a_hint():
    h, plugin, clock = harness()
    plugin.step(h.ctx, T)
    assert not h.statuses
    clock[0] = T + 31
    plugin.step(h.ctx, T)
    assert h.statuses[-1][0] == SourceState.STALE and "no packets received" in h.statuses[-1][1]


def test_usual_at_this_hour_needs_three_days_and_survives_a_restart():
    h, plugin, _ = harness()
    plugin.configure(h.ctx)
    for day, v in enumerate((10.0, 30.0, 20.0)):
        plugin._usual[int(T) - (3 - day) * 86400 - int(T) % 3600] = v
    assert plugin.usual(T) == (10.0, 30.0)
    plugin._usual.popitem()
    assert plugin.usual(T) is None
    for k in range(0, 2 * 3600 * 4):                       # two hours: the first full one is remembered
        plugin.recorder.add("EHZ", T - T % 3600 + k * 0.25, wave(25, k))
    plugin._remember(h.ctx)
    again = SeismoPlugin()
    again._load(h.ctx)
    assert again._usual and again._usual == plugin._usual


def test_p_wave_times_and_quakes():
    assert M.p_travel(0) == 0 and 400 < M.p_travel(4100) < 450 and M.p_travel(30000) == 1210
    got = M.quakes(D.hazards_view())
    assert [(q.mag, q.km) for q in got] == [(6.3, 4100), (2.6, 60)] and got[0].due > got[0].at
    far = M.quakes(D.hazards_view(quakes=((5.0, "Somewhere", None, 0),)))[0]
    assert far.km is None and far.due == far.at


def demo(state=SourceState.FRESH):
    return D.view(state, now=D.NOW)


def test_widgets_say_what_they_know():
    text = render(SeismoPlugin.widgets["trace"](), demo(), 80, 16, LINUX)
    assert "Ground now 0.29 µm/s" in text and "quiet" in text and "5 min ago" in text
    text = render(SeismoPlugin.widgets["trace"](), demo(SourceState.STALE), 80, 16, LINUX)
    assert "no data from the sensor since" in text and "0.29" not in text
    for name in ("trace", "activity"):
        empty = render(SeismoPlugin.widgets[name](), D.view(SourceState.STALE, data={}), 40, 8, LINUX)
        assert "waiting for the sensor" in empty
        assert "detected" not in render(SeismoPlugin.widgets[name](), demo(), 80, 24, LINUX)


@pytest.mark.parametrize("name", ["trace", "activity"])
def test_golden(name):
    check_golden(f"seismo_{name}", SeismoPlugin.widgets[name](), demo(), GOLDEN_SIZES)
