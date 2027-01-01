"""OpenAPI 3.0 description of ``/api/v1`` (#79), generated from the aiohttp route table.

The route table gives method, path and path parameters; the handler's ``require``/``public`` mark gives the
role; ``SUMMARIES`` gives the one-line summary (``REQUESTS`` in ``openapi_schemas`` gives the typed request bodies). A route without
a summary fails ``tests/web/test_openapi.py``, so a new route cannot ship undocumented. No example values are
included. ``docs/api.md`` is rendered from the same document by ``scripts/gen-api-docs.py``."""
from __future__ import annotations

import re
from typing import Any

from aiohttp import web

from ttywall.web.openapi_schemas import (ALSO_CREATED, ALSO_OK, COMPONENTS, MULTIPART, NON_JSON, REQUESTS, RESPONSES,
                                         ref)


API = "/api/v1"
_STATUS_TEXT = {200: "OK", 201: "Created", 202: "Accepted", 101: "Switching Protocols", 302: "Found"}
STR_T = {"type": "string"}

SUMMARIES: dict[str, str] = {
    "GET /auth/methods": "Sign-in methods this instance offers",
    "GET /auth/oidc/start": "Start OpenID Connect sign-in: redirects to the identity provider",
    "GET /auth/oidc/callback": "Return address of the identity provider: checks the ID token, signs in, redirects",
    "GET /auth/oidc/reauth": "Confirm a backup download or restore: sends an OpenID Connect user through the provider again",
    "POST /auth/login": "Sign in with user name and password; returns the CSRF token",
    "POST /auth/logout": "End the current session",
    "GET /auth/me": "The signed-in user, role and CSRF token",
    "POST /auth/password": "Change the signed-in user's password",
    "GET /openapi.json": "This description",
    "GET /state": "Whole state document: sources, problems, displays, mute",
    "GET /problems": "Current problems",
    "GET /incidents": "Incident history per source and per object (query: hours 1-744, source, limit)",
    "POST /problems/ack": "Acknowledge problems by key",
    "POST /problems/unack": "Take back acknowledgements by key",
    "POST /mute": "Mute flashing for some minutes",
    "DELETE /mute": "Unmute",
    "GET /events": "Server-sent events stream of state documents",
    "GET /plugin-types": "Source plugin types with their option forms",
    "GET /plugins": "Configured source instances, plus the built-in self source while it runs (origin builtin)",
    "GET /plugins/{id}": "One source instance",
    "POST /plugins": "Create a source instance",
    "PUT /plugins/{id}": "Replace a source instance",
    "PATCH /plugins/{id}": "Change fields of a source instance",
    "DELETE /plugins/{id}": "Delete a source instance",
    "POST /plugins/{id}/rename": "Rename a source and every reference to it (dry_run: only list them)",
    "GET /plugins/{id}/references": "Where a source is used (pages, rules)",
    "POST /plugins/{id}/test": "Run the source's test once with the stored configuration",
    "POST /plugins/{id}/choices": "Read-only lookup for a form field",
    "PUT /plugins/{id}/secrets/{name}": "Set a write-only secret of a source",
    "DELETE /plugins/{id}/secrets/{name}": "Delete a secret of a source",
    "POST /plugin-types/{type}/contexts": "Context names of a pasted kubeconfig or talosconfig",
    "GET /pages": "Pages, each with where it is used (used_by: kind, id, detail)",
    "PUT /pages/{id}": "Create or replace a page",
    "POST /pages/{id}/rename": "Rename a page and every reference to it",
    "PUT /pages/{id}/secrets/{name}": "Store the write-only Wi-Fi password of a qr box (value; never returned; a page not saved yet keeps it pending in memory)",
    "DELETE /pages/{id}/secrets/{name}": "Remove a stored qr box password",
    "POST /pages/{id}/pending-secrets/move": "A page not saved yet was renamed (to): its pending qr passwords follow",
    "DELETE /pages/{id}": "Delete a page",
    "POST /pages/delete": "Delete several unused pages as one change (ids; pages in use or managed by the file are skipped)",
    "POST /pages/preview": "Server-rendered preview of a page document: text, or the picture a graphics display shows",
    "POST /screensaver/preview": "A screensaver (a saver style) drawn at a size or a display's size, in a theme",
    "POST /pages/clock-preview": "Studio clock picture for the page editor",
    "POST /pages/template-preview": "Filled text of a template box from the live state, with the mistakes of each placeholder",
    "GET /templates": "Built-in templates with their roles and the sources that can fill them",
    "POST /templates/{id}/instantiate": "Create the pages and dashboard of a template for the chosen sources (dry run supported)",
    "POST /pages/layout": "Layout rules of the page editor",
    "GET /dashboards": "Dashboards",
    "PUT /dashboards/{id}": "Create or replace a dashboard",
    "DELETE /dashboards/{id}": "Delete a dashboard",
    "POST /dashboards/{id}/rename": "Rename a dashboard and every reference to it (dry_run: only list them)",
    "POST /themes/{id}/rename": "Rename a theme and every reference to it (dry_run: only list them)",
    "POST /schedules/{id}/rename": "Rename a schedule and every reference to it (dry_run: only list them)",
    "GET /schedules": "Schedules",
    "PUT /schedules/{id}": "Create or replace a schedule",
    "DELETE /schedules/{id}": "Delete a schedule",
    "GET /schedules/status": "What each schedule does now",
    "GET /themes": "Built-in and custom themes",
    "PUT /themes/{id}": "Create or replace a custom theme",
    "DELETE /themes/{id}": "Delete a custom theme",
    "POST /themes/preview": "Preview a theme on a sample dashboard",
    "GET /widgets": "Widget kinds and their options",
    "GET /fonts/{name}/preview.png": "Console font preview picture",
    "GET /view": "A stored dashboard or page as the text mirror",
    "GET /settings/{section}": "One settings section",
    "PUT /settings/{section}": "Replace a settings section",
    "PATCH /settings/{section}": "Change some keys of the general section (null removes one)",
    "DELETE /settings/{section}": "Reset a settings section",
    "DELETE /settings/{section}/secrets/{name}": "Delete a secret of a settings section",
    "POST /settings/mqtt/test": "Connect once to the MQTT broker of the form",
    "GET /settings/mqtt/status": "MQTT bridge connection state",
    "PUT /flashing": "Master flash switch",
    "GET /config/history": "Configuration revisions",
    "GET /config/history/{rev}": "One configuration revision",
    "POST /config/history/{rev}/revert": "Revert to a revision",
    "GET /config/export": "Export the configuration as YAML",
    "POST /config/import": "Import YAML (dry run supported)",
    "GET /audit": "Audit log",
    "GET /system/info": "Version and runtime information",
    "GET /system/log": "The last 200 log lines, secrets redacted",
    "GET /system/backups": "List backups",
    "POST /system/backups": "Create a backup",
    "PUT /system/backups/schedule": "Set the backup schedule",
    "POST /system/backups/download": "Create and download a backup archive",
    "GET /system/backups/latest": "Download the newest backup",
    "DELETE /system/backups/{name}": "Delete a backup",
    "POST /system/restore": "Restore a backup (the server restarts)",
    "GET /users": "Users",
    "POST /users": "Create a local user",
    "PATCH /users/{id}": "Change a user's role or state",
    "DELETE /users/{id}": "Delete a user",
    "PUT /users/{id}/password": "Reset a user's password",
    "DELETE /users/{id}/sessions": "End all sessions of a user",
    "GET /sessions": "Active sessions",
    "DELETE /sessions/{id}": "End one session",
    "GET /tokens": "API tokens (never the token values)",
    "POST /tokens": "Create an API token; the value is shown once",
    "DELETE /tokens/{id}": "Revoke an API token",
    "GET /viewer-keys": "SSH viewer keys",
    "POST /viewer-keys": "Add an SSH viewer key",
    "PATCH /viewer-keys/{id}": "Set the keyboard mode of a viewer key",
    "DELETE /viewer-keys/{id}": "Remove an SSH viewer key",
    "GET /displays": "Displays",
    "POST /displays": "Create a display and its key",
    "GET /displays/{id}": "One display",
    "PATCH /displays/{id}": "Change a display's name or settings",
    "DELETE /displays/{id}": "Delete a display",
    "POST /displays/{id}/key": "Rotate a display's key",
    "DELETE /displays/{id}/key": "Revoke a display's key",
    "GET /tls": "The served TLS certificate and the staged next one",
    "POST /tls/next": "Stage the next TLS certificate and announce its pin to the displays",
    "DELETE /tls/next": "Drop the staged certificate and end the announcement",
    "POST /tls/activate": "Switch to the staged TLS certificate",
    "POST /displays/{id}/command": "Send a command to a display (screen, page, camera, ...)",
    "POST /displays/{id}/client-update": "Tell a display that a new client is available (the device decides)",
    "PUT /displays/{id}/assignment": "What a display shows: dashboard, theme, font, schedules",
    "GET /displays/{id}/screen": "Text mirror of what a display shows now",
    "GET /pairing/requests": "Open pairing requests and the pairing window",
    "POST /pairing/window": "Open or close the pairing window",
    "POST /pairing/requests/{id}/approve": "Approve a pairing request",
    "POST /pairing/requests/{id}/deny": "Deny a pairing request",
    "POST /pair/start": "Display client: ask to pair",
    "POST /pair/poll": "Display client: poll for the pairing result",
    "GET /display/ws": "Display client: WebSocket stream (binary frames, docs/wire.md)",
    "GET /facts": "Facts the sources publish now (keys, short values), for the fact picker",
    "GET /plugins/{id}/data": "What one source publishes now: state, items, facts, series (read-only)",
    "GET /cameras": "Cameras: names, kind and status only",
    "GET /pictures": "Uploaded still pictures: names and sizes (never the picture)",
    "POST /pictures": "Upload or replace a still picture (JPEG or PNG, at most 8 MiB)",
    "DELETE /pictures/{name}": "Delete an uploaded picture",
    "GET /messages": "Active messages and limits",
    "POST /messages": "Post a message",
    "DELETE /messages": "Clear all messages",
    "DELETE /messages/{id}": "Delete one message",
    "GET /syslog/{id}/lines": "Live view of a syslog source: redacted lines from memory (after=), senders; audited",
    "POST /syslog/{id}/regex": "Test a regular expression against a syslog source's newest lines; nothing is stored",
    "GET /boards": "Boards with their fields and values",
    "POST /boards/{source}/{id}/import": "Fill a list of a board from CSV or lines (a dry run unless dry_run is false)",
    "POST /boards/{source}/{id}/{action}": "Change a board (set, inc, dec, next, prev, clear, add, remove, reset, undo, clock, next_period, order, call, collect, done, swap)",
    "GET /timers": "Timers and their state",
    "POST /timers/quick": "Start a quick timer",
    "POST /timers/{source}/{id}/{action}": "Operate a timer (start, pause, reset, ...)",
    "GET /walls": "Video walls: grid, members with their size and state, what the wall shows",
    "POST /walls/preview": "The whole wall drawn as one picture, with each member's slice (a saved wall by id, or a draft)",
    "POST /walls/{id}/command": "Send a command to every member of a wall (screen, page, next_page, prev_page, rotate, identify)",
    "POST /hooks/{id}/{secret}": "Inbound webhook delivery (the secret in the URL is the credential)",
    "GET /webhooks": "Webhooks, their deliveries and the presets",
    "PUT /webhooks/{id}": "Create or replace a webhook (a new one returns its URL secret once)",
    "DELETE /webhooks/{id}": "Delete a webhook",
    "POST /webhooks/{id}/regenerate": "New URL secret for a webhook (returned once)",
    "PUT /webhooks/{id}/signing-secret": "Set (or generate) the signing secret of a webhook",
    "DELETE /webhooks/{id}/signing-secret": "Remove the signing secret of a webhook",
    "POST /webhooks/{id}/test": "Run a sample body through a webhook's rules (dry run unless run is true)",
}

