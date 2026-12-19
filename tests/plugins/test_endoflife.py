"""endoflife plugin against the fake endoflife.date API (synthetic data only)."""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

import jsonschema
import pytest

from tests.plugins.fakes.endoflife import FakeEndOfLife
from tests.plugins.harness import Harness, check_golden, view_of
from ttywall.plugin_api import Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.endoflife import EndOfLifePlugin, cycle_of, parse_entry, parse_fact_entry

NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc).timestamp()


@pytest.fixture
async def eol():
    f = FakeEndOfLife()
    await f.start()
    yield f
    await f.stop()


def make(eol, plugin=None, facts=None, **config):
    plugin = plugin or EndOfLifePlugin(now=lambda: NOW, pause=0)
    return Harness(plugin, {"url": eol.url, **config}, facts=facts)


async def poll(eol, products, plugin=None, facts=None, **config):
    h = make(eol, plugin, facts=facts, products=products, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(EndOfLifePlugin.config_schema)
    validate_options(EndOfLifePlugin, {"id": "e", "type": "endoflife", "products": ["debian:12"], "warn_days": 30,
                                       "interval": "1d"})
    for bad in ({"id": "e", "type": "endoflife"}, {"id": "e", "type": "endoflife", "products": []},
                {"id": "e", "type": "endoflife", "products": ["a"], "warn_days": 0},
                {"id": "e", "type": "endoflife", "products": ["a"], "severity": {"eol": "boom"}},
                {"id": "e", "type": "endoflife", "products": ["a"], "token": "x"}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(EndOfLifePlugin, bad)
    assert EndOfLifePlugin.api == 1 and EndOfLifePlugin.secrets == {}


def test_entries():
    assert parse_entry("Debian: 12") == ("debian", "12")
    assert parse_entry("kubernetes:1.33") == ("kubernetes", "1.33")
    assert parse_entry("postgresql") == ("postgresql", None)
    for bad in ("", "../x", "a/b:1", "debian:1 2", ":12"):
        with pytest.raises(ValueError):
            parse_entry(bad)


async def test_healthy_and_each_condition(eol):
    snap = await poll(eol, ["debian:12", "debian:11", "debian:10", "postgresql", "examplelts:2", "examplelts:1"])
    k = by_key(snap)
    assert k["debian/12"].severity is Severity.INFO and "support ended 2026-06-10" in k["debian/12"].detail
    assert k["debian/11"].severity is Severity.CRIT and "2026-08-31" in k["debian/11"].detail  # past EOL
    assert k["debian/10"].severity is Severity.CRIT
    assert k["postgresql/17"].severity is Severity.OK  # newest cycle
    assert k["examplelts/2"].severity is Severity.OK and "no end of life" in k["examplelts/2"].detail
    assert k["examplelts/1"].severity is Severity.CRIT
    assert snap.facts["products"] == 6


async def test_eol_soon_window_and_overrides(eol):
    eol.tables["debian"][1]["eol"] = "2027-02-01"  # 44 days away
    assert by_key(await poll(eol, ["debian:12"]))["debian/12"].severity is Severity.WARN
    assert by_key(await poll(eol, ["debian:12"], warn_days=30))["debian/12"].severity is Severity.INFO
    snap = await poll(eol, ["debian:12", "debian:10"], severity={"eol_soon": "info", "eol": "warn"})
    assert by_key(snap)["debian/12"].severity is Severity.INFO and by_key(snap)["debian/10"].severity is Severity.WARN
    eol.tables["debian"][1]["eol"] = "2028-06-10"  # clears
    assert by_key(await poll(eol, ["debian:12"], warn_days=30))["debian/12"].severity is Severity.INFO


async def test_cache_keeps_requests_few_and_is_polite(eol):
    t = [NOW]
    p = EndOfLifePlugin(now=lambda: t[0], pause=0)
    await poll(eol, ["debian:12", "debian:11", "postgresql"], plugin=p)
    await poll(eol, ["debian:12"], plugin=p)
    assert eol.count("debian") == 1 and eol.count("postgresql") == 1  # one request per product
    t[0] += 13 * 3600
    await poll(eol, ["debian:12"], plugin=p)
    assert eol.count("debian") == 2
    assert eol.violations == [] and all(m == "GET" for m, _ in eol.requests)


async def test_cache_follows_the_url_and_the_product_list(eol):
    p = EndOfLifePlugin(now=lambda: NOW, pause=0)
    await poll(eol, ["debian:12", "postgresql"], plugin=p)
    await poll(eol, ["debian:12"], plugin=p)
    assert list(p._cache) == [f"{eol.url}/api/debian.json"]  # postgresql dropped from the cache
    other = FakeEndOfLife()
    await other.start()
    try:
        await poll(other, ["debian:12"], plugin=p)  # a new url asks the new server, not the old cache
        assert other.count("debian") == 1 and list(p._cache) == [f"{other.url}/api/debian.json"]
    finally:
        await other.stop()


def test_list_shows_over_for_a_cycle_ended_without_a_date():
    from tests.plugins.harness import render
    from ttywall.core.state import Snapshot as S
    from ttywall.plugin_api import Item
    from ttywall.render.term import LINUX
    items = (Item("x/1", "x 1", Severity.CRIT, "end of life (no date)",
                  labels={"kind": "product", "product": "x", "cycle": "1", "eol": "", "days": "0"}),
             Item("y/2", "y 2", Severity.CRIT, "end of life on 2026-01-01",
                  labels={"kind": "product", "product": "y", "cycle": "2", "eol": "2026-01-01", "days": "-352"}))
    text = render(EndOfLifePlugin.widgets["list"]({}), view_of(S(items=items), now=NOW), 40, 8, LINUX)
    lines = [ln for ln in str(text).splitlines() if ln.startswith(("x ", "y "))]
    assert lines[0].startswith("x ") and "over" in lines[0] and "today" not in str(text)


async def test_stale_cache_survives_an_outage(eol):
    t = [NOW]
    p = EndOfLifePlugin(now=lambda: t[0], pause=0)
    await poll(eol, ["debian:12"], plugin=p)
    t[0] += 13 * 3600
    eol.status_override = 503
    snap = await poll(eol, ["debian:12"], plugin=p)
    assert by_key(snap)["debian/12"].severity is Severity.INFO and snap.facts["stale"] == 1


async def test_unreachable_and_http_errors_raise(eol):
    eol.status_override = 500
    with pytest.raises(ConnectionError):
        await poll(eol, ["debian:12"])
    await eol.stop()
    with pytest.raises(Exception):
        await poll(eol, ["debian:12"])


async def test_unknown_product_or_cycle_is_a_loud_failure(eol):
    del eol.tables["postgresql"]  # 404: configuration problem, loud
    with pytest.raises(ValueError, match="does not know the product 'postgresql'"):
        await poll(eol, ["debian:12", "postgresql"])
    with pytest.raises(ValueError, match="no cycle '99'"):
        await poll(eol, ["debian:99"])


async def test_malformed_answer_raises(eol):
    for raw in ("{}", "[]", "[1, 2]", "not json", '[{"cycle": "1", "eol": 5}]'):
        eol.raw = raw
        with pytest.raises(ValueError):
            await poll(eol, ["debian:1"])


async def test_test_method(eol):
    h = make(eol, products=["debian:10", "debian:13"])
    assert await h.plugin.test(h.ctx) == "connected; 2 products checked, 1 need attention"
    await h.sessions.close()


async def test_no_secret_or_log_leak(eol, caplog):
    caplog.set_level(logging.DEBUG)
    snap = await poll(eol, ["debian:12"])
    assert "token" not in json.dumps([i.__dict__ for i in snap.items], default=str).lower() + caplog.text.lower()


async def test_widget_golden_frames(eol):
    snap = await poll(eol, ["debian:13", "debian:12", "debian:11", "debian:10", "postgresql:16", "examplelts:2", "examplelts:1"])
    check_golden("endoflife_list", EndOfLifePlugin.widgets["list"]({}), view_of(snap, now=NOW))
    check_golden("endoflife_problems", EndOfLifePlugin.widgets["problems"]({}), view_of(snap, now=NOW))


def test_widget_survives_empty_and_tiny_views():
    from ttywall.core.state import Snapshot
    for w, h in ((40, 8), (1, 1), (0, 0)):
        from tests.plugins.harness import render
        from ttywall.render.term import LINUX
        render(EndOfLifePlugin.widgets["list"]({}), view_of(Snapshot()), w, h, LINUX)


async def test_no_login_so_no_auth_failed(eol):
    """endoflife.date needs no credentials: a 401/403 is an ordinary failure (never auth_failed), with back-off."""
    from ttywall.plugin_api import AuthError
    eol.status_override = 403
    with pytest.raises(ConnectionError) as e:
        await poll(eol, ["debian:12"])
    assert not isinstance(e.value, AuthError)


def test_fact_entries_and_cycle_matching():
    assert parse_fact_entry("Debian:fact:node1.os/version") == ("debian", "node1", "os/version")
    assert parse_fact_entry("debian:12") is None
    for bad in ("debian:fact:", "debian:fact:nodot", "bad name:fact:a.b"):
        with pytest.raises(ValueError):
            parse_fact_entry(bad)
    assert cycle_of("v1.33.2+k3s1", ["1.34", "1.33", "1.3"]) == "1.33"
    assert cycle_of("12.5", ["13", "12", "1"]) == "12"
    assert cycle_of("2025.1.2", ["2025.1", "2025"]) == "2025.1"
    assert cycle_of("14.0", ["13", "12"]) is None and cycle_of("120", ["12"]) is None


async def test_version_from_another_sources_fact(eol):
    facts = {("k8s1", "node/node1/version"): "v12.5+x", ("k8s1", "node/node2/version"): "12.1",
             ("ha1", "version"): "16.2"}
    snap = await poll(eol, ["debian:fact:k8s1.node/node1/version", "debian:fact:k8s1.node/node2/version",
                            "postgresql:fact:ha1.version"], facts=facts)
    rows = by_key(snap)
    assert set(rows) == {"debian/12", "postgresql/16"}  # two nodes on one cycle make one row
    assert rows["debian/12"].severity == Severity.INFO and rows["postgresql/16"].severity == Severity.OK


async def test_missing_fact_or_unknown_cycle_is_an_unknown_row_not_a_failure(eol):
    h = make(eol, facts={("a1", "v"): "99.1"}, products=["debian:fact:a1.v", "debian:fact:a1.nothing", "debian:11"])
    try:
        snap = await h.plugin.poll(h.ctx)
        assert h.plugin._pending is True
    finally:
        await h.sessions.close()
    rows = list(snap.items)
    assert [i.severity for i in rows if i.key.startswith("debian/fact")] == [Severity.UNKNOWN, Severity.UNKNOWN]
    assert "no release cycle" in rows[0].detail and "version not known" in rows[1].detail
    assert by_key(snap)["debian/11"].severity != Severity.UNKNOWN


async def test_fact_entry_reads_only_and_context_without_lookup():
    h = Harness(EndOfLifePlugin(), {"products": ["debian"]})
    try:
        assert h.ctx.fact("x", "y") is None and h.ctx.fact("x", "y", 5) == 5
    finally:
        await h.sessions.close()


async def test_fact_entry_that_cannot_be_read_keeps_its_own_row(eol):
    eol.tables["postgresql"] = [{"cycle": "1", "eol": 5}]  # unreadable table: an unknown row, not a failure
    snap = await poll(eol, ["postgresql", "postgresql:fact:a1.v", "debian:12"], facts={("a1", "v"): "1.2"})
    keys = [i.key for i in snap.items]
    assert keys == ["postgresql/latest", "postgresql/fact/a1.v", "debian/12"]  # no two rows share a key


async def test_missing_fact_polls_again_soon(eol, monkeypatch):
    import ttywall.plugins.endoflife as mod
    slept: list[float] = []

    async def fake_sleep(s):
        slept.append(s)
    monkeypatch.setattr(mod.asyncio, "sleep", fake_sleep)
    facts: dict = {}
    h = make(eol, facts=facts, products=["debian:fact:a1.v"])
    h.ctx.interval = 86400.0
    try:
        gen = h.plugin.collect(h.ctx)
        await gen.__anext__()
        facts[("a1", "v")] = "12.4"
        await gen.__anext__()
        await gen.__anext__()
    finally:
        await h.sessions.close()
    assert slept == [mod.PENDING_RETRY, 86400.0]


async def test_cache_survives_a_restart_within_the_state_limit(eol):
    t = [NOW]
    h1 = make(eol, EndOfLifePlugin(now=lambda: t[0], pause=0), products=["debian:12", "postgresql"])
    await h1.plugin.poll(h1.ctx)
    await h1.sessions.close()
    saved = h1.ctx.load_state()
    assert len(json.dumps(saved)) < 64 * 1024 and "Authorization" not in json.dumps(saved)
    assert eol.count("debian") == 1
    t[0] += 3600  # restart: a new plugin instance, the saved state carried over
    h2 = make(eol, EndOfLifePlugin(now=lambda: t[0], pause=0), products=["debian:12", "postgresql"])
    h2.ctx.save_state(json.loads(json.dumps(saved)))
    snap = await h2.plugin.poll(h2.ctx)
    await h2.sessions.close()
    assert eol.count("debian") == 1 and eol.count("postgresql") == 1  # no new request
    assert by_key(snap)["debian/12"].severity is not Severity.UNKNOWN
    t[0] += 13 * 3600  # expired: fetched again
    h3 = make(eol, EndOfLifePlugin(now=lambda: t[0], pause=0), products=["debian:12"])
    h3.ctx.save_state(json.loads(json.dumps(saved)))
    await h3.plugin.poll(h3.ctx)
    await h3.sessions.close()
    assert eol.count("debian") == 2


async def test_damaged_or_oversized_saved_state_is_ignored_or_trimmed(eol):
    h = make(eol, products=["debian:12"])
    h.ctx.save_state({"tables": {"x": "bad", "y": [1], f"{eol.url}/api/debian.json": [NOW + 10**6, [{"cycle": "1"}]]}})
    await h.plugin.poll(h.ctx)
    assert eol.count("debian") == 1  # the future-dated entry was not trusted
    await h.sessions.close()
    good = h.ctx.load_state()  # what that poll saved: a sound entry next to damaged ones still counts
    h = make(eol, products=["debian:12"])
    h.ctx.save_state({"tables": {"x": "bad", "z": [float("nan"), [{"cycle": "1"}]], **good["tables"]}})
    await h.plugin.poll(h.ctx)
    await h.sessions.close()
    assert eol.count("debian") == 1  # served from the saved table, no new request
    from ttywall.plugins import endoflife as m
    p = EndOfLifePlugin(now=lambda: NOW, pause=0)
    h = make(eol, p, products=["debian:12"])
    p._cache = {f"https://e/{n}": (NOW - n, [{"cycle": str(i), "eol": "2030-01-01"} for i in range(60)])
                for n in range(200)}
    p._dirty = True
    p._save(h.ctx)
    await h.sessions.close()
    tables = h.ctx.load_state()["tables"]
    assert 0 < len(tables) < 200 and len(json.dumps(tables)) <= m.STATE_BUDGET
    assert "https://e/0" in tables  # the newest is kept
