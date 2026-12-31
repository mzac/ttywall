"""Displays, pairing, the display stream and the client download (M8).

Admin side (``@require``): list/create/edit/delete displays, rotate and revoke keys, open the pairing window,
approve or deny requests, commands. Device side (no sign-in, off while the default administrator password is
unchanged): ``POST /pair/start``, ``POST /pair/poll``, ``GET /display/ws``. ``/client/*`` is open (4.1).
"""

from __future__ import annotations

import dataclasses

import ssl
import time
from typing import Any

from aiohttp import web

from ttywall.config import DisplayConfig, KeyboardConfig
from ttywall.control.controller import command_source
from ttywall.core import clientver
from ttywall.core.dashboards import FONT_NAME, effective_bell_quiet, effective_mode
from ttywall.transport.displayws import CLOSE_DISABLED, CLOSE_REVOKED, display_ws
from ttywall.transport.pairing import WINDOW_SECONDS
from ttywall.web import clientpack
from ttywall.web.auth import PRINCIPAL, ApiError, public, public_open, read_json, require
from ttywall.core.screensaver import ScreensaverConfig, styles as ss_styles
from ttywall.web.api_write import guard_readonly
from ttywall.web.context import CTX

COMMANDS = ("screen", "identify", "console_rotate", "reconnect", "page", "next_page", "prev_page", "rotate", "dashboard", "theme", "night", "brightness", "schedules",
            "font_test", "mode", "camera", "camera_clear", "reset_radar_view", "bell_quiet_clear", "screensaver")


def _quiet_doc(q: Any) -> dict[str, str] | None:
    """#256: the display's quiet hours for the bell as the form shows them."""
    if not q:
        return None
    from ttywall.core.schedules import fmt_hhmm

    return {"from": fmt_hhmm(q[0]), "to": fmt_hhmm(q[1]), "mode": q[2]}


def _quiet_override(state: Any) -> list[str]:
    """#464: which parts of the quiet hours a command (MQTT) overrides now: ``from``, ``to``, ``mode``."""
    st = state or {}
    return [p for p in ("from", "to", "mode") if st.get(f"bell_quiet_{p}")]


def display_docs(ctx) -> list[dict[str, Any]]:
    """Every display: the paired ones (with live state) and any declared only by the configuration."""
    from ttywall.control.http import build_state

    cfg = ctx.config_getter()
    try:
        server_info = ctx.client_pack.info()
    except Exception:  # noqa: BLE001 - client files not installed with this server
        server_info = None
    live = {d["id"]: d for d in build_state(cfg, ctx.store, ctx.registry)["displays"]}
    paired = {r.id: r for r in ctx.displays.list()}
    out: list[dict[str, Any]] = []
    for did, d in cfg.displays.items():
        row = paired.get(did)
        lv = live.get(did, {"connected": False, "size": None, "page": None, "screen_on": True})
        doc = {"id": did, "paired": row is not None, "pages": list(d.pages) or list(cfg.pages), "rotate": d.rotate,
               "connected": lv["connected"], "size": lv["size"], "page": lv["page"], "screen_on": lv["screen_on"]}
        doc.update(_layout_doc(ctx, cfg, did, d, row, lv))
        doc["radar_views"] = radar_views_doc(ctx, cfg, did)
        if row is not None:
            doc.update(row.public())
            doc["client_status"] = (clientver.assess(dict(row.hello), server_info, clientver.wanted(d, (doc.get("effective") or {}).get("mode")))
                                    if row.hello else None)
            doc["client_update"] = _update_doc(ctx, row, lv["connected"])
            doc["update_allowed"] = "update" in (row.hello.get("caps") or [])
        else:
            doc.update({"name": did, "key_id": None, "enabled": True, "created": None, "last_seen": None,
                        "last_address": None, "client": None, "hostname": None, "temp_c": None, "throttled": None, "health": {}, "health_extra": {}, "net": None, "clock_skew": None,
                        "rekey_pending": False})
            doc["client_status"] = doc["client_update"] = None
            doc["update_allowed"] = False
        out.append(doc)
    for did, row in paired.items():  # paired just now, not yet in the running configuration
        if did not in cfg.displays:
            out.append({"id": did, "paired": True, "pages": list(cfg.pages), "rotate": 0.0, "connected": False,
                        "size": None, "page": None, "screen_on": True, "dashboard": None, "font": None, "theme": None,
                        "schedules": True, "mode": "text", "games": "off", "night": "off", "brightness": 100, "messages": "banner", "bell": "off", "bell_quiet": None, "lock_vt": False, "motion": True, "jitter": False, "header": {}, "fps": 15, "bandwidth": 500.0,
                        "screensaver": dataclasses.asdict(ScreensaverConfig()),
                        "keyboard": _keyboard_doc(KeyboardConfig(), dict(row.hello), None, False),
                        "graphics": _gfx_doc(dict(row.hello), None),
                        "effective": {"screensaver": {"style": "off", "showing": False, "reason": "off"}, "mode": "text", "night": "off", "brightness": 100, "dashboard": None, "theme": cfg.theme, "schedules": True,
                                      "lock_vt": False, "motion": True, "rotating": None,
                                      "bell_quiet": _quiet_doc(effective_bell_quiet(cfg, ctx.store.display_state(row.id), row.id)),
                                      "bell_quiet_override": _quiet_override(ctx.store.display_state(row.id))},
                        "console_lock": _console_lock_doc(dict(row.hello), dict(row.status), False),
                        "console_rotate": _console_rotate(dict(row.hello)),
                        "console_rotate_supported": False,
                        "fonts": {"current": "", "options": [], "pixels": None, "can_change": False},
                        "too_small_pages": [], "radar_views": [], **row.public(),
                        "client_update": None, "update_allowed": "update" in (row.hello.get("caps") or []),
                        "client_status": clientver.assess(dict(row.hello), server_info, clientver.wanted(
                            DisplayConfig(id=did), effective_mode(cfg, ctx.store.display_state(did), did)))
                        if row.hello else None})  # a new display gets the default settings
    return out


