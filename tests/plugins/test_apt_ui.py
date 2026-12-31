"""apt_ui plugin against the fake apt-ui API (synthetic data only)."""

from __future__ import annotations

import json
import logging

import jsonschema
import pytest

from tests.plugins.fakes.apt_ui import FakeAptUi, server
from tests.plugins.harness import Harness, check_golden, render, view_of
from tests.plugins.s2_helpers import Clock, scheduled, wait_state
from ttywall.core.severity import is_problem
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.apt_ui import ALLOWED, AptUiPlugin
from ttywall.plugins.base import validate_options
from ttywall.render.term import LINUX

TOKEN = "aptui_synthetic-token-0001"
NOW = 1_800_000_000.0  # 2027-01-15T08:00:00Z
PATHS = ["/api/v1/servers", "/api/security/summary", "/api/stats/trend?days=30"]


@pytest.fixture
async def apt():
    f = FakeAptUi()
    await f.start()
    yield f
    await f.stop()


def mk(apt, token=TOKEN, **config):
    return Harness(AptUiPlugin(now=lambda: NOW), {"url": apt.url, **config}, {"token": token})


async def poll(apt, token=TOKEN, **config):
    h = mk(apt, token, **config)
    try:
        return await h.plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


def problems(snap):
    return {i.key for i in snap.items if is_problem(i.severity)}


def text(widget, snap, w=80, h=24, options=None, **kw):
    return render(AptUiPlugin.widgets[widget](options or {}), view_of(snap, now=NOW, **kw), w, h,
                  LINUX).split("--- fg")[0]


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(AptUiPlugin.config_schema)
    validate_options(AptUiPlugin, {"id": "a", "type": "apt_ui", "url": "https://apt.example.com",
                                   "token_file": "/run/secrets/t", "interval": 300})
    for bad in ({"id": "a", "type": "apt_ui"}, {"id": "a", "type": "apt_ui", "url": "https://x", "token": "c"},
                {"id": "a", "type": "apt_ui", "url": "https://x", "severity": {"security": "boom"}},
                {"id": "a", "type": "apt_ui", "url": "https://x", "max_age_hours": 0}):
        with pytest.raises((jsonschema.ValidationError, ValueError)):
            validate_options(AptUiPlugin, bad)
    assert AptUiPlugin.api == 1 and set(AptUiPlugin.secrets) == {"token"}


def test_the_allow_list_is_closed():
    assert ALLOWED == {"/api/v1/servers": {}, "/api/security/summary": {}, "/api/stats/trend": {"days": "30"}}


async def test_a_path_outside_the_list_is_never_sent(apt):
    h = mk(apt)
    try:
        for bad in ("/api/servers/reachability", "/api/servers", "/api/v1/servers/1/check",
                    "/api/v1/servers/1/upgrade", "/api/v1/servers/", "/api/config/export"):
            with pytest.raises(RuntimeError, match="allow-list"):
                await h.plugin._get(h.ctx, bad)
    finally:
        await h.sessions.close()
    assert apt.requests == []


async def test_healthy(apt):
    apt.servers = [server(1, "node1"), server(2, "node2")]
    snap = await poll(apt)
    assert [i.severity for i in snap.items] == [Severity.OK, Severity.OK]
    assert set(by_key(snap)) == {"server/1", "server/2"} and by_key(snap)["server/1"].detail == "up to date"
    f = snap.facts
    assert (f["servers_total"], f["up_to_date"], f["with_updates"], f["pending_packages"]) == (2, 2, 0, 0)
    assert (f["cve_open"], f["cve_critical"], f["cve_high"], f["cve_mttr_hours"]) == (9, 1, 4, 30.5)
    assert f["left_out"] == {} and {s.name for s in snap.series} == {"apt.pending", "apt.security"}
    assert [q for _, q in apt.requests] == PATHS
    assert apt.violations == [] and {m for m, _ in apt.requests} == {"GET"}


