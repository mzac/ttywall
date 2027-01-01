"""#213: the typed responses in web/openapi_schemas.py match what the handlers really answer.

A small validator (type, nullable, enum, required, properties, items, additionalProperties, $ref) checks live
answers; keys a handler returns but the schema does not declare fail too, so the document cannot drift silently."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from tests.web.conftest import build_env, env  # noqa: F401
from tests.web.test_m11 import PAGE, PAGE2, PAL, wenv  # noqa: F401
from tests.web.test_users_tokens import KEY
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot
from ttywall.web import tls
from ttywall.web.openapi_schemas import ALSO_CREATED, ALSO_OK, COMPONENTS, NON_JSON, REQUESTS, RESPONSES

_PY = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "object": dict, "array": list}


def check(value: Any, schema: dict, where: str = "$") -> list[str]:
    if "$ref" in schema:
        return check(value, COMPONENTS[schema["$ref"].rsplit("/", 1)[1]], where)
    if value is None:
        return [] if schema.get("nullable") else [f"{where}: null but not nullable"]
    errs: list[str] = []
    t = schema.get("type")
    if t:
        ok = isinstance(value, _PY[t]) and not (t in ("integer", "number") and isinstance(value, bool))
        if not ok:
            return [f"{where}: {type(value).__name__} is not {t}"]
    if "enum" in schema and value not in schema["enum"]:
        errs.append(f"{where}: {value!r} not in {schema['enum']}")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        errs += [f"{where}: missing {k}" for k in schema.get("required", []) if k not in value]
        extra = schema.get("additionalProperties", False if props else True)
        for k, v in value.items():
            if k in props:
                errs += check(v, props[k], f"{where}.{k}")
            elif extra is False:
                errs.append(f"{where}: undeclared key {k}")
            elif isinstance(extra, dict):
                errs += check(v, extra, f"{where}.{k}")
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            errs += check(v, schema["items"], f"{where}[{i}]")
    return errs


SEEN: set[str] = set()
DONE: set[str] = set()  # the exercising tests that ran to the end


async def test_typed_responses_match_the_handlers(env):  # noqa: F811
    e = env
    e.store.publish("a", Snapshot(items=[Item("x1", "node1 down", Severity.CRIT, "boom")]))
    e.add_user("v1", "viewer", "viewer-password-1")
    seen: dict[str, Any] = {}

    async def hit(method: str, path: str, url: str | None = None, **kw) -> Any:
        key = f"{method} {path}"
        kw.setdefault("headers", e.hdr())
        r = await getattr(e.client, method.lower())("/api/v1" + (url or path), **kw)
        status, schema = RESPONSES[key]
        assert r.status == status, (key, r.status, await r.text())
        d = await r.json()
        errs = check(d, schema)
        assert not errs, (key, errs)
        seen[key] = d
        return d

    uid = e.settings.db.one("SELECT id FROM users WHERE name='v1'")["id"]
    await hit("GET", "/auth/methods")
    await hit("GET", "/auth/me")
    await hit("GET", "/state")
    d = await hit("GET", "/plugins/{id}/data", "/plugins/a/data")  # #550
    assert d["items"] and d["items"][0]["key"] == "x1"
    d = await hit("GET", "/problems")
    await hit("POST", "/problems/ack", json={"keys": [d["problems"][0]["key"], "a|gone"]})
    await hit("POST", "/problems/unack", json={"keys": [d["problems"][0]["key"], "a|gone"]})
    await hit("GET", "/incidents")
    await hit("POST", "/mute", json={"minutes": 5})
    await hit("DELETE", "/mute")
    m = await hit("POST", "/messages", json={"text": "Maintenance at noon", "title": "Note", "ttl": 600})
    await hit("GET", "/messages")
    await hit("DELETE", "/messages/{id}", f"/messages/{m['id']}")
    await hit("POST", "/messages", json={"text": "another"})
    await hit("DELETE", "/messages")
    # #474: the built-in self row and a stored row both match SourceRow
    r = await e.client.post("/api/v1/plugins", headers=e.hdr(), json={
        "id": "s1", "type": "selftest", "config": {"interval": "5s"}})
    assert r.status in (200, 201), await r.text()
    d = await hit("GET", "/plugins")
    assert [p["origin"] for p in d["plugins"]][:1] == ["builtin"] and any(p["id"] == "s1" for p in d["plugins"])
    await hit("GET", "/users")
    await hit("PATCH", "/users/{id}", f"/users/{uid}", json={"role": "admin"})
    await hit("PUT", "/users/{id}/password", f"/users/{uid}/password", json={"password": "another-password-2"})
    await hit("DELETE", "/users/{id}/sessions", f"/users/{uid}/sessions")
    me = e.settings.db.one("SELECT id FROM users WHERE name='admin'")["id"]
    e.auth.create_session(me, "192.0.2.5")
    s = await hit("GET", "/sessions")
    other = [x for x in s["sessions"] if not x.get("current")]
    await hit("DELETE", "/sessions/{id}", f"/sessions/{other[0]['id']}")
    t = await hit("POST", "/tokens", json={"name": "ci", "scope": "read", "expires_days": 30})
    await hit("GET", "/tokens")
    await hit("DELETE", "/tokens/{id}", f"/tokens/{t['id']}")
    k = await hit("POST", "/viewer-keys", json={"name": "k1", "public_key": KEY})
    await hit("GET", "/viewer-keys")
    await hit("PATCH", "/viewer-keys/{id}", f"/viewer-keys/{k['id']}", json={"keyboard": "operate"})
    await hit("DELETE", "/viewer-keys/{id}", f"/viewer-keys/{k['id']}")
    await hit("DELETE", "/users/{id}", f"/users/{uid}")
    pw = await hit("POST", "/auth/password", json={"current_password": "preset-admin-password",
                                                    "new_password": "a new admin password"})
    e.csrf = pw["csrf_token"]
    await hit("POST", "/auth/logout")
    await hit("POST", "/auth/login", json={"username": "admin", "password": "a new admin password"})
    await hit("GET", "/openapi.json")
    SEEN.update(seen)
    DONE.add("handlers")


class _Hub:
    announced_pin = ""
    announced_to: set = set()
    sessions: dict = {}

    def announce_pin(self, pin):
        return []

    def close_display(self, *a):
        pass

    def connected(self, did):
        return False

    def caps(self, did):
        return {"rekey"}

    def rekey(self, *a):
        pass

    def send_control(self, *a):
        pass


async def test_layout_and_display_responses_match_the_handlers(wenv):  # noqa: F811
    e = wenv
    e.ctx.hub = _Hub()
    e.ctx.tls = tls.ensure_certificate(e.ctx.data_dir, None, None)
    seen: dict[str, Any] = {}

    async def hit(method: str, path: str, url: str | None = None, **kw) -> Any:
        key = f"{method} {path}"
        r = await getattr(e.client, method.lower())("/api/v1" + (url or path), headers=e.hdr(), **kw)
        status, schema = RESPONSES[key]
        want = {status, 201} if key in ALSO_CREATED else {status}
        assert r.status in want, (key, r.status, await r.text())
        d = await r.json()
        errs = check(d, schema)
        assert not errs, (key, errs)
        seen[key] = d
        return d

    await hit("PUT", "/pages/{id}", "/pages/main", json=PAGE)
    await hit("PUT", "/pages/{id}", "/pages/net", json=PAGE2)
    await hit("PUT", "/pages/{id}", "/pages/old", json=PAGE2)
    await hit("PUT", "/dashboards/{id}", "/dashboards/day", json={"pages": ["main", "net"], "every": 20})
    await hit("PUT", "/themes/{id}", "/themes/mine", json={"palette": PAL})
    await hit("PUT", "/schedules/{id}", "/schedules/night", json={"start": "23:00", "end": "07:00",
                                                                 "set": {"screen": "off"}})
    await hit("GET", "/pages")
    await hit("GET", "/dashboards")
    await hit("GET", "/schedules")
    await hit("GET", "/themes")
    await hit("GET", "/widgets")
    await hit("POST", "/pages/{id}/rename", "/pages/old/rename", json={"to": "older"})
    await hit("POST", "/pages/delete", json={"ids": ["older"]})
    await hit("POST", "/schedules/{id}/rename", "/schedules/night/rename", json={"to": "night2"})
    await hit("POST", "/themes/{id}/rename", "/themes/mine/rename", json={"to": "mine2", "dry_run": True})
    await hit("POST", "/dashboards/{id}/rename", "/dashboards/day/rename", json={"to": "day2", "dry_run": True})
    e.settings.put_object("plugins", "clk", {"id": "clk", "type": "clock"}, actor="t")
    await hit("POST", "/plugins/{id}/rename", "/plugins/clk/rename", json={"to": "clk2"})
    await hit("DELETE", "/schedules/{id}", "/schedules/night2")
    h = await hit("PUT", "/webhooks/{id}", "/webhooks/protect", json={"rules": [{"when": 'a == 1', "do": {"page": "main"}}]})
    await hit("GET", "/webhooks")
    await hit("POST", "/webhooks/{id}/test", "/webhooks/protect/test", json={"body": {"a": 1}})
    await hit("PUT", "/webhooks/{id}/signing-secret", "/webhooks/protect/signing-secret", json={"generate": True})
    await hit("DELETE", "/webhooks/{id}/signing-secret", "/webhooks/protect/signing-secret")
    h = await hit("POST", "/webhooks/{id}/regenerate", "/webhooks/protect/regenerate")
    await hit("POST", "/hooks/{id}/{secret}", "/hooks/protect/" + h["secret"], json={"a": 1})
    await hit("DELETE", "/webhooks/{id}", "/webhooks/protect")
    await hit("DELETE", "/themes/{id}", "/themes/mine")
    d = await hit("POST", "/displays", json={"name": "wall-a"})
    did = d["display"]["id"]
    await e.ctx.reapply("t")
    await hit("GET", "/displays")
    await hit("GET", "/displays/{id}", f"/displays/{did}")
    await hit("PATCH", "/displays/{id}", f"/displays/{did}", json={"name": "wall-b"})
    await hit("PUT", "/displays/{id}/assignment", f"/displays/{did}/assignment", json={"dashboard": "day"})
    await hit("GET", "/displays/{id}/screen", f"/displays/{did}/screen")
    await hit("POST", "/displays/{id}/command", f"/displays/{did}/command", json={"command": "dashboard",
                                                                                    "dashboard": "day"})
    real, e.ctx.controller.update_client = e.ctx.controller.update_client, lambda *a, **k: "requested"  # no live client
    await hit("POST", "/displays/{id}/client-update", f"/displays/{did}/client-update", json={})
    e.ctx.controller.update_client = real
    await hit("POST", "/displays/{id}/key", f"/displays/{did}/key")
    await hit("DELETE", "/displays/{id}/key", f"/displays/{did}/key")
    await hit("DELETE", "/displays/{id}", f"/displays/{did}")
    e.settings.delete_object("display_configs", did, actor="t")  # the assignment is its own object
    await e.ctx.reapply("t")
    await hit("DELETE", "/dashboards/{id}", "/dashboards/day")
    await hit("DELETE", "/pages/{id}", "/pages/net")
    await hit("GET", "/tls")
    await hit("POST", "/tls/next")
    await hit("POST", "/tls/activate")
    await hit("POST", "/tls/next")
    await hit("DELETE", "/tls/next")
    await hit("PUT", "/flashing", json={"on": False})
    SEEN.update(seen)
    DONE.add("layout")


async def test_remaining_routes_match_the_handlers(tmp_path, monkeypatch):  # #405
    from tests.web.test_m11 import PAGE
    from ttywall.config import build_config
    from ttywall.core import timers as T
    from ttywall.plugins.adguard import AdGuardPlugin

    timers = [{"id": "tea", "label": "Tea", "kind": "timer", "duration": "5m"}]
    cfg = build_config({"plugins": [{"id": "tm", "type": "timer", "timers": timers}], "pages": {"main": {"boxes": []}},
                        "displays": {"d": {}}, "dashboards": {"day": {"pages": ["main"]}},
                        "walls": {"lobby": {"grid": [["d"]]}}})
    e = await build_env(data_dir=str(tmp_path / "data"), trusted=("127.0.0.1",), config=cfg)
    await e.login()
    eng = T.TimerEngine(e.clock)
    eng.configure("tm", T.parse_defs("tm", {"timers": timers}))
    e.ctx.controller.timers = eng
    from ttywall.core import boards as B

    boards = B.BoardEngine(e.clock)
    boards.configure("hall", B.parse_defs("hall", {"boards": [{"id": "m"}], "fields": [
        {"board": "m", "id": "n"}, {"board": "m", "id": "rows", "type": "list"}]}))
    e.ctx.controller.boards = boards
    # a source type with a list lookup and contexts, for the two routes that need them
    schema = {**AdGuardPlugin.config_schema, "properties": {**AdGuardPlugin.config_schema["properties"],
              "pick": {"type": "string", "x-ttywall": {"choices": "things"}}}}

    async def choices(self, ctx, field):
        return [{"value": "a", "label": "A", "detail": "first", "group": "g", "facets": {"area": ["x"]}}, {"value": "b"}]

    monkeypatch.setattr(AdGuardPlugin, "config_schema", schema)
    monkeypatch.setattr(AdGuardPlugin, "choices", choices)
    monkeypatch.setattr(AdGuardPlugin, "context_secret", "password", raising=False)
    monkeypatch.setattr(AdGuardPlugin, "contexts", classmethod(lambda cls, text: (["one", "two"], "one")), raising=False)
    seen: dict[str, Any] = {}
    try:
        async def hit(method: str, path: str, url: str | None = None, want: int | None = None, **kw) -> Any:
            key = f"{method} {path}"
            kw.setdefault("headers", e.hdr())
            r = await getattr(e.client, method.lower())("/api/v1" + (url or path), **kw)
            status, schema = RESPONSES[key]
            ok = {want or status} | ({200} if key in ALSO_OK else set()) | ({201} if key in ALSO_CREATED else set())
            assert r.status in ok, (key, r.status, await r.text())
            d = await r.json()
            errs = check(d, schema)
            assert not errs, (key, errs)
            seen[key] = d
            return d

        s = await hit("POST", "/plugins", json={"id": "ag", "type": "adguard", "config": {"url": "https://ag.example.com"}})
        assert s["id"] == "ag"
        await hit("GET", "/plugins/{id}", "/plugins/ag")
        await hit("GET", "/plugins/{id}/references", "/plugins/ag/references")
        await hit("POST", "/plugins", json={"id": "hzx", "type": "hazards", "config": {}}, want=201)
        await hit("PUT", "/plugins/{id}", "/plugins/ag", json={"config": {"url": "https://ag2.example.com"}})
        await hit("PATCH", "/plugins/{id}", "/plugins/ag", json={"enabled": False})
        await hit("PUT", "/plugins/{id}/secrets/{name}", "/plugins/ag/secrets/password", json={"value": "synthetic-pw"})
        await hit("DELETE", "/plugins/{id}/secrets/{name}", "/plugins/ag/secrets/password")
        await hit("POST", "/plugins/{id}/test", "/plugins/ag/test", json={"type": "selftest", "config": {}})
        await hit("POST", "/plugins/{id}/choices", "/plugins/ag/choices", json={"field": "things"})
        await hit("POST", "/plugin-types/{type}/contexts", "/plugin-types/adguard/contexts", json={"text": "x"})
        pt = await hit("GET", "/plugin-types")
        assert any(t["type"] == "adguard" and t["requires"] == [] for t in pt["types"])
        await hit("PUT", "/settings/{section}", "/settings/general", json={"settings": {"timezone": "UTC"}})
        await hit("GET", "/settings/{section}", "/settings/general")
        await hit("PATCH", "/settings/{section}", "/settings/general", json={"settings": {"header_spinner": None}})
        await hit("PUT", "/settings/{section}", "/settings/mqtt", json={"settings": {"host": "broker.example.net"},
                                                                       "secrets": {"password": "synthetic-pw"}})
        await hit("DELETE", "/settings/{section}/secrets/{name}", "/settings/mqtt/secrets/password")
        await hit("GET", "/settings/mqtt/status")
        await hit("POST", "/settings/mqtt/test", json={})
        await hit("DELETE", "/settings/{section}", "/settings/mqtt")
        await hit("GET", "/config/history")
        await hit("GET", "/config/history/{rev}", "/config/history/1")
        await hit("POST", "/config/history/{rev}/revert", "/config/history/1/revert", json={"dry_run": True})
        await hit("POST", "/config/import", json={"yaml": "general:\n  timezone: UTC\n", "dry_run": True})
        await hit("GET", "/audit")
        await hit("GET", "/system/info")
        await hit("GET", "/system/log")
        await hit("GET", "/cameras")
        from ttywall.core.pictures import PictureStore
        from PIL import Image
        import io as _io

        import aiohttp as _aiohttp

        e.store.pictures = PictureStore(e.settings.db)
        buf = _io.BytesIO()
        Image.new("RGB", (8, 8)).save(buf, "PNG")
        up = _aiohttp.FormData()
        up.add_field("name", "Plan")
        up.add_field("file", buf.getvalue(), filename="plan.png")
        await hit("POST", "/pictures", data=up, want=201)
        await hit("GET", "/pictures")
        await hit("DELETE", "/pictures/{name}", "/pictures/Plan")
        await hit("GET", "/facts")
        await hit("GET", "/schedules/status")
        from ttywall.plugins.syslog import SyslogPlugin

        log = SyslogPlugin()        # the live view reads the running instance through its widgets (#138)
        log.setup({"allow": ["192.0.2.1"]})
        log.receiver.receive(b"<13>hello", "192.0.2.1", "udp")
        log.receiver.refuse("192.0.2.9")
        e.store.register_source("log", 30, log.widgets)
        assert (await hit("GET", "/syslog/{id}/lines", "/syslog/log/lines"))["lines"]
        assert (await hit("POST", "/syslog/{id}/regex", "/syslog/log/regex", json={"pattern": "hel"}))["matched"] == 1
        await hit("POST", "/boards/{source}/{id}/{action}", "/boards/hall/m/inc", json={"field": "n"})
        await hit("POST", "/boards/{source}/{id}/import", "/boards/hall/m/import", json={"field": "rows", "text": "a"})
        await hit("GET", "/boards")
        await hit("GET", "/timers")
        await hit("POST", "/timers/{source}/{id}/{action}", "/timers/tm/tea/start", json={})
        await hit("POST", "/timers/quick", json={"label": "Tea", "minutes": 3})
        await hit("GET", "/walls")
        await hit("POST", "/walls/preview", json={"wall": {"grid": [["d"]]}})
        await hit("POST", "/walls/{id}/command", "/walls/lobby/command", json={"command": "identify"})
        await hit("POST", "/users", json={"name": "bob", "password": "bobs password 12", "role": "viewer"})
        b = await hit("POST", "/system/backups", json={})
        await hit("GET", "/system/backups")
        await hit("PUT", "/system/backups/schedule", json={"enabled": True, "time": "03:00", "keep": 5})
        await hit("DELETE", "/system/backups/{name}", "/system/backups/" + b["name"])
        # restore: a dry run answers 200, the staged one 202 (dry run here: nothing may restart)
        import io
        import aiohttp
        from ttywall.settings import backup
        data = await asyncio.to_thread(lambda: backup.build_archive(backup.from_db(e.settings.db), kind="manual",
                                                                    data_dir=e.ctx.data_dir, passphrase=None,
                                                                    box=e.settings.box))
        form = aiohttp.FormData()
        form.add_field("file", io.BytesIO(data), filename="b.zip")
        form.add_field("password", "preset-admin-password")
        form.add_field("dry_run", "1")
        await hit("POST", "/system/restore", data=form, want=200)
        await hit("PUT", "/pages/{id}", "/pages/main", json=PAGE)
        await hit("POST", "/pages/{id}/pending-secrets/move", "/pages/zz/pending-secrets/move", json={"to": "yy"})
        await hit("PUT", "/pages/{id}/secrets/{name}", "/pages/zz/secrets/qr_abcd1234", json={"value": "synthetic-pw"})
        await hit("DELETE", "/pages/{id}/secrets/{name}", "/pages/zz/secrets/qr_abcd1234")
        await hit("POST", "/pages/preview", json={"page": PAGE, "cols": 80, "rows": 24})
        await hit("POST", "/pages/clock-preview", json={"graphics": {"scene": "clock"}})
        await hit("POST", "/pages/template-preview", json={"text": "hi {x}"})
        await hit("GET", "/templates")
        await hit("POST", "/templates/{id}/instantiate", "/templates/weather/instantiate",
                  json={"roles": {"hazards": "hzx"}, "name": "wxt"}, want=201)
        await hit("POST", "/pages/layout", json={"page": PAGE, "op": "pack"})
        await hit("POST", "/themes/preview", json={"page": PAGE, "cols": 80, "rows": 24})
        await hit("POST", "/screensaver/preview", json={"style": "rain", "cols": 80, "rows": 24})
        await hit("GET", "/view", "/view?page=main&cols=80&rows=24")
        await hit("GET", "/pairing/requests")
        await hit("POST", "/pairing/window", json={"open": True})
        hdr = {"X-Forwarded-Proto": "https"}
        st = await hit("POST", "/pair/start", json={"hostname": "pi", "cols": 80, "rows": 24}, headers=hdr)
        poll = {"pairing_id": st["pairing_id"], "poll_token": st["poll_token"]}
        await hit("POST", "/pair/poll", json=poll, headers=hdr)
        await hit("POST", "/pairing/requests/{id}/approve", "/pairing/requests/" + st["pairing_id"] + "/approve",
                  json={"name": "wall-a"})
        approved = await hit("POST", "/pair/poll", json=poll, headers=hdr)
        assert approved["status"] == "approved" and approved["api_key"]
        st = await hit("POST", "/pair/start", json={"hostname": "pi2"}, headers=hdr)
        await hit("POST", "/pairing/requests/{id}/deny", "/pairing/requests/" + st["pairing_id"] + "/deny")
        await hit("DELETE", "/plugins/{id}", "/plugins/ag")
        SEEN.update(seen)
        DONE.add("rest")
    finally:
        await e.client.close()
        e.settings.close()


def test_every_route_with_a_special_answer_is_listed():
    """The routes that do not answer JSON are named in NON_JSON (their content types are in the document)."""
    assert {"GET /events", "GET /fonts/{name}/preview.png", "GET /display/ws"} <= set(NON_JSON)
    assert not set(NON_JSON) & set(RESPONSES)


def test_every_typed_route_was_exercised():
    """Runs after both tests above (file order): a typed route nobody calls would drift unnoticed. Run alone or
    with a subset (-k), the routes were not all called: nothing to judge (a failing test above fails already)."""
    if DONE != {"handlers", "layout", "rest"}:
        pytest.skip("needs both exercising tests above to have run in this session")
    untested = set(RESPONSES) - SEEN
    assert not untested, sorted(untested)
