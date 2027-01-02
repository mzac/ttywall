"""Issue #543: unifi.wan, unifi.talkers, dns.times and mikrotik.bgp at 40x8, 80x24, 160x45 and 240x67."""

from __future__ import annotations

from tests.plugins.harness import SIZES, check_golden, render, view_of
from ttywall.core.state import Item, Severity, Snapshot, SourceState
from ttywall.plugins.dns import DnsPlugin
from ttywall.plugins.mikrotik import MikrotikPlugin
from ttywall.plugins.unifi import UnifiPlugin
from ttywall.render.term import LINUX, LINUX_BLOCKS

# the plugin checklist's 40x8 and 80x24, and the sizes of issue #543
SIZES_543 = (*SIZES, ("160x45", 160, 45, (LINUX_BLOCKS,)))


WAN = Snapshot(
    items=(Item("wan/wan", "WAN", Severity.OK, "203.0.113.10"), Item("wan/wan2", "WAN 2", Severity.WARN, "degraded or failed over"),
           Item("wanloss/wan2", "WAN 2 loss", Severity.WARN, "loss 4.5% for 3 polls")),
    facts={"devices": 4, "wan/status": "ok", "wan/ip": "203.0.113.10", "wan/latency": 14.0, "wan/loss": 0.0,
           "wan2/status": "warning", "wan2/ip": "198.51.100.10", "wan2/latency": 88.0, "wan2/loss": 4.5})


def _probe(res: str, sev: Severity) -> Item:
    return Item(f"probe/{res}/example.com", f"{res} example.com", sev, "", labels={"resolver": res, "kind": "probe"})


DNS = Snapshot(
    items=(_probe("192.0.2.53", Severity.OK), _probe("198.51.100.53", Severity.INFO), _probe("203.0.113.53", Severity.CRIT)),
    facts={"resolvers": [{"resolver": "192.0.2.53", "probes": 1, "answered": 1, "ok": 1, "ms": 3.2},
                         {"resolver": "198.51.100.53", "probes": 1, "answered": 1, "ok": 1, "ms": 240.0},
                         {"resolver": "203.0.113.53", "probes": 1, "answered": 0, "ok": 0, "ms": None}]})

BGP = Snapshot(
    items=(Item("bgp/peer1", "peer1", Severity.OK, "established, up 3d", labels={"peer": "192.0.2.1", "as": "64496"}),
           Item("bgp/peer2", "peer2", Severity.CRIT, "active", labels={"peer": "192.0.2.2", "as": "64497"}),
           Item("ospf/198.51.100.2", "198.51.100.2", Severity.OK, "Full")),
    facts={"has_bgp": True, "bgp_up": 1, "bgp_down": 1})

TALK = Snapshot(facts={"devices": 4, "talk/on": True, **{
    f"talk/{n}/{k}": v for n, row in enumerate((("nas-box", 412_000_000, 3_100_000), ("media-player", 88_000_000, 900_000),
                                                ("laptop1", 21_500_000, 18_000_000), ("printer", 12_000, 4_000)), 1)
    for k, v in zip(("name", "down", "up"), row)}})

CASES = ((UnifiPlugin.widgets["talkers"], TALK, "unifi_talkers"), (UnifiPlugin.widgets["wan"], WAN, "unifi_wan"), (DnsPlugin.widgets["times"], DNS, "dns_times"),
         (MikrotikPlugin.widgets["bgp"], BGP, "mikrotik_bgp"))


def test_golden_frames():
    for cls, snap, name in CASES:
        check_golden(name, cls({}), view_of(snap), SIZES_543)


def test_empty_stale_and_tiny_views():
    for cls, snap, _name in CASES:
        for view in (view_of(Snapshot()), view_of(snap, state=SourceState.STALE, age=300)):
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(cls({}), view, *size, LINUX)
        assert "no data" in render(cls({}), view_of(Snapshot()), 40, 8, LINUX)
        assert "STALE" in render(cls({}), view_of(snap, state=SourceState.STALE, age=300), 80, 8, LINUX)


def test_overflow_and_no_bgp():
    bgp = MikrotikPlugin.widgets["bgp"]
    assert "BGP is not read" in render(bgp({}), view_of(Snapshot(facts={"has_bgp": False})), 60, 8, LINUX)
    assert "no BGP sessions" in render(bgp({}), view_of(Snapshot(facts={"has_bgp": True})), 60, 8, LINUX)
    assert "+2 more" in render(DnsPlugin.widgets["times"]({}), view_of(DNS), 40, 2, LINUX)


def test_dns_down_is_red_before_the_probe_is_a_problem():
    row = {"resolver": "192.0.2.53", "probes": 1, "answered": 0, "ok": 0, "ms": None}
    snap = Snapshot(items=(_probe("192.0.2.53", Severity.INFO),), facts={"resolvers": [row]})
    text, colours = render(DnsPlugin.widgets["times"]({}), view_of(snap), 40, 1, LINUX).split("--- fg")
    assert "DOWN" in text
    assert colours.strip().endswith("1111")
