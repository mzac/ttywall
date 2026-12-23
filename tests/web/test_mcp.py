"""#274: the MCP endpoint /mcp: off by default, API tokens only, scopes, Origin, both protocol eras, the two-step
configuration change and what it refuses."""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from tests.control.helpers import make_config
from tests.web.conftest import build_env, fresh  # noqa: F401
from ttywall.config import build_config
from ttywall.web import mcp_tools

MODERN = "2026-07-28"


@pytest.fixture
async def m():
    e = await build_env(config=replace(make_config(), mcp_enabled=True))
    e.read, e.control, e.admin = (e.add_token(s, s) for s in ("read", "control", "admin"))
    yield e
    await e.client.close()
    e.settings.close()


async def rpc(e, token, method, params=None, *, headers=None):
    h = {"Authorization": f"Bearer {token}"} if token else {}
    h.update(headers or {})
    return await e.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
                               headers=h)


async def tool(e, token, name, args=None, *, ok=True):
    r = await rpc(e, token, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status == 200, await r.text()
    res = (await r.json())["result"]
    text = res["content"][0]["text"]
    assert text.startswith(mcp_tools.NOTICE)
    assert res["isError"] is (not ok), text
    body = text[len(mcp_tools.NOTICE):]
    try:
        return json.loads(body)
    except ValueError:
        return body


async def names(e, token):
    r = await rpc(e, token, "tools/list")
    return {t["name"] for t in (await r.json())["result"]["tools"]}


def test_off_by_default():
    assert build_config({}).mcp_enabled is False
    assert build_config({"general": {"mcp": True}}).mcp_enabled is True


async def test_disabled_is_404():
    e = await build_env()
    tok = e.add_token("admin")
    for method in ("post", "get", "delete"):
        r = await getattr(e.client, method)("/mcp", headers={"Authorization": f"Bearer {tok}"})
        assert r.status == 404
    await e.client.close()
    e.settings.close()


async def test_read_only_token_cannot_change_anything(m):
    for name, t in mcp_tools.TOOLS.items():
        if t.level != "read":
            r = await rpc(m, m.read, "tools/call", {"name": name, "arguments": {}})
            assert r.status == 403, name


async def test_enabling_in_the_settings_is_not_open_while_the_default_password_stands(fresh):
    fresh.ctx.config_getter = lambda: replace(make_config(), mcp_enabled=True)
    tok = fresh.add_token("admin")
    assert (await rpc(fresh, tok, "tools/list")).status == 403


async def test_only_a_bearer_token_signs_in(m):
    r = await rpc(m, None, "tools/list")
    assert r.status == 401 and r.headers["WWW-Authenticate"] == "Bearer"
    assert (await rpc(m, "ttwa_1_wrong", "tools/list")).status == 401
    await m.login()  # a session cookie is not accepted, with or without the CSRF token
    assert (await rpc(m, None, "tools/list", headers=m.hdr())).status == 401
    assert (await rpc(m, m.read, "tools/list")).status == 200  # ... and does not get in the way of a token
    assert (await m.client.get("/mcp", headers={"Authorization": f"Bearer {m.read}"})).status == 405


async def test_origin_is_checked(m):
    for h in ({"Origin": "http://evil.example.com"}, {"Sec-Fetch-Site": "cross-site"}):
        assert (await rpc(m, m.admin, "tools/list", headers=h)).status == 403
    assert (await rpc(m, m.admin, "tools/list", headers={"Origin": m.origin})).status == 200


async def test_scopes_decide_the_tools(m):
    read, control, admin = [await names(m, t) for t in (m.read, m.control, m.admin)]
    assert read < control < admin
    assert "get_status" in read and "mute" not in read
    assert "mute" in control and "preview_config_change" not in control
    assert {"preview_config_change", "apply_config_change", "get_config"} <= admin
    assert not [n for n in admin if any(w in n for w in ("user", "token", "backup", "restore"))]
    for token, name in ((m.read, "mute"), (m.control, "get_config")):
        r = await rpc(m, token, "tools/call", {"name": name, "arguments": {}})
        assert r.status == 403
    assert m.store.muted_until is None


async def test_legacy_initialize(m):
    r = await rpc(m, m.read, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {}})
    d = (await r.json())["result"]
    assert d["protocolVersion"] == "2025-06-18" and d["capabilities"] == {"tools": {}} and "resultType" not in d
    r = await rpc(m, m.read, "initialize", {"protocolVersion": "1999-01-01"})
    assert (await r.json())["result"]["protocolVersion"] == "2025-11-25"
    r = await m.client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                            headers={"Authorization": f"Bearer {m.read}"})
    assert r.status == 202
    r = await rpc(m, m.read, "tools/list", headers={"MCP-Protocol-Version": "1999-01-01"})
    assert r.status == 400 and (await r.json())["error"]["code"] == -32022


