"""The web shell: server-rendered Jinja2 pages (auto-escaped; every string also goes through ``visible``).

All links in the templates are RELATIVE and every page sits one level below the application root, so the
shell works under a path prefix (reverse proxy sub-path, Home Assistant ingress) without knowing it.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import jinja2
from markupsafe import Markup
from aiohttp import web

from ttywall import __version__
from ttywall.web.api_config import page_docs, source_docs, system_doc
from ttywall.web.api_displays import display_docs
from ttywall.web.api_status import state_doc
from ttywall.web.auth import PRINCIPAL, public_open, require
from ttywall.web.context import CTX, JINJA, redact, visible

TEMPLATES = Path(__file__).parent / "templates"
STATIC = Path(__file__).parent / "static"

# (href, label, level needed to see the entry)
NAV = (("./", "Status", "read"), ("problems", "Problems", "read"), ("sources", "Sources", "admin"),
       ("displays", "Displays", "admin"), ("pages", "Pages", "admin"), ("alerts", "Alerts", "admin"),
       ("settings", "Settings", "admin"), ("users", "Users", "admin"), ("history", "History", "admin"),
       ("about", "About", "admin"))


def make_env() -> jinja2.Environment:
    def finalize(v: Any) -> Any:
        return visible(v) if isinstance(v, str) and not isinstance(v, Markup) else v

    env = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES), autoescape=True, finalize=finalize,
                             undefined=jinja2.StrictUndefined)

    def ts(v: float | None) -> str:
        return "-" if v is None else time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(v)) + " UTC"

    def age(v: float | None) -> str:
        if v is None:
            return "-"
        v = int(max(0, v))
        for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
            if v >= n:
                return f"{v // n}{unit}"
        return f"{v}s"

    env.filters["ts"], env.filters["age"] = ts, age
    # an identifier sent back to the API as-is (a problem key): HTML-escaped but NOT made visible, else a key
    # holding a control character would no longer match
    env.filters["ident"] = lambda v: Markup.escape(str(v))
    env.filters["pretty"] = lambda d: json.dumps(d, indent=2, sort_keys=True, ensure_ascii=False)
    return env


def render(request: web.Request, template: str, status: int = 200, **kw: Any) -> web.Response:
    ctx = request.app[CTX]
    p = request.get(PRINCIPAL)
    nav = [(h, label) for h, label, lvl in NAV if p is not None and p.allows(lvl)] if p else []
    body = request.app[JINJA].get_template(template).render(
        user=p, csrf=p.csrf if p else None, nav=nav, version=__version__, setup_pending=ctx.auth.setup_pending,
        readonly=ctx.readonly, **kw)
    return web.Response(text=body, status=status, content_type="text/html")


def warnings(ctx) -> list[str]:
    out = []
    if ctx.auth.setup_pending:
        out.append("The administrator still has the default password: pairing and the API are disabled until it is changed.")
    if ctx.readonly:
        out.append("Configuration is read-only (TTYWALL_CONFIG_READONLY): managed outside the web interface.")
    for s in ctx.settings.secret_info():
        if s["needs_reentry"]:
            out.append(f"A stored secret ({s['kind']}/{s['owner']}/{s['name']}) cannot be decrypted and needs re-entry.")
    for t, why in (getattr(ctx.plugin_registry, "refused", {}) or {}).items():
        out.append(f"Plugin type {t!r} was refused: {why}")
    return out


@public_open
async def login_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    p = request.get(PRINCIPAL)
    if p is not None:
        raise web.HTTPFound("password" if p.must_change else "./")
    return render(request, "login.html", title="Sign in", page="login",
                  default_admin=ctx.auth.setup_pending)


@require("read", allow_must_change=True)
async def password_page(request: web.Request) -> web.Response:
    return render(request, "password.html", title="Change password", page="password")


@require("read")
async def status_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    return render(request, "status.html", title="Status", page="status", state=state_doc(ctx),
                  warnings=warnings(ctx))


@require("read")
async def problems_page(request: web.Request) -> web.Response:
    return render(request, "problems.html", title="Problems", page="problems", state=state_doc(request.app[CTX]))


def table(head: list[str], rows: list[list[Any]]) -> dict[str, Any]:
    return {"head": head, "rows": rows}


def _doc_page(request: web.Request, title: str, sections: list[dict[str, Any]]) -> web.Response:
    return render(request, "doc.html", title=title, page=title.lower(), sections=sections)


def _lock(d: dict) -> str:
    return "managed by the configuration file" if d.get("locked") else ""


@require("admin")
async def sources_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    docs = source_docs(ctx)
    t = table(["Source", "Type", "State", "Age", "Items", "Secrets", "Origin", "Last error"], [
        [d["id"], d["type"], d["state"] or "not running", None if d["age"] is None else int(d["age"]),
         d["items"], ", ".join(f"{s['name']}{' (needs re-entry)' if s['needs_reentry'] else ''}"
                               for s in d["secrets"]) or "-",
         d["origin"] + (" - " + _lock(d) if d["locked"] else ""), d["last_error"] or ""] for d in docs])
    return _doc_page(request, "Sources", [{"title": "Configured sources", "table": t}] + [
        {"title": f"{d['id']} ({d['type']})", "doc": d["config"]} for d in docs])


@require("admin")
async def displays_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    return render(request, "displays.html", title="Displays", page="displays", displays=display_docs(ctx),
                  plaintext=ctx.config_getter().allow_plaintext_displays)


@require("admin")
async def pages_page(request: web.Request) -> web.Response:
    ps = page_docs(request.app[CTX])
    return _doc_page(request, "Pages", [{"title": p["id"] + (" (" + _lock(p) + ")" if p["locked"] else ""),
                                         "doc": p["page"]} for p in ps] or [{"title": "No pages", "doc": {}}])


@require("admin")
async def alerts_page(request: web.Request) -> web.Response:
    st = request.app[CTX].settings
    secs = []
    for name in ("problems", "rules"):
        got = st.get_section(name)
        secs.append({"title": name + (" (managed by the configuration file)" if got and got[1] == "file" else ""),
                     "doc": redact(got[0]) if got else {}})
    return _doc_page(request, "Alerts", secs)


@require("admin")
async def settings_page(request: web.Request) -> web.Response:
    st = request.app[CTX].settings
    secs = []
    for name in ("general", "mqtt"):
        got = st.get_section(name)
        secs.append({"title": name + (" (managed by the configuration file)" if got and got[1] == "file" else ""),
                     "doc": redact(got[0]) if got else {}})
    return _doc_page(request, "Settings", secs)


@require("admin")
async def users_page(request: web.Request) -> web.Response:
    ctx, me = request.app[CTX], request[PRINCIPAL]
    db = ctx.settings.db
    users = [[r["name"], r["role"], "yes" if r["disabled"] else "no", r["last_login"] and
              time.strftime("%Y-%m-%d %H:%M", time.gmtime(r["last_login"])) + " UTC" or "never"]
             for r in db.query("SELECT name, role, disabled, last_login FROM users ORDER BY name")]
    sess = [[r["name"], r["address"] or "-", time.strftime("%Y-%m-%d %H:%M", time.gmtime(r["created"])) + " UTC",
             "this session" if r["id_hash"] == me.session_hash else ""]
            for r in db.query("SELECT s.id_hash, s.created, s.address, u.name FROM sessions s JOIN users u "
                              "ON u.id=s.user_id WHERE s.expires > ? ORDER BY s.created DESC", (ctx.auth.clock(),))]
    return _doc_page(request, "Users", [
        {"title": "Local users", "table": table(["Name", "Role", "Disabled", "Last sign-in"], users)},
        {"title": "Active sessions", "table": table(["User", "Address", "Started", ""], sess)}])


@require("admin")
async def history_page(request: web.Request) -> web.Response:
    st = request.app[CTX].settings
    hist = [[h["revision"], h["at"], h["actor"], h["summary"]] for h in st.history(50)]
    aud = [[r["at"], r["actor"], r["action"], r["target"] or "", r["address"] or ""] for r in st.db.query(
        "SELECT at, actor, action, target, address FROM audit ORDER BY id DESC LIMIT 100")]
    fmt = lambda rows, i: [[time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(r[i])) + " UTC" if k == i else v  # noqa: E731
                            for k, v in enumerate(r)] for r in rows]
    return _doc_page(request, "History", [
        {"title": "Configuration revisions", "table": table(["Revision", "When", "Who", "What"], fmt(hist, 1))},
        {"title": "Audit log", "table": table(["When", "Who", "Action", "Target", "Address"], fmt(aud, 0))}])


@require("admin")
async def about_page(request: web.Request) -> web.Response:
    return _doc_page(request, "About", [{"title": "ttywall", "doc": system_doc(request.app[CTX])}])


def add_routes(app: web.Application) -> None:
    g = app.router.add_get
    g("/", status_page)
    g("/login", login_page)
    g("/password", password_page)
    g("/problems", problems_page)
    g("/sources", sources_page)
    g("/displays", displays_page)
    g("/pages", pages_page)
    g("/alerts", alerts_page)
    g("/settings", settings_page)
    g("/users", users_page)
    g("/history", history_page)
    g("/about", about_page)
    app.router.add_static("/static/", STATIC, follow_symlinks=False)
