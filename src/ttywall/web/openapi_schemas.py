"""Response schemas for the OpenAPI document (#213). Types only, never example values.

``RESPONSES`` maps ``"METHOD /path"`` to ``(status, schema)``; a schema is a plain OpenAPI schema dict, with
``{"$ref": ...}`` into ``COMPONENTS``. ``NON_JSON`` describes the routes whose answer is not JSON (event stream,
image, archive, WebSocket upgrade). ``PENDING`` lists the routes that do not have a typed response yet (they keep
the generic ``200 OK``; it is empty now); ``tests/web/test_openapi.py`` fails for a route in none of the three, so a
new route has to be typed or listed on purpose. ``REQUESTS`` holds the typed JSON request bodies."""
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
_BELL_PATTERN: Schema = {"type": "object", "properties": {"count": INT, "every": INT, "max": INT}}  # #543
_LOG_LINE: Schema = obj("seq time severity host app message", seq=INT, time=TS, severity=STR, host=STR, app=STR,
                        message=STR)  # #138
SEVERITY = {"type": "string", "enum": ["ok", "info", "warn", "crit", "unknown"]}

COMPONENTS: dict[str, Schema] = {
    "Widget": obj("widget title", widget=STR, source=nullable(STR), title=STR, min=arr(INT), default=arr(INT),
                  max=nullable(arr(INT)), grow=STR,
                  about={"type": "string", "description": "first sentence of the widget's own description; absent when it has none"},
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
                        screen_on=BOOL, name=STR, enabled=BOOL, paired=BOOL, dashboard=nullable(STR)),
    "State": obj("version now counts sources problems displays", version=INT, now=TS,
                 starting_sources=arr(STR), counts=ref("Counts"), muted_until=nullable(TS), flashing_enabled=BOOL,
                 sources=arr(ref("StateSource")), problems=arr(ref("Problem")), displays=arr(ref("StateDisplay")),
                 mqtt={"type": "string", "enum": ["connected", "disconnected", "not configured", "not running"]}),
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
                   mode=STR, games=STR, night=STR, brightness=INT, schedules=BOOL, rekey_pending=BOOL, rotate=NUM, messages=STR, bell=STR,
                   bell_pattern=nullable(_BELL_PATTERN), bell_quiet=nullable(_QUIET), lock_vt=BOOL, motion=BOOL, jitter=BOOL, header=_Y, screensaver=_Y,
                   fps=NUM, bandwidth=NUM, effective=_Y,
                   keyboard=_Y, graphics=_Y, fonts=_Y, console_lock=_Y, console_rotate=INT, console_rotate_supported=BOOL, health=_Y, health_extra=_Y,
                   client_status=nullable(_Y), client_update=nullable(_Y), update_allowed=BOOL, too_small_pages=arr(_Y), radar_views=arr(_Y), control=_Y),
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

# #405: components for the routes typed in the second pass
_LINES = arr(arr(arr({})))  # per row: runs of [text, fg, bg, bold]
_SCREEN = dict(cols=INT, rows=INT, lines=_LINES, palette=arr(STR), theme=STR)
_WALL_MEMBER = obj("id x y cols rows connected", id=STR, x=INT, y=INT, cols=INT, rows=INT, connected=BOOL)
_WALL = obj("id grid enabled bezel lead pages connected members", id=STR, grid=arr(arr(STR)), page=nullable(STR),
            enabled=BOOL, bezel=obj(cols=INT, rows=INT), lead=STR, shown_page=nullable(STR), pages=arr(STR),
            connected=INT, size=nullable(obj(cols=INT, rows=INT)), members=arr(_WALL_MEMBER))
_SECTION = dict(section=STR, origin=nullable(STR), locked=BOOL, settings=nullable({}),
                secrets=arr(obj("name set", name=STR, set=BOOL, updated=nullable(NUM), needs_reentry=BOOL)))
