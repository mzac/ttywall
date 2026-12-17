from __future__ import annotations

from ttywall.core.rules import RuleSet
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot


def snap(*items, **kw):
    return Snapshot(items=items, **kw)


def it(key, sev=Severity.CRIT, title="T", **labels):
    return Item(key, title, sev, labels=labels)


def test_no_rules_passthrough():
    s = snap(it("a"))
    assert RuleSet([]).apply("src", s) is s


def test_ignore_by_key_glob():
    rs = RuleSet([{"match": {"key": "disk/*"}, "action": "ignore"}])
    out = rs.apply("src", snap(it("disk/a"), it("cpu/a")))
    assert [i.key for i in out.items] == ["cpu/a"]


def test_match_source_glob_and_labels():
    rs = RuleSet([{"match": {"source": "ic*", "labels": {"host": "n1"}}, "action": "ignore"}])
    s = snap(it("a", host="n1"), it("b", host="n2"))
    assert [i.key for i in rs.apply("icinga", s).items] == ["b"]
    assert len(rs.apply("unifi", s).items) == 2


def test_cap_and_raise():
    rs = RuleSet(
        [
            {"match": {"key": "a"}, "cap": "warn"},
            {"match": {"key": "b"}, "raise": "crit"},
        ]
    )
    out = rs.apply("s", snap(it("a", Severity.CRIT), it("b", Severity.WARN), it("c", Severity.CRIT)))
    assert [i.severity for i in out.items] == [Severity.WARN, Severity.CRIT, Severity.CRIT]


def test_cap_does_not_raise_lower():
    rs = RuleSet([{"match": {}, "cap": "warn"}])
    assert rs.apply("s", snap(it("a", Severity.OK))).items[0].severity is Severity.OK


def test_cap_unknown_ranks_above_warn():
    rs = RuleSet([{"match": {}, "cap": "warn"}])
    assert rs.apply("s", snap(it("a", Severity.UNKNOWN))).items[0].severity is Severity.WARN


def test_rename_template():
    rs = RuleSet([{"match": {"key": "a"}, "rename": "{title} @ {labels[host]} ({key})"}])
    out = rs.apply("s", snap(it("a", title="Disk", host="n1")))
    assert out.items[0].title == "Disk @ n1 (a)"


def test_rename_bad_template_keeps_title():
    rs = RuleSet([{"match": {}, "rename": "{nope}"}])
    assert rs.apply("s", snap(it("a", title="Disk"))).items[0].title == "Disk"


def test_for_holds_back_then_counts(clock):
    rs = RuleSet([{"match": {"key": "a"}, "for": "5m"}], clock=clock)
    assert rs.apply("s", snap(it("a"))).items[0].severity is Severity.OK
    clock.advance(200)
    assert rs.apply("s", snap(it("a"))).items[0].severity is Severity.OK
    clock.advance(101)
    out = rs.apply("s", snap(it("a"))).items[0]
    assert out.severity is Severity.CRIT
    assert out.since == 1_000_000.0


def test_for_resets_when_ok(clock):
    rs = RuleSet([{"match": {}, "for": 60}], clock=clock)
    rs.apply("s", snap(it("a")))
    clock.advance(50)
    rs.apply("s", snap(it("a", Severity.OK)))
    clock.advance(50)
    assert rs.apply("s", snap(it("a"))).items[0].severity is Severity.OK  # timer restarted
    clock.advance(61)
    assert rs.apply("s", snap(it("a"))).items[0].severity is Severity.CRIT


def test_for_resets_when_item_disappears(clock):
    rs = RuleSet([{"match": {}, "for": 60}], clock=clock)
    rs.apply("s", snap(it("a")))
    clock.advance(50)
    rs.apply("s", snap())
    clock.advance(50)
    assert rs.apply("s", snap(it("a"))).items[0].severity is Severity.OK


def test_for_state_per_source(clock):
    rs = RuleSet([{"match": {}, "for": 60}], clock=clock)
    rs.apply("s1", snap(it("a")))
    clock.advance(61)
    assert rs.apply("s1", snap(it("a"))).items[0].severity is Severity.CRIT
    assert rs.apply("s2", snap(it("a"))).items[0].severity is Severity.OK


def test_for_partial_snapshot_keeps_other_timers(clock):
    rs = RuleSet([{"match": {}, "for": 60}], clock=clock)
    rs.apply("s", snap(it("a")))
    clock.advance(61)
    rs.apply("s", snap(it("b"), partial=True))  # a untouched
    assert rs.apply("s", snap(it("a"), partial=True)).items[0].severity is Severity.CRIT


def test_rules_apply_in_order():
    rs = RuleSet([{"match": {}, "cap": "warn"}, {"match": {}, "raise": "crit"}])
    assert rs.apply("s", snap(it("a", Severity.WARN))).items[0].severity is Severity.CRIT


def test_input_not_mutated_and_facts_kept():
    rs = RuleSet([{"match": {}, "cap": "info"}])
    s = Snapshot(items=(it("a"),), facts={"x": 1})
    out = rs.apply("s", s)
    assert s.items[0].severity is Severity.CRIT
    assert out.facts["x"] == 1


def test_config_schema_accepts_rules():
    from ttywall.config import validate_dict

    # smoke: schema and RuleSet agree on shape
    validate_dict({"rules": [{"match": {"source": "a*"}, "cap": "warn", "for": "5m"}]})
