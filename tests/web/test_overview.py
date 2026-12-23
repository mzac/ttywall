"""The Overview page (#758): tiles that link to what they sum up (only where the user may go), the MQTT state, display
rows with Open, the warnings with their links, and the event stream sending what changed without a new store version."""

from __future__ import annotations

import asyncio
import json
import re

from ttywall.web import api_status, pages


async def page(env) -> str:
    return await (await env.client.get("/")).text()


def hrefs(html: str) -> list[str]:
    return re.findall(r'href="([^"]*)"', html.split("<main>", 1)[1].split("</main>", 1)[0])


async def viewer(env):
    env.add_user("vera", "viewer", "viewer-password-1")
    await env.login("vera", "viewer-password-1")


async def test_tiles_and_rows(env):
    env.ctx.mqtt_status = lambda: {"configured": True, "connected": True, "host": "mqtt.example.net"}
    env.registry.add("desk-1", page="main")
    html = await page(env)
    for href in ('href="problems"', 'href="sources"', 'href="displays"', 'href="settings#mqtt"',
                 'href="view?display=desk-1"', 'href="view?display=wall.2"'):
        assert href in html, href
    assert "MQTT &middot; mqtt.example.net" in html and ">connected</b>" in html
    assert "page main · 240x67" in html
    assert not [h for h in hrefs(html) if h.startswith("/")]  # relative: Home Assistant ingress prefix


async def test_viewer_gets_no_admin_link(env):
    env.ctx.mqtt_status = lambda: {"configured": True, "connected": False, "host": "mqtt.example.net",
                                   "last_error": "refused"}
    env.ctx.restore_staged = True
    await viewer(env)
    html = await page(env)
    assert set(hrefs(html)) == {"problems", "view?display=desk-1", "view?display=wall.2"}
    assert "disconnected" in html and "mqtt.example.net" not in html and "refused" not in html
    assert 'class="warn"' not in html
    for h in hrefs(html):
        assert (await env.client.get("/" + h)).status == 200, h


async def test_missing_source_and_links_in_warnings(env):
    env.settings.put_object("pages", "lost", {"grid": {"cols": 12, "rows": 12},
                                              "boxes": [{"widget": "ghost.clock", "at": [0, 0, 6, 6]}]}, actor="test")
    html = await page(env)
    assert "points at a missing source" in html and 'href="displays?page=lost&amp;box=1#pages"' in html
    assert 'class="syswarn"' in html


def test_secret_that_needs_reentry_links_to_its_form():
    for (kind, owner, name), href in {
            ("plugins", "a b", "token"): "sources#edit=a%20b", ("settings", "mqtt", "password"): "settings#mqtt",
            ("settings", "general", "oidc_client_secret"): "settings#sign-in",
            ("settings", "general", "metrics_token"): "settings#tokens",
            ("webhooks", "door", "secret"): "settings#webhooks", ("pages", "main", "wifi"): "displays?page=main#pages"}.items():
        assert [h for _, h in pages._secret_link(kind, owner, name)] == [href]
    assert pages._secret_link("other", "x", "y") == []


async def test_all_displays_disabled(env):
    for did in ("desk-1", "wall.2"):
        if env.ctx.displays.get(did) is None:
            env.ctx.displays.create(did)
        env.ctx.displays.set_enabled(did, False)
    html = await page(env)
    assert "no enabled displays" in html and html.count(">disabled</span>") == 2


async def test_state_document(env):
    env.ctx.mqtt_status = lambda: {"configured": False}
    d = await (await env.client.get("/api/v1/state")).json()
    assert d["mqtt"] == "not configured"
    assert d["displays"][0] == {**d["displays"][0], "name": "desk-1", "enabled": True, "dashboard": None}


async def test_events_resend_what_has_no_store_version(env, monkeypatch):
    monkeypatch.setattr(api_status, "SSE_KEEPALIVE", 0.05)
    monkeypatch.setattr(api_status, "SSE_MIN_GAP", 0.0)
    monkeypatch.setattr(api_status, "SSE_SHARE_AGE", 0.0)
    link = {"configured": True, "connected": False}
    env.ctx.mqtt_status = lambda: link
    r = await env.client.get("/api/v1/events")

    async def event() -> dict:
        while True:
            line = await r.content.readline()
            if line.startswith(b"data: "):
                return json.loads(line[6:])

    try:
        assert (await asyncio.wait_for(event(), 5))["mqtt"] == "disconnected"
        link["connected"] = True
        assert (await asyncio.wait_for(event(), 5))["mqtt"] == "connected"
    finally:
        r.close()