async def test_per_request_protocol(m):
    meta = {"io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientCapabilities": {}}
    head = {"MCP-Protocol-Version": MODERN, "Mcp-Method": "server/discover"}
    r = await rpc(m, m.read, "server/discover", {"_meta": meta}, headers=head)
    d = (await r.json())["result"]
    assert MODERN in d["supportedVersions"] and d["resultType"] == "complete" and d["cacheScope"] == "private"
    call = {"_meta": meta, "name": "get_status", "arguments": {}}
    head = {"MCP-Protocol-Version": MODERN, "Mcp-Method": "tools/call", "Mcp-Name": "get_status"}
    r = await rpc(m, m.read, "tools/call", call, headers=head)
    assert (await r.json())["result"]["isError"] is False
    for bad in ({"Mcp-Name": "mute"}, {"Mcp-Method": "tools/list"}, {"MCP-Protocol-Version": "2025-11-25"}):
        r = await rpc(m, m.read, "tools/call", call, headers={**head, **bad})
        assert r.status == 400 and (await r.json())["error"]["code"] == -32020, bad
    r = await rpc(m, m.read, "resources/list", {"_meta": meta},
                  headers={"MCP-Protocol-Version": MODERN, "Mcp-Method": "resources/list"})
    assert r.status == 404 and (await r.json())["error"]["code"] == -32601


async def test_read_and_control(m):
    from ttywall.plugin_api import Item, Severity, Snapshot
    m.store.register_source("s1", 600)
    m.store.publish("s1", Snapshot(items=[Item("s1/x/a", "disk\x1b[31m full", Severity.CRIT)]))
    doc = await tool(m, m.read, "get_problems")
    key = doc["problems"][0]["key"]
    assert "\x1b" not in json.dumps(doc, ensure_ascii=False)
    assert (await tool(m, m.control, "acknowledge_problems", {"keys": [key]}))["acked"] == 1
    assert (await tool(m, m.control, "unacknowledge_problems", {"keys": [key]}))["unacked"] == 1
    assert m.store.ack_time(key) is None
    await tool(m, m.control, "mute", {"minutes": 5})
    assert m.store.muted_until is not None
    await tool(m, m.control, "unmute")
    posted = await tool(m, m.control, "post_message", {"text": "Lunch at noon"})
    assert posted["origin"] == "mcp" and posted["by"] == "mcp:control"
    actors = {r["actor"] for r in m.settings.db.query("SELECT actor FROM audit")}
    assert "mcp:control" in actors and "token:control" not in actors
    bad = await tool(m, m.control, "mute", {"minutes": "soon"}, ok=False)
    assert "soon" not in json.dumps(bad)


async def test_rate_limit(m, monkeypatch):
    from ttywall.web import mcp
    monkeypatch.setattr(mcp, "RATE_WRITES", 2)
    for _ in range(2):
        await tool(m, m.control, "unmute")
    r = await rpc(m, m.control, "tools/call", {"name": "unmute"})
    assert r.status == 429 and r.headers["Retry-After"]
    await tool(m, m.control, "get_status")  # reading still works


PAGE = {"boxes": [{"widget": "clock", "at": [0, 0, 12, 4]}]}


async def preview(e, kind, oid, document=None, action="set", **kw):
    args = {"kind": kind, "id": oid, "action": action, **({"document": document} if document is not None else {})}
    return await tool(e, e.admin, "preview_config_change", args, **kw)