@pytest.mark.parametrize("change,severity,word", [
    ({"packages_available": 5, "security_packages": 2}, Severity.WARN, "security"),
    ({"packages_available": 5}, Severity.INFO, "updates"),
    ({"reboot_required": True}, Severity.WARN, "reboot"),
    ({"reachable": False}, Severity.CRIT, "down"),
    ({"status": "error"}, Severity.WARN, "failed"),
    ({"last_check": "2027-01-12T06:00:00Z"}, Severity.WARN, "old"),
    ({"status": None, "packages_available": None, "security_packages": None, "reboot_required": None,
      "last_check": None}, Severity.UNKNOWN, "never"),
])
async def test_each_condition_appears_and_clears(apt, change, severity, word):
    apt.servers = [server(1, "node1", **{}) | change]
    snap = await poll(apt)
    assert by_key(snap)["server/1"].severity is severity and snap.facts["servers"][0]["state"] == word
    apt.servers = [server(1, "node1")]
    assert by_key(await poll(apt))["server/1"].severity is Severity.OK


async def test_the_worst_condition_wins_and_every_one_is_named(apt):
    apt.servers = [server(1, "node1", 7, 2, reboot_required=True, reachable=False)]
    item = by_key(await poll(apt))["server/1"]
    assert item.severity is Severity.CRIT
    assert item.detail == ("unreachable, 2 security updates, reboot required, 5 other updates "
                           "(checked 2027-01-15 06:00 UTC)")


async def test_severity_options_and_max_age(apt):
    snap = await poll(apt)
    assert problems(snap) == {"server/1", "server/2"}
    snap = await poll(apt, severity={"security": "info", "reboot": "ok"})
    assert problems(snap) == set()
    apt.servers = [server(3, "node3", 4)]
    assert problems(await poll(apt, severity={"updates": "warn"})) == {"server/3"}
    assert problems(await poll(apt, max_age_hours=1)) == {"server/3"}


async def test_a_failed_or_missing_check_is_not_zero_updates(apt):
    apt.servers = [server(1, "node1", status="error"),
                   server(2, "node2", status=None, packages_available=None, security_packages=None,
                          reboot_required=None, last_check=None)]
    snap = await poll(apt)
    f = snap.facts
    assert (f["up_to_date"], f["check_failed"], f["never_checked"], f["pending_packages"]) == (0, 1, 1, 0)
    assert all(s["pending"] is None and s["security"] is None for s in f["servers"])


async def test_an_old_check_or_a_server_that_is_away_is_not_up_to_date(apt):
    apt.servers = [server(1, "node1", reachable=False), server(2, "node2", last_check="2027-01-01T06:00:00Z")]
    assert (await poll(apt)).facts["up_to_date"] == 0


async def test_disabled_servers_are_left_out(apt):
    apt.servers.append(server(4, "node4", 50, 50, enabled=False, reachable=False))
    snap = await poll(apt)
    assert "server/4" not in by_key(snap) and snap.facts["servers_total"] == 3
    assert snap.facts["security_packages"] == 3 and snap.facts["unreachable"] == 0


async def test_worst_first_and_never_cut_off(apt):
    apt.servers = [server(n, f"node{n:03d}") for n in range(1, 601)]
    apt.servers[-1]["reachable"] = False
    snap = await poll(apt, max_age_hours=48)
    assert snap.facts["servers_total"] == 600 and len(snap.items) == 500
    assert snap.facts["servers"][0]["name"] == "node600" and by_key(snap)["server/600"].severity is Severity.CRIT


async def test_optional_parts_off(apt):
    snap = await poll(apt, cves=False, trend=False)
    assert [q for _, q in apt.requests] == ["/api/v1/servers"]
    assert "cve_open" not in snap.facts and not snap.series
    assert "option cves" in text("cves", snap) and "option trend" in text("trend", snap)


@pytest.mark.parametrize("breakage", [401, 403, 404, 500, "shape", "huge"])
async def test_a_broken_optional_part_does_not_fail_the_source(apt, breakage):
    if breakage == "shape":
        apt.cves, apt.points = {"total": 1}, "no"
    elif breakage == "huge":
        apt.cves["open_total"] = apt.points[0]["pending_packages_total"] = 10**400
    else:
        apt.denied = {"/api/security/summary": breakage, "/api/stats/trend": breakage}
    snap = await poll(apt)
    word = "not permitted" if breakage in (401, 403) else "not available"
    assert snap.facts["left_out"] == {"cves": word, "trend": word}
    assert "cve_open" not in snap.facts and not snap.series and len(snap.items) == 3
    assert f"CVE counts: {word}" in text("cves", snap) and f"history: {word}" in text("trend", snap)


