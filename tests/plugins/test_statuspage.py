"""statuspage plugin against the fake Atlassian Statuspage (synthetic data only)."""

from __future__ import annotations

import logging

import aiohttp
import jsonschema
import pytest

from tests.plugins.fakes.uptime import FakeStatuspage
from tests.plugins.harness import Harness, check_golden, render, view_of
from ttywall.core.state import Snapshot, SourceState
from ttywall.plugin_api import AuthError, Severity
from ttywall.plugins.base import validate_options
from ttywall.plugins.statuspage import StatuspagePlugin, parse_pages

NOW = 1_800_000_000.0


async def poll(plugin, fakes, **config):
    fakes = fakes if isinstance(fakes, list) else [fakes]
    pages = config.pop("pages", None) or [f"{f.name} | {f.url}" for f in fakes]
    h = Harness(plugin, {"pages": pages, **config})
    try:
        return await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


def by_key(snap):
    return {i.key: i for i in snap.items}


@pytest.fixture
async def sp():
    f = FakeStatuspage()
    await f.start()
    yield f
    await f.stop()


def test_schema_is_valid_and_strict():
    jsonschema.Draft202012Validator.check_schema(StatuspagePlugin.config_schema)
    validate_options(StatuspagePlugin, {"id": "a", "type": "statuspage", "pages": ["https://status.example.com"]})
    for bad in ({"id": "a", "type": "statuspage"}, {"id": "a", "type": "statuspage", "pages": []},
                {"id": "a", "type": "statuspage", "pages": ["x"], "severity": {"major": "boom"}},
                {"id": "a", "type": "statuspage", "pages": ["x"], "bogus": 1}):
        with pytest.raises(jsonschema.ValidationError):
            validate_options(StatuspagePlugin, bad)
    assert StatuspagePlugin.api == 1 and not StatuspagePlugin.secrets


def test_parse_pages():
    got = parse_pages(["Example | https://status.example.com/", "https://status.example.net/foo",
                       "Raw | https://status.example.org/api/v2/summary.json"])
    assert got == [("Example", "https://status.example.com/api/v2/summary.json"),
                   ("status.example.net", "https://status.example.net/foo/api/v2/summary.json"),
                   ("Raw", "https://status.example.org/api/v2/summary.json")]
    for bad in ([], ["ftp://x.example.com"], ["Name | nothing"], ["a | https://x.example.com", "a | https://y.example.com"]):
        with pytest.raises(ValueError):
            parse_pages(bad)


async def test_healthy_page(sp):
    snap = await poll(StatuspagePlugin(), sp)
    assert all(i.severity is Severity.OK for i in snap.items) and len(snap.items) == 3
    assert snap.facts["total"] == 1 and snap.facts["ok"] == 1 and snap.facts["pages"][0]["state"] == "ok"
    assert snap.facts["pages"][0]["text"] == "All Systems Operational"


async def test_states_incident_and_maintenance(sp):
    sp.components = [sp.comp("c1", "API", "major_outage"), sp.comp("c2", "Dashboard", "degraded_performance"),
                     sp.comp("c3", "Webhooks", "partial_outage"), sp.comp("c4", "Jobs", "under_maintenance"),
                     sp.comp("g1", "Group", group=True)]
    sp.incidents = [{"name": "Elevated API errors", "impact": "major", "created_at": "2026-01-01T09:00:00Z",
                     "components": [{"id": "c1", "name": "API"}]}]
    snap = await poll(StatuspagePlugin(), sp)
    k = by_key(snap)
    assert set(k) == {f"Example Cloud/{n}" for n in ("API", "Dashboard", "Webhooks", "Jobs")}  # groups skipped
    assert k["Example Cloud/API"].severity is Severity.CRIT and k["Example Cloud/API"].detail == "Elevated API errors"
    assert k["Example Cloud/API"].since is not None
    assert k["Example Cloud/Dashboard"].severity is Severity.WARN and k["Example Cloud/Dashboard"].detail == "degraded"
    assert k["Example Cloud/Webhooks"].severity is Severity.WARN
    assert k["Example Cloud/Jobs"].severity is Severity.INFO
    row = snap.facts["pages"][0]
    assert row["state"] == "outage" and row["incident"] == "Elevated API errors" and row["problems"] == 4
    k = by_key(await poll(StatuspagePlugin(), sp, severity={"major": "warn", "partial": "crit"}))
    assert k["Example Cloud/API"].severity is Severity.WARN and k["Example Cloud/Webhooks"].severity is Severity.CRIT