def _update_doc(ctx, row, connected: bool) -> dict[str, Any] | None:
    """#279: the display's update state (live, else the last recorded one) with its text for the page."""
    reg = ctx.registry
    u = reg.update_status(row.id) if connected and reg is not None and hasattr(reg, "update_status") else None
    u = u or clientver.clean_update(row.status.get("update"))
    if not u:
        return None
    return {**u, "text": clientver.update_text(u)}


def radar_views_doc(ctx, cfg, did: str) -> list[dict[str, Any]]:
    """#365: the remembered radar views of a display, one per radar page (pages that are gone are skipped):
    ``{page, range, offset, sweep}`` as text (``range`` None = the page's own; ``offset`` None = centred)."""
    import math

    from ttywall.core import dashboards as dash

    out: list[dict[str, Any]] = []
    r = ctx.store.display_state(did).get("radar")
    for page in (r if isinstance(r, dict) else {}):
        view = ctx.store.radar_view(did, page)
        g = dash.page_graphics(cfg, page) if page in cfg.pages else None
        if view is None or g is None or g.get("scene") != "radar":
            continue
        src = g.get("source") or next((p.id for p in cfg.plugins if p.type == "adsb"), None)
        nm = ctx.store.fact(src, "units", "aviation") != "metric" if src else True
        k = 1.852 if nm else 1.0
        unit = "NM" if nm else "km"
        rng, de, dn, sweep = view
        off = None
        dist = math.hypot(de, dn) / k
        if dist >= 0.5:
            ang = (math.degrees(math.atan2(de, dn)) + 360.0) % 360.0
            off = f"{dist:.0f} {unit} {('N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW')[int((ang + 22.5) // 45) % 8]}"
        out.append({"page": page, "range": None if rng is None else f"{rng / k:.0f} {unit}", "offset": off,
                    "sweep": None if sweep is None else ("on" if sweep else "off")})
    return out


