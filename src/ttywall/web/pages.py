"""The web shell: server-rendered Jinja2 pages (auto-escaped; every string also goes through ``visible``).

All links in the templates are RELATIVE and every page sits one level below the application root, so the
shell works under a path prefix (reverse proxy sub-path, Home Assistant ingress) without knowing it.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import jinja2
from markupsafe import Markup
from aiohttp import web

from ttywall import __version__
from ttywall.core import screensaver as ss
from ttywall.core.screensaver import installed as external_savers, option_schemas as external_saver_options
from ttywall.config import builtin_self_wanted, fallback_timezone
from ttywall.core.weatherpanels import PANELS, source_fields
from ttywall.core.keyboard import key_rules
from ttywall.web.api_config import (builtin_source_doc, page_docs, plugin_type_docs, source_docs, system_doc,
                                    tls_expiry, tls_info, tls_next_doc)
from ttywall.render import themes as T
from ttywall.render.appearance import APPEARANCE_SCHEMA, DEFAULTS_SCHEMA
from ttywall.web.api_displays import _server_urls, display_docs
from ttywall.web.api_layout import object_docs, theme_docs, widget_docs
from ttywall.web.api_status import state_doc
from ttywall.web.help import help_for
from ttywall.web.auth import ApiError, PRINCIPAL, public_open, require
from ttywall.web.context import CTX, JINJA, redact, visible
from ttywall.web.oidc import MESSAGES as OIDC_MESSAGES

TEMPLATES = Path(__file__).parent / "templates"
STATIC = Path(__file__).parent / "static"

# The top bar (#755): ten entries in two groups, "use it" then "set it up": (href, label, level needed to see it)
NAV_GROUPS = (("Use", (("./", "Overview", "read"), ("problems", "Problems", "read"), ("messages", "Messages", "read"),
                       ("timers", "Timers", "read"), ("boards", "Boards", "read"))),
              ("Set up", (("displays", "Displays", "admin"), ("pages", "Pages", "admin"),
                          ("sources", "Sources", "admin"), ("alerts", "Alerts", "admin"),
                          ("settings", "Settings", "admin"))))
NAV = tuple(e for _, entries in NAV_GROUPS for e in entries)
# The side menus (#756), one per entry that has more than one page or section, drawn by templates/_sidenav.html.
# An item is (group, page, section, label): a section is a tab of its page, chosen by the URL hash (config.js);
# without one the item is a page of its own. The group is a label above its items, "" for none. All for administrators.
SIDE_MENUS: dict[str, tuple[tuple[str, str, str, str], ...]] = {
    "Displays": (("", "displays", "displays", "Displays"), ("", "displays", "add", "Add display"),
                 ("", "walls", "", "Walls"), ("", "schedules", "", "Schedules")),
    "Pages": (("", "pages", "pages", "Pages"), ("", "pages", "dashboards", "Dashboards"),
              ("", "themes", "", "Themes")),
    "Alerts": (("", "alerts", "flashing", "Flashing"), ("", "alerts", "ack-mute", "Acknowledge and mute"),
               ("", "alerts", "overrides", "Overrides"), ("", "alerts", "rules", "Rules")),
    "Timers": (("", "timers", "running", "Running now"), ("", "timers", "quick", "Quick timer"),
               ("", "timers", "countdowns", "Countdowns"), ("", "timers", "stopwatches", "Timers and stopwatches"),
               ("", "timers", "show", "Show on a display"), ("", "timers", "ha", "Home Assistant timers")),
    "Settings": (("Server", "settings", "general", "General"),
                 ("Server", "settings", "display-defaults", "Display defaults"),
                 ("Server", "settings", "display-connection", "Display connection"),
                 ("Access", "settings", "users", "Users"), ("Access", "settings", "sign-in", "Sign-in"),
                 ("Access", "settings", "tokens", "API tokens"), ("Access", "settings", "viewer-keys", "SSH viewer keys"),
                 ("Integrations", "settings", "mqtt", "MQTT"), ("Integrations", "settings", "webhooks", "Webhooks"),
                 ("Data", "settings", "backup", "Backup and restore"),
                 ("Data", "settings", "import-export", "Import and export"),
                 ("Data", "history", "", "History"), ("About", "about", "", "About and log")),
}
# a count the page's script keeps current, hidden until there is something to count: section -> element id
SCRIPT_COUNTS = {"overrides": "ov-count", "rules": "rule-count"}


def nav_entry(page: str) -> str | None:
    """The top-bar entry a page belongs to."""
    if page == "incidents":   # the incident history (#543): reached from Problems
        return "Problems"
    if page == "syslog":      # the log of one source (#138): under Sources, without a menu of its own
        return "Sources"
    for entry, items in SIDE_MENUS.items():
        if any(page == p for _, p, _, _ in items):
            return entry
    return next((label for _, label, _ in NAV if label.lower() == page), None)


def side_menus(page: str, counts: dict[str, int] | None = None,
               only: tuple[str, ...] | None = None) -> list[dict[str, Any]]:
    """The side menu of a page."""
    counts = counts or {}
    out = []
    for entry, items in SIDE_MENUS.items():
        if all(p != page for _, p, _, _ in items):
            continue
        rows = []
        for group, p, section, label in items:
            if only is not None and section not in only:
                continue
            here = bool(section) and p == page  # a tab of this very page
            href = "#" + section if here else (f"{p}#{section}" if section else p)
            key = section or p
            rows.append({"group": group, "label": label, "href": href, "tab": section if here else "",
                         "current": not section and p == page, "key": key, "count": counts.get(key),
                         "count_id": SCRIPT_COUNTS.get(key, "") if here else ""})
        out.append({"entry": entry, "items": rows, "tabs": [r for r in rows if r["tab"]],
                    "links": [r for r in rows if not r["tab"]]})
    return out


def _menu_counts(ctx, page: str) -> dict[str, int]:
    """The numbers beside the items of the Displays and Pages menus."""
    if nav_entry(page) not in ("Displays", "Pages"):
        return {}
    cfg = ctx.config_getter()
    out = {"walls": len(cfg.walls), "schedules": len(cfg.schedules), "themes": len(cfg.theme_names()),
           "pages": len(object_docs(ctx, "pages")), "dashboards": len(object_docs(ctx, "dashboards"))}
    if n := len(display_docs(ctx)):
        out["displays"] = n
    return out


def make_env() -> jinja2.Environment:
    def finalize(v: Any) -> Any:
        return visible(v) if isinstance(v, str) and not isinstance(v, Markup) else v

    env = jinja2.Environment(loader=jinja2.FileSystemLoader(TEMPLATES), autoescape=True, finalize=finalize,
                             undefined=jinja2.StrictUndefined)
    # keep the declared order of JSON objects (a plugin's config_schema lists its important options first)
    env.policies["json.dumps_kwargs"] = {"sort_keys": False}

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
    env.globals["external_savers"] = external_savers  # #89: saver options beside the built-in ones
    env.globals["external_saver_options"] = external_saver_options  # their own options: the form is made from these
    # an identifier sent back to the API as-is (a problem key): HTML-escaped but NOT made visible, else a key
    # holding a control character would no longer match
    env.filters["ident"] = lambda v: Markup.escape(str(v))
    # multi-line JSON: each line made visible (control characters shown), the line breaks themselves kept
    env.filters["pretty"] = lambda d: Markup("\n").join(
        Markup.escape(visible(line)) for line in json.dumps(d, indent=2, sort_keys=True, ensure_ascii=False).split("\n"))
    return env


def _asset_version() -> str:
    """A short hash of the static files: appended to their URLs so a browser never runs the scripts of an older
    version against a newer page after an upgrade."""
    import hashlib

    h = hashlib.sha256()
    for f in sorted(Path(STATIC).rglob("*")):
        if f.is_file():
            h.update(f.name.encode() + b"\0" + f.read_bytes())
    return h.hexdigest()[:10]


ASSET_VERSION = _asset_version()


def render(request: web.Request, template: str, status: int = 200, **kw: Any) -> web.Response:
    ctx = request.app[CTX]
    p = request.get(PRINCIPAL)
    page = kw.get("page", "")
    # nothing but the password page works until the default password is changed: no menu to lead anywhere else
    ready = p is not None and not p.must_change
    groups = [(g, [(h, label) for h, label, lvl in entries if p.allows(lvl)]) for g, entries in NAV_GROUPS] if ready else []
    groups = [(g, entries) for g, entries in groups if entries]
    admin = ready and p.allows("admin")
    entry = nav_entry(page)
    warn = kw["warnings"] if "warnings" in kw else (warnings(ctx) if admin else [])  # Overview has them already
    menus = side_menus(page, _menu_counts(ctx, page)) if admin else []
    if page == "timers" and ready and not admin:  # #204: a viewer operates timers; it does not define them
        menus = side_menus(page, only=("running", "quick", "ha") if p.allows("control") else ("running", "ha"))
    # a session principal without a session row is signed in by Home Assistant ingress or the trusted proxy (14.4)
    ingress = ctx.auth.is_ingress(request) and p is not None and p.session_hash is None
    proxy_user = p is not None and p.kind == "session" and p.session_hash is None and not ingress
    mode = ctx.auth.reauth_mode(p) if p is not None and not ingress and not proxy_user else None
    allowed = {h for _, entries in groups for h, _ in entries} | {p for m in menus for _, p, _, _ in SIDE_MENUS[m["entry"]]}
    helps = [(kw.get("title", ""), help_for(page, allowed))]
    body = request.app[JINJA].get_template(template).render(
        user=p, csrf=p.csrf if p else None, groups=groups, entry=entry, menus=menus, admin=admin,
        counts=ctx.store.counts() if ready else None, warn_count=len(warn) if admin else 0,
        version=__version__, asset=ASSET_VERSION, setup_pending=ctx.auth.setup_pending, readonly=ctx.readonly,
        helps=[(t, h) for t, h in helps if h] if ready else [], ingress=ingress, proxy_user=proxy_user,
        sso=mode == "oidc", own_password=mode == "password", **kw)
    return web.Response(text=body, status=status, content_type="text/html")


TLS_EXPIRY_WARN_DAYS = 60


def warnings(ctx) -> list[str]:
    return [w["text"] for w in warning_items(ctx)]


def warning_items(ctx) -> list[dict[str, Any]]:
    """The server's warnings for Overview (and the count in the top bar): ``{text, links}``, each link
    ``(label, relative href)`` to where it is fixed."""
    out: list[dict[str, Any]] = []

    def add(text: str, *links: tuple[str, str]) -> None:
        out.append({"text": text, "links": list(links)})

    connection = ("Settings > Display connection", "settings#display-connection")
    if ctx.auth.setup_pending:
        add("The administrator still has the default password: pairing and the API are disabled until it is changed.",
            ("Change password", "password"))
    if ctx.readonly:
        add("Configuration is read-only (TTYWALL_CONFIG_READONLY): managed outside the web interface.")
    for s in ctx.settings.secret_info():
        if s["needs_reentry"]:
            add(f"A stored secret ({s['kind']}/{s['owner']}/{s['name']}) cannot be decrypted and needs re-entry.",
                *_secret_link(s["kind"], s["owner"], s["name"]))
    if ctx.data_dir:
        from ttywall.settings import backup

        try:
            w = backup.staleness(ctx.settings.db, ctx.data_dir)
        except OSError:
            w = None
        if w:
            add(w, ("Settings > Backup and restore", "settings#backup"))
    if ctx.config_getter().allow_plaintext_displays:
        add("Plaintext displays are allowed (general.allow_plaintext_displays): displays may connect without TLS, "
            "so their API keys and screen contents cross the network unencrypted.", connection)
    from ttywall.web.api_config import tls_expiry
    exp = tls_expiry(ctx)
    if exp is not None and exp["days"] <= TLS_EXPIRY_WARN_DAYS:
        from ttywall.web import tls as T
        how = ("replace the file given by TTYWALL_TLS_CERT_FILE (stage the next one under Settings > Display "
               "connection first so the displays learn its pin)" if not T.in_data_dir(ctx.tls, ctx.data_dir) else
               "stage the next one under Settings > Display connection so the displays learn its pin before the switch")
        add(f"The TLS certificate for the displays has expired: {how}." if exp["days"] < 0 else
            f"The TLS certificate for the displays expires in {exp['days']} days: {how}.", connection)
    if ctx.restore_staged:
        add("A restore is staged: ttywall is restarting to apply it.")
    for t, why in (getattr(ctx.plugin_registry, "refused", {}) or {}).items():
        add(f"Plugin type {t!r} was refused: {why}", ("About and log", "about"))
    from ttywall.settings.refs import missing_source_boxes

    miss = missing_source_boxes(ctx.settings)   # issue #140, also listed on About
    if miss:
        more = len(miss) - MISSING_LINKS
        add(("A page box or graphics setting points" if len(miss) == 1 else f"{len(miss)} page boxes or graphics settings point")
            + " at a missing source." + (f" The first {MISSING_LINKS} are linked here; About lists all." if more > 0 else ""),
            *[(f"{m['id']} ({m['source']})", m["link"]) for m in miss[:MISSING_LINKS]],
            *([("About and log", "about")] if more > 0 else []))
    return out


MISSING_LINKS = 5


def _secret_link(kind: str, owner: str, name: str) -> list[tuple[str, str]]:
    if kind == "plugins":
        return [("Edit the source", f"sources#edit={quote(owner, safe='')}")]
    if kind == "settings" and owner == "mqtt":
        return [("Settings > MQTT", "settings#mqtt")]
    if kind == "settings" and owner == "general":
        return [("Settings > API tokens", "settings#tokens")] if name == "metrics_token" else \
            [("Settings > Sign-in", "settings#sign-in")]
    if kind == "pages":
        from ttywall.settings.refs import page_link

        return [("Edit the page", page_link(owner))]
    if kind == "webhooks":
        return [("Settings > Webhooks", "settings#webhooks")]
    return []


@public_open
async def login_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    p = request.get(PRINCIPAL)
    if p is not None:
        raise web.HTTPFound("password" if p.must_change else "./")
    allowed = ctx.auth.host_allowed_for_default_login(request)
    return render(request, "login.html", title="Sign in", page="login",
                  default_admin=ctx.auth.setup_pending and allowed,
                  host_blocked=ctx.auth.setup_pending and not allowed,
                  oidc=ctx.auth.oidc.label() if ctx.auth.oidc.conf() is not None else None,
                  oidc_error=OIDC_MESSAGES.get(request.query.get("oidc", "")))


@require("read", allow_must_change=True)
async def password_page(request: web.Request) -> web.Response:
    return render(request, "password.html", title="Change password", page="password")


@require("read")
async def status_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    admin = request[PRINCIPAL].allows("admin")
    # the warnings and their links are the administrator's; a viewer gets neither (nor a link to any admin page)
    items = warning_items(ctx) if admin else []
    mqtt = ctx.mqtt_status() if ctx.mqtt_status else None
    return render(request, "status.html", title="Overview", page="overview", state=state_doc(ctx),
                  warnings=items, checklist=first_run_checklist(ctx) if admin else None,
                  mqtt_host=str((mqtt or {}).get("host") or "") if admin else "")


def first_run_checklist(ctx) -> list[dict[str, Any]]:
    """The first-run steps with what is already done, taken from real state (#560); the page lets the user dismiss it."""
    def count(kind: str) -> int:
        try:
            return len(ctx.settings.list_objects(kind))
        except Exception:  # a store without that kind: counts as not done
            return 0
    try:
        paired = len(ctx.displays.list())
    except Exception:
        paired = 0
    return [
        {"label": "Add a source", "href": "sources", "done": count("plugins") > 0},
        {"label": "Make a page", "href": "pages", "done": count("pages") > 0},
        {"label": "Pair a display", "href": "displays", "done": paired > 0},
    ]


@require("read")
async def help_page(request: web.Request) -> web.Response:
    """The bundled documentation (#560): an index, one document (``?doc=plugins/camera``) or search results (``?q=``)."""
    from ttywall.web import helpdocs

    docs = helpdocs.cached_docs()
    q = request.query.get("q", "").strip()[:100]
    slug = request.query.get("doc", "")
    doc = docs.get(slug)
    status = 200
    body = results = None
    if slug and doc is None:
        status = 404
    elif doc is not None:
        body = helpdocs.render_markdown(doc.text, doc.slug)
    elif q:
        results = helpdocs.search(docs, q, limit=30)
    plugins = sorted((d for d in docs.values() if d.slug.startswith("plugins/")), key=lambda d: d.slug)
    guides = sorted((d for d in docs.values() if "/" not in d.slug), key=lambda d: d.title.lower())
    return render(request, "help.html", status=status, title=doc.title if doc else "Documentation", page="documentation", q=q,
                  doc=doc, body=body, results=results, limit=30, guides=guides, plugin_docs=plugins, missing=bool(slug and doc is None),
                  available=bool(docs))


@require("read")
async def problems_page(request: web.Request) -> web.Response:
    return render(request, "problems.html", title="Problems", page="problems", state=state_doc(request.app[CTX]))


@require("read")
async def incidents_page(request: web.Request) -> web.Response:
    """The incident history (#543): a bar and the uptime per source, then the incidents of single objects."""
    from ttywall.web.api_incidents import history

    ctx = request.app[CTX]
    q = {k: request.query[k] for k in ("hours", "source") if k in request.query}
    try:
        data = history(ctx, q)
    except ApiError:  # a stale link (a removed source) or a typed address: the default view
        q, data = {}, history(ctx, {})
    span = data["to"] - data["from"]
    for s in data["sources"]:
        since = max(s["first"], data["from"])
        s["seen_x"] = round((since - data["from"]) / span * 1000, 1)
        for g in s["segments"]:
            a = max(g["from"], data["from"])
            g["x"] = round(min((a - data["from"]) / span * 1000, 997), 1)
            g["w"] = round(max(((g["to"] or data["to"]) - a) / span * 1000, 3), 1)
    return render(request, "incidents.html", title="Incident history", page="incidents", data=data,
                  source=q.get("source", ""), sources=ctx.store.source_ids())


@require("read")
async def messages_page(request: web.Request) -> web.Response:
    """The message board (#130): the active messages, and a form to post one (needs ``control``)."""
    from ttywall.web.api_messages import _limits, message_docs

    ctx, p = request.app[CTX], request[PRINCIPAL]
    cfg = ctx.config_getter()
    data = {"messages": message_docs(ctx), "limits": _limits(), "displays": sorted(cfg.displays, key=str.lower),
            "dashboards": sorted(cfg.dashboards, key=str.lower), "can_post": p.allows("control"),
            "timezone": cfg.timezone}
    return render(request, "messages.html", title="Messages", page="messages", data=data)


def table(head: list[str], rows: list[list[Any]]) -> dict[str, Any]:
    return {"head": head, "rows": rows}


def _doc_page(request: web.Request, title: str, sections: list[dict[str, Any]]) -> web.Response:
    return render(request, "doc.html", title=title, page=title.lower(), sections=sections)


def _lock(d: dict) -> str:
    return "managed by the configuration file" if d.get("locked") else ""


@require("admin")
async def sources_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    general, g_locked = _section(ctx.settings, "general", {})
    # #757: the built-in self source has its switch on its row here. Turned off it keeps a row, wherever it would run if
    # it were on (a disabled stored "self" does not replace it), or it could not be turned on again
    off = general.get("self_source", True) is False and builtin_self_wanted(
        None, [r.doc for r in ctx.settings.list_objects("plugins") if r.enabled and isinstance(r.doc, dict)])
    return render(request, "sources.html", title="Sources", page="sources", sources=source_docs(ctx),
                  builtin=builtin_source_doc(ctx), builtin_off=off, general_locked=g_locked, timezone_groups=timezone_groups(),
                  types=plugin_type_docs(ctx), refused=dict(getattr(ctx.plugin_registry, "refused", {}) or {}))


def clock_warn_seconds(cfg) -> float:
    """The clock difference the Displays page flags (#376): the smallest threshold of the enabled ``displays`` sources,
    each source's ``clock_warn`` or, with that off (0), its ``clock_crit``; 60 s without such a source; 0 when every
    source has both off."""
    def num(v, default):
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default
    vals = []
    for p in cfg.plugins:
        if p.type != "displays" or p.raw.get("enabled", True) is False:
            continue
        warn, crit = num(p.raw.get("clock_warn"), 60.0), num(p.raw.get("clock_crit"), 3600.0)
        vals.append(warn if warn > 0 else max(crit, 0.0))
    on = [v for v in vals if v > 0]
    return min(on) if on else (0.0 if vals else 60.0)


def _weather_sources(ctx) -> list[dict[str, Any]]:
    """The configured sources that provide weather, with the contract fields each can feed."""
    reg = ctx.plugin_registry
    out = []
    for p in ctx.config_getter().plugins:
        try:
            cls = reg.get(p.type) if reg is not None else None
        except KeyError:
            cls = None
        if "weather" in (getattr(cls, "provides", ()) or ()):
            out.append({"id": p.id, "type": p.type, "fields": source_fields(
                p.type, getattr(cls, "weather_fields", ()), p.raw, getattr(cls, "widgets", ()) or ())})
    return sorted(out, key=lambda s: s["id"].lower())


def _layout(ctx) -> dict[str, Any]:
    """What the scripts of the Pages page and of a display's settings work with (config.js ``layout-data``)."""
    cfg = ctx.config_getter()
    return {"dashboards": object_docs(ctx, "dashboards"), "pages": object_docs(ctx, "pages"),
            "widgets": widget_docs(ctx), "themes": theme_docs(ctx), "displays": _layout_displays(ctx),
            "page_names": list(cfg.pages), "readonly": ctx.readonly, "key_rules": key_rules(),
            "sources": [r.id for r in ctx.settings.list_objects("plugins")],
            "weather": {"sources": _weather_sources(ctx), "panels": PANELS},   # the weather page form (#587)
            "appearance_schema": APPEARANCE_SCHEMA, "defaults_schema": DEFAULTS_SCHEMA,  # the box look form of the page editor (#92)
            "timezone": cfg.timezone}  # the schedule timeline shows times in the server's zone (issue #359)


@require("admin")
async def displays_page(request: web.Request) -> web.Response:
    if "page" in request.query:   # an old link into the page editor (/displays?page=<id>#pages, #761); the hash stays
        raise web.HTTPFound("pages?" + request.rel_url.raw_query_string)
    ctx = request.app[CTX]
    docs = display_docs(ctx)
    cfgs = {o.id: o for o in ctx.settings.list_objects("display_configs")}
    assign = {}
    for d in docs:
        o = cfgs.get(d["id"])
        d["config_locked"] = bool(o and o.locked)
        doc = o.doc if o else {}
        assign[d["id"]] = {"name": d["name"], "pages": list(doc.get("pages", [])),
                           "rotate": d.get("rotate") or 0, "dashboard": doc.get("dashboard"), "font": doc.get("font"),
                           "theme": doc.get("theme"), "schedules": doc.get("schedules", True),
                           "fonts": d.get("fonts"), "effective": d.get("effective"), "too_small": d.get("too_small_pages"),
                           "connected": bool(d.get("connected")),
                           "health": {**(d.get("health") or {}), **(d.get("health_extra") or {}),
                                      **({"temp_c": d["temp_c"]} if d.get("temp_c") is not None else {}),
                                      **({"throttled": d["throttled"]} if d.get("throttled") is not None else {})},
                           **{k: d[k] for k in ("mode", "games", "night", "brightness", "messages", "bell", "bell_pattern", "bell_quiet", "lock_vt", "motion", "jitter", "header", "fps", "bandwidth", "graphics", "keyboard", "screensaver") if k in d}}
    cfg = ctx.config_getter()
    layout = _layout(ctx)
    return render(request, "displays.html", title="Displays", page="displays", displays=docs, layout=layout,
                  clock_warn=clock_warn_seconds(cfg),
                  plaintext=cfg.allow_plaintext_displays, assign=assign,
                  upgrade_cmd=_server_urls(ctx, request).get("upgrade_command"),
                  page_names=list(cfg.pages), dashboard_names=list(cfg.dashboards), theme_names=cfg.theme_names(),
                  saver_pages=_saver_pages(cfg))


def _saver_pages(cfg) -> list[str]:
    """The pages a screensaver may show (``page:<name>``, #905)."""
    return [ss.page_of(x) for x in ss.page_styles(cfg.pages)]


@require("admin")
async def pages_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    # what the dashboard editor needs of the displays: the warning about a go-to key that a display uses itself
    assign = {d["id"]: {k: d.get(k) for k in ("name", "dashboard", "keyboard")} for d in display_docs(ctx)}
    for o in ctx.settings.list_objects("display_configs"):
        if o.id in assign:
            assign[o.id]["dashboard"] = o.doc.get("dashboard")
    return render(request, "pages.html", title="Pages", page="pages", layout=_layout(ctx), assign=assign,
                  saver_pages=_saver_pages(ctx.config_getter()))


def _layout_displays(ctx) -> list[dict[str, Any]]:
    cfg = ctx.config_getter()
    live = {d["id"]: d for d in display_docs(ctx)}
    def screen(d: str) -> list[int] | None:  # the framebuffer a graphics preview can be drawn for (#243)
        v = ctx.registry.get(d) if ctx.registry is not None else None
        row = ctx.displays.get(d)
        gfx = getattr(v, "gfx", None) or (row.hello.get("gfx") if row is not None else None)
        if not isinstance(gfx, dict):
            return None
        return [gfx["h"], gfx["w"]] if gfx.get("rotate") in (1, 3) else [gfx["w"], gfx["h"]]

    return [{"id": d, "name": live.get(d, {}).get("name", d), "size": live.get(d, {}).get("size"), "screen": screen(d),
             "mode": cfg.displays[d].mode} for d in cfg.displays]


@require("admin")
async def dashboards_page(request: web.Request) -> web.Response:
    raise web.HTTPFound("pages#dashboards")


@require("read")
async def view_page(request: web.Request) -> web.Response:
    """Issue #10: a read-only, auto-refreshing view of a dashboard or page (the text mirror, in its own tab)."""
    ctx = request.app[CTX]
    cfg = ctx.config_getter()
    disp = request.query.get("display", "")
    if disp:  # follow a display live: exactly what it shows right now (its own size, page and theme)
        if disp not in cfg.displays and ctx.displays.get(disp) is None:
            raise web.HTTPNotFound(text="no such display")
        return render(request, "view.html", title=disp, page="view", dash="", pg="", disp=disp, size="",
                      themes=cfg.theme_names())
    dash, page = request.query.get("dashboard", ""), request.query.get("page", "")
    if dash and dash not in cfg.dashboards or page and page not in cfg.pages or not (dash or page):
        raise web.HTTPNotFound(text="no such dashboard or page")
    size = request.query.get("size", "")
    if not re.fullmatch(r"\d{2,3}x\d{1,3}", size):
        size = ""
    return render(request, "view.html", title=dash or page, page="view", dash=dash, pg=page, disp="", size=size,
                  themes=cfg.theme_names())


@require("admin")
async def themes_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    cfg = ctx.config_getter()
    data = {"themes": theme_docs(ctx), "roles": {k: list(v) for k, v in T.ROLE_SLOTS.items()},
            "lines": list(T.LINE_STYLES), "page_names": list(cfg.pages), "displays": _layout_displays(ctx),
            "readonly": ctx.readonly, "defaults_schema": DEFAULTS_SCHEMA}
    return render(request, "themes.html", title="Themes", page="themes", data=data)


@require("admin")
async def schedules_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    cfg = ctx.config_getter()
    data = {"schedules": object_docs(ctx, "schedules"), "displays": _layout_displays(ctx),
            "dashboards": list(cfg.dashboards), "pages": list(cfg.pages), "themes": cfg.theme_names(),
            "timezone": cfg.timezone, "readonly": ctx.readonly}
    return render(request, "schedules.html", title="Schedules", page="schedules", data=data, saver_pages=_saver_pages(cfg))


def _webhooks_data(request: web.Request) -> dict:
    """Inbound webhooks (#151): the hooks, their rules and last deliveries, a test form (a Settings section, #549)."""
    from ttywall.core import webhooks as W
    from ttywall.web.api_webhooks import _public_doc, get_hub

    ctx = request.app[CTX]
    cfg, hub = ctx.config_getter(), get_hub(request)
    return {"webhooks": [_public_doc(ctx, hub, r) for r in ctx.settings.list_objects("webhooks")], "presets": W.PRESETS,
            "readonly": ctx.readonly, "pages": sorted(cfg.pages), "dashboards": sorted(cfg.dashboards),
            "displays": sorted(cfg.displays, key=str.lower),
            "limits": {"body_bytes": W.MAX_BODY, "rate_default": W.DEFAULT_RATE, "signature_header": W.SIGNATURE_HEADER},
            "ingress": ctx.auth.is_ingress(request)}


@require("admin")
async def webhooks_page(request: web.Request) -> web.Response:
    """The old top-level page: now a section of Settings (relative, so it works behind Home Assistant ingress)."""
    raise web.HTTPFound("settings#webhooks")


@require("read")
async def boards_page(request: web.Request) -> web.Response:
    """Boards (#812): operate them (``api_boards.may_operate``: not a viewer); administrators also add and edit them."""
    from ttywall.web.api_boards import may_operate

    ctx = request.app[CTX]
    p = request[PRINCIPAL]
    data = {"can_control": may_operate(p), "can_admin": p.allows("admin"), "readonly": ctx.readonly}
    return render(request, "boards.html", title="Boards", page="boards", data=data)


@require("read")
async def timers_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    p = request[PRINCIPAL]
    cfg = ctx.config_getter()
    data = {"can_control": p.allows("control"), "can_admin": p.allows("admin"), "timezone": cfg.timezone,
            "readonly": ctx.readonly, "boxes": _timer_boxes(cfg), "ha": _ha_timers(ctx, cfg)}
    return render(request, "timers.html", title="Timers", page="timers", data=data)


def _timer_boxes(cfg) -> list[dict[str, Any]]:
    """Every ``timer.*`` box of the configured pages, and the displays that show its page (#204: "where is it shown")."""
    sources = {p.id for p in cfg.plugins if p.type == "timer"}
    shows = {d: set(cfg.page_names_for(d)) for d in cfg.displays}
    out = []
    for name, page in cfg.pages.items():
        for box in (page.get("boxes") or []) if isinstance(page, dict) else []:
            sid, _, widget = str(box.get("widget", "")).partition(".")
            if sid not in sources or widget not in ("big", "list", "tile"):
                continue
            o = box.get("options") or {}
            out.append({"page": name, "source": sid, "widget": widget, "own": o.get("own", True) is not False,
                        "timers": [str(x) for x in o.get("timers") or []], "kinds": list(o.get("kinds") or []),
                        "from": [str(x) for x in o.get("from") or []], "idle": o.get("idle", True) is not False,
                        "displays": sorted((d for d, names in shows.items() if name in names), key=str.lower)})
    return out


def _ha_timers(ctx, cfg) -> list[dict[str, Any]]:
    """The read-only timer rows of the Home Assistant sources, as they are when the page is loaded."""
    out = []
    for p in cfg.plugins:
        if p.type != "homeassistant":
            continue
        rows = ctx.store.fact(p.id, "timers") if p.id in ctx.store.source_ids() else None
        out.append({"source": p.id, "rows": [
            {"id": str(r.get("id", "")), "label": visible(str(r.get("label") or r.get("id") or "")),
             "kind": str(r.get("kind", "countdown")), "state": str(r.get("state", "")), "end": r.get("end"),
             "remaining": r.get("remaining")} for r in rows or [] if isinstance(r, dict)]})
    return out


@require("admin")
async def walls_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    cur = ctx.settings.get_section("walls")
    data = {"readonly": ctx.readonly, "locked": bool(cur and cur[1] == "file")}
    return render(request, "walls.html", title="Walls", page="walls", data=data)


def _section(st, name: str, default: Any) -> tuple[Any, bool]:
    got = st.get_section(name)
    return (got[0], got[1] == "file") if got else (default, False)


@require("admin")
async def alerts_page(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    st = ctx.settings
    problems, p_locked = _section(st, "problems", {})
    rules, r_locked = _section(st, "rules", [])
    cfg = ctx.config_getter()
    return render(request, "alerts.html", title="Alerts", page="alerts", problems=problems, rules=rules,
                  problems_locked=p_locked, rules_locked=r_locked, flashing=ctx.store.flashing_enabled, muted_until=ctx.store.muted_until,
                  sources=sorted((p.id for p in cfg.plugins), key=str.lower), displays=sorted(cfg.displays, key=str.lower))


def timezone_groups() -> list[tuple[str, list[str]]]:
    """IANA zones grouped by region (the part before the first slash), sorted; zones without one go to Other."""
    from ttywall.config import known_timezones
    groups: dict[str, list[str]] = {}
    for z in sorted(known_timezones()):
        region, _, rest = z.partition("/")
        if not rest or region in ("Etc", "SystemV", "posix", "right"):
            region = "Other"
        groups.setdefault(region, []).append(z)
    return sorted(groups.items(), key=lambda kv: (kv[0] == "Other", kv[0]))


def mqtt_state_text(status: dict[str, Any] | None) -> str:
    """Settings > MQTT: connection state and the last error (the error text is printable only, made so by the bridge)."""
    if status is None:
        return "not running"
    if not status.get("configured", True):
        return "not configured"
    host = str(status.get("host") or "the broker")
    if status.get("connected"):
        return "connected to " + host
    err = status.get("last_error")
    return "not connected to " + host + (f" (last error: {err})" if err else "")


@require("admin")
async def settings_page(request: web.Request) -> web.Response:
    from ttywall.control.http import metrics_token_source

    ctx = request.app[CTX]
    st = ctx.settings
    general, g_locked = _section(st, "general", {})
    mqtt, m_locked = _section(st, "mqtt", {})
    state = mqtt_state_text(ctx.mqtt_status() if ctx.mqtt_status else None)
    tls = {"tls": tls_info(ctx), "tls_next": tls_next_doc(ctx), "tls_expiry": tls_expiry(ctx)}
    return render(request, "settings.html", title="Settings", page="settings", data=_webhooks_data(request), general=redact(general),
                  general_locked=g_locked, mqtt=redact(mqtt), mqtt_locked=m_locked, mqtt_state=state,
                  timezone_groups=timezone_groups(), default_timezone=fallback_timezone(ctx.config_getter().raw),
                  current_timezone=ctx.config_getter().timezone,
                  mqtt_from_supervisor=bool(getattr(st, "mqtt_auto", None)) and not mqtt,
                  metrics_token_from=metrics_token_source(ctx),
                  general_secrets=[{k: x[k] for k in ("name", "needs_reentry")} for x in st.secret_info("settings", "general")],
                  mqtt_secrets=[{k: s[k] for k in ("name", "needs_reentry")} for s in st.secret_info("settings", "mqtt")],
                  tls_rows=tls_rows(tls), tls_on=ctx.tls is not None,
                  ask_password=ctx.auth.reauth_mode(request[PRINCIPAL]) == "password",
                  reauth_mode=ctx.auth.reauth_mode(request[PRINCIPAL]), reauth_label=ctx.auth.oidc.label(),
                  reauth_left={a: ctx.auth.reauth_left(request[PRINCIPAL], a) for a in ("backup_download", "restore")},
                  reauth_result=request.query.get("reauth", ""))


@require("admin")
async def users_page(request: web.Request) -> web.Response:
    """Users moved into Settings (tab "Users"); old links still work."""
    raise web.HTTPFound("settings#users")


@require("admin")
async def history_page(request: web.Request) -> web.Response:
    st = request.app[CTX].settings
    aud = [dict(r) for r in st.db.query("SELECT at, actor, action, target, address FROM audit ORDER BY id DESC LIMIT 100")]
    return render(request, "history.html", title="History", page="history", history=st.history(50), audit=aud)


@require("admin")
async def about_page(request: web.Request) -> web.Response:
    from ttywall import logtail

    ctx = request.app[CTX]
    secs = about_sections(system_doc(ctx), logtail.tail())
    at = next(i for i, s in enumerate(secs) if s["title"] == "Listeners")
    secs.insert(at + 1, _mcp_section(ctx, request))
    return _doc_page(request, "About", secs)


def _mcp_section(ctx, request: web.Request) -> dict[str, Any]:
    """#274: whether the MCP endpoint is on, and where an AI assistant reaches it."""
    if not ctx.config_getter().mcp_enabled:
        value = "off (Settings, API tokens)"
    elif ctx.auth.is_ingress(request):  # the panel's address needs a Home Assistant session: clients use the app's port
        value = "/mcp on the app's own port (not through the Home Assistant panel)"
    else:
        scheme = "https" if ctx.auth.is_https(request) else "http"
        value = f"{scheme}://{request.host}{ctx.auth.prefix(request)}/mcp"
    return {"title": "MCP endpoint (AI assistants)", "table": {"head": ["Item", "Value"], "rows": [["Address", value]]}}


def _cell(v: Any) -> str:
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, (list, tuple)):
        return ", ".join(str(x) for x in v) or "-"
    if isinstance(v, dict):
        return ", ".join(f"{k}: {_cell(x)}" for k, x in v.items()) or "-"
    return str(v)


def tls_rows(doc: dict[str, Any]) -> list[list[Any]]:
    """The certificate the displays are served (and the staged next one) as table rows: Settings > Display connection."""
    tls = doc.get("tls")
    rows = ([["Certificate SHA-256", tls.get("fingerprint_sha256")], ["Client pin", tls.get("pin")],
             ["Self-signed", _cell(tls.get("self_signed"))]] if tls else [["TLS", "off"]])
    nxt = doc.get("tls_next")
    if nxt:  # a planned certificate change (3.7): the staged certificate and the displays its pin reached
        told = set(nxt.get("announced_to") or [])
        rows += [["Next certificate (staged) SHA-256", nxt.get("fingerprint_sha256")],
                 ["Next pin announced to", _cell(sorted(told))],
                 ["Next pin confirmed by (stored by the display)", _cell(nxt.get("confirmed_by"))],
                 ["Connected, not yet told", _cell([d for d in nxt.get("connected") or [] if d not in told])]]
    exp = doc.get("tls_expiry")
    if exp:
        rows.insert(2, ["Expires", f"{time.strftime('%Y-%m-%d', time.gmtime(exp['not_after']))} UTC ({exp['days']} days)"])
    return rows


def about_sections(doc: dict[str, Any], log: list[str] | None = None) -> list[dict[str, Any]]:
    """The system document as readable tables instead of raw JSON."""
    age = lambda v: "-" if v is None else (  # noqa: E731
        f"{int(v // 86400)}d {int(v % 86400 // 3600)}h" if v >= 86400 else f"{int(v // 3600)}h {int(v % 3600 // 60)}m")
    started = doc.get("started")
    general = [("Version", doc.get("version")), ("Plugin API", doc.get("plugin_api")),
               ("Python", f"{doc.get('python')} ({doc.get('platform')})"),
               ("Started", "-" if started is None else time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(started))),
               ("Uptime", age(doc.get("uptime"))), ("Settings revision", doc.get("revision")),
               ("Configuration read-only", doc.get("config_readonly")),
               ("Data directory configured", doc.get("data_dir_configured"))]
    key = doc.get("secret_key") or {}
    general.append(("Secret key", f"{key.get('source') or '-'} (id {key.get('id') or '-'})"))
    sections = [{"title": "ttywall", "table": {"head": ["Item", "Value"], "rows": [[k, _cell(v)] for k, v in general]}}]
    sections.append({"title": "Listeners", "table": {"head": ["Listener", "Address"],
                                                     "rows": [[k, _cell(v)] for k, v in (doc.get("listeners") or {}).items()]}})
    du = doc.get("data_usage")
    if du:
        mb = lambda v: f"{v / 1048576:.1f} MiB"  # noqa: E731
        drows = [["Total", mb(du["total"])], ["Free on the volume", mb(du["free"])]] + [[k, mb(v)] for k, v in du["parts"].items()]
        sections.append({"title": "Data directory", "table": {"head": ["Item", "Size"], "rows": drows}})
    if log is not None:
        sections.append({"title": "Log (last 200 lines, secrets redacted)", "doc": "\n".join(log) or "(empty)", "raw": True})
    pl = doc.get("plugins") or {}
    org = pl.get("origins") or {}
    head = ["Plugin", "State", "Origin"]
    loaded = [[n, "loaded", org.get(n, "-")] for n in pl.get("loaded") or []]
    refused = [[n, f"refused: {why}", org.get(n, "-")] for n, why in (pl.get("refused") or {}).items()]
    if refused:
        sections.append({"title": "Refused plugins", "warn": True, "table": {"head": head, "rows": refused}})
    sections.append({"title": "Plugins", "fold": f"{len(loaded)} loaded", "table": {"head": head, "rows": loaded}})
    miss = doc.get("missing_sources") or []
    if miss:  # issue #140: boxes left behind by a deleted source (forced, or by a file that went away); shown first
        n = sum(1 for m in miss if m.get("box_index") is not None)
        parts = [f"{k} {w}{'' if k == 1 else pl_}" for k, w, pl_ in ((n, "box", "es"), (len(miss) - n, "graphics setting", "s")) if k]
        verb = "points" if len(miss) == 1 else "point"
        sections.insert(0, {"title": f"{' and '.join(parts)} {verb} at missing sources", "warn": True,
                            "note": "Each link opens that page in the page editor: choose another widget, remove the box, "
                                    "or add the source again.",
                            "table": {"head": ["Page", "Box", "Missing source"],
                                      "rows": [[{"href": m["link"], "text": m["id"]}, m.get("widget") or "-", m["source"]]
                                               for m in miss]}})
    return sections