_REPORT = dict(dry_run=BOOL, added=arr(STR), updated=arr(STR), removed=arr(STR), skipped_managed_by_file=arr(STR),
               diff=STR)
_PAIR_REQUEST = obj("id code", id=STR, code=STR, address=nullable(STR), created=NUM, expires=NUM, hostname=nullable(STR),
                    client=nullable(STR), cols=nullable(INT), rows=nullable(INT), term=nullable(STR),
                    caps=nullable(arr(STR)))
_BACKUP = obj("name", name=STR, kind=STR, size=INT, created=STR, schema=INT, keys=BOOL, readable=BOOL, version=nullable(STR),
              mtime=NUM)
_SCHEDULE = obj("enabled time keep", enabled=BOOL, time=STR, keep=INT)
_TIMER = obj("key source id label kind state", key=STR, source=STR, id=STR, label=STR, kind=STR, quick=BOOL, state=STR,
             value=NUM, text=STR, progress=nullable(NUM), end=nullable(NUM), duration=nullable(NUM), repeat=STR,
             target=STR, role=STR, by=STR, at=nullable(NUM), actions=arr(STR))
_BOARD_FIELD = obj("id label type value", id=STR, label=STR, type=STR, value={"description": "number or null, text, choice or null, or the rows of a list"},
                   step=nullable(NUM), min=nullable(NUM), max=nullable(NUM), max_length=INT, choices=arr(STR), columns=arr(STR))
_BOARD = obj("key source id label kind fields undo", key=STR, source=STR, id=STR, label=STR, kind=STR,
             fields=arr(_BOARD_FIELD), undo=INT, by=STR, at=nullable(NUM))
_PAIRING = obj("window requests server now", window=obj("open seconds", open=BOOL, until=nullable(NUM), seconds=NUM),
               requests=arr(ref("PairRequest")),
               server=obj("plaintext_allowed", https_url=nullable(STR), pin=nullable(STR), fingerprint=nullable(STR),
                          self_signed=nullable(BOOL), installer_sha256=nullable(STR), plaintext_allowed=BOOL,
                          client_build=STR, upgrade_command=nullable(STR)), now=NUM)
COMPONENTS.update({
    "Lines": _LINES,
    "Preview": obj("cols rows lines", **_SCREEN, layout_problems=arr({}), area=arr(INT),
                   image={"type": "string", "description": "mode graphics: the picture as a data URL (PNG; JPEG with "
                          "live camera pictures)"},
                   width=INT, height=INT, cell=arr(INT), region=arr(INT),
                   scene={"type": "string", "description": "mode graphics: the scene name, \"boxes\" (text with "
                          "pixel boxes) or \"text\""},
                   cameras=nullable({"type": "string", "enum": ["live", "placeholder"]})),
    "Section": obj("section", **_SECTION),
    "PairRequest": _PAIR_REQUEST,
    "Backup": _BACKUP,
    "BackupSchedule": _SCHEDULE,
    "Board": _BOARD,
    "Timer": _TIMER,
    "Pairing": _PAIRING,
    "TestResult": obj("ok message", ok=BOOL, message=STR, supported=BOOL, field=STR, retrying=BOOL),
    "Choice": obj("value label", value=STR, label=STR, detail=STR, group=STR,
                  facets={"type": "object", "additionalProperties": arr(STR)}),
    "PluginType": obj("type title category", type=STR, title=STR, api=nullable(INT), category=STR, category_label=STR,
                      category_heading=STR, category_order=INT, summary=STR, keywords=arr(STR),
                      page_scenes=arr(obj("scene name text", scene=STR, name=STR, text=STR)),
                      requires=arr(obj("name present", name=STR, present=BOOL,
                                       when=nullable(obj("field pattern", field=STR, pattern=STR)))),
                      external=BOOL, config_schema=_Y, secrets={"type": "object", "additionalProperties": STR},
                      secrets_multiline=arr(STR), context_secret=STR, default_interval=nullable(NUM),
                      has_choices=BOOL, has_test=BOOL, widgets=arr(STR)),
    "System": obj("version plugin_api revision", version=STR, plugin_api=STR, python=STR, platform=STR, revision=INT,
                  started=NUM, uptime=NUM, config_readonly=BOOL,
                  listeners={"type": "object", "additionalProperties": STR},
                  tls=nullable(obj("pin fingerprint_sha256 self_signed", pin=STR, fingerprint_sha256=STR,
                                   self_signed=BOOL)),
                  tls_next=nullable(obj("pin fingerprint_sha256", pin=STR, fingerprint_sha256=STR,
                                        self_signed=BOOL, not_after=nullable(NUM), announced_to=arr(STR),
                                        confirmed_by=arr(STR), connected=arr(STR))),
                  tls_expiry=nullable(obj("not_after days", not_after=NUM, days=INT)),
                  plugins=obj("loaded", loaded=arr(STR), refused={"type": "object", "additionalProperties": STR},
                              origins={"type": "object", "additionalProperties": STR}),
                  data_usage=nullable(obj("total free parts", total=INT, free=INT,
                                          parts={"type": "object", "additionalProperties": INT})),
                  secret_key=obj(source=nullable(STR), id=nullable(STR)), data_dir_configured=BOOL,
                  missing_sources=arr(_Y)),
})