def _layout_doc(ctx, cfg, did: str, d, row, lv) -> dict[str, Any]:
    """M11: dashboard, font, theme and schedules of a display: what is assigned, what is in force now, the fonts
    the device offers with the grid each would give, and pages the display is too small for."""
    from ttywall.core import dashboards as dash
    from ttywall.web.api_layout import font_options

    state = ctx.store.display_state(did)
    eff = dash.effective_dashboard(cfg, state, did)
    size = lv["size"]
    hello = dict(row.hello) if row is not None else {}
    status = dict(row.status) if row is not None else {}
    v = ctx.registry.get(did) if ctx.registry is not None else None
    if v is not None:  # live values beat what was stored at the last report
        vs = getattr(v, "status", None) or {}
        status.update({k: vs[k] for k in ("font", "cols", "rows", "vt_lock", "vt_lock_local") if k in vs})
        if getattr(v, "fonts", ()):
            hello["fonts"] = list(v.fonts)[:60]
        hello["caps"] = list(getattr(v, "caps", ())) or hello.get("caps") or []
        if getattr(v, "font", ""):
            hello.setdefault("font", v.font)
    fonts = font_options(hello, status, size[0] if size else None, size[1] if size else None)
    cols, rows = (size or [None, None])[:2] if size else (hello.get("cols"), hello.get("rows"))
    small = []
    if cols and rows:
        names = list(eff.pages) if eff else cfg.page_names_for(did)
        small = [{"page": n, "needs": list(dash.page_min_size(cfg, n))} for n in names
                 if not dash.page_fits(cfg, n, cols, rows)]
    gfx = _gfx_doc(hello, v)
    return {"dashboard": d.dashboard, "font": d.font, "theme": d.theme, "schedules": d.schedules,
            "mode": d.mode, "games": "on" if d.games else "off", "night": d.night, "brightness": d.brightness, "messages": d.messages, "bell": d.bell, "bell_quiet": _quiet_doc(d.bell_quiet), "bell_pattern": dict(zip(("count", "every", "max"), d.bell_pattern)), "lock_vt": d.lock_vt, "motion": d.motion, "jitter": d.jitter, "header": dict(d.header), "fps": d.fps, "bandwidth": d.bandwidth, "graphics": gfx,
            "screensaver": dataclasses.asdict(d.screensaver),
            "keyboard": _keyboard_doc(d.keyboard, hello, v, bool(getattr(ctx.registry, "keyboard_active", lambda _d: False)(did))),
            "effective": {"screensaver": ctx.registry.saver_state(did) if hasattr(ctx.registry, "saver_state") else None,
                          "mode": dash.effective_mode(cfg, state, did),
                          "night": dash.effective_look(cfg, state, did).night,
                          "brightness": dash.effective_look(cfg, state, did).brightness, "dashboard": eff.id if eff else None, "theme": dash.effective_theme_name(cfg, state, did),
                          "schedules": dash.schedules_enabled(cfg, state, did), "lock_vt": dash.effective_vt_lock(cfg, state, did),
                          "motion": dash.effective_motion(cfg, state, did),
                          "bell_quiet": _quiet_doc(dash.effective_bell_quiet(cfg, state, did)),
                          "bell_quiet_override": _quiet_override(state),
                          "rotating": bool(getattr(v, "rotating", False))
                          if v is not None else None},
            "fonts": fonts, "too_small_pages": small, "console_lock": _console_lock_doc(hello, status, v is not None),
            "console_rotate": _console_rotate(hello),
            "console_rotate_supported": bool(v is not None and "rotate" in getattr(v, "caps", ()))}


def _console_rotate(hello: dict) -> int:
    """#147: the fbcon rotation the client reported (quarter turns clockwise, 0 = not turned). Not ``rotate``: that
    is the page rotation interval of the display."""
    r = hello.get("rotate")
    return r if isinstance(r, int) and not isinstance(r, bool) and r in (1, 2, 3) else 0


def _console_lock_doc(hello: dict, status: dict, connected: bool) -> dict[str, Any]:
    """#272: what the device reports about console switching. ``supported``: the client takes the setting (``vtlock``
    capability; an older one keeps its own ``lock_vt``, locked unless its client.conf says no). ``locked``: in force on
    the device at its last report (None: not reported). ``local``: client.conf sets ``lock_vt`` and wins."""
    caps = hello.get("caps") or []
    return {"supported": "vtlock" in caps, "owned": bool(caps),
            "locked": status["vt_lock"] if isinstance(status.get("vt_lock"), bool) else None,
            "local": status.get("vt_lock_local") is True, "connected": connected}


def _keyboard_doc(kb, hello: dict, v, active: bool) -> dict[str, Any]:
    """17.8: what the keyboard of a display may do, whether its client can send keys at all, and the last key."""
    ks = getattr(v, "keys", None) if v is not None else None
    caps = list(getattr(v, "caps", ()) or hello.get("caps") or [])
    return {"mode": kb.mode, "hints": kb.hints, "idle": kb.idle, "hold": kb.hold, "wake": kb.wake,
            "wake_for": kb.wake_for, "dashboards": list(kb.dashboards),
            "keys": {k: b.to_doc() for k, b in kb.keys.items()}, "goto_key": kb.goto_key,
            "capable": "keys" in caps, "client_known": bool(caps or hello),
            "last_key": getattr(ks, "last_key_wall", None), "active": active}


def _gfx_doc(hello: dict, v) -> dict[str, Any]:
    """D26: what the display's client reported about its framebuffer, and the live numbers of the picture stream."""
    cap = hello.get("gfx") if isinstance(hello.get("gfx"), dict) else None
    from ttywall.render import gfx as gfxmod

    out: dict[str, Any] = {"capable": cap is not None, "size": [cap["w"], cap["h"]] if cap else None,
                           "format": cap.get("fmt") if cap else None, "rotate": int(cap.get("rotate", 0)) if cap else 0, "error": hello.get("gfx_error") or None,
                           "server_can": gfxmod.available(), "active": False, "stats": None}
    pump = getattr(v, "gfx_pump", None) if v is not None else None
    if pump is not None:
        out["active"] = True
        out["stats"] = pump.stats()
    return out


