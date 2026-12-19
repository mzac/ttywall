"""#213: the typed responses in web/openapi_schemas.py match what the handlers really answer.

A small validator (type, nullable, enum, required, properties, items, additionalProperties, $ref) checks live
answers; keys a handler returns but the schema does not declare fail too, so the document cannot drift silently."""
from __future__ import annotations

from typing import Any

from tests.web.conftest import env  # noqa: F401
from tests.web.test_users_tokens import KEY
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot
from ttywall.web.openapi_schemas import COMPONENTS, RESPONSES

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
    d = await hit("GET", "/problems")
    await hit("POST", "/problems/ack", json={"keys": [d["problems"][0]["key"], "a|gone"]})
    await hit("POST", "/mute", json={"minutes": 5})
    await hit("DELETE", "/mute")
    m = await hit("POST", "/messages", json={"text": "Maintenance at noon", "title": "Note", "ttl": 600})
    await hit("GET", "/messages")
    await hit("DELETE", "/messages/{id}", f"/messages/{m['id']}")
    await hit("POST", "/messages", json={"text": "another"})
    await hit("DELETE", "/messages")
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
    untested = set(RESPONSES) - set(seen)
    assert not untested, sorted(untested)
