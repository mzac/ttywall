"""#213: the typed responses in web/openapi_schemas.py match what the handlers really answer.

A small validator (type, nullable, enum, required, properties, items, additionalProperties, $ref) checks live
answers; keys a handler returns but the schema does not declare fail too, so the document cannot drift silently."""
from __future__ import annotations

from typing import Any

import pytest

from tests.web.conftest import env  # noqa: F401
from tests.web.test_m11 import PAGE, PAGE2, PAL, wenv  # noqa: F401
from tests.web.test_users_tokens import KEY
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot
from ttywall.web import tls
from ttywall.web.openapi_schemas import ALSO_CREATED, COMPONENTS, RESPONSES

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
    await hit("DELETE", "/schedules/{id}", "/schedules/night")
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


def test_every_typed_route_was_exercised():
    """Runs after both tests above (file order): a typed route nobody calls would drift unnoticed. Run alone or
    with a subset (-k), the routes were not all called: nothing to judge (a failing test above fails already)."""
    if DONE != {"handlers", "layout"}:
        pytest.skip("needs both exercising tests above to have run in this session")
    untested = set(RESPONSES) - SEEN
    assert not untested, sorted(untested)