def _server_urls(ctx, request: web.Request) -> dict[str, Any]:
    """What a device needs to know about this server: URL, pin, installer checksum."""
    cfg = ctx.config_getter()
    host = request.host.rsplit(":", 1)[0] if not request.host.startswith("[") else request.host.rsplit("]", 1)[0] + "]"
    out: dict[str, Any] = {"https_url": None, "pin": None, "fingerprint": None, "self_signed": None,
                           "installer_sha256": None, "plaintext_allowed": cfg.allow_plaintext_displays}
    if ctx.tls is not None and cfg.https_port:
        # Opened over the TLS listener itself: the address the browser used is the one a device can use too
        # (a published port such as 18443 -> 8443 is only known from it). Over HTTP: a guess from the host.
        url = f"https://{request.host}" if request.scheme == "https" else f"https://{host}:{cfg.https_port}"
        out.update(https_url=url, pin=ctx.tls.pin, fingerprint=ctx.tls.fingerprint, self_signed=ctx.tls.self_signed)
    elif ctx.auth.is_https(request):
        out["https_url"] = f"https://{request.host}"
    try:
        out["installer_sha256"] = ctx.client_pack.installer_sha256()
        out["client_build"] = ctx.client_pack.info()["build"]
    except Exception:  # noqa: BLE001 - client files not installed with this server
        pass
    out["upgrade_command"] = clientver.upgrade_command(out["https_url"], out["installer_sha256"])
    return out


def control_doc(ctx, did: str) -> dict[str, Any]:
    """#759: what the Control dialog of one display needs beyond its row: the values that came by command (or a
    schedule) and have not been taken back, what can be chosen, and the camera shown. Names only."""
    from ttywall.core import camctl

    cfg = ctx.config_getter()
    state = ctx.store.display_state(did)
    note = getattr(ctx.registry, "camera_note", None)
    return {"commanded": {k: state[k] for k in ("dashboard", "theme", "mode", "night", "brightness", "screensaver")
                          if state.get(k) is not None},
            "pages": cfg.page_names_for(did, dashboard=state.get("dashboard")),
            "dashboards": list(cfg.dashboards), "themes": list(cfg.theme_names()), "screensavers": list(ss_styles(cfg.pages)),
            "cameras": [c.name for c in camctl.choices(cfg, ctx.store, did)],
            "camera": note(did) if note is not None else None}


@require("admin")
async def displays(request: web.Request) -> web.Response:
    return web.json_response({"displays": display_docs(request.app[CTX])})


@require("admin")
async def display_create(request: web.Request) -> web.Response:
    """The alternative to pairing: make a display and its key, shown once, to paste into the installer."""
    ctx, p = request.app[CTX], request[PRINCIPAL]
    guard_readonly(ctx)
    body = await read_json(request)
    row, key = ctx.displays.create(body.get("name"), actor=p.actor)
    return web.json_response({"display": row.public(), "api_key": key}, status=201)


def _row(ctx, request: web.Request):
    row = ctx.displays.get(request.match_info["id"])
    if row is None:
        raise ApiError(404, "not_found", "no such display")
    return row


