"""The DNS blocker redundancy view: one box compares every adguard/pihole instance (synthetic data only)."""

from __future__ import annotations

from types import SimpleNamespace

from tests.conftest import FakeClock
from tests.plugins.harness import check_golden, view_of
from ttywall.core.dashboards import holding_pages
from ttywall.core.state import Item, Snapshot, SourceState, Store
from ttywall.plugin_api import Severity
from ttywall.plugins._common import C_GREEN, C_RED, C_YELLOW
from ttywall.plugins.adguard import AdGuardPlugin
from ttywall.plugins.pihole import PiholePlugin
from ttywall.render.info import HeaderInfo
from ttywall.render.layout import group_members, render_page
from ttywall.render.term import LINUX_BLOCKS

T0 = 1_800_000_000.0


def facts(kind: str, protection: bool = True, queries: int = 12000, pct: float = 25.0) -> dict:
    return {"kind": kind, "running": True, "protection": protection, "queries": queries,
            "blocked": int(queries * pct / 100), "blocked_pct": pct}


def ok_items(protection: bool = True) -> tuple[Item, ...]:
    return (Item("dns", "DNS", Severity.OK, "running"),
            Item("protection", "blocking", Severity.OK if protection else Severity.WARN,
                 "on" if protection else "disabled"))


def mk_store(clock: FakeClock, *, all_down: bool = False) -> Store:
    s = Store(clock=clock)
    s.pages = {"dns": {"grid": {"cols": 1, "rows": 1}, "boxes": [{"widget": "dns-a.redundancy", "at": [0, 0, 1, 1],
                                                                   "title": "RESOLVERS"}]},
               "other": {"grid": {"cols": 1, "rows": 1}, "boxes": [{"widget": "k8s.summary", "at": [0, 0, 1, 1]}]}}
    s.register_source("dns-a", 30, widgets=AdGuardPlugin.widgets)
    s.register_source("dns-b", 30, widgets=PiholePlugin.widgets)
    s.register_source("dns-c", 30, widgets=PiholePlugin.widgets)
    s.register_source("k8s", 30, widgets={"summary": PiholePlugin.widgets["problems"]})
    s.publish("dns-a", Snapshot(items=ok_items(), facts=facts("adguard")))
    s.publish("dns-b", Snapshot(items=ok_items(False), facts=facts("pihole", False, 20000, 31.5)))
    s.publish("dns-c", Snapshot(items=ok_items(), facts=facts("pihole", True, 8000, 12.0)))
    s.publish("k8s", Snapshot(items=()))
    clock.advance(10)
    s.set_source_status("dns-c", SourceState.FAILED, last_error="connection refused")
    if all_down:
        s.set_source_status("dns-a", SourceState.FAILED, last_error="connection refused")
        s.set_source_status("dns-b", SourceState.AUTH_FAILED, last_error="HTTP 401")
    s.tick()
    return s


def info(now: float) -> HeaderInfo:
    return HeaderInfo(display_id="desk-1", page_name="dns", page_index=0, page_count=1, now=now, timezone="UTC",
                      connected_since=None)


def test_members_are_every_blocker_of_any_kind():
    s = mk_store(FakeClock(T0))
    assert group_members(s, "dns") == ["dns-a", "dns-b", "dns-c"]  # not k8s


def test_one_box_lists_every_resolver_with_state():
    s = mk_store(FakeClock(T0))
    g = render_page(s, "dns", 80, 12, LINUX_BLOCKS, 0, info(s.clock()))
    text = "\n".join(g.text_lines())
    for sid, word in (("dns-a", "UP"), ("dns-b", "OFF"), ("dns-c", "DOWN")):
        line = next(ln for ln in text.splitlines() if sid in ln)
        assert word in line, line
    assert "2/3 up" in text and "1 of 3 blocking, 1 down, 1 not blocking" in text
    assert "k8s" not in text


def test_group_label_and_summary_colours():
    w = AdGuardPlugin.widgets["redundancy"]({})
    s = mk_store(FakeClock(T0))
    views = [s.view(x) for x in group_members(s, "dns")]
    assert w.group_label(views) == ("2/3 up", C_YELLOW)
    assert w.group_label(views[:1]) == ("1/1 up", C_GREEN)
    s2 = mk_store(FakeClock(T0), all_down=True)
    assert w.group_label([s2.view(x) for x in group_members(s2, "dns")]) == ("0/3 up", C_RED)
    g = render_page(s2, "dns", 80, 12, LINUX_BLOCKS, 0, info(s2.clock()))
    assert "ALL RESOLVERS DOWN" in "\n".join(g.text_lines())


def test_only_self_shows_this_source_alone():
    s = mk_store(FakeClock(T0))
    s.pages["dns"]["boxes"][0]["options"] = {"only_self": True}
    text = "\n".join(render_page(s, "dns", 80, 12, LINUX_BLOCKS, 0, info(s.clock())).text_lines())
    assert "dns-a" in text and "dns-b" not in text and "dns-c" not in text


def test_a_crit_of_any_member_holds_the_page():
    s = mk_store(FakeClock(T0))
    s.publish("dns-b", Snapshot(items=(Item("dns", "DNS", Severity.CRIT, "blocking failed"),),
                                facts={**facts("pihole"), "running": False}))
    cfg = SimpleNamespace(pages=s.pages)
    assert holding_pages(s, cfg, ["other", "dns"]) == ["dns"]


class _Group:
    """Adapter: the golden harness renders one view; this draws the group of three."""

    def __init__(self, views):
        self.views = views

    def render(self, view, canvas, caps):
        AdGuardPlugin.widgets["redundancy"]({}).render_group(self.views, canvas, caps)


def test_group_golden_frames():
    s = mk_store(FakeClock(T0))
    views = [s.view(x) for x in group_members(s, "dns")]
    check_golden("dnsblock_group", _Group(views), view_of(Snapshot(), now=s.clock()))
