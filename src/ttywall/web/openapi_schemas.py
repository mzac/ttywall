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


_Y: Schema = {"type": "object", "additionalProperties": True}
# #256: a display's quiet hours for the bell ({"from": "HH:MM", "to": "HH:MM", "mode": "off|once"})
_QUIET: Schema = {"type": "object", "properties": {"from": STR, "to": STR, "mode": STR}}
SEVERITY = {"type": "string", "enum": ["ok", "info", "warn", "crit", "unknown"]}

COMPONENTS: dict[str, Schema] = {
    "Widget": obj("widget title", widget=STR, source=nullable(STR), title=STR, min=arr(INT), default=arr(INT),
                  max=nullable(arr(INT)), grow=STR,
                  options_schema={"type": "object", "additionalProperties": True,
                                  "description": "JSON Schema of the widget's box options; absent when it declares none"}),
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
        "info", "warn", "crit"]}, created=TS, expires=TS, flash=BOOL, bell=BOOL,
        target=obj("kind", kind=STR, name=STR), by=STR, origin=STR),
    "User": obj("id name role", id=INT, name=STR, role={"type": "string", "enum": ["admin", "viewer"]},
                must_change=BOOL, disabled=BOOL, created=TS, last_login=nullable(TS)),
    "Session": obj("id user", id=STR, user=STR, user_id=INT, created=TS, expires=TS, address=nullable(STR),
                   current=BOOL),
    "Token": obj("id name scope", id=INT, name=STR, prefix=STR, scope={"type": "string", "enum": [
        "read", "control", "admin"]}, scopes=arr(STR), created=TS, last_used=nullable(TS), expires=nullable(TS),
        owner=nullable(STR), expired=BOOL),
    "ViewerKey": obj("id name", id=INT, name=STR, type=STR, created=TS, keyboard=STR, fingerprint=nullable(STR)),
    "Display": obj("id name paired enabled connected", id=STR, name=STR, paired=BOOL, key_id=nullable(STR),
                   enabled=BOOL, created=nullable(TS),
                   last_seen=nullable(TS), last_address=nullable(STR), client=nullable(STR), hostname=nullable(STR),
                   size=nullable(arr(INT)), net=nullable(_Y), clock_skew=nullable(NUM), temp_c=nullable(NUM),
                   throttled=nullable({}), connected=BOOL, page=nullable(STR), screen_on=BOOL,
                   pages=arr(STR), dashboard=nullable(STR), theme=nullable(STR), font=nullable(STR),
                   mode=STR, schedules=BOOL, rekey_pending=BOOL, rotate=NUM, messages=STR, bell=STR,
                   bell_quiet=nullable(_QUIET), lock_vt=BOOL, motion=BOOL, screensaver=_Y,
                   fps=NUM, bandwidth=NUM, effective=_Y,
                   keyboard=_Y, graphics=_Y, fonts=_Y, console_lock=_Y, console_rotate=INT, health=_Y, health_extra=_Y,
                   client_status=nullable(_Y), too_small_pages=arr(_Y), radar_views=arr(_Y)),
    "DisplayRow": obj("id name enabled", id=STR, name=STR, key_id=nullable(STR), enabled=BOOL, created=nullable(TS),
                      last_seen=nullable(TS), last_address=nullable(STR), client=nullable(STR), hostname=nullable(STR),
                      size=nullable(arr(INT)), rekey_pending=BOOL, health=_Y, health_extra=_Y, net=nullable(_Y), clock_skew=nullable(NUM),
                      temp_c=nullable(NUM), throttled=nullable({})),
    "ConfigObject": obj("id origin locked doc", id=STR, origin=STR, locked=BOOL, doc=_Y,
                        used_by=arr(obj("kind id", kind=STR, id=STR, detail=STR))),
    "SourceRow": obj("id type enabled origin locked config options secret_refs secrets_missing secrets",
                     id=STR, type=STR, enabled=BOOL, origin=STR, locked=BOOL, locked_reason=nullable(STR), config=_Y,
                     options=_Y, secret_refs=_Y, secrets_missing=arr(STR),
                     secrets=arr(obj("name set", name=STR, set=BOOL, updated=nullable(NUM), needs_reentry=BOOL)),
                     state=nullable(STR), last_ok=nullable(NUM), last_error=nullable(STR), age=nullable(NUM),
                     items=nullable(INT), builtin=BOOL, id_taken=BOOL),
    "PageRow": obj("id origin locked enabled page used_by", id=STR, origin=STR, locked=BOOL, enabled=BOOL, page=_Y,
                   used_by=arr(obj("kind id", kind=STR, id=STR, detail=STR))),
    "Theme": obj("id title builtin locked origin doc", id=STR, title=STR, builtin=BOOL, locked=BOOL, origin=STR,
                 doc=_Y),
    "Tls": obj("current next", current=nullable(obj("pin fingerprint_sha256 self_signed", pin=STR,
                                                    fingerprint_sha256=STR, self_signed=BOOL,
                                                    not_after=nullable(NUM), expires_in_days=nullable(INT),
                                                    managed_by_env=BOOL)),
               next=nullable(obj("pin fingerprint_sha256 announced_to connected", pin=STR, fingerprint_sha256=STR,
                                 self_signed=BOOL, not_after=nullable(NUM), announced_to=arr(STR),
                                 confirmed_by=arr(STR), connected=arr(STR))),
               announced_now=arr(STR), not_announced=arr(STR)),
}