@require("admin")
async def display_one(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    row = _row(ctx, request)
    doc = next((d for d in display_docs(ctx) if d["id"] == row.id), row.public())
    return web.json_response({**doc, "control": control_doc(ctx, row.id)})


@require("admin")
async def display_patch(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    guard_readonly(ctx)
    row = _row(ctx, request)
    body = await read_json(request)
    unknown = set(body) - {"name", "enabled"}
    if unknown or not body:
        raise ApiError(400, "bad_request", 'send {"name": ...} and/or {"enabled": true|false}')
    if "enabled" in body:
        if not isinstance(body["enabled"], bool):
            raise ApiError(400, "bad_request", "enabled must be true or false")
        ctx.displays.set_enabled(row.id, body["enabled"], actor=p.actor)
        if not body["enabled"]:
            ctx.hub.close_display(row.id, CLOSE_DISABLED, "display disabled")
    if "name" in body:
        ctx.displays.rename(row.id, body["name"], actor=p.actor)
        ctx.hub.send_control(row.id, {"name": body["name"]})
    return web.json_response(ctx.displays.get(row.id).public())


@require("admin")
async def display_delete(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    guard_readonly(ctx)
    row = _row(ctx, request)
    ctx.displays.delete(row.id, actor=p.actor)
    ctx.hub.close_display(row.id, CLOSE_REVOKED, "key revoked")
    ctx.store.forget_display(row.id)
    if hasattr(ctx.registry, "forget_metrics"):
        ctx.registry.forget_metrics(row.id)
    return web.json_response({"deleted": row.id})


@require("admin")
async def key_rotate(request: web.Request) -> web.Response:
    """The new key travels inside the authenticated stream; without a live, capable session there is no safe
    way to deliver it, so this refuses."""
    ctx, p = request.app[CTX], request[PRINCIPAL]
    row = _row(ctx, request)
    if "rekey" not in ctx.hub.caps(row.id):
        raise ApiError(409, "rekey_unavailable", "rotating needs the display to be connected and to support "
                                                 "key replacement; otherwise revoke the key and pair again")
    row, key = ctx.displays.begin_rotation(row.id, actor=p.actor)
    ctx.hub.rekey(row.id, key)
    return web.json_response({"display": row.public(), "rotating": True})  # the key is never shown


def _tls_doc(ctx) -> dict[str, Any]:
    from ttywall.web.api_config import tls_expiry, tls_next_doc
    from ttywall.web import tls as T
    cur = ctx.tls
    exp = tls_expiry(ctx)
    return {"current": ({"pin": cur.pin, "fingerprint_sha256": cur.fingerprint, "self_signed": cur.self_signed,
                         "not_after": exp["not_after"] if exp else None, "expires_in_days": exp["days"] if exp else None,
                         "managed_by_env": not T.in_data_dir(cur, ctx.data_dir)}
                        if cur is not None else None), "next": tls_next_doc(ctx)}


@require("admin")
async def tls_get(request: web.Request) -> web.Response:
    return web.json_response(_tls_doc(request.app[CTX]))


@require("admin")
async def tls_stage(request: web.Request) -> web.Response:
    """Stage the next certificate (generated, or ``{"cert": pem, "key": pem}``) and announce its pin to every
    connected display (and to each one that connects until it goes live)."""
    from ttywall.web import tls as T
    ctx, p = request.app[CTX], request[PRINCIPAL]
    if ctx.tls is None or not ctx.data_dir:
        raise ApiError(409, "tls_off", "the TLS listener is off or there is no data directory")
    try:
        body = await request.json() if request.can_read_body else {}
    except ValueError:
        raise ApiError(400, "bad_json", "the body must be JSON") from None
    if not isinstance(body, dict):
        raise ApiError(400, "bad_request", "the body must be an object")
    cert, key = body.get("cert"), body.get("key")
    if (cert is not None and not isinstance(cert, str)) or (key is not None and not isinstance(key, str)):
        raise ApiError(400, "bad_request", "cert and key are PEM text")
    try:
        nxt = T.stage(ctx.data_dir, cert, key)
    except ValueError as e:
        raise ApiError(400, "bad_certificate", str(e)) from None
    if nxt.pin == ctx.tls.pin:
        T.discard(ctx.data_dir)
        raise ApiError(400, "same_certificate", "that is the certificate already in use")
    told = ctx.hub.announce_pin(nxt.pin)
    ctx.settings.audit(p.actor, "tls_next_staged", nxt.pin, ctx.auth.client_ip(request))
    out = _tls_doc(ctx)
    out["announced_now"] = told
    return web.json_response(out, status=201)


@require("admin")
async def tls_unstage(request: web.Request) -> web.Response:
    from ttywall.web import tls as T
    ctx, p = request.app[CTX], request[PRINCIPAL]
    if T.discard(ctx.data_dir):
        ctx.settings.audit(p.actor, "tls_next_discarded", None, ctx.auth.client_ip(request))
    ctx.hub.announce_pin("")
    return web.json_response(_tls_doc(ctx))


@require("admin")
async def tls_activate(request: web.Request) -> web.Response:
    """Switch to the staged certificate: new TLS handshakes use it at once; connected displays keep their stream.
    Only ttywall's own certificate in the data directory can be switched here: one given by TTYWALL_TLS_CERT_FILE is
    switched by installing the staged files there (or pointing the variable at them) and restarting, while the pin
    stays announced."""
    from ttywall.web import tls as T
    ctx, p = request.app[CTX], request[PRINCIPAL]
    nxt = T.staged(ctx.data_dir)
    if nxt is None or ctx.tls is None:
        raise ApiError(409, "nothing_staged", "no certificate is staged")
    if not T.in_data_dir(ctx.tls, ctx.data_dir):
        raise ApiError(409, "managed_by_env", "the certificate comes from TTYWALL_TLS_CERT_FILE: install the staged "
                                              "files (tls/next.crt, tls/next.key in the data directory) there and "
                                              "restart; displays keep the announced pin until then")
    told = set(ctx.hub.announced_to) if ctx.hub.announced_pin == nxt.pin else set()
    known = {s.row.id for s in ctx.hub.sessions.values()}
    try:
        if ctx.tls_context is not None:  # check the pair loads before anything on disk moves
            T.TlsMaterial(nxt.cert_file, nxt.key_file, nxt.fingerprint, nxt.self_signed).context()
        new = T.promote(ctx.data_dir)
        if ctx.tls_context is not None:
            ctx.tls_context.load_cert_chain(new.cert_file, new.key_file)
    except (OSError, ValueError, ssl.SSLError) as e:
        raise ApiError(500, "activate_failed", f"could not switch: {e}") from None
    ctx.tls = new
    ctx.hub.announce_pin("")
    ctx.settings.audit(p.actor, "tls_activated", new.pin, ctx.auth.client_ip(request))
    out = _tls_doc(ctx)
    out["not_announced"] = sorted(known - told)
    return web.json_response(out)


@require("admin")
async def key_revoke(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    row = _row(ctx, request)
    ctx.displays.revoke(row.id, actor=p.actor)
    ctx.hub.close_display(row.id, CLOSE_REVOKED, "key revoked")  # the device shows it within a second or two
    return web.json_response(ctx.displays.get(row.id).public())


@require("admin")
async def display_client_update(request: web.Request) -> web.Response:
    """#279: tell one display that the server has another client. Only a hint: the device decides and verifies."""
    ctx, p = request.app[CTX], request[PRINCIPAL]
    row = _row(ctx, request)
    with command_source(f"{p.via} ({p.actor})"):
        result = ctx.controller.update_client(row.id, audit=False)
    ctx.settings.audit(p.actor, "client_update", f"{row.id}: {result}", ctx.auth.client_ip(request))
    errors = {"not_connected": "the display is not connected", "no_client": "this server has no client files",
              "up_to_date": "the display's client is not older than the server's"}
    if result in errors:
        raise ApiError(409, result, errors[result])
    return web.json_response({"ok": True, "result": result})


@require("control")
async def display_command(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    row = _row(ctx, request)
    body = await read_json(request)
    cmd = body.get("command")
    if cmd not in COMMANDS:
        raise ApiError(400, "bad_request", "command is one of: " + ", ".join(COMMANDS))
    # dashboard, theme and the schedules switch are desired state: they apply to a display that is offline too
    if cmd not in ("dashboard", "theme", "night", "brightness", "schedules", "mode", "camera_clear", "reset_radar_view",
                   "bell_quiet_clear", "screensaver") and not ctx.hub.connected(row.id):
        raise ApiError(409, "not_connected", "the display is not connected")
    c = ctx.controller
    with command_source(f"{p.via} ({p.actor})"):
        _run_command(ctx, c, row, cmd, body)
    ctx.settings.audit(p.actor, "display_command", f"{row.id}: {cmd}", ctx.auth.client_ip(request))
    return web.json_response({"ok": True})


def _run_command(ctx, c, row, cmd: str, body: dict) -> None:
    if cmd == "screen":
        if not isinstance(body.get("on"), bool):
            raise ApiError(400, "bad_request", 'send {"command": "screen", "on": true|false}')
        c.set_screen(row.id, body["on"])
    elif cmd == "identify":
        c.identify(row.id)
    elif cmd == "console_rotate":
        n = body.get("console_rotate")
        if type(n) is not int or n not in (0, 1, 2, 3):
            raise ApiError(400, "bad_request", 'send {"command": "console_rotate", "console_rotate": 0-3 (quarter turns clockwise)}')
        result = c.console_rotate(row.id, n, audit=False)
        if result != "requested":
            raise ApiError(409, result, "not supported by this device" if result == "not_supported"
                           else "the display is not connected")
    elif cmd == "reconnect":
        ctx.hub.send_control(row.id, {"reconnect": True})
    elif cmd == "page":
        if not isinstance(body.get("page"), str):
            raise ApiError(400, "bad_request", 'send {"command": "page", "page": "<name>"}')
        reg = getattr(ctx, "registry", None)
        if reg is not None and hasattr(reg, "pages_for"):
            allowed = reg.pages_for(row.id)
            if body["page"] not in allowed:  # the display would ignore it: say so instead of answering ok
                eff = reg.dashboard_for(row.id) if hasattr(reg, "dashboard_for") else None
                where = f'dashboard "{eff.id}"' if eff is not None else "its pages"
                raise ApiError(409, "page_not_available",
                               f'page "{body["page"]}" is not in {where} of display {row.id}: '
                               f'add it there or switch the dashboard first')
        c.set_page(row.id, body["page"])
    elif cmd == "next_page":
        c.next_page(row.id)
    elif cmd == "prev_page":
        c.prev_page(row.id)
    elif cmd in ("dashboard", "theme"):
        value = body.get(cmd)
        if value is not None and not isinstance(value, str):
            raise ApiError(400, "bad_request", f'send {{"command": "{cmd}", "{cmd}": "<name>" or null (as assigned)}}')
        cfg = ctx.config_getter()
        if value is not None and value not in (cfg.dashboards if cmd == "dashboard" else cfg.theme_names()):
            raise ApiError(422, "invalid", f"unknown {cmd}")
        (c.set_dashboard if cmd == "dashboard" else c.set_theme)(row.id, value)
    elif cmd == "night":  # #799
        value = body.get("night")
        if value not in ("off", "red", None):
            raise ApiError(400, "bad_request", 'send {"command": "night", "night": "off"|"red"|null (as set)}')
        c.set_night(row.id, value)
    elif cmd == "brightness":
        value = body.get("brightness")
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 10 <= value <= 100):
            raise ApiError(400, "bad_request", 'send {"command": "brightness", "brightness": 10-100 or null (as set)}')
        c.set_brightness(row.id, value)
    elif cmd == "mode":
        value = body.get("mode")
        if value not in ("text", "graphics", None):
            raise ApiError(400, "bad_request", 'send {"command": "mode", "mode": "text"|"graphics"|null (as set)}')
        c.set_mode(row.id, value)
    elif cmd == "screensaver":  # #89: a style, "off", or null = as set; it shows after a short quiet time
        value = body.get("screensaver")
        styles = ss_styles(ctx.config_getter().pages)
        if value is not None and value not in styles:
            raise ApiError(400, "bad_request", 'send {"command": "screensaver", "screensaver": "' + "|".join(styles) + '"|null (as set)}')
        c.set_screensaver(row.id, value)
    elif cmd == "camera":
        from ttywall.core.camctl import CameraRefused

        cam, secs = body.get("camera"), body.get("seconds")
        if not isinstance(cam, str) or not cam.strip() or (secs is not None and (
                isinstance(secs, bool) or not isinstance(secs, (int, float)))):
            raise ApiError(400, "bad_request", 'send {"command": "camera", "camera": "<name or source/camera>", '
                                               '"seconds": 0..3600 (optional, default 120, 0 = until cleared)}')
        try:
            c.set_camera(row.id, cam, secs)
        except CameraRefused as e:
            raise ApiError(e.status, e.code, e.message) from None
    elif cmd == "camera_clear":
        c.clear_camera(row.id)
    elif cmd == "bell_quiet_clear":  # #464: drop the quiet-hours overrides that came by command (MQTT)
        c.clear_bell_quiet(row.id)
    elif cmd == "reset_radar_view":
        page = body.get("page")
        if page is not None and not isinstance(page, str):
            raise ApiError(400, "bad_request", 'send {"command": "reset_radar_view", "page": "<name>" (optional: all pages)}')
        c.reset_radar_view(row.id, page)
    elif cmd == "font_test":
        f, secs = body.get("font"), body.get("seconds", 10)
        if not isinstance(f, str) or not FONT_NAME.match(f) or isinstance(secs, bool) \
                or not isinstance(secs, (int, float)) or not 3 <= secs <= 60:
            raise ApiError(400, "bad_request", 'send {"command": "font_test", "font": "<file>", "seconds": 3..60}')
        if ctx.registry is None:
            raise ApiError(409, "not_connected", "the display is not connected")
        try:
            ctx.registry.try_font(row.id, f, float(secs))
        except ValueError as e:
            raise ApiError(409, "not_possible", str(e)) from None
    elif cmd == "schedules":
        if not isinstance(body.get("on"), bool):
            raise ApiError(400, "bad_request", 'send {"command": "schedules", "on": true|false}')
        c.set_schedules(row.id, body["on"])
    else:
        if not isinstance(body.get("on"), bool):
            raise ApiError(400, "bad_request", 'send {"command": "rotate", "on": true|false}')
        c.rotate(row.id, body["on"])


# ---- pairing, administrator side --------------------------------------------------------------------------------


@require("admin")
async def pairing_state(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    pr = ctx.pairing
    return web.json_response({
        "window": {"open": pr.window_open, "until": pr.window_until if pr.window_open else None,
                   "seconds": WINDOW_SECONDS},
        "requests": [r.public() for r in pr.pending()], "server": _server_urls(ctx, request), "now": time.time()})


@require("admin")
async def pairing_window(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    body = await read_json(request)
    if not isinstance(body.get("open"), bool):
        raise ApiError(400, "bad_request", 'send {"open": true} or {"open": false}')
    if body["open"]:
        ctx.pairing.open_window()
    else:
        ctx.pairing.close_window()
    ctx.settings.audit(p.actor, "pairing_window_opened" if body["open"] else "pairing_window_closed", None,
                       ctx.auth.client_ip(request))
    return await pairing_state(request)


@require("admin")
async def pairing_approve(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    body = await read_json(request)
    name, did = body.get("name"), body.get("display_id")
    if (name is None) == (did is None):
        raise ApiError(400, "bad_request", 'send {"name": ...} for a new display or {"display_id": ...} to give '
                                           "an existing one a new key")
    if did is not None and (not isinstance(did, str) or ctx.displays.get(did) is None):
        raise ApiError(404, "not_found", "no such display")
    row = ctx.pairing.approve(request.match_info["id"], name=name, display_id=did, actor=p.actor)
    ctx.settings.audit(p.actor, "pairing_approved", row.id, ctx.auth.client_ip(request))
    return web.json_response({"display": row.public()})


@require("admin")
async def pairing_deny(request: web.Request) -> web.Response:
    ctx, p = request.app[CTX], request[PRINCIPAL]
    ctx.pairing.deny(request.match_info["id"])
    ctx.settings.audit(p.actor, "pairing_denied", request.match_info["id"], ctx.auth.client_ip(request))
    return web.json_response({"ok": True})


# ---- pairing, device side -----------------------------------------------------------------------------------------


def _need_secure(ctx, request: web.Request) -> None:
    if not (ctx.auth.is_https(request) or ctx.config_getter().allow_plaintext_displays):
        raise ApiError(403, "plaintext_refused", "pairing needs TLS (https) on this server")


@public
async def pair_start(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    _need_secure(ctx, request)
    body = await read_json(request)
    return web.json_response(ctx.pairing.start(body, ctx.auth.client_ip(request)))


@public
async def pair_poll(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    _need_secure(ctx, request)
    body = await read_json(request)
    return web.json_response(ctx.pairing.poll(body.get("pairing_id"), body.get("poll_token"),
                                              ctx.auth.client_ip(request)))


@public
async def display_stream(request: web.Request) -> web.StreamResponse:
    return await display_ws(request)


# ---- the client download --------------------------------------------------------------------------------------------

CLIENT_FILES = {"install.sh": ("ttywall-client-install.sh", "text/x-shellscript"),
                "ttywall-tty": ("ttywall-tty", "text/x-python"), "SHA256SUMS": ("SHA256SUMS", "text/plain")}


@public_open
async def client_file(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    name = request.match_info["name"]
    if name not in CLIENT_FILES:
        raise web.HTTPNotFound()
    try:
        body = ctx.client_pack.files()[name]
    except clientpack.ClientFilesMissing:
        raise ApiError(404, "not_found", "this server was installed without the display client files") from None
    fname, ctype = CLIENT_FILES[name]
    return web.Response(body=body, content_type=ctype, charset="utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{fname}"', "Cache-Control": "no-cache"})


def add_routes(app: web.Application, prefix: str) -> None:
    r = app.router
    r.add_get(prefix + "/displays", displays)
    r.add_post(prefix + "/displays", display_create)
    r.add_get(prefix + "/displays/{id}", display_one)
    r.add_patch(prefix + "/displays/{id}", display_patch)
    r.add_delete(prefix + "/displays/{id}", display_delete)
    r.add_post(prefix + "/displays/{id}/key", key_rotate)
    r.add_delete(prefix + "/displays/{id}/key", key_revoke)
    r.add_get(prefix + "/tls", tls_get)
    r.add_post(prefix + "/tls/next", tls_stage)
    r.add_delete(prefix + "/tls/next", tls_unstage)
    r.add_post(prefix + "/tls/activate", tls_activate)
    r.add_post(prefix + "/displays/{id}/command", display_command)
    r.add_post(prefix + "/displays/{id}/client-update", display_client_update)
    r.add_get(prefix + "/pairing/requests", pairing_state)
    r.add_post(prefix + "/pairing/window", pairing_window)
    r.add_post(prefix + "/pairing/requests/{id}/approve", pairing_approve)
    r.add_post(prefix + "/pairing/requests/{id}/deny", pairing_deny)
    r.add_post(prefix + "/pair/start", pair_start)
    r.add_post(prefix + "/pair/poll", pair_poll)
    r.add_get(prefix + "/display/ws", display_stream)
    r.add_get("/client/{name}", client_file)
