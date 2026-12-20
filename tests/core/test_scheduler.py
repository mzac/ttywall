from __future__ import annotations

import asyncio

import pytest

from ttywall.config import PluginConfig
from ttywall.control.metrics import Metrics
from ttywall.core.rules import RuleSet
from ttywall.core.scheduler import BACKOFF_MAX, Scheduler, redact
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot, SourceState, Store
from ttywall.plugins.base import AuthError, Plugin, PluginRegistry


class FakeSleep:
    """Records requested sleeps and yields to the loop instead of waiting."""

    def __init__(self, on_sleep=None) -> None:
        self.calls: list[float] = []
        self.on_sleep = on_sleep

    async def __call__(self, d: float) -> None:
        self.calls.append(d)
        if self.on_sleep:
            self.on_sleep(d)
        await asyncio.sleep(0)


class Boom(Plugin):
    name = "boom"
    default_interval = 10
    runs = 0
    message = "connection refused"

    async def run(self, ctx):
        type(self).runs += 1
        raise RuntimeError(self.message)


class Auth(Plugin):
    name = "auth"
    runs = 0

    async def run(self, ctx):
        type(self).runs += 1
        raise AuthError("bad credentials for https://admin:hunter2@example.com/api")


class Good(Plugin):
    name = "good"
    default_interval = 7
    widgets = {"w": lambda o: None}

    async def run(self, ctx):
        ctx.publish(Snapshot(items=[Item("k", "t", Severity.CRIT)]))


class Strict(Plugin):
    name = "strict"
    config_schema = {
        "type": "object",
        "properties": {"url": {"type": "string"}},
        "required": ["url"],
    }

    async def run(self, ctx):
        raise AssertionError("must not run")


class Hang(Plugin):
    name = "hang"

    async def run(self, ctx):
        await asyncio.Event().wait()


def make(clock, *classes, rules=(), sleep=None, metrics=None):
    store = Store(clock=clock)
    reg = PluginRegistry()
    for c in classes:
        reg.register(c)
    sched = Scheduler(
        store, reg, RuleSet(rules, clock=clock), metrics=metrics, sleep=sleep or FakeSleep(), clock=clock
    )
    return store, sched


def cfg(id, type, **extra):
    return PluginConfig(id=id, type=type, raw={"id": id, "type": type, **extra})


async def settle(n=20):
    for _ in range(n):
        await asyncio.sleep(0)


async def test_publish_through_rules_and_register(clock):
    store, sched = make(clock, Good, rules=[{"match": {}, "cap": "warn"}], sleep=FakeSleep())
    sched.start([cfg("g1", "good")])
    await settle()
    await sched.stop()
    v = store.view("g1")
    assert v.items[0].severity is Severity.WARN
    assert v.status.interval == 7
    assert "w" in store.widget_factories("g1")


async def test_interval_from_entry(clock):
    store, sched = make(clock, Good)
    sched.start([cfg("g1", "good", interval="2m")])
    await settle()
    await sched.stop()
    assert store.view("g1").status.interval == 120


async def test_normal_return_restarts_after_interval(clock):
    sl = FakeSleep()
    store, sched = make(clock, Good, sleep=sl)
    sched.start([cfg("g1", "good")])
    await settle()
    await sched.stop()
    assert 7 in sl.calls


async def test_backoff_exponential_capped_and_failed(clock):
    Boom.runs = 0
    sl = FakeSleep()
    store, sched = make(clock, Boom, sleep=sl)
    sched.start([cfg("b", "boom")])
    await settle(2000)
    await sched.stop()
    waits = [c for c in sl.calls if c != 5.0]
    assert waits[:5] == [1, 2, 4, 8, 16]
    assert max(waits) == BACKOFF_MAX
    assert store.view("b").status.state is SourceState.FAILED
    assert store.view("b").status.last_error.startswith("RuntimeError")


async def test_auth_error_sleeps_15min_and_redacts(clock):
    Auth.runs = 0
    sl = FakeSleep()
    store, sched = make(clock, Auth, sleep=sl)
    sched.start([cfg("a", "auth")])
    await settle(30)
    await sched.stop()
    st = store.view("a").status
    assert st.state is SourceState.AUTH_FAILED
    assert "hunter2" not in st.last_error
    assert 900 in sl.calls
    # only retried after the long sleep: runs bounded by the number of 900 s sleeps
    assert Auth.runs == sl.calls.count(900)