def _key(method: str, path: str) -> str:
    return f"{method} {path[len(API):]}"


def iter_routes(app: web.Application):
    """(method, path under /api/v1, handler) for every API route, in registration order, HEAD skipped."""
    for r in app.router.routes():
        path = r.resource.canonical if r.resource is not None else ""
        if r.method == "HEAD" or not path.startswith(API + "/"):
            continue
        yield r.method, path, r.handler


def summary_for(method: str, path: str, handler: Any) -> str | None:
    s = SUMMARIES.get(_key(method, path))
    if s:
        return s
    return None


def build_spec(app: web.Application) -> dict[str, Any]:
    paths: dict[str, dict[str, Any]] = {}
    for method, path, h in iter_routes(app):
        level = getattr(h, "auth_level", None) or "admin"
        op: dict[str, Any] = {
            "summary": summary_for(method, path, h) or "",
            "operationId": re.sub(r"\W+", "_", f"{method.lower()}{path[len(API):]}").strip("_"),
            "tags": [path[len(API) + 1:].split("/")[0]],
            "x-ttywall-role": "none" if level == "public" else level,
            "responses": {"4XX": {"description": "Error document {\"error\": {\"code\", \"message\"}}",
                                  "content": {"application/json": {"schema": ref("Error")}}}},
        }
        key = _key(method, path)
        typed = RESPONSES.get(key)
        other = NON_JSON.get(key)
        if typed:
            status, schema = typed
            op["responses"][str(status)] = {"description": _STATUS_TEXT.get(status, "OK"),
                                            "content": {"application/json": {"schema": schema}}}
            if key in ALSO_CREATED:
                op["responses"]["201"] = {"description": "Created (the object is new)",
                                          "content": {"application/json": {"schema": schema}}}
            if key in ALSO_OK:
                op["responses"]["200"] = {"description": "OK (a dry run: nothing is changed)",
                                          "content": {"application/json": {"schema": schema}}}
        elif other:
            status, ctype, text = other
            op["responses"][str(status)] = {"description": text}
            if ctype:
                op["responses"][str(status)]["content"] = {ctype: {"schema": {
                    "type": "string", **({"format": "binary"} if ctype.startswith(("image/", "application/")) else {})}}}
        else:
            op["responses"]["200"] = {"description": "OK"}
        op["responses"] = dict(sorted(op["responses"].items()))
        params = re.findall(r"\{(\w+)\}", path)
        if params:
            op["parameters"] = [{"name": n, "in": "path", "required": True, "schema": {"type": "string"}}
                                for n in params]
        body = REQUESTS.get(key)
        if body:
            op["requestBody"] = {"required": bool(body.get("required")),
                                 "content": {"application/json": {"schema": body}}}
        elif key in MULTIPART:
            op["requestBody"] = {"required": True, "description": MULTIPART[key], "content": {"multipart/form-data": {
                "schema": {"type": "object", "required": ["file"], "properties": {
                    "file": {"type": "string", "format": "binary"}, "password": STR_T, "passphrase": STR_T,
                    "dry_run": STR_T}}}}}
        if level == "public":
            op["security"] = []
        else:
            op["security"] = [{"session": []}, {"token": []}]
        paths.setdefault(path[len(API):], {})[method.lower()] = op
    return {
        "openapi": "3.0.3",
        "info": {"title": "ttywall API", "version": "v1",
                 "description": "Generated from the route table. Errors are {\"error\": {\"code\", \"message\"}}. "
                                "Roles: read < control < admin. Unsafe methods with a session need X-CSRF-Token."},
        "servers": [{"url": API}],
        "components": {"schemas": COMPONENTS, "securitySchemes": {
            "session": {"type": "apiKey", "in": "cookie", "name": "ttywall_session"},
            "token": {"type": "http", "scheme": "bearer"}}},
        "paths": dict(sorted(paths.items())),
    }