RESPONSES: dict[str, tuple[int, Schema]] = {
    "GET /auth/methods": (200, obj("local", local=BOOL, setup_pending=BOOL, host_not_allowed=STR,
                                   default_admin=obj(username=STR, password=STR),
                                   oidc=obj("label start", label=STR, start=STR), proxy=BOOL)),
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
    "GET /incidents": (200, obj("from to hours sources incidents incidents_total annotations", **{
        "from": TS}, to=TS, hours=INT,
        sources=arr(obj("source first uptime uptime_24h uptime_7d uptime_30d segments", source=STR, first=TS,
                        uptime=nullable(NUM), uptime_24h=nullable(NUM), uptime_7d=nullable(NUM),
                        uptime_30d=nullable(NUM),
                        segments=arr(obj("from to level", **{"from": TS}, to=nullable(TS), level=STR)))),
        incidents=arr(obj("source key title level from to", source=STR, key=STR, title=STR, level=STR,
                          **{"from": TS}, to=nullable(TS))),
        incidents_total=INT, annotations=arr(obj("at kind source", at=TS, kind=STR, source=STR)))),
    "POST /problems/ack": (200, obj("acked unknown", acked=INT, unknown=arr(STR))),
    "POST /problems/unack": (200, obj("unacked unknown", unacked=INT, unknown=arr(STR))),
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
    "POST /displays/{id}/client-update": (200, obj("ok result", ok=BOOL, result=STR)),
    "PUT /displays/{id}/assignment": (200, obj("id pages rotate", id=STR, pages=arr(STR), rotate=NUM,
                                               dashboard=STR, font=STR, theme=STR, schedules=BOOL, mode=STR, games=STR, night=STR, brightness=INT, fps=NUM,
                                               bandwidth=NUM, keyboard=_Y, messages=STR, bell=STR,
                                               bell_pattern=nullable(_BELL_PATTERN), bell_quiet=nullable(_QUIET), lock_vt=BOOL, motion=BOOL, jitter=BOOL, header=_Y, screensaver=_Y)),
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
    **{f"POST /{k}/{{id}}/rename": (200, obj("id updated warnings dry_run", id=STR, updated=arr(STR), warnings=arr(STR),
                                             dry_run=BOOL)) for k in ("plugins", "dashboards", "themes", "schedules")},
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
    # #405: the remaining JSON routes
    "GET /plugin-types": (200, obj("types refused", types=arr(ref("PluginType")),
                                   refused={"type": "object", "additionalProperties": STR})),
    "GET /plugins/{id}": (200, ref("SourceRow")),
    "GET /plugins/{id}/references": (200, obj("id references boxes can_remove_boxes", id=STR, references=arr(_Y),
                                              boxes=INT, can_remove_boxes=BOOL)),
    "POST /plugins": (201, ref("SourceRow")),
    "PUT /plugins/{id}": (200, ref("SourceRow")),
    "PATCH /plugins/{id}": (200, ref("SourceRow")),
    "DELETE /plugins/{id}": (200, obj("deleted removed_boxes", deleted=STR, removed_boxes=INT)),
    "PUT /plugins/{id}/secrets/{name}": (200, ref("SourceRow")),
    "DELETE /plugins/{id}/secrets/{name}": (200, ref("SourceRow")),
    "POST /plugins/{id}/test": (200, ref("TestResult")),
    "POST /plugins/{id}/choices": (200, obj("choices truncated", choices=arr(ref("Choice")), truncated=BOOL)),
    "POST /plugin-types/{type}/contexts": (200, obj("contexts current", contexts=arr(STR), current=nullable(STR))),
    "GET /settings/{section}": (200, obj("section origin locked settings", section=STR, origin=nullable(STR),
                                         locked=BOOL, settings=nullable({}))),
    "PUT /settings/{section}": (200, ref("Section")),
    "PATCH /settings/{section}": (200, ref("Section")),
    "DELETE /settings/{section}": (200, obj("deleted", deleted=STR)),
    "DELETE /settings/{section}/secrets/{name}": (200, ref("Section")),
    "GET /settings/mqtt/status": (200, obj("state connected", state=STR, connected=BOOL, last_error=nullable(STR))),
    "POST /settings/mqtt/test": (200, obj("ok message", ok=BOOL, message=STR)),
    "GET /config/history": (200, obj("history", history=arr(obj("revision at actor summary", revision=INT, at=NUM,
                                                               actor=nullable(STR), summary=STR)))),
    "GET /config/history/{rev}": (200, obj("revision snapshot", revision=INT, snapshot=_Y)),
    "POST /config/history/{rev}/revert": (200, obj("dry_run revision added updated removed", revision=INT, **_REPORT)),
    "POST /config/import": (200, obj("dry_run added updated removed", **_REPORT, ignored=arr(STR),
                                     reenter_secrets=arr(STR))),
    "GET /audit": (200, obj("audit", audit=arr(obj("at actor action", at=NUM, actor=nullable(STR), action=STR,
                                                   target=nullable(STR), address=nullable(STR))))),
    "GET /system/info": (200, ref("System")),
    "GET /system/log": (200, obj("lines", lines=arr(STR))),
    "GET /system/backups": (200, obj("backups schedule", backups=arr(ref("Backup")), schedule=ref("BackupSchedule"),
                                     warning=nullable(STR), directory=nullable(STR), min_passphrase=INT)),
    "POST /system/backups": (201, ref("Backup")),
    "PUT /system/backups/schedule": (200, ref("BackupSchedule")),
    "DELETE /system/backups/{name}": (200, obj("deleted", deleted=STR)),
    "POST /system/restore": (202, obj("includes_keys key_note", created=nullable(STR), kind=nullable(STR), app_version=nullable(STR),
                                      schema=nullable(INT), instance_id=nullable(STR), includes_keys=arr(STR),
                                      key_note=nullable(STR), dry_run=BOOL, safety_backup=STR, restart=BOOL)),
    "GET /cameras": (200, obj("cameras now", cameras=arr(obj(
        "source camera label kind state", source=STR, camera=STR, label=STR, kind=STR,
        state=obj(ok=nullable(BOOL), last_picture_at=nullable(NUM), width=nullable(INT), height=nullable(INT),
                  error=STR))), now=NUM)),
    "GET /pictures": (200, obj("pictures max", pictures=arr(obj("name width height size updated camera", name=STR,
        width=INT, height=INT, size=INT, updated=TS, camera=STR)), max=INT)),
    "POST /pictures": (201, obj("name width height size updated camera", name=STR, width=INT, height=INT, size=INT,
                                updated=TS, camera=STR)),
    "DELETE /pictures/{name}": (200, obj("deleted", deleted=STR)),
    "GET /facts": (200, obj("sources", sources=arr(obj("source type facts", source=STR, type=STR, facts=arr(
        obj("key value", key=STR, value=STR)))))),
    "GET /boards": (200, obj("boards now sources limits", boards=arr(ref("Board")), now=NUM, sources=arr(STR), limits=_Y)),
    "POST /boards/{source}/{id}/{action}": (200, obj("ok changed board", ok=BOOL, changed=BOOL, board=ref("Board"))),
    "POST /boards/{source}/{id}/import": (200, obj("key field columns rows read before after notes dry_run changed",
        key=STR, field=STR, columns=arr(STR), rows=arr(arr(STR)), read=INT, before=INT, after=INT, notes=arr(STR),
        dry_run=BOOL, changed=BOOL)),
    "GET /timers": (200, obj("timers now time sources events", timers=arr(ref("Timer")), now=NUM, time=NUM,
                             sources=arr(STR), events=arr(_Y))),
    "GET /syslog/{id}/lines": (200, obj("lines seq buffered senders now", lines=arr(_LOG_LINE), seq=INT, buffered=INT,
                                        senders=arr(obj("address allowed accepted dropped last", address=STR,
                                                        allowed=BOOL, accepted=INT, dropped=INT, last=TS)), now=TS)),
    "POST /syslog/{id}/regex": (200, obj("checked matched too_slow lines", checked=INT, matched=INT, too_slow=BOOL,
                                         lines=arr(_LOG_LINE))),
    "GET /walls": (200, obj("walls displays pages", walls=arr(_WALL), displays=arr(STR), pages=arr(STR))),
    "POST /walls/preview": (200, obj("cols rows lines palette theme page members", **_SCREEN, page=STR,
                                     members=arr(_WALL_MEMBER))),
    "POST /walls/{id}/command": (200, obj("ok", ok=BOOL)),
    "POST /timers/quick": (201, obj("ok key", ok=BOOL, key=STR)),
    "POST /timers/{source}/{id}/{action}": (200, obj("ok state", ok=BOOL, state=nullable(STR))),
    "GET /schedules/status": (200, obj("timezone now displays", timezone=STR, now=NUM, displays=arr(obj(
        "display properties", display=STR, properties=_Y, active=arr(STR), today=arr(_Y), timeline=_Y,
        schedules_on=BOOL)))),
    "POST /users": (201, obj("ok name role", ok=BOOL, name=STR, role=STR)),
    "PUT /pages/{id}/secrets/{name}": (200, obj("stored", stored=BOOL, pending=BOOL)),
    "DELETE /pages/{id}/secrets/{name}": (200, obj("stored", stored=BOOL)),
    "POST /pages/{id}/pending-secrets/move": (200, obj("moved", moved=INT)),
    "POST /pages/preview": (200, ref("Preview")),
    "POST /pages/clock-preview": (200, obj("png width height", png=STR, width=INT, height=INT)),
    "GET /templates": (200, obj("templates readonly", templates=arr(_Y), readonly=BOOL)),
    "POST /templates/{id}/instantiate": (201, obj("dry_run pages dashboards added", dry_run=BOOL, pages=arr(STR),
                                                   dashboards=arr(STR), added=arr(STR))),
    "POST /pages/template-preview": (200, obj("text lines errors syntax sources", text=STR, lines=arr(STR),
                                              errors=arr(_Y), syntax=arr(_Y), sources=arr(STR))),
    "POST /pages/layout": (200, obj(box=_Y, at=arr({}), leftover=INT)),
    "POST /themes/preview": (200, obj("cols rows lines", **_SCREEN)),
    "POST /screensaver/preview": (200, obj("cols rows lines style", **_SCREEN, style=STR,
                                        pixel=nullable(obj("src exact", src=STR, exact=BOOL)))),
    "GET /view": (200, obj("cols rows lines page pages", **_SCREEN, page=STR, index=INT, pages=arr(STR),
                           dwell=arr(NUM), dashboard=nullable(STR), theme_names=arr(STR))),
    "GET /pairing/requests": (200, ref("Pairing")),
    "POST /pairing/window": (200, ref("Pairing")),
    "POST /pairing/requests/{id}/approve": (200, obj("display", display=ref("DisplayRow"))),
    "POST /pairing/requests/{id}/deny": (200, OK),
    "POST /pair/start": (200, obj("pairing_id poll_token code", pairing_id=STR, poll_token=STR, code=STR,
                                  expires_in=INT, interval=NUM)),
    "POST /pair/poll": (200, obj("status", status={"type": "string", "enum": ["pending", "approved", "denied",
                                                                              "expired"]},
                                 display=obj("id name", id=STR, name=STR),
                                 api_key={"type": "string", "description": "Shown once, never again"})),
}