async def test_no_mttr_and_no_history_yet(apt):
    apt.cves["median_mttr_hours"] = None
    apt.points = []
    snap = await poll(apt)
    assert "cve_mttr_hours" not in snap.facts and "--" in text("cves", snap)
    assert "no history yet" in text("trend", snap)


async def test_wrong_token_is_an_auth_error_without_the_secret(apt, caplog):
    caplog.set_level(logging.DEBUG)
    with pytest.raises(AuthError) as e:
        await poll(apt, token="wrong-marker-token-9999")
    assert "wrong-marker-token-9999" not in str(e.value) + caplog.text
    apt.denied = {"/api/v1/servers": 403}
    with pytest.raises(AuthError, match="read scope"):
        await poll(apt)


async def test_scheduler_shows_auth_failed_and_failed(apt):
    cfg = {"id": "a", "type": "apt_ui", "url": apt.url, "token_env": "APT_TEST_TOKEN"}
    async with scheduled(Clock(), cfg, {"APT_TEST_TOKEN": "wrong-marker-token-9999"}) as store:
        await wait_state(store, "a", SourceState.AUTH_FAILED)
        assert "wrong-marker-token-9999" not in (store.view("a").status.last_error or "")
    await apt.stop()
    async with scheduled(Clock(), cfg, {"APT_TEST_TOKEN": TOKEN}) as store:
        await wait_state(store, "a", SourceState.FAILED)
        err = store.view("a").status.last_error or ""
        assert err and TOKEN not in err and not store.view("a").items


async def test_malformed_and_http_errors(apt):
    good = server(1, "node1")
    for raw in ("<html>oops</html>", "[1]", "{}", '{"servers": "no"}', '{"servers": [{"id": 1}]}',
                json.dumps({"servers": [good | {"packages_available": "many"}]}),
                json.dumps({"servers": [good | {"id": "../../users"}]})):
        apt.raw = raw
        with pytest.raises(ValueError):
            await poll(apt)
    apt.raw, apt.status_override = None, 502
    with pytest.raises(ConnectionError, match="502"):
        await poll(apt)


async def test_only_reads_and_secret_never_leaks(apt, caplog):
    caplog.set_level(logging.DEBUG)
    apt.token = marker = "aptui_marker-secret-4242"
    snap = await poll(apt, token=marker)
    blob = json.dumps([[i.title, i.detail, dict(i.labels)] for i in snap.items]) + \
        json.dumps(dict(snap.facts), default=str) + caplog.text
    assert marker not in blob and apt.violations == [] and {m for m, _ in apt.requests} == {"GET"}
    assert "192.0.2." not in blob  # host names of the fleet are not published


async def test_test_method(apt):
    apt.servers.append(server(4, "node4", enabled=False))
    h = mk(apt)
    try:
        assert await h.plugin.test(h.ctx) == "connected; 3 enabled servers"
    finally:
        await h.sessions.close()


async def fleet(apt):
    apt.servers += [server(4, "node4", reachable=False), server(5, "node5", status="error"),
                    server(6, "node6", status=None, packages_available=None, security_packages=None,
                           reboot_required=None, last_check=None)]
    return await poll(apt)


async def test_widgets(apt):
    snap = await fleet(apt)
    out = text("servers", snap)
    assert out.index("DOWN") < out.index("NEVER") < out.index("SECURITY") < out.index("OK")
    only = text("servers", snap, options={"problems": True})
    assert "node1" in only and "node6" in only and "node3" not in only
    assert "1/6" in text("summary", snap, 40, 8) and "open CVEs" in text("summary", snap)
    assert "1.3 d" not in text("cves", snap) and "30.5 h" in text("cves", snap)


async def test_widget_golden_frames(apt):
    view = view_of(await fleet(apt), now=NOW)
    for name in ("summary", "servers", "cves", "trend", "problems"):
        check_golden(f"apt_ui_{name}", AptUiPlugin.widgets[name]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(apt):
    snap = await poll(apt)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap, now=NOW)):
        for w in AptUiPlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (240, 67)):
                render(w({}), view, *size, LINUX)
    assert "STALE" in text("summary", snap, state=SourceState.STALE, age=300)
