"""bgp plugin against the fake RIPEstat Data API (synthetic data: documentation prefixes and ASNs only)."""

from __future__ import annotations

import logging

import jsonschema
import pytest

from tests.plugins.fakes.ripestat import FakeRipeStat
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.bgp import BgpPlugin, parse_asns, parse_prefixes

NOW = 1_800_000_000.0
LIST = ["192.0.2.0/24 AS64496 Office", "2001:db8::/32 AS64496 Lab v6"]


async def poll(rs, **config):
    h = Harness(BgpPlugin(), {"prefixes": LIST, "url": rs.url, **config})
    try:
        return await BgpPlugin().poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def rs():
    f = FakeRipeStat()
    await f.start()
    yield f
    await f.stop()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(BgpPlugin.config_schema)
    validate_options(BgpPlugin, {"id": "a", "type": "bgp", "prefixes": ["192.0.2.0/24"]})
    validate_options(BgpPlugin, {"id": "a", "type": "bgp", "prefixes": [{"prefix": "192.0.2.0/24", "origin": "AS64496"}]})
    for bad in ({"id": "a", "type": "bgp"}, {"id": "a", "type": "bgp", "prefixes": []},
                {"id": "a", "type": "bgp", "prefixes": ["x"], "severity": {"not_visible": "boom"}},
                {"id": "a", "type": "bgp", "prefixes": ["x"], "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(BgpPlugin, bad)
    assert BgpPlugin.api == 1 and not BgpPlugin.secrets


def test_parse_entries_and_check_config():
    got = parse_prefixes(["192.0.2.0/24 AS64496,as64497 Office", {"prefix": "2001:db8::/32"}, "198.51.100.0/24 Name"])
    assert got[0]["origins"] == (64496, 64497) and got[0]["name"] == "Office"
    assert got[1]["origins"] == () and got[1]["name"] == "2001:db8::/32"
    assert got[2]["name"] == "Name" and got[2]["origins"] == ()
    for bad in ([], ["nope"], ["192.0.2.1/24"], ["192.0.2.0/24", "192.0.2.0/24"], ["192.0.2.0/24 AS99999999999"],
                [{"prefix": "192.0.2.0/24", "origin": "x"}]):
        with pytest.raises(ValueError):
            parse_prefixes(bad)
    assert parse_asns(["AS64496", "64496", "as64511"]) == [64496, 64511]
    with pytest.raises(ValueError):
        parse_asns(["AS"])
    assert BgpPlugin.check_config({"prefixes": LIST}) is None
    assert BgpPlugin.check_config({"prefixes": ["bad"]}) == (["prefixes"], "bad-entry")
    assert BgpPlugin.check_config({"prefixes": LIST, "sourceapp": "a b"}) == (["sourceapp"], "bad-name")


async def test_healthy(rs):
    snap = await poll(rs, asns=["AS64496"])
    assert all(i.severity is Severity.OK for i in snap.items)
    assert snap.facts["total"] == 2 and snap.facts["ok"] == 2 and snap.facts["problems"] == 0
    row = snap.facts["prefixes"][0]
    assert row["visibility"] in (97, 98) and row["origins"] == [64496] and row["rpki"] == "valid"
    assert snap.facts["asns"] == [{"asn": 64496, "announced": 2, "unlisted": 0}]
    assert rs.violations == [] and rs.sourceapps == {"ttywall"}


async def test_not_visible_and_low_visibility_appear_and_clear(rs):
    rs.routes["192.0.2.0/24"].update(seeing=0, origins=[])
    rs.routes["2001:db8::/32"].update(seeing=100)
    k = by_key(await poll(rs))
    assert k["192.0.2.0/24"].severity is Severity.CRIT and k["192.0.2.0/24"].detail == "not visible"
    assert k["2001:db8::/32"].severity is Severity.WARN and "32%" in k["2001:db8::/32"].detail
    assert rs.count("rpki-validation") == 2  # the v4 one falls back to the expected origin
    rs.routes["192.0.2.0/24"].update(seeing=335, origins=[64496])
    rs.routes["2001:db8::/32"].update(seeing=305)
    assert all(i.severity is Severity.OK for i in (await poll(rs)).items)


async def test_min_visibility_is_an_option(rs):
    rs.routes["2001:db8::/32"].update(seeing=200)  # 65 %
    assert by_key(await poll(rs))["2001:db8::/32"].severity is Severity.WARN
    assert by_key(await poll(rs, min_visibility=50))["2001:db8::/32"].severity is Severity.OK


async def test_unexpected_origin_is_crit(rs):
    rs.routes["192.0.2.0/24"]["origins"] = [64496, 64511]
    it = by_key(await poll(rs))["192.0.2.0/24"]
    assert it.severity is Severity.CRIT and "AS64511" in it.detail and "expected AS64496" in it.detail
    # several origins allowed
    assert by_key(await poll(rs, prefixes=["192.0.2.0/24 AS64496,AS64511"]))["192.0.2.0/24"].severity is Severity.OK
    # no expected origin: any origin is fine
    assert by_key(await poll(rs, prefixes=["192.0.2.0/24"]))["192.0.2.0/24"].severity is Severity.OK


async def test_rpki_invalid_and_unknown(rs):
    rs.rpki[("64496", "192.0.2.0/24")] = "invalid_length"
    rs.rpki[("64496", "2001:db8::/32")] = "unknown"
    k = by_key(await poll(rs))
    assert k["192.0.2.0/24"].severity is Severity.CRIT and "invalid length" in k["192.0.2.0/24"].detail
    assert k["2001:db8::/32"].severity is Severity.INFO
    k = by_key(await poll(rs, severity={"rpki_unknown": "warn", "rpki_invalid": "warn"}))
    assert k["192.0.2.0/24"].severity is Severity.WARN and k["2001:db8::/32"].severity is Severity.WARN
    rs.rpki[("64496", "2001:db8::/32")] = "not_found"
    assert by_key(await poll(rs))["2001:db8::/32"].severity is Severity.INFO
    rs.rpki.clear()
    assert all(i.severity is Severity.OK for i in (await poll(rs)).items)


async def test_new_more_specific_and_unlisted_prefix(rs):
    rs.routes["192.0.2.0/24"]["more"] = [("192.0.2.128/25", 64511), ("192.0.2.0/24", 64496)]
    rs.announced["64496"] = ["192.0.2.0/24", "2001:db8::/32", "198.51.100.0/24", "192.0.2.0/25"]
    snap = await poll(rs, asns=["AS64496"])
    k = by_key(snap)
    ms = k["192.0.2.0/24/more-specific/192.0.2.128/25"]
    assert ms.severity is Severity.WARN and "AS64511" in ms.detail
    assert "192.0.2.0/24/more-specific/192.0.2.0/24" not in k
    un = k["AS64496/198.51.100.0/24"]
    assert un.severity is Severity.WARN and un.detail == "not in the prefix list"
    assert "AS64496/192.0.2.0/25" not in k  # inside a listed prefix: a more-specific, not an unlisted one
    assert snap.facts["asns"][0]["unlisted"] == 1
    # a prefix withdrawn earlier in RIPEstat's two-week window is not announced any more
    rs.withdrawn.add("198.51.100.0/24")
    snap2 = await poll(rs, asns=["AS64496"])
    assert "AS64496/198.51.100.0/24" not in by_key(snap2) and snap2.facts["asns"][0]["announced"] == 3
    # the prefix itself stays ok; listing the more-specific clears it
    assert k["192.0.2.0/24"].severity is Severity.OK
    k = by_key(await poll(rs, prefixes=LIST + ["192.0.2.128/25 AS64496"]))
    assert not any("more-specific" in x for x in k)


async def test_one_prefix_unreadable_others_stay(rs):
    del rs.routes["2001:db8::/32"]  # the fake answers 400
    snap = await poll(rs)
    k = by_key(snap)
    assert k["2001:db8::/32"].severity is Severity.UNKNOWN and k["192.0.2.0/24"].severity is Severity.OK
    assert snap.facts["prefixes"][-1]["state"] == "unknown" or snap.facts["prefixes"][0]["state"] == "unknown"


async def test_unreachable_and_errors_fail_the_source(rs):
    rs.status_override = 503
    with pytest.raises(ConnectionError):
        await poll(rs)
    rs.status_override = 429
    with pytest.raises(ConnectionError, match="rate limit"):
        await poll(rs)
    rs.status_override = 403
    with pytest.raises(AuthError):
        await poll(rs)
    rs.status_override = None
    h = Harness(BgpPlugin(), {"prefixes": LIST, "url": "http://127.0.0.1:9"})
    try:
        with pytest.raises(Exception):
            await BgpPlugin().poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_malformed_answers(rs):
    for raw in ("not json", "[]", '{"status": "ok"}', '{"status": "ok", "data": {"visibility": {}}}',
                '{"status": "error", "data": {}}',
                '{"status": "ok", "data": {"visibility": {"v4": {"ris_peers_seeing": "x", "total_ris_peers": 1}}}}'):
        rs.raw = raw
        with pytest.raises(ValueError):
            await poll(rs, prefixes=["192.0.2.0/24 AS64496"])
    assert rs.violations == []


async def test_test_method_and_rate(rs):
    h = Harness(BgpPlugin(), {"prefixes": LIST, "asns": ["AS64496"], "url": rs.url})
    try:
        assert await BgpPlugin().test(h.ctx) == "connected; 2 prefixes"
    finally:
        await h.sessions.close()
    assert rs.count("routing-status") == 2 and rs.count("rpki-validation") == 2 and rs.count("announced-prefixes") == 1
    assert rs.max_inflight <= 3 and rs.violations == []


async def test_sourceapp_option_and_no_secret_leak(rs, caplog):
    caplog.set_level(logging.DEBUG)
    await poll(rs, sourceapp="my-wall")
    assert rs.sourceapps == {"my-wall"}
    h = Harness(BgpPlugin(), {"prefixes": LIST, "url": rs.url, "sourceapp": "bad name!"})
    try:
        with pytest.raises(ValueError):
            await BgpPlugin().poll(h.ctx)
    finally:
        await h.sessions.close()
    # no credentials exist for this source: nothing to leak, the marker check is that logs stay quiet about answers
    assert "marker" not in caplog.text and rs.violations == []


async def test_widget_golden_frames(rs):
    rs.routes["192.0.2.0/24"]["origins"] = [64496, 64511]
    rs.routes["2001:db8::/32"].update(seeing=100)
    rs.rpki[("64496", "2001:db8::/32")] = "unknown"
    rs.routes["198.51.100.0/24"] = {"seeing": 300, "total": 340, "origins": [64497], "more": []}
    snap = await poll(rs, prefixes=LIST + ["198.51.100.0/24 AS64497 Customer"])
    view = view_of(snap, now=NOW)
    for wn in ("prefixes", "problems"):
        check_golden(f"bgp_{wn}", BgpPlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(rs):
    from ttywall.render.term import LINUX

    snap = await poll(rs)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in BgpPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (160, 45), (240, 67)):
                render(w({}), view, *size, LINUX)
    render(BgpPlugin.widgets["prefixes"]({"only_problems": True, "max": 1}), view_of(snap), 80, 24, LINUX)