def render_markdown(spec: dict[str, Any]) -> str:
    out = ["# HTTP API (`/api/v1`)", "",
           "Generated by `scripts/gen-api-docs.py` from the route table (`ttywall.web.openapi`): do not edit by hand.",
           "The machine-readable description is served at `/api/v1/openapi.json` (sign-in required).", "",
           "Authentication: a session cookie (unsafe methods also need the `X-CSRF-Token` header) or an API token as "
           "`Authorization: Bearer <token>`. Roles: `read` < `control` < `admin`; `none` means no sign-in. "
           "Errors are `{\"error\": {\"code\", \"message\"}}`.", ""]
    tags: dict[str, list[tuple[str, str, dict]]] = {}
    for path, ops in spec["paths"].items():
        for m, op in ops.items():
            tags.setdefault(op["tags"][0], []).append((m.upper(), path, op))
    def fields(schema: dict) -> str:
        if "$ref" in schema:
            schema = spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]]
        props = schema.get("properties")
        return ", ".join(f"`{k}`" for k in props) if props else "an object"

    for tag in sorted(tags):
        out += [f"## {tag}", "", "| Method | Path | Role | Summary |", "|---|---|---|---|"]
        for m, path, op in tags[tag]:
            out.append(f"| {m} | `{path}` | {op['x-ttywall-role']} | {op['summary']} |")
        out.append("")
        for m, path, op in tags[tag]:
            rb = op.get("requestBody")
            if rb:
                content = rb["content"]
                if "application/json" in content:
                    sch = content["application/json"]["schema"]
                    req = set(sch.get("required", []))
                    props = sch.get("properties")
                    desc = ", ".join(f"`{k}`" + (" (required)" if k in req else "") for k in props) if props else "an object"
                    out.append(f"`{m} {path}` body: {desc}")
                else:
                    out.append(f"`{m} {path}` body: {rb['description']}")
                out.append("")
            for code in ("200", "201", "202", "101"):
                full = op["responses"].get(code, {})
                rsp = full.get("content")
                if rsp and "application/json" in rsp:
                    out.append(f"`{m} {path}` returns {code}: " + fields(rsp["application/json"]["schema"]))
                    out.append("")
                elif rsp:
                    out.append(f"`{m} {path}` returns {code} `{next(iter(rsp))}`: {full['description']}")
                    out.append("")
                elif code == "101" and full:
                    out.append(f"`{m} {path}` returns 101: {full['description']}")
                    out.append("")
    return "\n".join(out).rstrip() + "\n"