OK = ref("Ok")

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
    "GET /plugins/{id}/data": (200, obj(
        "id state items facts series pages", id=STR, type=nullable(STR), state=STR, last_ok=nullable(NUM), age=nullable(NUM),
        last_error=nullable(STR), interval=NUM, since=NUM, now=TS, muted_until=nullable(TS), items_total=INT, facts_total=INT,
        items=arr(obj("key severity title detail acked", key=STR, severity=STR, title=STR, detail=STR, since=nullable(NUM),
                      acked=BOOL)),
        facts=arr(obj("key value", key=STR, value=STR)),
        series=arr(obj("name unit points", name=STR, unit=STR, count=INT, latest=nullable(NUM), points=arr(NUM))),
        pages=arr(STR))),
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
    "GET /displays": (200, obj("displays", displays=arr(ref("Display")))),
    "POST /displays": (201, obj("display api_key", display=ref("DisplayRow"),
                                api_key={"type": "string", "description": "Shown once, never again"})),
    "GET /displays/{id}": (200, ref("Display")),
    "PATCH /displays/{id}": (200, ref("DisplayRow")),
    "DELETE /displays/{id}": (200, obj("deleted", deleted=STR)),
    "POST /displays/{id}/key": (200, obj("display rotating", display=ref("DisplayRow"), rotating=BOOL)),
    "DELETE /displays/{id}/key": (200, ref("DisplayRow")),
    "POST /displays/{id}/command": (200, OK),
    "PUT /displays/{id}/assignment": (200, obj("id pages rotate", id=STR, pages=arr(STR), rotate=NUM,
                                               dashboard=STR, font=STR, theme=STR, schedules=BOOL, mode=STR, fps=NUM,
                                               bandwidth=NUM, keyboard=_Y, messages=STR, bell=STR,
                                               bell_quiet=nullable(_QUIET), lock_vt=BOOL, motion=BOOL, screensaver=_Y)),
    "GET /displays/{id}/screen": (200, obj("id connected lines", id=STR, connected=BOOL, cols=nullable(INT),
                                           rows=nullable(INT), lines=arr(arr(arr({}))), page=nullable(STR),
                                           screen_on=nullable(BOOL), graphics=BOOL, camera=nullable({}),
                                           palette=nullable(arr(INT)))),
    "GET /tls": (200, ref("Tls")),
    "POST /tls/next": (201, ref("Tls")),
    "DELETE /tls/next": (200, ref("Tls")),
    "POST /tls/activate": (200, ref("Tls")),
    "PUT /flashing": (200, obj("flashing_enabled", flashing_enabled=BOOL)),
    # #474: the built-in self source (not stored) comes first with origin "builtin", locked, builtin true, no secrets
    "GET /plugins": (200, obj("plugins", plugins=arr(ref("SourceRow")))),
    "GET /pages": (200, obj("pages", pages=arr(ref("PageRow")))),
    "GET /dashboards": (200, obj("dashboards", dashboards=arr(ref("ConfigObject")))),
    "GET /schedules": (200, obj("schedules", schedules=arr(ref("ConfigObject")))),
    "GET /widgets": (200, obj("widgets", widgets=arr(ref("Widget")))),
    "GET /themes": (200, obj("themes roles lines", themes=arr(ref("Theme")), roles=_Y, lines=arr(STR))),
    "PUT /pages/{id}": (200, ref("ConfigObject")),
    "PUT /dashboards/{id}": (200, ref("ConfigObject")),
    "PUT /schedules/{id}": (200, ref("ConfigObject")),
    "PUT /themes/{id}": (200, ref("ConfigObject")),
    "DELETE /pages/{id}": (200, obj("deleted", deleted=STR)),
    "DELETE /dashboards/{id}": (200, obj("deleted", deleted=STR)),
    "DELETE /schedules/{id}": (200, obj("deleted", deleted=STR)),
    "DELETE /themes/{id}": (200, obj("deleted", deleted=STR)),
    "POST /pages/delete": (200, obj("deleted skipped", deleted=arr(STR), skipped=_Y)),
    "POST /pages/{id}/rename": (200, obj("id updated", id=STR, updated=arr({}))),
    # #151: inbound webhooks (the URL secret is returned once, by the create and regenerate answers only)
    "POST /hooks/{id}/{secret}": (200, obj("ok matched", ok=BOOL, matched=INT)),
    "GET /webhooks": (200, obj("webhooks presets limits", webhooks=arr(_Y), presets=_Y, limits=_Y)),
    "PUT /webhooks/{id}": (200, obj("id doc origin locked", id=STR, doc=_Y, origin=STR, locked=BOOL, has_secret=BOOL,
                                    signing=BOOL, url=STR, deliveries=arr(_Y), secret=STR)),
    "DELETE /webhooks/{id}": (200, obj("deleted", deleted=STR)),
    "POST /webhooks/{id}/regenerate": (200, obj("id secret url", id=STR, secret=STR, url=STR)),
    "PUT /webhooks/{id}/signing-secret": (200, obj("id signing", id=STR, signing=BOOL, signing_secret=STR)),
    "DELETE /webhooks/{id}/signing-secret": (200, obj("id signing", id=STR, signing=BOOL)),
    "POST /webhooks/{id}/test": (200, obj("run matched", run=BOOL, matched=arr(_Y))),
}

