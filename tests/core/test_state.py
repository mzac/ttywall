from __future__ import annotations

import asyncio
import json

import pytest

from ttywall.core.severity import Severity, worst
from ttywall.core.state import (
    FlashPolicy,
    Item,
    ProblemsPolicy,
    Snapshot,
    SourceState,
    Store,
)


def mk(key: str, sev: Severity, **kw) -> Item:
    return Item(key=key, title=kw.pop("title", key), severity=sev, **kw)


def pub(store: Store, sid: str, *items: Item, **kw) -> None:
    store.publish(sid, Snapshot(items=items, **kw))


def test_severity_order():
    assert Severity.OK < Severity.INFO < Severity.WARN < Severity.UNKNOWN < Severity.CRIT
    assert worst([Severity.WARN, Severity.UNKNOWN]) is Severity.UNKNOWN
    assert worst([]) is Severity.OK
    assert Severity.parse("CRIT") is Severity.CRIT
    with pytest.raises(ValueError):
        Severity.parse("bogus")


def test_publish_and_view(clock):
    s = Store(clock=clock)
    pub(s, "a", mk("a/1", Severity.OK), mk("a/2", Severity.WARN), facts={"x": 1})
    v = s.view("a")
    assert len(v.items) == 2 and v.facts["x"] == 1
    assert v.status.state is SourceState.FRESH
    assert v.item("a/2").since == clock.t
    with pytest.raises(TypeError):
        v.facts["y"] = 2  # type: ignore[index]
    assert v.worst is Severity.WARN


def test_since_kept_while_severity_same(clock):
    s = Store(clock=clock)
    pub(s, "a", mk("k", Severity.WARN))
    t0 = clock.t
    clock.advance(60)
    pub(s, "a", mk("k", Severity.WARN))
    assert s.view("a").item("k").since == t0
    pub(s, "a", mk("k", Severity.CRIT))
    assert s.view("a").item("k").since == clock.t


def test_partial_merge_and_remove(clock):
    s = Store(clock=clock)
    pub(s, "a", mk("1", Severity.OK), mk("2", Severity.OK), facts={"f": 1})
    pub(s, "a", mk("3", Severity.WARN), partial=True, removed=("1",), facts={"g": 2})
    v = s.view("a")
    assert sorted(i.key for i in v.items) == ["2", "3"]
    assert dict(v.facts) == {"f": 1, "g": 2}
    pub(s, "a", mk("9", Severity.OK))
    assert [i.key for i in s.view("a").items] == ["9"]


def test_problems_sorted_and_synthetic(clock):
    s = Store(clock=clock)
    pub(s, "a", mk("w", Severity.WARN), mk("c", Severity.CRIT), mk("i", Severity.INFO))
    s.register_source("b", 10)
    ps = s.problems()
    assert [p.item_key for p in ps] == ["c", "w"]  # b is within startup grace
    clock.advance(100)
    s.set_source_status("b", SourceState.FAILED, last_error="boom")
    ps = s.problems()
    syn = [p for p in ps if p.synthetic]
    assert len(syn) == 1 and syn[0].severity is Severity.UNKNOWN
    assert "boom" in syn[0].detail and syn[0].source_id == "b"
    # order: crit, unknown, warn
    assert [p.severity for p in ps] == [Severity.CRIT, Severity.UNKNOWN, Severity.WARN]
    pub(s, "b")
    assert not [p for p in s.problems() if p.synthetic]


def test_stale_sweep(clock):
    s = Store(clock=clock)
    s.register_source("a", 10)
    pub(s, "a")
    clock.advance(25)
    s.sweep_stale()
    assert s.view("a").status.state is SourceState.FRESH
    clock.advance(10)
    s.sweep_stale()
    assert s.view("a").status.state is SourceState.STALE
    (p,) = s.problems()
    assert p.synthetic and "STALE" in p.detail