def openapi_handler_factory():
    from ttywall.web.auth import require

    @require("read")
    async def openapi_json(request: web.Request) -> web.Response:
        return web.json_response(build_spec(request.app))

    return openapi_json


def add_routes(app: web.Application, prefix: str) -> None:
    app.router.add_get(prefix + "/openapi.json", openapi_handler_factory())


def offline_spec() -> dict[str, Any]:
    """The document built from a throwaway in-memory application (for the docs script and the stale test)."""
    from ttywall.config import build_config
    from ttywall.control.controller import StoreController
    from ttywall.control.http import make_app
    from ttywall.control.metrics import Metrics
    from ttywall.core.state import Store
    from ttywall.plugins.base import load_registry
    from ttywall.settings import SettingsStore
    from ttywall.settings.process import ProcessSettings
    from ttywall.web.auth import AuthService
    from ttywall.web.context import WebContext

    st = SettingsStore.open(ProcessSettings(data_dir=None))
    try:
        store = Store()
        plugins = load_registry(())
        cfg = build_config({})
        ctx = WebContext(settings=st, auth=AuthService(st), store=store, controller=StoreController(store, None),
                         config_getter=lambda: cfg, registry=None, plugin_registry=plugins)
        return build_spec(make_app(cfg, store, None, Metrics(), web_ctx=ctx))
    finally:
        st.close()
