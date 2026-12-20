"""Late backup jobs are problems (#528): limits in problems.backups, one problem per job."""

from __future__ import annotations

from tests.conftest import FakeClock
from ttywall.config import build_config
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, Store

T0 = 1_800_000_000.0


def bk(key, job, age_h, **extra):
    labels = {"backup": job, "backup_last_ok": "" if age_h is None else f"{T0 - age_h * 3600:.0f}", **extra}
    return Item(key, job, Severity.OK, "x", labels=labels)


def mk(policy=None):
    clock = FakeClock(T0)
    s = Store(clock=clock, policy=policy)
    for sid in ("k8s", "nas"):
        s.register_source(sid, 30, widgets={})
    return s, clock


def probs(s):
    return {p.key: p for p in s.problems() if not p.synthetic}


def test_default_limits_warn_and_crit():
    s, _ = mk()
    s.publish("k8s", Snapshot(items=(bk("a", "apps/db-dump", 60), bk("b", "apps/files", 30), bk("c", "x", 3),
                                     bk("d", "never", None))))
    p = probs(s)
    assert p["k8s|a"].severity is Severity.CRIT and "last good backup 2 d" in p["k8s|a"].detail
    assert p["k8s|b"].severity is Severity.WARN
    assert p["k8s|d"].severity is Severity.CRIT
    assert "k8s|c" not in p
    assert s.counts()["crit"] == 2


def test_newer_backup_ends_it_and_ack_holds():
    s, _ = mk()
    s.publish("k8s", Snapshot(items=(bk("a", "apps/db-dump", 60),)))
    assert s.ack("k8s|a") and probs(s)["k8s|a"].acked
    s.publish("k8s", Snapshot(items=(bk("a", "apps/db-dump", 1),)))
    assert probs(s) == {}


def test_ack_ends_when_it_worsens_and_time_makes_it_late():
    s, clock = mk()
    s.publish("k8s", Snapshot(items=(bk("a", "j", 27),)))
    assert probs(s)["k8s|a"].severity is Severity.WARN
    s.ack("k8s|a")
    clock.t += 30 * 3600  # 57 h now: crit
    s.tick()
    p = probs(s)["k8s|a"]
    assert p.severity is Severity.CRIT and not p.acked


def test_one_problem_per_job_across_sources():
    s, _ = mk()
    s.publish("k8s", Snapshot(items=(bk("a", "apps/db-dump", 60),)))
    s.publish("nas", Snapshot(items=(bk("z", "apps/db-dump", 70),)))
    assert list(probs(s)) == ["k8s|a"]
    s.publish("nas", Snapshot(items=(bk("z", "apps/db-dump", 1),)))
    assert probs(s) == {}


def test_judged_item_keeps_its_own_severity():
    s, _ = mk()
    s.publish("k8s", Snapshot(items=(bk("a", "weekly", 60, backup_judged="1"),)))
    assert probs(s) == {}


def test_policy_limits_per_job_and_disable():
    cfg = build_config({"problems": {"backups": {"warn_age": "2d", "crit_age": "4d",
                                                 "jobs": [{"match": "apps/*", "warn_age": "10h", "crit_age": "20h"}]}}})
    s, _ = mk(cfg.problems)
    s.publish("k8s", Snapshot(items=(bk("a", "apps/db", 21), bk("b", "other", 60))))
    p = probs(s)
    assert p["k8s|a"].severity is Severity.CRIT and p["k8s|b"].severity is Severity.WARN
    off, _ = mk(build_config({"problems": {"backups": {"enabled": False}}}).problems)
    off.publish("k8s", Snapshot(items=(bk("a", "apps/db", 99),)))
    assert probs(off) == {}


def test_judged_source_with_newer_backup_covers_the_job():
    s, _ = mk()
    s.publish("k8s", Snapshot(items=(bk("a", "apps/db-dump", 2, backup_judged="1"),)))
    s.publish("nas", Snapshot(items=(bk("z", "apps/db-dump", 70),)))
    assert probs(s) == {}
    s.publish("k8s", Snapshot(items=(bk("a", "apps/db-dump", 80, backup_judged="1"),)))
    assert list(probs(s)) == ["nas|z"]


def test_time_alone_makes_a_job_late_and_wakes_watchers():
    s, clock = mk()
    s.publish("k8s", Snapshot(items=(bk("a", "j", 25),)))
    s.tick()
    v = s.version
    s.tick()
    assert s.version == v  # nothing changed
    clock.t += 2 * 3600  # 27 h: warn, with no new snapshot
    assert s.tick() and s.version > v
    assert probs(s)["k8s|a"].severity is Severity.WARN
    v = s.version
    s.tick()
    assert s.version == v
