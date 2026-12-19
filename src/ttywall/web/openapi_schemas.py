"""Response schemas for the OpenAPI document (#213). Types only, never example values.

``RESPONSES`` maps ``"METHOD /path"`` to ``(status, schema)``; a schema is a plain OpenAPI schema dict, with
``{"$ref": ...}`` into ``COMPONENTS``. ``PENDING`` lists the routes that do not have a typed response yet (they
keep the generic ``200 OK``); ``tests/web/test_openapi.py`` fails for a route in neither, so a new route has to be
typed or listed on purpose. Remove a route from ``PENDING`` when it gets a schema."""
from __future__ import annotations

from typing import Any

Schema = dict[str, Any]


def ref(name: str) -> Schema:
    return {"$ref": f"#/components/schemas/{name}"}


def obj(required: str = "", **props: Schema) -> Schema:
    d: Schema = {"type": "object", "properties": props}
    if required:
        d["required"] = required.split()
    return d


def arr(item: Schema) -> Schema:
    return {"type": "array", "items": item}


STR: Schema = {"type": "string"}
INT: Schema = {"type": "integer"}
NUM: Schema = {"type": "number"}
BOOL: Schema = {"type": "boolean"}
TS: Schema = {"type": "number", "description": "Unix time, seconds"}


def nullable(s: Schema) -> Schema:
    return {**s, "nullable": True}


SEVERITY = {"type": "string", "enum": ["ok", "info", "warn", "crit", "unknown"]}

COMPONENTS: dict[str, Schema] = {
    "Error": obj("error", error=obj("code message", code=STR, message=STR)),
    "Ok": obj("ok", ok={"type": "boolean", "enum": [True]}),
    "Counts": {"type": "object", "additionalProperties": INT,
               "description": "Problem counts by severity and acknowledgement"},
    "Problem": obj("key source title severity", key=STR, source=STR, title=STR, severity=SEVERITY, detail=STR,
                   since=TS, acked=BOOL, synthetic=BOOL),
    "Principal": obj("user csrf_token", user=obj("name role kind", name=STR, role={"type": "string", "enum": [
        "read", "control", "admin", "viewer"]}, kind=STR), must_change=BOOL, csrf_token=STR, setup_pending=BOOL,
        config_readonly=BOOL),
    "StateSource": obj("id state", id=STR, state=STR, last_ok=nullable(TS), age=nullable(NUM), items=INT),
    "StateDisplay": obj("id connected", id=STR, connected=BOOL, size=nullable(arr(INT)), page=nullable(STR),
                        screen_on=BOOL),
    "State": obj("version now counts sources problems displays", version=INT, now=TS,
                 starting_sources=arr(STR), counts=ref("Counts"), muted_until=nullable(TS), flashing_enabled=BOOL,
                 sources=arr(ref("StateSource")), problems=arr(ref("Problem")), displays=arr(ref("StateDisplay"))),
    "Problems": obj("problems counts", problems=arr(ref("Problem")), counts=ref("Counts"),
                    muted_until=nullable(TS), flashing_enabled=BOOL, now=TS),
    "Message": obj("id text severity", id=STR, text=STR, title=STR, severity={"type": "string", "enum": [
        "info", "warn", "crit"]}, created=TS, expires=TS, flash=BOOL,
        target=obj("kind", kind=STR, name=STR), by=STR, origin=STR),
    "User": obj("id name role", id=INT, name=STR, role={"type": "string", "enum": ["admin", "viewer"]},
                must_change=BOOL, disabled=BOOL, created=TS, last_login=nullable(TS)),
    "Session": obj("id user", id=STR, user=STR, user_id=INT, created=TS, expires=TS, address=nullable(STR),
                   current=BOOL),
    "Token": obj("id name scope", id=INT, name=STR, prefix=STR, scope={"type": "string", "enum": [
        "read", "control", "admin"]}, scopes=arr(STR), created=TS, last_used=nullable(TS), expires=nullable(TS),
        owner=nullable(STR), expired=BOOL),
    "ViewerKey": obj("id name", id=INT, name=STR, type=STR, created=TS, keyboard=STR, fingerprint=nullable(STR)),
}

OK = ref("Ok")
_Y = {"type": "object", "additionalProperties": True}