def test_auth_failed_problem(clock):
    s = Store(clock=clock)
    s.set_source_status("a", SourceState.AUTH_FAILED, last_error="401")
    (p,) = s.problems()
    assert "AUTH FAILED" in p.detail


def test_ack_flow(clock):
    s = Store(clock=clock)
    pub(s, "a", mk("c", Severity.CRIT))
    (p,) = s.problems()
    assert s.is_flashing(p)
    assert s.screen_flash() and s.needs_flash_clock()
    assert s.ack(p.key) is True
    (p,) = s.problems()
    assert p.acked and not s.is_flashing(p)
    assert not s.needs_flash_clock()
    assert s.ack("a|nope") is False
    assert s.counts()["acked"] == 1 and s.counts()["unacked"] == 0


def test_ack_ends_on_resolve(clock):
    s = Store(clock=clock)
    pub(s, "a", mk("c", Severity.CRIT))
    s.ack_all()
    pub(s, "a", mk("c", Severity.OK))
    pub(s, "a", mk("c", Severity.CRIT))
    (p,) = s.problems()
    assert not p.acked


def test_ack_ends_on_severity_rise(clock):
    s = Store(clock=clock)
    pub(s, "a", mk("c", Severity.WARN))
    assert s.ack_all() == 1
    assert s.problems()[0].acked
    pub(s, "a", mk("c", Severity.CRIT))
    assert not s.problems()[0].acked
    # a drop does not end the ack
    s.ack_all()
    pub(s, "a", mk("c", Severity.WARN))
    assert s.problems()[0].acked


def test_ack_ttl(clock):
    s = Store(clock=clock, policy=ProblemsPolicy(ack_ttl=3600))
    pub(s, "a", mk("c", Severity.CRIT))
    s.ack_all()
    clock.advance(3599)
    assert s.problems()[0].acked
    clock.advance(2)
    assert not s.problems()[0].acked


def test_upstream_ack(clock):
    s = Store(clock=clock)
    pub(s, "a", mk("c", Severity.CRIT, upstream_ack=True))
    (p,) = s.problems()
    assert p.acked and not s.is_flashing(p)


def test_mute(clock):
    s = Store(clock=clock)
    pub(s, "a", mk("c", Severity.CRIT))
    until = s.mute(10)
    assert until == clock.t + 600 and s.is_muted
    assert not s.needs_flash_clock()
    clock.advance(601)
    assert not s.is_muted
    assert s.needs_flash_clock()
    s.mute()
    assert s.muted_until == clock.t + 1800
    s.unmute()
    assert not s.is_muted


def test_mute_breakthrough(clock):
    s = Store(clock=clock, policy=ProblemsPolicy(mute_break=120))
    s.mute(30)
    clock.advance(10)
    pub(s, "a", mk("c", Severity.CRIT))
    assert not s.needs_flash_clock()
    clock.advance(130)
    assert s.needs_flash_clock()


def test_flash_policy(clock):
    pol = ProblemsPolicy(flash=FlashPolicy(flash_decay=300))
    s = Store(clock=clock, policy=pol)
    pub(s, "a", mk("c", Severity.CRIT), mk("w", Severity.WARN))
    flashing = s.flashing_problems()
    assert [p.item_key for p in flashing] == ["c"]  # warn: none
    clock.advance(301)
    assert not s.flashing_problems()
    s2 = Store(clock=clock)
    pub(s2, "a", mk("c", Severity.CRIT))
    s2.set_flashing_enabled(False)
    assert not s2.flashing_problems()


async def test_wait_changed(clock):
    s = Store(clock=clock)
    v = s.version
    assert await s.wait_changed(v, timeout=0.01) == v
    task = asyncio.create_task(s.wait_changed(v, timeout=2))
    await asyncio.sleep(0)
    pub(s, "a", mk("c", Severity.WARN))
    assert await task > v
    assert await s.wait_changed(v) > v  # already moved on: immediate