async def test_component_filter_and_componentless_items(sp):
    sp.components[0] = sp.comp("c1", "API", "major_outage")
    k = by_key(await poll(StatuspagePlugin(), sp, components=["dash*"]))  # case-insensitive
    assert set(k) == {"Example Cloud/Dashboard"} and k["Example Cloud/Dashboard"].severity is Severity.OK
    sp.incidents = [{"name": "DNS trouble", "impact": "minor", "components": []}]
    sp.maintenances = [{"name": "Database upgrade", "status": "in_progress", "components": [],
                        "scheduled_for": "2026-01-01T08:00:00Z"},
                       {"name": "Later", "status": "scheduled", "components": []}]
    k = by_key(await poll(StatuspagePlugin(), sp))
    assert k["Example Cloud/incident"].severity is Severity.WARN
    assert k["Example Cloud/maintenance"].severity is Severity.INFO and "Later" not in str(k)


async def test_several_pages_one_unreachable(sp):
    other = FakeStatuspage("Other Net")
    await other.start()
    try:
        pages = [f"Example Cloud | {sp.url}", f"Other Net | {other.url}"]
        other.components[1] = other.comp("c2", "Dashboard", "degraded_performance")
        snap = await poll(StatuspagePlugin(), [sp, other], pages=pages)
        assert [r["name"] for r in snap.facts["pages"]] == ["Other Net", "Example Cloud"]  # worst first
        other.status_override = 503
        snap = await poll(StatuspagePlugin(), [sp, other], pages=pages)
        k = by_key(snap)
        assert k["Other Net"].severity is Severity.UNKNOWN and "503" in k["Other Net"].detail
        assert snap.facts["pages"][0]["state"] == "unreachable" and snap.facts["ok"] == 1
        sp.status_override = 500
        with pytest.raises(ConnectionError):
            await poll(StatuspagePlugin(), [sp, other], pages=pages)
    finally:
        await other.stop()


async def test_errors_and_read_only(sp):
    for raw in ("<html>x</html>", '{"a": 1}', "[]",
                '{"components": [{"name": "x", "status": "operational"}], "incidents": 5}'):
        sp.raw = raw
        with pytest.raises((ValueError, TypeError)):
            await poll(StatuspagePlugin(), sp)
    sp.raw = None
    sp.status_override = 404
    with pytest.raises(ConnectionError, match="404"):
        await poll(StatuspagePlugin(), sp)
    sp.status_override = None
    assert (await poll(StatuspagePlugin(), sp)).facts["total"] == 1
    assert sp.violations == []


async def test_etag_revalidation_and_problem_clears(sp):
    plugin = StatuspagePlugin()
    h = Harness(plugin, {"pages": [f"X | {sp.url}"]})
    try:
        first = await plugin.poll(h.ctx)
        second = await plugin.poll(h.ctx)
        assert sp.not_modified == 1 and len(second.items) == len(first.items) == 3
        sp.components[0] = sp.comp("c1", "API", "major_outage")
        sp.etag = '"v2"'
        assert by_key(await plugin.poll(h.ctx))["X/API"].severity is Severity.CRIT
        sp.components[0] = sp.comp("c1", "API")
        sp.etag = '"v3"'
        assert by_key(await plugin.poll(h.ctx))["X/API"].severity is Severity.OK
        await sp.stop()
        with pytest.raises(aiohttp.ClientError):
            await plugin.poll(h.ctx)
    finally:
        await h.sessions.close()


async def test_test_method(sp):
    h = Harness(StatuspagePlugin(), {"pages": [f"X | {sp.url}"]})
    try:
        assert await StatuspagePlugin().test(h.ctx) == "connected; 1 page"
    finally:
        await h.sessions.close()