RESPONSES: dict[str, tuple[int, Schema]] = {
    "GET /auth/methods": (200, obj("local", local=BOOL, setup_pending=BOOL, host_not_allowed=STR,
                                   default_admin=obj(username=STR, password=STR))),
    "POST /auth/login": (200, obj("user csrf_token", user=obj("name role", name=STR, role=STR), csrf_token=STR,
                                  must_change=BOOL)),
    "POST /auth/logout": (200, OK),
    "GET /auth/me": (200, ref("Principal")),
    "POST /auth/password": (200, obj("ok csrf_token", ok=BOOL, csrf_token=STR)),
    "GET /openapi.json": (200, {"type": "object", "description": "OpenAPI 3.0 document"}),
    "GET /state": (200, ref("State")),
    "GET /problems": (200, ref("Problems")),
    "POST /problems/ack": (200, obj("acked unknown", acked=INT, unknown=arr(STR))),
    "POST /mute": (200, obj("muted_until", muted_until=TS)),
    "DELETE /mute": (200, obj("muted_until", muted_until={"type": "number", "nullable": True, "enum": [None]})),
    "GET /messages": (200, obj("messages limits now", messages=arr(ref("Message")),
                               limits={"type": "object", "additionalProperties": True}, now=TS)),
    "POST /messages": (201, ref("Message")),
    "DELETE /messages": (200, obj("ok deleted", ok=BOOL, deleted=INT)),
    "DELETE /messages/{id}": (200, OK),
    "GET /users": (200, obj("users", users=arr(ref("User")))),
    "PATCH /users/{id}": (200, obj("ok id name role disabled", ok=BOOL, id=INT, name=STR, role=STR, disabled=BOOL)),
    "DELETE /users/{id}": (200, OK),
    "PUT /users/{id}/password": (200, obj("ok must_change", ok=BOOL, must_change=BOOL)),
    "DELETE /users/{id}/sessions": (200, obj("ok revoked", ok=BOOL, revoked=INT)),
    "GET /sessions": (200, obj("sessions", sessions=arr(ref("Session")))),
    "DELETE /sessions/{id}": (200, OK),
    "GET /tokens": (200, obj("tokens", tokens=arr(ref("Token")))),
    "POST /tokens": (201, obj("id name scope token prefix", id=INT, name=STR, scope=STR,
                              token={"type": "string", "description": "Shown once, never again"}, prefix=STR)),
    "DELETE /tokens/{id}": (200, OK),
    "GET /viewer-keys": (200, obj("viewer_keys", viewer_keys=arr(ref("ViewerKey")), ssh_enabled=BOOL)),
    "POST /viewer-keys": (201, obj("id name", id=INT, name=STR, fingerprint=nullable(STR), keyboard=STR)),
    "PATCH /viewer-keys/{id}": (200, obj("ok keyboard", ok=BOOL, keyboard=STR)),
    "DELETE /viewer-keys/{id}": (200, OK),
}

# Routes whose responses are not typed yet (they answer the generic 200 in the document).
PENDING: frozenset[str] = frozenset({
    "DELETE /dashboards/{id}",
    "DELETE /displays/{id}",
    "DELETE /displays/{id}/key",
    "DELETE /pages/{id}",
    "DELETE /pages/{id}/secrets/{name}",
    "DELETE /plugins/{id}",
    "DELETE /plugins/{id}/secrets/{name}",
    "DELETE /schedules/{id}",
    "DELETE /settings/{section}",
    "DELETE /settings/{section}/secrets/{name}",
    "DELETE /system/backups/{name}",
    "DELETE /themes/{id}",
    "DELETE /tls/next",
    "GET /audit",
    "GET /cameras",
    "GET /facts",
    "GET /config/export",
    "GET /config/history",
    "GET /config/history/{rev}",
    "GET /dashboards",
    "GET /display/ws",
    "GET /displays",
    "GET /displays/{id}",
    "GET /displays/{id}/screen",
    "GET /events",
    "GET /fonts/{name}/preview.png",
    "GET /pages",
    "GET /pairing/requests",
    "GET /plugin-types",
    "GET /plugins",
    "GET /plugins/{id}",
    "GET /plugins/{id}/references",
    "GET /schedules",
    "GET /schedules/status",
    "GET /settings/mqtt/status",
    "GET /settings/{section}",
    "GET /system/backups",
    "GET /system/backups/latest",
    "GET /system/info",
    "GET /system/log",
    "GET /themes",
    "GET /timers",
    "GET /tls",
    "GET /view",
    "GET /widgets",
    "PATCH /displays/{id}",
    "PATCH /plugins/{id}",
    "POST /config/history/{rev}/revert",
    "POST /config/import",
    "POST /displays",
    "POST /displays/{id}/command",
    "POST /displays/{id}/key",
    "POST /pages/clock-preview",
    "POST /pages/delete",
    "POST /pages/layout",
    "POST /pages/preview",
    "POST /pages/template-preview",
    "POST /pages/{id}/rename",
    "POST /pair/poll",
    "POST /pair/start",
    "POST /pairing/requests/{id}/approve",
    "POST /pairing/requests/{id}/deny",
    "POST /pairing/window",
    "POST /plugin-types/{type}/contexts",
    "POST /plugins",
    "POST /plugins/{id}/choices",
    "POST /plugins/{id}/test",
    "POST /settings/mqtt/test",
    "POST /system/backups",
    "POST /system/backups/download",
    "POST /system/restore",
    "POST /themes/preview",
    "POST /timers/quick",
    "POST /timers/{source}/{id}/{action}",
    "POST /tls/activate",
    "POST /tls/next",
    "POST /users",
    "PUT /dashboards/{id}",
    "PUT /displays/{id}/assignment",
    "PUT /flashing",
    "PUT /pages/{id}",
    "PUT /pages/{id}/secrets/{name}",
    "PUT /plugins/{id}",
    "PUT /plugins/{id}/secrets/{name}",
    "PUT /schedules/{id}",
    "PUT /settings/{section}",
    "PUT /system/backups/schedule",
    "PUT /themes/{id}",
})