def test_no_change_no_bump(clock):
    s = Store(clock=clock)
    pub(s, "a", mk("c", Severity.WARN))
    v = s.version
    pub(s, "a", mk("c", Severity.WARN))
    assert s.version == v


def test_tick_expires(clock):
    s = Store(clock=clock, policy=ProblemsPolicy(ack_ttl=10))
    pub(s, "a", mk("c", Severity.CRIT))
    s.ack_all()
    v = s.version
    clock.advance(11)
    assert s.tick() is True and s.version > v


def test_persistence_roundtrip(clock, tmp_path):
    path = tmp_path / "state.json"
    s = Store(clock=clock, path=path)
    pub(s, "a", mk("c", Severity.CRIT))
    s.ack_all()
    s.mute(15)
    s.set_display_state("desk-1", page="net", screen=False)
    assert json.loads(path.read_text())["version"] == 1
    assert not list(tmp_path.glob("*.tmp.*"))

    s2 = Store(clock=clock, path=path)
    assert s2.display_state("desk-1") == {"page": "net", "screen": False}
    assert s2.is_muted
    # ack survives until the source reports; then still matches the open problem
    s2.register_source("a")
    assert s2.problems() == []
    pub(s2, "a", mk("c", Severity.CRIT))
    assert s2.problems()[0].acked


def test_persistence_ack_dropped_when_resolved_after_restart(clock, tmp_path):
    path = tmp_path / "state.json"
    s = Store(clock=clock, path=path)
    pub(s, "a", mk("c", Severity.CRIT))
    s.ack_all()
    s2 = Store(clock=clock, path=path)
    pub(s2, "a", mk("c", Severity.OK))
    pub(s2, "a", mk("c", Severity.CRIT))
    assert not s2.problems()[0].acked


def test_corrupt_state_file_fails_safe(clock, tmp_path):
    path = tmp_path / "state.json"
    path.write_text("{not json")
    s = Store(clock=clock, path=path)
    assert not s.is_muted and s.problems() == []


def test_expired_mute_not_loaded(clock, tmp_path):
    path = tmp_path / "state.json"
    s = Store(clock=clock, path=path)
    s.mute(1)
    clock.advance(120)
    assert not Store(clock=clock, path=path).is_muted


def test_set_status_fresh_is_a_keepalive(clock):
    s = Store(clock=clock)
    s.register_source("w", 10)
    s.publish("w", Snapshot())
    clock.advance(25)
    s.set_source_status("w", SourceState.FRESH)
    clock.advance(25)
    s.sweep_stale()
    assert s.view("w").status.state is SourceState.FRESH
    clock.advance(31)
    s.sweep_stale()
    assert s.view("w").status.state is SourceState.STALE


def test_ack_all_skips_upstream_acked(clock):
    s = Store(clock=clock)
    s.publish("i", Snapshot(items=[Item("a", "a", Severity.CRIT, upstream_ack=True), Item("b", "b", Severity.CRIT)]))
    assert s.ack_all() == 1
    # the upstream ack ends: the problem must flash again
    s.publish("i", Snapshot(items=[Item("a", "a", Severity.CRIT), Item("b", "b", Severity.CRIT)]))
    flashing = [p.key for p in s.flashing_problems()]
    assert flashing == ["i|a"]


def test_register_source_updates_interval_and_remove_source(clock):
    s = Store(clock=clock)
    s.register_source("a", 2)
    s.register_source("a", 60)
    assert s.view("a").status.interval == 60
    s.publish("a", Snapshot(items=[Item("x", "x", Severity.CRIT)]))
    s.ack_all()
    v = s.version
    assert s.remove_source("a") and s.version > v
    assert s.source_ids() == [] and s.problems() == [] and s._acks == {}
    assert not s.remove_source("a")