async def test_widget_golden_frames(sp):
    sp.components[0] = sp.comp("c1", "API", "major_outage")
    sp.incidents = [{"name": "Elevated API errors", "impact": "major", "created_at": "2026-01-01T09:00:00Z",
                     "components": [{"id": "c1"}]}]
    other = FakeStatuspage("Other Net")
    await other.start()
    try:
        snap = await poll(StatuspagePlugin(), [sp, other])
    finally:
        await other.stop()
    # since is derived from the fixture's fixed date: pin it relative to NOW
    for r in snap.facts["pages"]:
        if r["since"]:
            r["since"] = NOW - 5400
    view = view_of(snap, now=NOW)
    for wn in ("list", "tiles", "problems"):
        check_golden(f"statuspage_{wn}", StatuspagePlugin.widgets[wn]({}), view)


async def test_widgets_survive_tiny_empty_and_stale_views(sp):
    from ttywall.render.term import LINUX

    snap = await poll(StatuspagePlugin(), sp)
    for view in (view_of(Snapshot()), view_of(Snapshot(), state=SourceState.STALE, age=300),
                 view_of(snap, state=SourceState.STALE, age=300), view_of(snap)):
        for w in StatuspagePlugin.widgets.values():
            for size in ((40, 8), (1, 1), (0, 0), (160, 45), (240, 67)):
                render(w({}), view, *size, LINUX)
        render(StatuspagePlugin.widgets["list"]({"only_problems": True, "max": 2}), view, 80, 24, LINUX)


async def test_private_page_is_auth_failed(sp, caplog):
    caplog.set_level(logging.DEBUG)
    sp.status_override = 401
    with pytest.raises(AuthError):
        await poll(StatuspagePlugin(), sp)
    assert "synthetic" not in caplog.text and sp.violations == []


async def test_no_leak_of_url_userinfo_or_query_marker(sp, caplog):
    caplog.set_level(logging.DEBUG)
    url = sp.url.replace("http://", "http://user:marker-pass-9999@") + "/?token=marker-token-9999"
    sp.status_override = 503
    with pytest.raises(ConnectionError) as err:
        await poll(StatuspagePlugin(), sp, pages=[f"X | {url}"])
    assert "marker" not in str(err.value) and "marker" not in caplog.text
    sp.status_override = None
    snap = await poll(StatuspagePlugin(), sp, pages=[f"X | {url}"])
    assert "marker" not in repr(snap) and sp.violations == []


async def test_unknown_status_and_one_malformed_page_stay_local(sp):
    sp.components[1] = sp.comp("c2", "Dashboard", "some_new_status")
    k = by_key(await poll(StatuspagePlugin(), sp))
    assert k["Example Cloud/Dashboard"].severity is Severity.UNKNOWN and k["Example Cloud/API"].severity is Severity.OK
    other = FakeStatuspage("Other Net")
    await other.start()
    try:
        other.raw = '{"components": [{"name": "x", "status": "operational"}], "incidents": 5}'
        snap = await poll(StatuspagePlugin(), [sp, other])
        k = by_key(snap)
        assert k["Other Net"].severity is Severity.UNKNOWN and "unexpected answer" in k["Other Net"].detail
        assert "Example Cloud/API" in k and snap.facts["pages"][0]["state"] == "unreachable"
    finally:
        await other.stop()


