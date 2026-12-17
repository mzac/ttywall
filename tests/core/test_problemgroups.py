"""Grouping of alike problems (issue #160)."""

from __future__ import annotations

from ttywall.core.problemgroups import (GROUP_PREFIX, ProblemGroup, compress_objects, find_group, group_problems,
                                        normalise_detail)
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store


def mk(clock, items, source="icinga"):
    s = Store(clock=clock)
    s.publish(source, Snapshot(items=tuple(items)))
    return s


def reboot(i, detail="uptime 12 days", sev=Severity.WARN):
    return Item(f"service/node{i}!reboot", f"node{i} / Reboot Required", sev, detail)


def test_alike_problems_collapse(clock):
    s = mk(clock, [reboot(i) for i in range(1, 7)])
    rows = group_problems(s.problems())
    assert len(rows) == 1 and isinstance(rows[0], ProblemGroup)
    g = rows[0]
    assert len(g.members) == 6 and g.key.startswith(GROUP_PREFIX)
    assert g.label() == "node1-6 / Reboot Required (6)"


def test_numbers_in_detail_are_normalised():
    assert normalise_detail("uptime 12 days, 3 users") == normalise_detail("uptime 5 days, 9 users")


def test_numbers_in_detail_group_but_words_do_not(clock):
    s = mk(clock, [reboot(1, "uptime 12 days"), reboot(2, "uptime 400 days"), reboot(3, "kernel too old")])
    rows = group_problems(s.problems())
    assert [type(r).__name__ for r in rows] == ["ProblemGroup", "Problem"]
    assert len(rows[0].members) == 2


def test_severity_ack_source_and_check_separate_groups(clock):
    s = mk(clock, [reboot(1), reboot(2), reboot(3, sev=Severity.CRIT), reboot(4, sev=Severity.CRIT),
                   Item("service/node5!disk", "node5 / Disk Full", Severity.WARN, "uptime 12 days"),
                   Item("service/node6!disk", "node6 / Disk Full", Severity.WARN, "uptime 12 days")])
    s.ack("icinga|service/node2!reboot")
    rows = group_problems(s.problems())
    groups = [r for r in rows if isinstance(r, ProblemGroup)]
    # node1 (warn, open) and node2 (warn, acked) differ in ack state: not alike
    assert sorted(len(g.members) for g in groups) == [2, 2]
    assert sum(1 for r in rows if not isinstance(r, ProblemGroup)) == 2
    s.publish("other", Snapshot(items=(reboot(9),)))
    assert all(len(g.members) <= 2 for g in group_problems(s.problems()) if isinstance(g, ProblemGroup))


def test_group_age_is_the_oldest_and_order_follows_first_member(clock):
    s = Store(clock=clock)
    s.publish("icinga", Snapshot(items=(reboot(1),)))
    clock.advance(600)
    s.publish("icinga", Snapshot(items=(reboot(2),), partial=True))
    g = group_problems(s.problems())[0]
    assert g.since == min(p.since for p in g.members) and clock() - g.since >= 600


def test_off_and_synthetic_never_group(clock):
    s = mk(clock, [reboot(i) for i in range(1, 4)])
    assert len(group_problems(s.problems(), "off")) == 3
    s2 = Store(clock=clock)
    s2.register_source("a", 30)
    s2.register_source("b", 30)
    clock.advance(1000)
    s2.tick()
    probs = s2.problems()
    assert len(probs) == 2 and all(p.synthetic for p in probs)
    assert not any(isinstance(r, ProblemGroup) for r in group_problems(probs))


def test_object_compression():
    assert compress_objects(["node1", "node2", "node3"]) == "node1-3"
    assert compress_objects(["web01.example.net", "web02.example.net"]) == "web01-02.example.net"
    assert compress_objects(["node3", "node1", "node2"]) == "node1-3"
    assert compress_objects(["node1", "node3", "node4", "node6", "node9", "node10"]) == "node1, node3 +4"
    assert compress_objects(["alpha", "beta", "gamma"]) == "alpha, beta +1"
    assert compress_objects(["node1", "db2"]) == "node1, db2"


def test_group_key_survives_membership_changes(clock):
    s = mk(clock, [reboot(i) for i in range(1, 4)])
    k = group_problems(s.problems())[0].key
    s.publish("icinga", Snapshot(items=(reboot(4),), partial=True))
    assert find_group(s.problems(), k) is not None and len(find_group(s.problems(), k).members) == 4
    assert find_group(s.problems(), "grp:nope") is None