def test_version_moves_when_ack_ttl_or_mute_ends_during_publish(clock):
    s = Store(clock=clock, policy=ProblemsPolicy(ack_ttl=60))
    pub(s, "a", mk("k", Severity.WARN))
    key = s.problems()[0].key
    assert s.ack(key)
    s.mute(1)
    v = s.version
    clock.t += 61
    pub(s, "a", mk("k", Severity.WARN))  # same snapshot: the expiry is noticed here
    assert s.version != v
    assert not s.problems()[0].acked and not s.is_muted
    # noticed by problems() instead of publish() or tick()
    assert s.ack(key)
    s.mute(1)
    v = s.version
    clock.t += 61
    assert not s.problems()[0].acked
    assert s.version != v


def test_problems_cache_follows_changes(clock):
    s = Store(clock=clock)
    pub(s, "a", mk("k", Severity.WARN))
    first = s.problems()
    assert s.problems() == first and s.problems() is not first
    assert s.counts()["unacked"] == 1
    s.ack(first[0].key)
    assert s.counts()["acked"] == 1 and s.problems()[0].acked
    s.policy = ProblemsPolicy(ack_ttl=0)
    assert not s.problems()[0].acked
    s.register_source("b")
    s.set_source_status("b", SourceState.FAILED, last_error="x")
    assert any(p.synthetic for p in s.problems())
    clock.t += 5
    assert "5s" in [p for p in s.problems() if p.synthetic][0].detail


def test_expiry_in_problems_moves_the_version():
    """An ack or mute that runs out inside problems() (the render loop) must still bump the version (SSE)."""
    t = [1000.0]
    s = Store(clock=lambda: t[0])
    s.mute(1)
    v = s.version
    t[0] += 61
    s.problems()
    assert not s.is_muted
    assert s.version > v
    assert s.tick() is False


def test_problems_memo_follows_changes_and_time():
    t = [1000.0]
    s = Store(clock=lambda: t[0])
    pub(s, "a", mk("x", Severity.CRIT))
    first = s.problems()
    assert [p.key for p in first] == [p.key for p in s.problems()]
    first.clear()  # a caller changing its copy must not touch the cache
    assert len(s.problems()) == 1
    pub(s, "a", mk("x", Severity.CRIT), mk("y", Severity.WARN))
    assert len(s.problems()) == 2
    assert s.ack(s.problems()[0].key)
    assert s.problems()[0].acked is False or s.counts()["acked"] == 1


def test_view_facts_are_read_only_and_not_copied_per_call():
    from ttywall.plugin_api import Snapshot
    st = Store()
    st.register_source("s")
    st.publish("s", Snapshot(items=(), facts={"a": 1}))
    v1, v2 = st.view("s"), st.view("s")
    assert v1.facts is v2.facts
    with pytest.raises(TypeError):
        v1.facts["b"] = 2  # type: ignore[index]
    st.publish("s", Snapshot(items=(), facts={"a": 2}))
    assert st.view("s").facts is not v1.facts and v1.facts["a"] == 1


def test_forget_display_drops_state_and_provenance(clock):
    s = Store(clock=clock)
    s.set_display_state("desk-1", page="net", screen=False, by="web")
    s.set_display_state("desk-2", page="net")
    assert s.display_state("desk-1") and s.display_prov("desk-1")
    s.forget_display("desk-1")
    s.forget_display("never-seen")
    assert s.display_state("desk-1") == {} and s.display_prov("desk-1") == {}
    assert s.display_state("desk-2")["page"] == "net"


def test_remove_matching_drops_partial_label_match():
    from ttywall.control.metrics import Metrics
    c = Metrics().counter("t_keys_total", "k", ["display", "result"])
    c.inc(display="a", result="ok")
    c.inc(display="a", result="bad")
    c.inc(display="b", result="ok")
    c.remove_matching(display="a")
    assert list(c._children) == [("b", "ok")]


def test_remove_source_drops_plugin_state():
    store = Store()
    store.set_plugin_state("s1", {"a": 1})
    assert store.get_plugin_state("s1") == {"a": 1}
    store.remove_source("s1")
    assert store.get_plugin_state("s1") is None