async def test_preview_then_apply(m):
    rev = m.settings.revision
    audits = m.settings.db.one("SELECT COUNT(*) AS n FROM audit")["n"]
    p = await preview(m, "page", "p1", PAGE)
    assert "clock" in p["diff"] and p["confirm"]
    assert m.settings.get_object("pages", "p1") is None and m.settings.revision == rev
    assert m.settings.db.one("SELECT COUNT(*) AS n FROM audit")["n"] == audits
    assert (await tool(m, m.admin, "apply_config_change", {"confirm": p["confirm"]}))["applied"]
    assert m.settings.get_object("pages", "p1").doc == PAGE
    assert m.settings.history(1)[0]["actor"] == "mcp:admin"
    again = await tool(m, m.admin, "apply_config_change", {"confirm": p["confirm"]}, ok=False)
    assert again["error"]["code"] == "no_preview"
    assert (await tool(m, m.admin, "get_config", {"kind": "page", "id": "p1"}))["page"] == PAGE
    assert "p1:" in await tool(m, m.admin, "export_config", {"kind": "page", "id": "p1"})
    gone = await preview(m, "page", "p1", action="delete")
    m.settings.put_object("pages", "other", PAGE)  # somebody else changes the configuration in between
    stale = await tool(m, m.admin, "apply_config_change", {"confirm": gone["confirm"]}, ok=False)
    assert stale["error"]["code"] == "conflict" and m.settings.get_object("pages", "p1") is not None


async def test_readonly_and_file_managed(m):
    m.settings.put_object("pages", "p1", PAGE)
    m.settings.db.execute("UPDATE pages SET origin='file' WHERE id='p1'")
    r = await preview(m, "page", "p1", action="delete", ok=False)
    assert r["error"]["code"] == "managed_by_file"
    m.ctx.readonly = True
    r = await preview(m, "page", "p2", PAGE, ok=False)
    assert r["error"]["code"] == "managed_by_file"


async def test_what_configuration_refuses(m, monkeypatch):
    src = {"type": "http_snapshot", "config": {"url": "http://node1.example.com/s", "token_file": "/etc/passwd"}}
    r = await preview(m, "source", "h1", src, ok=False)
    assert "references to files" in r["error"]["message"]
    monkeypatch.setenv("TTYWALL_ALLOW_EXEC", "1")
    r = await preview(m, "source", "e1", {"type": "exec", "config": {"command": ["true"]}}, ok=False)
    assert r["error"]["code"] == "not_over_mcp"
    for section, doc in (("mqtt", {"host": "mqtt.example.com"}),
                         ("general", {"proxy_signin": {"enabled": True, "user_header": "X-User"}}),
                         ("general", {"mcp": True})):
        r = await preview(m, "settings", section, doc, ok=False)
        assert r["error"]["code"] == "not_over_mcp", (section, doc)
    assert "after" in (await preview(m, "settings", "general", {"instance": "wall2"}))["diff"]


async def test_a_source_with_a_secret_keeps_its_destination(m):
    cfg = {"url": "http://node1.example.com/s"}
    m.settings.put_object("plugins", "h1", {"id": "h1", "type": "http_snapshot", **cfg})
    m.settings.set_secret("plugins", "h1", "token", "very-secret-value")
    moved = {"type": "http_snapshot", "config": {"url": "http://198.51.100.7/s"}}
    r = await preview(m, "source", "h1", moved, ok=False)
    assert r["error"]["code"] == "not_over_mcp"
    p = await preview(m, "source", "h1", {"type": "http_snapshot", "config": {**cfg, "interval": "5m"}})
    assert p["confirm"]
    for out in (await tool(m, m.admin, "get_config", {"kind": "source", "id": "h1"}),
                await tool(m, m.admin, "export_config", {"kind": "source", "id": "h1"}), p):
        assert "very-secret-value" not in json.dumps(out)


async def test_screen_text_hides_wifi_codes(m):
    page = {"boxes": [{"widget": "qr", "at": [0, 0, 12, 12], "options": {"type": "wifi", "ssid": "example"}}]}
    m.ctx.config_getter().pages["wifi"] = page
    text = await tool(m, m.read, "get_screen_text", {"page": "wifi"})
    assert not set(text) & set("\u2580\u2584\u2588")


async def test_round_trip_of_what_get_config_shows(m):
    m.settings.put_object("plugins", "h1", {"id": "h1", "type": "http_snapshot", "url": "http://node1.example.com/s"})
    m.settings.set_secret("plugins", "h1", "token", "very-secret-value")
    seen = await tool(m, m.admin, "get_config", {"kind": "source", "id": "h1"})
    p = await preview(m, "source", "h1", {"type": "http_snapshot", "config": {**seen["config"], "timeout": 5}})
    await tool(m, m.admin, "apply_config_change", {"confirm": p["confirm"]})
    assert m.settings.get_object("plugins", "h1").doc["timeout"] == 5
    assert m.settings.get_secret("plugins", "h1", "token") == "very-secret-value"
    off = await preview(m, "source", "h1", {"enabled": False})
    assert "enabled: false" in off["diff"]