async def test_secret_value_redacted_from_exception(clock, tmp_path):
    f = tmp_path / "pw"
    f.write_text("s3cr3tvalue\n")

    class Leaky(Plugin):
        name = "leaky"
        secrets = {"password": "x"}

        async def run(self, ctx):
            raise ValueError(f"login failed with {ctx.secret('password')}")

    store, sched = make(clock, Leaky)
    sched.start([cfg("l", "leaky", password_file=str(f))])
    await settle(20)
    await sched.stop()
    assert "s3cr3tvalue" not in store.view("l").status.last_error


async def test_secret_not_in_logs(clock, caplog):
    Boom.message = "GET https://u:pw12345@example.com/x?token=abcdef failed; Authorization: Bearer xyz123456"
    store, sched = make(clock, Boom)
    with caplog.at_level("DEBUG"):
        sched.start([cfg("b", "boom")])
        await settle(20)
        await sched.stop()
    Boom.message = "connection refused"
    text = caplog.text + store.view("b").status.last_error
    for leak in ("pw12345", "abcdef", "xyz123456"):
        assert leak not in text


async def test_invalid_config_not_started(clock):
    store, sched = make(clock, Strict)
    sched.start([cfg("s", "strict", url=5)])
    await settle()
    await sched.stop()
    st = store.view("s").status
    assert st.state is SourceState.FAILED
    assert "url" in st.last_error


async def test_unknown_type_marks_failed(clock):
    store, sched = make(clock)
    sched.start([cfg("x", "nope")])
    await settle()
    await sched.stop()
    assert store.view("x").status.state is SourceState.FAILED


async def test_stale_detection_via_sweeper(clock):
    class Gate:
        def __init__(self):
            self.ev = asyncio.Event()

        async def __call__(self, d):
            if d == 5.0:  # sweeper: tick only when released
                await self.ev.wait()
                self.ev.clear()
            else:
                await asyncio.Event().wait()  # plugin restarts parked

    g = Gate()
    store, sched = make(clock, Good, sleep=g)
    sched.start([cfg("g1", "good")])  # interval 7, stale after 21 s
    await settle()
    assert store.view("g1").status.state is SourceState.FRESH
    clock.advance(30)
    g.ev.set()
    await settle()
    assert store.view("g1").status.state is SourceState.STALE
    await sched.stop()


async def test_reconfigure_start_stop_restart(clock):
    store, sched = make(clock, Hang)
    sched.start([cfg("a", "hang"), cfg("b", "hang")])
    await settle()
    ta = sched._instances["a"].task
    tb = sched._instances["b"].task
    await sched.reconfigure([cfg("a", "hang"), cfg("b", "hang", x=1), cfg("c", "hang")])
    await settle()
    assert not ta.done()
    assert tb.done() or tb.cancelled()
    assert sorted(sched.instance_ids()) == ["a", "b", "c"]
    assert sched._instances["b"].task is not tb
    await sched.reconfigure([cfg("c", "hang")])
    await settle()
    assert sched.instance_ids() == ["c"]
    await sched.stop()
    assert sched.instance_ids() == []


async def test_cancel_propagates(clock):
    store, sched = make(clock, Hang)
    sched.start([cfg("a", "hang")])
    await settle()
    t = sched._instances["a"].task
    await sched.stop()
    assert t.cancelled()


async def test_metrics(clock):
    Boom.runs = 0
    m = Metrics()
    store, sched = make(clock, Good, Boom, metrics=m)
    sched.start([cfg("g1", "good"), cfg("b", "boom")])
    await settle(50)
    await sched.stop()
    text = m.exposition()
    assert 'ttywall_source_up{source="g1"} 1' in text
    assert 'ttywall_source_up{source="b"} 0' in text
    assert 'ttywall_source_last_success_timestamp_seconds{source="g1"}' in text
    assert 'ttywall_plugin_errors_total{source="b",kind="error"}' in text