@require("admin")
async def syslog_page(request: web.Request) -> web.Response:
    """The live view and regex tester of one syslog source (``?source=``); the lines come over the API."""
    from ttywall.web.api_syslog import plugin_of

    sid = request.query.get("source", "")
    plugin_of(request.app[CTX], sid)      # 404 for anything that is not a running syslog source
    return render(request, "syslog.html", title="Log", page="syslog", sid=sid)


def add_routes(app: web.Application) -> None:
    g = app.router.add_get
    g("/", status_page)
    g("/messages", messages_page)
    g("/login", login_page)
    g("/password", password_page)
    g("/problems", problems_page)
    g("/incidents", incidents_page)
    g("/sources", sources_page)
    g("/syslog", syslog_page)
    g("/displays", displays_page)
    g("/pages", pages_page)
    g("/dashboards", dashboards_page)
    g("/view", view_page)
    g("/themes", themes_page)
    g("/schedules", schedules_page)
    g("/timers", timers_page)
    g("/boards", boards_page)
    g("/walls", walls_page)
    g("/webhooks", webhooks_page)
    g("/alerts", alerts_page)
    g("/settings", settings_page)
    g("/users", users_page)
    g("/history", history_page)
    g("/about", about_page)
    g("/help", help_page)
    app.router.add_static("/static/", STATIC, follow_symlinks=False)