async def test_preview_of_rules_dashboards_and_displays(m):
    m.settings.put_object("pages", "p1", PAGE)
    assert (await preview(m, "settings", "rules", [{"match": {"source": "s1"}, "action": "ignore"}]))["confirm"]
    assert (await preview(m, "dashboard", "main", {"pages": ["p1"]}))["confirm"]
    assert m.settings.get_object("dashboards", "main") is None
    assert m.settings.get_section("rules") is None


async def test_round_trip_of_a_page_with_masked_values(m):
    page = {"boxes": [{"widget": "qr", "at": [0, 0, 4, 6], "options": {"ssid": "example", "password_secret": "qr_abcd1"}}]}
    m.settings.put_object("pages", "wifi", page)
    m.settings.set_secret("pages", "wifi", "qr_abcd1", "very-secret-value")
    seen = (await tool(m, m.admin, "get_config", {"kind": "page", "id": "wifi"}))["page"]
    assert "qr_abcd1" not in json.dumps(seen)
    seen["boxes"][0]["at"] = [0, 0, 6, 6]
    p = await preview(m, "page", "wifi", seen)
    assert m.settings.get_secret("pages", "wifi", "qr_abcd1")  # the preview pruned nothing
    await tool(m, m.admin, "apply_config_change", {"confirm": p["confirm"]})
    box = m.settings.get_object("pages", "wifi").doc["boxes"][0]
    assert box["options"]["password_secret"] == "qr_abcd1" and box["at"] == [0, 0, 6, 6]
    assert m.settings.get_secret("pages", "wifi", "qr_abcd1") == "very-secret-value"
    seen["boxes"].insert(0, PAGE["boxes"][0])  # which box the mask belongs to is not known any more: refused, not stored
    r = await preview(m, "page", "wifi", seen, ok=False)
    assert "masked value" in r["error"]["message"]
    r = await preview(m, "page", "copy", seen, ok=False)
    assert "masked value" in r["error"]["message"]


async def test_a_masked_plain_option_is_not_sent_to_a_new_address(m):
    """A secret-looking option stored in the clear is masked by get_config: "(hidden)" must not follow a new URL."""
    from ttywall.web.context import redact
    old = {"id": "h1", "type": "http_snapshot", "url": "http://node1.example.com/s"}
    m.settings.put_object("plugins", "h1", old)
    m.settings.db.execute("UPDATE plugins SET json=? WHERE id='h1'", (json.dumps({**old, "api_key": "plain-value"}),))
    assert redact({"api_key": "plain-value"}) == {"api_key": "(hidden)"}
    moved = {"type": "http_snapshot", "config": {"url": "http://198.51.100.7/s", "api_key": "(hidden)"}}
    r = await preview(m, "source", "h1", moved, ok=False)
    assert r["error"]["code"] == "not_over_mcp", r


async def test_two_tokens_of_the_same_name_do_not_share_a_confirmation(m):
    import hashlib
    p = await preview(m, "page", "p1", PAGE)
    m.settings.db.execute("INSERT INTO api_tokens (name, token_hash, scope, created) VALUES ('admin',?,'admin',1)",
                          (hashlib.sha256(b"ttwa_9_other").hexdigest(),))
    r = await tool(m, "ttwa_9_other", "apply_config_change", {"confirm": p["confirm"]}, ok=False)
    assert r["error"]["code"] == "no_preview"
    assert (await tool(m, m.admin, "apply_config_change", {"confirm": p["confirm"]}))["applied"]


async def test_display_screen_text_and_assignment(m):
    from ttywall.render.cells import Grid
    row, _key = m.ctx.displays.create("wall-a", actor="t")
    g = Grid(12, 3)
    g.set(0, 0, "H", 10, 0, True)
    m.registry.add(row.id, last_grid=g, page="net")
    text = await tool(m, m.read, "get_screen_text", {"display": row.id})
    assert text.splitlines()[:2] == ["page: net, size: 12x3", "H"]
    m.settings.put_object("pages", "p1", PAGE)
    p = await preview(m, "display", row.id, {"pages": ["p1"], "lock_vt": True})
    assert m.settings.get_object("display_configs", row.id) is None
    await tool(m, m.admin, "apply_config_change", {"confirm": p["confirm"]})
    assert m.settings.get_object("display_configs", row.id).doc["pages"] == ["p1"]