# Routes that answer 201 instead of the listed status when they create (same schema).
ALSO_CREATED: frozenset[str] = frozenset({"PUT /webhooks/{id}", "PUT /pages/{id}", "PUT /dashboards/{id}", "PUT /schedules/{id}",
                                          "PUT /themes/{id}"})

# Routes whose responses are not typed yet (they answer the generic 200 in the document).
PENDING: frozenset[str] = frozenset({
    "DELETE /pages/{id}/secrets/{name}",
    "DELETE /plugins/{id}",
    "DELETE /plugins/{id}/secrets/{name}",
    "DELETE /settings/{section}",
    "DELETE /settings/{section}/secrets/{name}",
    "DELETE /system/backups/{name}",
    "GET /audit",
    "GET /cameras",
    "GET /facts",
    "GET /config/export",
    "GET /config/history",
    "GET /config/history/{rev}",
    "GET /display/ws",
    "GET /events",
    "GET /fonts/{name}/preview.png",
    "GET /pairing/requests",
    "GET /plugin-types",
    "GET /plugins/{id}",
    "GET /plugins/{id}/references",
    "GET /schedules/status",
    "GET /settings/mqtt/status",
    "GET /settings/{section}",
    "GET /system/backups",
    "GET /system/backups/latest",
    "GET /system/info",
    "GET /system/log",
    "GET /timers",
    "GET /view",
    "PATCH /plugins/{id}",
    "POST /config/history/{rev}/revert",
    "POST /config/import",
    "POST /pages/clock-preview",
    "POST /pages/layout",
    "POST /pages/preview",
    "POST /pages/template-preview",
    "POST /screensaver/preview",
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
    "POST /pages/{id}/pending-secrets/move",
    "POST /users",
    "PUT /pages/{id}/secrets/{name}",
    "PUT /plugins/{id}",
    "PUT /plugins/{id}/secrets/{name}",
    "PUT /settings/{section}",
    "PUT /system/backups/schedule",
})