# Routes that answer 201 instead of the listed status when they create (same schema).
ALSO_CREATED: frozenset[str] = frozenset({"PUT /webhooks/{id}", "PUT /pages/{id}", "PUT /dashboards/{id}", "PUT /schedules/{id}",
                                          "PUT /themes/{id}"})

# Routes that also answer 200 (the listed status is the usual one).
ALSO_OK: frozenset[str] = frozenset({"POST /system/restore", "POST /pictures"})  # 200: a dry run; a replaced picture

# Answers that are not JSON: key -> (status, content type, description). ``GET /display/ws`` upgrades to a WebSocket.
NON_JSON: dict[str, tuple[int, str | None, str]] = {
    "GET /events": (200, "text/event-stream", "Server-sent events: one `data:` line of JSON per change"),
    "GET /fonts/{name}/preview.png": (200, "image/png", "A PNG sample of the font"),
    "GET /auth/oidc/start": (302, None, "Redirect to the identity provider (or to the login page with ?oidc=<reason>)"),
    "GET /auth/oidc/reauth": (302, None, "Redirect to the identity provider, which asks for the credentials again"),
    "GET /auth/oidc/callback": (302, None, "Redirect to the web interface after sign-in (or to the login page with ?oidc=<reason>)"),
    "GET /display/ws": (101, None, "Switching Protocols: the display WebSocket (binary frames, docs/wire.md)"),
    "GET /config/export": (200, "text/yaml", "The configuration as YAML, secrets never included"),
    "POST /system/backups/download": (200, "application/zip", "The backup archive (needs the password again)"),
    "GET /system/backups/latest": (200, "application/zip", "The newest backup archive (API tokens only)"),
}