async def test_masked_rule_keys_survive_a_round_trip(m):
    m.settings.set_section("rules", [{"match": {"key": "s1/x/a"}, "cap": "info"}])
    seen = (await tool(m, m.admin, "get_config", {"kind": "settings", "id": "rules"}))["settings"]
    r = await preview(m, "settings", "rules", [*seen, {"match": {"source": "s2"}, "action": "ignore"}], ok=False)
    assert "export_config" in r["error"]["message"]
    assert "s1/x/a" in await tool(m, m.admin, "export_config", {"kind": "settings", "id": "rules"})
    assert (await preview(m, "settings", "rules", [{**seen[0], "cap": "warn"}]))["confirm"]


async def test_every_tool_runs_its_handler(m):
    """The handlers get a stand-in for ``web.Request``: one that reads another attribute would answer 500 here."""
    from ttywall.core import timers
    from ttywall.plugin_api import Item, Severity, Snapshot
    m.store.register_source("s1", 600)
    m.store.publish("s1", Snapshot(items=[Item("s1/x/a", "disk full", Severity.CRIT)]))
    m.settings.put_object("pages", "p1", PAGE)
    m.ctx.controller.timers = eng = timers.TimerEngine(m.clock)
    eng.configure("tm", timers.parse_defs("tm", {"timers": [{"id": "tea", "kind": "timer", "duration": "5m"}]}))
    m.ctx.hub.connected = lambda _id: True
    row, _key = m.ctx.displays.create("wall-a", actor="t")
    m.registry.add(row.id)
    posted = await tool(m, m.control, "post_message", {"text": "hello"})
    args = {
        "get_screen_text": {"page": "net"}, "acknowledge_problems": {"all": True},
        "unacknowledge_problems": {"keys": ["s1/x/a"]},
        "display_command": {"display": row.id, "command": "screen", "on": True},
        "post_message": {"text": "again"}, "delete_message": {"id": posted["id"]},
        "timer_command": {"source": "tm", "id": "tea", "action": "start"},
        "quick_timer": {"label": "tea", "minutes": 3}, "get_config": {"kind": "page"},
        "get_config_schema": {"what": "widgets", "name": "note"}, "export_config": {"kind": "page", "id": "p1"},
        "preview_config_change": {"kind": "page", "id": "p1", "action": "delete"},
        "apply_config_change": {"confirm": "mcpc_unknown"},
    }
    refused = {}
    for name in mcp_tools.TOOLS:
        r = await rpc(m, m.admin, "tools/call", {"name": name, "arguments": args.get(name, {})})
        d = await r.json()
        assert r.status == 200 and "result" in d, (name, d)
        if d["result"]["isError"]:
            refused[name] = json.loads(d["result"]["content"][0]["text"][len(mcp_tools.NOTICE):])["error"]["code"]
    assert refused == {"apply_config_change": "no_preview"}
    assert {t["by"] for t in (await tool(m, m.read, "list_timers"))["timers"]} == {"mcp (mcp:admin)"}
    for kind in ("source", "dashboard", "theme", "schedule", "display"):
        await tool(m, m.admin, "get_config", {"kind": kind})
    assert await tool(m, m.admin, "get_config_schema", {"what": "source_types"})


async def test_a_display_assignment_changes_only_what_it_names(m):
    m.settings.put_object("pages", "p1", PAGE)
    row, _key = m.ctx.displays.create("wall-a", actor="t")
    m.settings.put_object("display_configs", row.id, {"pages": ["p1"], "lock_vt": True})
    p = await preview(m, "display", row.id, {"lock_vt": None})
    await tool(m, m.admin, "apply_config_change", {"confirm": p["confirm"]})
    assert m.settings.get_object("display_configs", row.id).doc == {"pages": ["p1"]}


async def test_the_night_look_of_a_display(m):
    """#799: both commands take a value, and null for the display's own setting."""
    row, _key = m.ctx.displays.create("wall-a", actor="t")
    cmd = {"display": row.id, "command": "night"}
    await tool(m, m.control, "display_command", {**cmd, "night": "red"})
    await tool(m, m.control, "display_command", {**cmd, "command": "brightness", "brightness": 40})
    assert (m.store.display_state(row.id)["night"], m.store.display_state(row.id)["brightness"]) == ("red", 40)
    await tool(m, m.control, "display_command", {**cmd, "night": None})
    assert m.store.display_state(row.id).get("night") is None