def test_redact_helpers():
    assert "pw" not in redact("see https://user:pw@example.com/")
    assert "secret" not in redact("password=secret123 next")
    assert redact("plain message") == "plain message"
    assert "topsecretvalue" not in redact("oops topsecretvalue here", ["topsecretvalue"])
    assert len(redact("x" * 1000)) <= 200


class Once(Plugin):
    """Publishes one crit item, then waits forever (a watch plugin)."""

    name = "once"

    async def run(self, ctx):
        ctx.publish(Snapshot(items=[Item("k", "disk", Severity.CRIT)]))
        await asyncio.Event().wait()


async def test_reconfigure_removes_dropped_source_and_its_problems(clock):
    store, sched = make(clock, Once, Hang)
    sched.start([cfg("w", "once"), cfg("h", "hang")])
    await settle()
    assert [p.source_id for p in store.problems()] == ["w"]
    store.ack_all()
    t = sched._instances["w"].task
    changes = await sched.reconfigure([cfg("h", "hang")])
    assert t.done() and changes["removed"] == ["w"]
    assert "w" not in store.source_ids()
    assert store.problems() == [] and store._acks == {}
    clock.advance(3600)
    store.tick()
    assert all(p.source_id != "w" for p in store.problems())  # no synthetic STALE problem for it
    # retyped id: old source dropped, new one starts from scratch
    changes = await sched.reconfigure([cfg("h", "once")])
    await settle()
    assert changes["removed"] == ["h"] and changes["started"] == ["h"]
    assert [p.source_id for p in store.problems()] == ["h"]
    await sched.stop()


async def test_reconfigure_applies_new_interval(clock):
    store, sched = make(clock, Once)
    sched.start([cfg("w", "once", interval="2s")])
    await settle()
    assert store.view("w").status.interval == 2
    changes = await sched.reconfigure([cfg("w", "once", interval="60s")])
    await settle()
    assert changes["restarted"] == ["w"]
    assert store.view("w").status.interval == 60
    clock.advance(30)
    store.sweep_stale()
    assert store.view("w").status.state is SourceState.FRESH  # 30 s < 3 x 60 s
    await sched.stop()


async def test_for_hold_promoted_without_new_publish(clock):
    store, sched = make(clock, Once, rules=[{"match": {"key": "k"}, "for": "60s"}])
    sched.start([cfg("w", "once")])
    await settle()
    assert store.problems() == []  # held back
    clock.advance(30)
    sched.promote_holds()
    assert store.problems() == []
    last_ok = store.view("w").status.last_ok
    clock.advance(31)
    sched.promote_holds()
    assert [p.severity for p in store.problems()] == [Severity.CRIT]
    assert store.view("w").status.last_ok == last_ok  # promotion is not a source update
    await sched.stop()


class FactReader(Plugin):
    name = "factreader"
    seen: list = []

    async def run(self, ctx):
        FactReader.seen = [ctx.fact("g1", "n"), ctx.fact("g1", "nope", "dflt"), ctx.fact("ghost", "n")]


class FactMaker(Plugin):
    name = "factmaker"

    async def run(self, ctx):
        ctx.publish(Snapshot(items=[], facts={"n": 42}))


async def test_plugin_reads_facts_of_other_sources(clock):
    store, sched = make(clock, FactMaker, FactReader, sleep=FakeSleep())
    sched.start([cfg("g1", "factmaker")])
    await settle()
    sched.start([cfg("r1", "factreader")])
    await settle()
    await sched.stop()
    assert FactReader.seen == [42, "dflt", None]


class HealthReader(Plugin):
    name = "healthreader"
    seen: list = []

    async def run(self, ctx):
        HealthReader.seen = [ctx.source_state("g1"), ctx.source_state("ghost")]


async def test_plugin_reads_health_of_other_sources(clock):
    store, sched = make(clock, FactMaker, HealthReader, sleep=FakeSleep())
    sched.start([cfg("g1", "factmaker")])
    await settle()
    sched.start([cfg("r1", "healthreader")])
    await settle()
    await sched.stop()
    h, ghost = HealthReader.seen
    assert h.state in ("fresh", "stale") and h.age is not None and h.age >= 0 and ghost is None