# Routes whose responses are not typed yet (they answer the generic 200 in the document).
PENDING: frozenset[str] = frozenset()

# Typed JSON request bodies (#405): key -> an OpenAPI object schema with ``required``. Types only, never values.
# A route with no entry takes no body, or one the document does not describe yet.
_SECRETS: Schema = {"type": "object", "additionalProperties": STR,
                    "description": "Typed secret values for this call, by secret name (write-only)"}
_VALUE = obj("value", value={"type": "string", "description": "The secret; write-only, never returned"})
_MOVES: Schema = {"type": "object", "additionalProperties": nullable(STR),
                  "description": "Stored row secrets of reordered or removed rows: new name -> old name or null"}
_FORM = dict(type=STR, config={"type": "object", "additionalProperties": True,
                               "description": "The unsaved form's options (the stored ones when absent)"},
             secrets=_SECRETS, secret_moves=_MOVES)
_SEV: Schema = {"type": "string", "enum": ["info", "warn", "crit"]}
_ROLE: Schema = {"type": "string", "enum": ["admin", "viewer"]}
_SIZE = dict(cols=INT, rows=INT, theme=STR)

REQUESTS: dict[str, Schema] = {
    "POST /auth/login": obj("username password", username=STR, password=STR),
    "POST /auth/password": obj("current_password new_password", current_password=STR, new_password=STR),
    "POST /problems/ack": obj(keys=arr(STR), all={"type": "boolean", "description": "Acknowledge every problem"}),
    "POST /problems/unack": obj("keys", keys=arr(STR)),
    "POST /mute": obj(minutes={"type": "number", "description": "0 to the server's maximum; default from the alert policy"}),
    "POST /messages": obj("text", text=STR, title=STR, severity=_SEV, ttl=NUM, until=TS, flash=BOOL, bell=BOOL,
                          target={"description": "\"all\", {\"display\": id} or {\"dashboard\": id}"}),
    "POST /tokens": obj("name", name=STR, scope={"type": "string", "enum": ["read", "control", "admin"]},
                        expires_days=NUM),
    "POST /users": obj("name password", name=STR, password=STR, role=_ROLE),
    "PATCH /users/{id}": obj(role=_ROLE, disabled=BOOL),
    "PUT /users/{id}/password": obj("password", password=STR),
    "POST /viewer-keys": obj("name public_key", name=STR, public_key=STR, keyboard=STR),
    "PATCH /viewer-keys/{id}": obj("keyboard", keyboard=STR),
    "POST /displays": obj(name=STR),
    "PATCH /displays/{id}": obj(name=STR, enabled=BOOL),
    "PUT /displays/{id}/assignment": obj(pages=arr(STR), rotate=NUM, dashboard=STR, font=STR, theme=STR, schedules=BOOL,
                                         mode=STR, games=STR, night=STR, brightness=INT, fps=NUM, bandwidth=NUM, keyboard=_Y, messages=STR, bell=STR,
                                         bell_pattern=nullable(_BELL_PATTERN), bell_quiet=nullable(_QUIET), lock_vt=BOOL, motion=BOOL, jitter=BOOL, header=_Y, screensaver=_Y),
    "POST /displays/{id}/command": obj("command", command=STR, console_rotate=INT, on=BOOL, page=STR, dashboard=STR, theme=STR, night=STR, brightness=INT, mode=STR,
                                       font=STR, camera=STR, seconds=NUM, screensaver=STR),
    "PUT /flashing": obj("on", on=BOOL),
    "POST /tls/next": obj(cert={"type": "string", "description": "PEM certificate (generated when absent)"},
                          key={"type": "string", "description": "PEM private key (write-only)"}),
    "PUT /pages/{id}": _Y, "PUT /dashboards/{id}": _Y, "PUT /schedules/{id}": _Y, "PUT /themes/{id}": _Y,
    "POST /pages/delete": obj("ids", ids=arr(STR)),
    "POST /pages/{id}/rename": obj("to", to=STR),
    **{f"POST /{k}/{{id}}/rename": obj("to", to=STR, dry_run=BOOL) for k in ("plugins", "dashboards", "themes", "schedules")},
    "POST /pages/{id}/pending-secrets/move": obj("to", to=STR),
    "PUT /pages/{id}/secrets/{name}": _VALUE,
    "POST /pages/preview": obj("page", page={"description": "A page document, or the name of a stored page"},
                               page_id=STR, mode={"type": "string", "enum": ["text", "graphics"]},
                               kpi={"type": "array", "items": _Y, "description": "KPI strip cells to draw under the header"},
                               display=STR, width=INT, height=INT,
                               cameras={"type": "string", "enum": ["placeholder", "live"],
                                        "description": "mode graphics: live pictures only for a signed-in administrator"},
                               **_SIZE),
    "POST /pages/clock-preview": obj("graphics", graphics=_Y, width=INT),
    "POST /pages/template-preview": obj("text", text=STR),
    "POST /templates/{id}/instantiate": obj("", roles=_Y, name=STR, dry_run=BOOL),
    "POST /pages/layout": obj("op", op=STR, page=_Y, index=INT, widget=STR, at=arr(INT), gravity=BOOL, direction=STR,
                              edge=STR, sizes=STR, display=STR, **_SIZE),
    "POST /themes/preview": obj(page={"description": "A page document, or the name of a stored page"}, **_SIZE,
                                theme_doc=_Y),
    "POST /screensaver/preview": obj("style", style=STR, display=STR, theme_doc=_Y, mode=STR, **_SIZE),
    "POST /plugins": obj("id type", id=STR, type=STR, config=_Y, enabled=BOOL, secrets=_SECRETS),
    "PUT /plugins/{id}": obj(type=STR, config=_Y, secrets=_SECRETS, secret_moves=_MOVES, enabled=BOOL),
    "PATCH /plugins/{id}": obj("enabled", enabled=BOOL),
    "PUT /plugins/{id}/secrets/{name}": _VALUE,
    "POST /plugins/{id}/test": obj(**_FORM),
    "POST /plugins/{id}/choices": obj("field", field=STR, **_FORM),
    "POST /plugin-types/{type}/contexts": obj(text=STR, id=STR),
    "PUT /settings/{section}": obj("settings", settings=_Y, secrets=_SECRETS),
    "PATCH /settings/{section}": obj("settings", settings=_Y, secrets=_SECRETS),
    "POST /settings/mqtt/test": obj(settings=_Y, secrets=_SECRETS),
    "POST /config/import": obj("yaml", yaml=STR, replace=BOOL, dry_run=BOOL),
    "POST /config/history/{rev}/revert": obj(dry_run=BOOL),
    "POST /walls/preview": obj(id=STR, wall=_Y, theme=STR, theme_doc=_Y),
    "POST /walls/{id}/command": obj("command", command=STR, on=BOOL, page=STR),
    "POST /syslog/{id}/regex": obj("pattern", pattern=STR),
    "POST /boards/{source}/{id}/{action}": obj(field=STR, value=_Y),
    "POST /boards/{source}/{id}/import": obj("field text", field=STR, text=STR, mode=STR, dry_run=BOOL),
    "POST /timers/quick": obj(label=STR, minutes=NUM, seconds=NUM, source=STR),
    "POST /timers/{source}/{id}/{action}": obj(seconds=NUM, minutes=NUM, label=STR),
    "POST /system/backups": obj(passphrase=STR),
    "PUT /system/backups/schedule": obj("enabled time keep", enabled=BOOL, time=STR, keep=INT),
    "POST /system/backups/download": obj("password", password=STR, name=STR, passphrase=STR),
    "POST /pairing/window": obj("open", open=BOOL),
    "POST /pairing/requests/{id}/approve": obj(name=STR, display_id=STR),
    "POST /pair/start": obj(hostname=STR, client=STR, term=STR, cols=INT, rows=INT, caps=arr(STR)),
    "POST /pair/poll": obj("pairing_id poll_token", pairing_id=STR, poll_token=STR),
    "POST /webhooks/{id}/test": obj(body=_Y, run=BOOL),
    "PUT /webhooks/{id}": obj(title=STR, enabled=BOOL, allow_ips=arr(STR), rate=INT, rules=arr(_Y)),
    "PUT /webhooks/{id}/signing-secret": obj(value=STR, generate=BOOL),
}
# Bodies that are multipart uploads: key -> what the form carries.
MULTIPART: dict[str, str] = {"POST /pictures": "multipart/form-data: `file` (a JPEG or PNG picture), `name`",
                             "POST /system/restore": "multipart/form-data: `file` (the archive), `password`, "
                                                    "`passphrase`, `dry_run`"}