async def test_upcoming_maintenance(sp):
    import time
    from datetime import datetime, timezone

    from ttywall.render.term import LINUX

    def iso(h):
        return datetime.fromtimestamp(time.time() + h * 3600, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    sp.maintenances = [{"id": "m1", "name": "Soon", "status": "scheduled", "scheduled_for": iso(3), "components": []},
                       {"id": "m2", "name": "Soon", "status": "scheduled", "scheduled_for": iso(5), "components": []},
                       {"name": "Far", "status": "scheduled", "scheduled_for": iso(72), "components": []},
                       {"name": "Past", "status": "scheduled", "scheduled_for": iso(-3), "components": []},
                       {"name": "Other", "status": "scheduled", "scheduled_for": iso(2),
                        "components": [{"name": "Billing"}]}]
    snap = await poll(StatuspagePlugin(), sp)
    k = by_key(snap)
    up = sorted(x for x in k if "/upcoming/" in x)
    # two windows with the same name stay two items; the start is ahead, so ``since`` is left to the store
    assert up == ["Example Cloud/upcoming/Other", "Example Cloud/upcoming/m1", "Example Cloud/upcoming/m2"]
    it = k["Example Cloud/upcoming/m1"]
    assert it.severity is Severity.INFO and it.title == "Example Cloud/upcoming: Soon" and it.since is None
    assert it.detail.startswith("maintenance starts in ")
    row = snap.facts["pages"][0]
    assert row["state"] == "ok" and row["upcoming"] == 3 and row["next_name"] == "Other"
    text = render(StatuspagePlugin.widgets["list"]({}), view_of(snap, now=time.time()), 80, 8, LINUX)
    assert "maint in 1h: Other" in text  # nothing else to say on the row: the next window shows
    for size in ((40, 8), (160, 45), (240, 67)):
        render(StatuspagePlugin.widgets["list"]({}), view_of(snap), *size, LINUX)
    # a components filter keeps only windows that name a matching component
    k = by_key(await poll(StatuspagePlugin(), sp, components=["bill*"]))
    assert [x for x in k if "/upcoming/" in x] == ["Example Cloud/upcoming/Other"]
    assert not any("upcoming" in x for x in by_key(await poll(StatuspagePlugin(), sp, upcoming_hours=0)))
    assert "Example Cloud/upcoming/Far" in by_key(await poll(StatuspagePlugin(), sp, upcoming_hours=100))


def test_pages_accept_name_url_objects():
    got = parse_pages([{"name": "Example", "url": "https://status.example.com"}, {"url": "https://status.example.net/"},
                       "Third | https://status.example.org"])
    assert [n for n, _ in got] == ["Example", "status.example.net", "Third"]
    assert got[0][1] == "https://status.example.com/api/v2/summary.json"
    validate_options(StatuspagePlugin, {"id": "a", "type": "statuspage", "pages": [{"name": "A", "url": "https://x.example.com"}]})
    with pytest.raises(Exception):
        validate_options(StatuspagePlugin, {"id": "a", "type": "statuspage", "pages": [{"name": "A"}]})
    with pytest.raises(ValueError):
        parse_pages([{"name": "A", "url": "nope"}])


# --- RSS / Atom feeds ---------------------------------------------------------------------------------------------

from datetime import datetime, timedelta, timezone  # noqa: E402

from tests.plugins.fakes.uptime import FakeStatusFeed  # noqa: E402
from ttywall.plugins.statuspage import feed_resolved, parse_feed  # noqa: E402


def _rss(items):
    body = "".join(f"<item><title>{t}</title><guid>{g}</guid><pubDate>{d}</pubDate>"
                   f"<description><![CDATA[{x}]]></description></item>" for g, t, d, x in items)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title>{body}</channel></rss>'


def _rfc(delta_h):
    return (datetime.now(timezone.utc) - timedelta(hours=delta_h)).strftime("%a, %d %b %Y %H:%M:%S +0000")


@pytest.fixture
async def feed():
    f = FakeStatusFeed()
    await f.start()
    yield f
    await f.stop()


def test_parse_pages_keeps_feed_urls():
    assert parse_pages(["F | https://status.example.com/history.rss?x=1"]) == [
        ("F", "https://status.example.com/history.rss")]


def test_feed_resolved_words():
    assert feed_resolved("<strong>Resolved</strong> - fixed. <strong>Investigating</strong> - looking")
    assert not feed_resolved("<strong>Monitoring</strong> - watching. <strong>Resolved</strong>".replace("<strong>", ""))
    assert not feed_resolved("Something odd happened")


async def test_rss_unresolved_entry_is_warn(feed):
    feed.raw = _rss([("a", "API errors", _rfc(1), "<p><strong>Investigating</strong> - we look</p>"),
                     ("b", "Old thing", _rfc(2), "<strong>Resolved</strong> - fixed"),
                     ("c", "Ancient", _rfc(24 * 10), "<strong>Investigating</strong>")])
    snap = await poll(StatuspagePlugin(), feed, pages=[f"F | {feed.url}/history.rss"])
    assert [(i.key, i.severity) for i in snap.items] == [("F/a", Severity.WARN)]
    assert snap.facts["pages"][0]["state"] == "degraded" and snap.facts["pages"][0]["since"]
    feed.raw = _rss([("a", "API errors", _rfc(1), "Resolved")])
    assert (await poll(StatuspagePlugin(), feed, pages=[f"F | {feed.url}/history.rss"])).facts["pages"][0]["state"] == "ok"
    assert feed.violations == []


async def test_atom_feed_and_sniffed_content(feed):
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    feed.raw = ('<feed xmlns="http://www.w3.org/2005/Atom"><entry><id>tag:e,1</id><title>DB slow</title>'
                f'<updated>{ts}</updated><content type="html">&lt;b&gt;Identified&lt;/b&gt; - cause found</content>'
                '</entry></feed>')
    feed.content_type = "application/atom+xml"
    snap = await poll(StatuspagePlugin(), feed, pages=[f"F | {feed.url}/history.atom"])
    assert snap.items[0].severity is Severity.WARN and snap.items[0].detail == "DB slow"


async def test_feed_refuses_entities_and_garbage(feed):
    evil = ('<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
            '<rss version="2.0"><channel><item><title>&x;</title></item></channel></rss>')
    with pytest.raises(ValueError, match="DOCTYPE"):
        parse_feed(evil.encode())
    for bad in ("<rss><channel>", "<html><body>x</body></html>"):
        feed.raw = bad
        with pytest.raises(ValueError):
            await poll(StatuspagePlugin(), feed, pages=[f"F | {feed.url}/history.rss"])


def test_feed_refuses_dtd_in_any_encoding_and_names_html():
    evil = '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE rss [<!ENTITY x "y">]><rss version="2.0"/>'
    with pytest.raises(ValueError, match="DOCTYPE"):
        parse_feed(evil.encode("utf-16"))
    with pytest.raises(ValueError, match="HTML"):
        parse_feed(b"<!DOCTYPE html><html><body>status</body></html>")


def test_feed_text_decides_before_title():
    assert feed_resolved("<strong>Resolved</strong> - fixed", "Monitoring service slow")
    assert not feed_resolved("<strong>Investigating</strong>", "[Resolved] earlier report")
    assert feed_resolved("no status word here", "[Resolved] API errors")
    doc = _rss([("m", "Monitoring stack slow", _rfc(1), "<strong>Resolved</strong> - fine again")]).encode()
    assert parse_feed(doc)["_feed"][0]["title"] == "Monitoring stack slow"


# --- instatus, Better Stack, status.io ----------------------------------------------------------------------------

from tests.plugins.fakes.uptime import FakeStatusOther  # noqa: E402


@pytest.fixture
async def other():
    f = FakeStatusOther()
    await f.start()
    yield f
    await f.stop()


def _iso(hours):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


async def test_instatus_is_found_once_and_read(other):
    other.documents["/summary.json"] = {
        "page": {"name": "Example", "status": "HASISSUES"},
        "activeIncidents": [{"name": "API errors", "started": _iso(-1), "status": "INVESTIGATING",
                             "impact": "MAJOROUTAGE"},
                            {"name": "Slow mail", "status": "MONITORING", "impact": "DEGRADEDPERFORMANCE"},
                            {"name": "Old", "status": "RESOLVED", "impact": "MAJOROUTAGE"}],
        "activeMaintenances": [{"name": "DB upgrade", "status": "NOTSTARTEDYET", "start": _iso(2)}]}
    plugin = StatuspagePlugin()
    h = Harness(plugin, {"pages": [f"I | {other.url}"]})
    try:
        snap = await plugin.poll(h.ctx)
        other.asked.clear()
        await plugin.poll(h.ctx)
        assert other.asked == ["/summary.json"]  # the address that answered is kept
    finally:
        await h.sessions.close()
    k = by_key(snap)
    assert k["I/API errors"].severity is Severity.CRIT and k["I/API errors"].since
    assert k["I/Slow mail"].severity is Severity.WARN and "I/Old" not in k
    assert [i.title for i in snap.items if "/upcoming/" in i.key] == ["I/upcoming: DB upgrade"]
    row = snap.facts["pages"][0]
    assert row["state"] == "outage" and row["components"] == 0 and row["upcoming"] == 1
    k = by_key(await poll(StatuspagePlugin(), other, pages=[f"I | {other.url}"], components=["*mail*"],
                          severity={"degraded": "crit"}))
    assert list(k) == ["I/Slow mail"] and k["I/Slow mail"].severity is Severity.CRIT
    other.documents["/summary.json"] = {"page": {"status": "HASISSUES"}}
    snap = await poll(StatuspagePlugin(), other, pages=[f"I | {other.url}/summary.json"])
    assert snap.facts["pages"][0]["state"] == "degraded"
    assert other.violations == []


async def test_betterstack(other):
    def res(rid, name, status):
        return {"type": "status_page_resource", "id": rid, "attributes": {"public_name": name, "status": status}}

    def report(rid, title, kind, state, start, end, affected):
        return {"type": "status_report", "id": rid, "attributes": {
            "title": title, "report_type": kind, "aggregate_state": state, "starts_at": start, "ends_at": end,
            "affected_resources": [{"status_page_resource_id": a} for a in affected]}}

    other.documents["/index.json"] = {
        "data": {"type": "status_page", "attributes": {"aggregate_state": "downtime"}},
        "included": [res("1", "API", "downtime"), res("2", "Web", "operational"), res("3", "Lab", "not_monitored"),
                     report("9", "API unreachable", "manual", "downtime", _iso(-1), None, ["1"]),
                     report("8", "Login trouble", "manual", "degraded", _iso(-1), None, []),
                     report("7", "Past", "manual", "resolved", _iso(-9), _iso(-8), ["1"]),
                     report("6", "Disk swap", "maintenance", "maintenance", _iso(3), _iso(4), ["2"])]}
    snap = await poll(StatuspagePlugin(), other, pages=[f"B | {other.url}"])
    k = by_key(snap)
    assert k["B/API"].severity is Severity.CRIT and k["B/API"].detail == "API unreachable"
    assert k["B/Web"].severity is Severity.OK and "B/Lab" not in k
    assert k["B/Login trouble"].severity is Severity.WARN
    assert k["B/upcoming/6"].severity is Severity.INFO
    assert snap.facts["pages"][0]["components"] == 2 and other.violations == []
    # a report written by hand about a resource whose monitor is still green
    manual = report("5", "Web is slow", "manual", "degraded", _iso(-1), None, ["2"])
    manual["attributes"]["affected_resources"][0]["status"] = "degraded"
    other.documents["/index.json"]["included"].append(manual)
    other.failing = {"/summary.json"}  # a guess answered with a 5xx does not stop the search
    k = by_key(await poll(StatuspagePlugin(), other, pages=[f"B | {other.url}"]))
    assert k["B/Web"].severity is Severity.WARN and k["B/Web"].detail == "Web is slow"


async def test_statusio(other):
    other.documents["/1.0/status/abc123"] = {"result": {
        "status_overall": {"status": "Partial Service Disruption", "status_code": 400},
        "status": [{"id": "c1", "name": "API", "status_code": 400}, {"id": "c2", "name": "CDN", "status_code": 100},
                   {"id": "c3", "name": "New", "status_code": 999}],
        "incidents": [{"name": "Packet loss", "datetime_open": _iso(-2), "components_affected": [{"_id": "c1"}]}],
        "maintenance": {"active": [], "upcoming": [{"_id": "m1", "name": "Router work",
                                                    "datetime_planned_start": _iso(5)}]}}}
    snap = await poll(StatuspagePlugin(), other, pages=[f"S | {other.url}/1.0/status/abc123"])
    k = by_key(snap)
    assert k["S/API"].severity is Severity.WARN and k["S/API"].detail == "Packet loss"
    assert k["S/CDN"].severity is Severity.OK and k["S/New"].severity is Severity.UNKNOWN
    assert k["S/upcoming/m1"].title == "S/upcoming: Router work"
    assert snap.facts["pages"][0]["text"] == "Partial Service Disruption"
    assert other.asked == ["/1.0/status/abc123"]


async def test_feed_address_without_suffix_and_nothing_found(other):
    other.documents["/feed"] = _rss([("a", "API errors", _rfc(1), "Investigating")])
    snap = await poll(StatuspagePlugin(), other, pages=[f"F | {other.url}/feed"])
    assert [i.key for i in snap.items] == ["F/a"]
    other.documents = {"/api/v2/summary.json": "<!DOCTYPE html><html></html>", "/index.json": {"hello": 1}}
    with pytest.raises(ValueError, match="HTML page"):  # the first address's answer is what gets reported
        await poll(StatuspagePlugin(), other, pages=[f"N | {other.url}"])
