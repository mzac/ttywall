"""Configuration writes of the web interface (M10): sources, settings sections, display assignment, YAML
export/import, history and revert, the text mirror.

Every write goes through the settings store (validated, in one transaction, with history). Rules that apply to ALL
of them:

* ``TTYWALL_CONFIG_READONLY`` (``ctx.readonly``) and objects/sections of origin ``file`` answer 409
  ``managed_by_file`` with the reason; nothing is written.
* Secrets are write-only: they are accepted in a ``secrets`` object (a blank value keeps the stored one), stored
  encrypted, and never returned, logged or audited with their value.
* Errors of invalid input are 422 ``invalid`` with a message that never quotes a value.
"""

from __future__ import annotations

import asyncio
import ipaddress
import hashlib
import re
import sqlite3
from collections import OrderedDict
from typing import Any, Collection, Mapping

import yaml

from ttywall.core import screensaver as ss
from ttywall.core import yamlload
from ttywall.render.cells import ATTR_PICTURE
from aiohttp import web

from ttywall.config import ConfigError
from ttywall.settings.refs import SourceInUse, source_refs
from ttywall.settings.store import SECTIONS, LockedError
from ttywall.web.api_config import source_docs
from ttywall.web.auth import PRINCIPAL, ApiError, read_json, require
from ttywall.web.context import CTX, redact

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
WRITABLE_SECTIONS = ("general", "problems", "rules", "mqtt", "walls")
SECTION_SECRETS = {"mqtt": ("password", "username"), "general": ("metrics_token", "oidc_client_secret")}  # secret names a section accepts besides its own keys
MAX_IMPORT_BYTES = 1024 * 1024
TEST_TIMEOUT = 20.0
_URL_AUTHORITY = re.compile(r"://([^/@\s]*)@")  # user info of a URL; linear: each match ends at the next "/"


def _has_url_creds(v: str) -> bool:
    """True when ``v`` holds ``scheme://user:password@...``."""
    return any(":" in m.group(1) for m in _URL_AUTHORITY.finditer(v))
_REF_SUFFIXES = ("_file", "_env")


# ---- shared helpers ------------------------------------------------------------------


def guard_readonly(ctx) -> None:
    if ctx.readonly:
        raise ApiError(409, "managed_by_file",
                       "configuration is read-only (TTYWALL_CONFIG_READONLY): it is managed outside the web interface")


def guard_locked(what: str, origin: str | None) -> None:
    if origin == "file":
        raise ApiError(409, "managed_by_file", f"{what} is managed by the configuration file: change it there")


def _in_use(e: Any) -> ApiError:
    err = ApiError(409, "in_use", f"{e}. Remove those boxes and settings first.")
    err.refs = e.refs
    return err


def _assign_field(e: Exception, did: str) -> str | None:
    """The setting a ConfigError names (``displays.<id>.keyboard.idle: ...`` gives ``keyboard.idle``)."""
    m = re.match(r"displays\.%s\.([\w.]+)" % re.escape(did), str(e))
    return m.group(1) if m else None


def _path_field(e: Exception, prefix: tuple[Any, ...]) -> str | None:
    """The refused setting's path inside the object or section being written: the segments a ConfigError carries
    after ``prefix`` (``("plugins", <id>)``, ``("pages", <id>)``, ``("problems",)``). None when the path is about
    another object (the whole configuration is checked on a write) or names nothing deeper."""
    path = getattr(e, "path", None)
    n = len(prefix)
    if not path or len(path) <= n or tuple(str(p) for p in path[:n]) != tuple(str(p) for p in prefix):
        return None
    return ".".join(str(p) for p in path[n:])[:120]


def _fail(e: Exception, field: str | None = None, prefix: tuple[Any, ...] | None = None) -> ApiError:
    """``prefix``: the path of the object being written; a ConfigError's path below it becomes ``error.field``."""
    if field is None and prefix is not None and isinstance(e, ConfigError):
        field = _path_field(e, prefix)
    if isinstance(e, SourceInUse):
        return _in_use(e)
    if isinstance(e, LockedError):
        return ApiError(409, "managed_by_file", f"{e}: change it in the configuration file")
    if isinstance(e, KeyError):
        return ApiError(404, "not_found", "no such object")
    if isinstance(e, ConfigError):
        return ApiError(422, "invalid", str(e)[:600], field=field)
    raise e


async def _changed(ctx) -> None:
    """Apply the new configuration now (the server also notices a revision within 2 s)."""
    fn = getattr(ctx, "reapply", None)
    if fn is not None:
        await fn("web")


def _audit(ctx, request: web.Request, action: str, target: str | None = None) -> None:
    ctx.settings.audit(request[PRINCIPAL].actor, action, target, ctx.auth.client_ip(request))


def _clean_config(raw: Any, secret_names: set[str]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ApiError(400, "bad_request", "config must be an object")
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if not isinstance(k, str):
            raise ApiError(400, "bad_request", "option names are strings")
        if v is None:
            continue
        if k in secret_names:
            raise ApiError(422, "invalid", f"{k!r} is a secret: send it in 'secrets' (it is stored encrypted)")
        _no_url_creds(k, v)
        out[k] = v
    return out


def _no_url_creds(key: str, v: Any) -> None:
    if isinstance(v, str) and _has_url_creds(v):
        raise ApiError(422, "invalid", f"option {key!r} contains a password inside a URL: use a secret field instead")
    if isinstance(v, dict):
        for k2, v2 in v.items():
            _no_url_creds(f"{key}.{k2}", v2)
    elif isinstance(v, list):
        for v2 in v:
            _no_url_creds(key, v2)


MAX_SECRET = 8192
MAX_MULTILINE_SECRET = 65536  # a pasted kubeconfig / talosconfig with embedded certificates


def _secrets_in(body: Mapping[str, Any], allowed: set[str], multiline: Collection[str] = ()) -> dict[str, str]:
    """The secrets to store: blank = keep what is stored. Unknown names are refused."""
    sec = body.get("secrets") or {}
    if not isinstance(sec, dict):
        raise ApiError(400, "bad_request", "secrets must be an object")
    out: dict[str, str] = {}
    for k, v in sec.items():
        if k not in allowed:
            raise ApiError(422, "invalid", f"{k!r} is not a secret of this object")
        if v is None or v == "":
            continue
        limit = MAX_MULTILINE_SECRET if k in multiline else MAX_SECRET
        if not isinstance(v, str) or len(v) > limit or "\x00" in v:
            raise ApiError(422, "invalid", f"secret {k!r} must be text of at most {limit} characters")
        out[k] = v
    return out


def _check_pasted(cls: Any, secrets: Mapping[str, str], config: Mapping[str, Any]) -> None:
    """Let the plugin refuse a pasted secret (multiline files) that cannot work; the message never quotes it."""
    for name, value in secrets.items():
        if name in (getattr(cls, "secrets_multiline", ()) or ()):
            try:
                cls.check_secret(name, value, config)
            except ValueError as e:
                raise ApiError(422, "invalid", f"{name}: {e}") from None


def _check_stored(ctx: Any, cls: Any, pid: str, typed: Mapping[str, str], doc: Mapping[str, Any],
                  old: Mapping[str, Any]) -> None:
    """A changed configuration (another context, ...) must still work with the stored pasted file."""
    for name in getattr(cls, "secrets_multiline", ()) or ():
        if name in typed or dict(doc) == dict(old):
            continue
        try:
            text = ctx.settings.secret_lookup("plugins", pid)(old, name)
        except Exception:  # noqa: BLE001 undecryptable: re-entry is asked for elsewhere
            continue
        if text:
            _check_pasted(cls, {name: text}, doc)


def _check_secret_aware(ctx: Any, cls: Any, pid: str, typed: Mapping[str, str], doc: Mapping[str, Any]) -> None:
    """``cls.check_saved``: a rule that depends on which secrets exist (a token raises a rate limit). Only names
    are looked at, never values."""
    hook = getattr(cls, "check_saved", None)
    if not callable(hook):
        return
    have = set(typed)
    try:
        have |= {n for n, _ in ctx.settings.secret_names("plugins", pid)}
    except Exception:  # noqa: BLE001
        pass
    from ttywall.config import parse_duration

    try:
        interval = parse_duration(doc["interval"]) if "interval" in doc else float(cls.default_interval)
    except Exception:  # noqa: BLE001  the runtime schema reports a bad interval
        interval = float(cls.default_interval)
    bad = hook(doc, has_secrets=frozenset(have), interval=float(interval))
    if bad:
        path, why = bad
        raise ApiError(422, "invalid", f"{'.'.join(map(str, path))}: {why}", field=str(path[0]))


def _secret_moves(body: Mapping[str, Any], cls: Any) -> dict[str, str | None]:
    """``secret_moves`` {new name: old name or null}: the stored secrets of rows that were reordered or removed in
    the form (the schema's ``x-ttywall.row_secret``). Only names of the plugin; nothing is ever read back."""
    raw = body.get("secret_moves")
    if raw is None:
        return {}
    allowed: set[str] = set()
    for spec in (cls.config_schema.get("properties") or {}).values():
        rsh = (spec.get("x-ttywall") or {}).get("row_secret") if isinstance(spec, Mapping) else None
        if rsh:
            allowed |= {n for n in cls.secrets if n.startswith(rsh["prefix"])
                        and n[len(rsh["prefix"]):].isdigit() and int(n[len(rsh["prefix"]):]) >= rsh["first"]}
    if not isinstance(raw, dict) or len(raw) > 64:
        raise ApiError(400, "bad_request", "secret_moves must be an object of secret names")
    for k, v in raw.items():
        if k not in allowed or not (v is None or (isinstance(v, str) and v in allowed)):
            raise ApiError(422, "invalid", f"secret_moves: {k!r} is not a movable secret of this source")
    return dict(raw)


def _moved_values(ctx: Any, pid: str, moves: Mapping[str, str | None]) -> dict[str, str | None]:
    """The stored values the moves take, read before anything is written (a swap or a shift cannot overwrite its own
    source). One that cannot be decrypted moves as nothing: the form already asks for it again."""
    from ttywall.settings.secrets import NeedsReentry

    values: dict[str, str | None] = {}
    for old in {o for o in moves.values() if o}:
        try:
            values[old] = ctx.settings.get_secret("plugins", pid, old)
        except NeedsReentry:
            values[old] = None
    return values


def _apply_moves(ctx: Any, pid: str, moves: Mapping[str, str | None], values: Mapping[str, str | None],
                 actor: str) -> None:
    for new in moves:
        try:
            ctx.settings.delete_secret("plugins", pid, new, actor=actor)
        except KeyError:  # nothing stored under that name
            pass
    for new, old in moves.items():
        if old and values.get(old):
            ctx.settings.set_secret("plugins", pid, new, values[old], actor=actor)


def _ref_keys(doc: Mapping[str, Any] | None, legit: set[str]) -> dict[str, Any]:
    return {k: v for k, v in (doc or {}).items() if isinstance(k, str) and k.endswith(_REF_SUFFIXES) and k not in legit}


def _no_new_refs(what: str, new: Mapping[str, Any], old: Mapping[str, Any] | None, legit: set[str]) -> None:
    """``<x>_file`` / ``<x>_env`` references belong to the bootstrap file (3.9): the web interface keeps the
    stored ones but cannot add or change one. Otherwise an administrator could point a secret at any file or
    environment variable of the server (the master key, a Supervisor token) and send it to a host of their
    choosing with Test."""
    old_refs = _ref_keys(old, legit)
    bad = sorted(k for k, v in _ref_keys(new, legit).items() if old_refs.get(k, object()) != v)
    if bad:
        raise ApiError(422, "invalid", f"{what}: {', '.join(repr(b[:60]) for b in bad[:5])}: references to files or "
                                       "environment variables are set in the configuration file, not here; "
                                       "enter the secret in its write-only field instead")


def _plugin_legit(cls) -> set[str]:
    """Option names ending in ``_file``/``_env`` that are real options (``ca_file``), not secret references."""
    from ttywall.plugins.base import RUNTIME_OPTIONS

    return set(RUNTIME_OPTIONS) | (set((cls.config_schema or {}).get("properties") or {}) if cls else set())


SECTION_LEGIT = {"mqtt": {"ca_file"}}


def _keep_refs(old: Mapping[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    """``<x>_file`` / ``<x>_env`` references of the stored document survive an edit that does not mention them
    (the form never shows them; a null in the request removes one)."""
    if old:
        for k, v in old.items():
            if k.endswith(_REF_SUFFIXES) and k not in new:
                new[k] = v
    return new


def _plugin_cls(ctx, ptype: str):
    reg = ctx.plugin_registry
    if reg is not None and ptype in (getattr(reg, "refused", {}) or {}):
        raise ApiError(422, "invalid", f"plugin type {ptype!r} was refused: {reg.refused[ptype]}")
    cls = ctx.settings.plugin_class(ptype)
    if cls is None:
        raise ApiError(422, "invalid", f"unknown source type {ptype!r}")
    return cls


def _web_save_gate(cls, pid: str, doc: Any, old: Any) -> None:
    """A source type that may refuse being added or changed through the web interface (``exec`` without
    ``TTYWALL_ALLOW_EXEC=1``: ``web_save_refused``). A document equal to the stored one passes (enable/disable)."""
    hook = getattr(cls, "web_save_refused", None)
    if callable(hook) and doc != old:
        why = hook()
        if why:
            raise ApiError(422, "invalid", f"source {pid!r}: {why}", field="type")


def _check_ports(ctx, cls, pid: str, doc: Mapping[str, Any]) -> None:
    """A source that listens (``listen_claims``) is refused a port another enabled source already listens on."""
    claims = getattr(cls, "listen_claims", None)
    if not callable(claims):
        return

    def overlap(a: str, b: str) -> bool:
        try:
            x, y = ipaddress.ip_address(a), ipaddress.ip_address(b)
        except ValueError:
            return a == b
        return x == y or x.is_unspecified or y.is_unspecified

    mine = claims(doc)
    for row in ctx.settings.list_objects("plugins"):
        if row.id == pid or not row.enabled or not isinstance(row.doc, dict):
            continue
        other = ctx.settings.plugin_class(str(row.doc.get("type", "")))
        theirs = getattr(other, "listen_claims", None)
        if not callable(theirs):
            continue
        try:
            used = theirs(row.doc)
        except (TypeError, ValueError):
            continue
        for proto, host, port, field in mine:
            if any(p == proto and n == port and overlap(host, h) for p, h, n, _ in used):
                raise ApiError(422, "invalid", f"{proto} port {port} is already used by the source {row.id!r}",
                               field=field)


# ---- sources ------------------------------------------------------------------------------


def _row_or_404(ctx, pid: str):
    row = ctx.settings.get_object("plugins", pid)
    if row is None:
        raise ApiError(404, "not_found", "no such source")
    return row


def _source_doc(ctx, pid: str) -> dict[str, Any]:
    return next(d for d in source_docs(ctx) if d["id"] == pid)


@require("admin")
async def plugin_create(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    body = await read_json(request)
    pid, ptype = body.get("id"), body.get("type")
    if not isinstance(pid, str) or not ID_RE.match(pid):
        raise ApiError(422, "invalid", "id: letters, digits, '-' and '_' (at most 64)", field="id")
    if not isinstance(ptype, str):
        raise ApiError(422, "invalid", "type is required", field="type")
    cls = _plugin_cls(ctx, ptype)
    if ctx.settings.get_object("plugins", pid) is not None:
        raise ApiError(409, "exists", f"a source named {pid!r} exists already", field="id")
    names = set(cls.secrets)
    doc = _clean_config(body.get("config", {}), names)
    _no_new_refs(f"source {pid!r}", doc, None, _plugin_legit(cls))
    doc.pop("id", None), doc.pop("type", None)
    doc = {"id": pid, "type": ptype, **doc}
    _web_save_gate(cls, pid, doc, None)
    secrets = _secrets_in(body, names, cls.secrets_multiline)
    _check_pasted(cls, secrets, doc)
    _check_secret_aware(ctx, cls, pid, secrets, doc)
    enabled = body.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ApiError(400, "bad_request", "enabled is true or false")
    if enabled:
        _check_ports(ctx, cls, pid, doc)
    p = request[PRINCIPAL]
    try:
        ctx.settings.put_object("plugins", pid, doc, enabled=enabled, actor=p.actor)
        try:
            for name, value in secrets.items():
                ctx.settings.set_secret("plugins", pid, name, value, actor=p.actor)
        except Exception:
            ctx.settings.delete_object("plugins", pid, actor=p.actor)
            raise
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e, prefix=("plugins", pid)) from None
    _audit(ctx, request, "source_add", pid)
    await _changed(ctx)
    return web.json_response(_source_doc(ctx, pid), status=201)


@require("admin")
async def plugin_put(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    pid = request.match_info["id"]
    row = _row_or_404(ctx, pid)
    guard_locked(f"source {pid!r}", row.origin)
    body = await read_json(request)
    ptype = str(row.doc.get("type", ""))
    if "type" in body and body["type"] != ptype:
        raise ApiError(422, "invalid", "the type of a source cannot change: add a new source")
    cls = _plugin_cls(ctx, ptype)
    names = set(cls.secrets)
    new = _keep_refs(row.doc, _clean_config(body.get("config", {}), names))
    _no_new_refs(f"source {pid!r}", new, row.doc, _plugin_legit(cls))
    new.pop("id", None), new.pop("type", None)
    doc = {"id": pid, "type": ptype, **new}
    _web_save_gate(cls, pid, doc, row.doc)
    secrets = _secrets_in(body, names, cls.secrets_multiline)
    _check_pasted(cls, secrets, doc)
    _check_stored(ctx, cls, pid, secrets, doc, row.doc)
    if doc != row.doc:  # enable/disable of an old source is not blocked
        _check_secret_aware(ctx, cls, pid, secrets, doc)
    moves = _secret_moves(body, cls)
    moved = _moved_values(ctx, pid, moves)
    enabled = body["enabled"] if "enabled" in body else row.enabled
    if not isinstance(enabled, bool):
        raise ApiError(400, "bad_request", "enabled is true or false")
    if enabled and (doc != row.doc or not row.enabled):
        _check_ports(ctx, cls, pid, doc)
    p = request[PRINCIPAL]
    try:
        ctx.settings.put_object("plugins", pid, doc, enabled=enabled, actor=p.actor)
        _apply_moves(ctx, pid, moves, moved, p.actor)
        for name, value in secrets.items():
            ctx.settings.set_secret("plugins", pid, name, value, actor=p.actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e, prefix=("plugins", pid)) from None
    _audit(ctx, request, "source_edit", pid)
    await _changed(ctx)
    return web.json_response(_source_doc(ctx, pid))


@require("admin")
async def plugin_patch(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    pid = request.match_info["id"]
    row = _row_or_404(ctx, pid)
    guard_locked(f"source {pid!r}", row.origin)
    body = await read_json(request)
    if set(body) != {"enabled"} or not isinstance(body["enabled"], bool):
        raise ApiError(400, "bad_request", 'send {"enabled": true|false}')
    cls = ctx.settings.plugin_class(str(row.doc.get("type", "")))
    if body["enabled"] and not row.enabled and cls is not None:
        _check_ports(ctx, cls, pid, row.doc)
    try:
        ctx.settings.set_enabled("plugins", pid, body["enabled"], actor=request[PRINCIPAL].actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e) from None
    _audit(ctx, request, "source_enable" if body["enabled"] else "source_disable", pid)
    await _changed(ctx)
    return web.json_response(_source_doc(ctx, pid))


@require("admin")
async def plugin_references(request: web.Request) -> web.Response:
    """Where the source is used (pages and boxes, dashboards, rules, alert overrides); empty: it may be deleted."""
    ctx = request.app[CTX]
    pid = request.match_info["id"]
    _row_or_404(ctx, pid)
    refs = source_refs(ctx.settings, pid)
    boxes = sum(1 for r in refs if r["kind"] == "page" and r.get("box_index") is not None)
    return web.json_response({"id": pid, "references": refs, "boxes": boxes,
                              "can_remove_boxes": bool(boxes) and all(r["removable"] for r in refs)})


@require("admin")
async def plugin_delete(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    pid = request.match_info["id"]
    row = _row_or_404(ctx, pid)
    guard_locked(f"source {pid!r}", row.origin)
    rb = request.query.get("remove_boxes", "")
    if rb not in ("", "0", "1"):
        raise ApiError(400, "bad_request", "remove_boxes is 0 or 1")
    try:
        ctx.settings.delete_object("plugins", pid, actor=request[PRINCIPAL].actor, remove_boxes=rb == "1")
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e) from None
    removed = ctx.settings.removed_boxes
    _audit(ctx, request, "source_delete", f"{pid} (and {removed} boxes)" if removed else pid)
    await _changed(ctx)
    return web.json_response({"deleted": pid, "removed_boxes": removed})


@require("admin")
async def secret_put(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    pid, name = request.match_info["id"], request.match_info["name"]
    row = _row_or_404(ctx, pid)
    guard_locked(f"source {pid!r}", row.origin)
    cls = _plugin_cls(ctx, str(row.doc.get("type", "")))
    if name not in cls.secrets:
        raise ApiError(404, "not_found", f"{name!r} is not a secret of this source type")
    body = await read_json(request)
    value = body.get("value")
    limit = MAX_MULTILINE_SECRET if name in cls.secrets_multiline else MAX_SECRET
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ApiError(422, "invalid", "value must be non-empty text")
    _check_pasted(cls, {name: value}, row.doc)
    try:
        ctx.settings.set_secret("plugins", pid, name, value, actor=request[PRINCIPAL].actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e) from None
    _audit(ctx, request, "secret_set", f"plugins/{pid}/{name}")
    await _changed(ctx)
    return web.json_response(_source_doc(ctx, pid))


@require("admin")
async def secret_delete(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    pid, name = request.match_info["id"], request.match_info["name"]
    row = _row_or_404(ctx, pid)
    guard_locked(f"source {pid!r}", row.origin)
    try:
        ctx.settings.delete_secret("plugins", pid, name, actor=request[PRINCIPAL].actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e) from None
    _audit(ctx, request, "secret_delete", f"plugins/{pid}/{name}")
    await _changed(ctx)
    return web.json_response(_source_doc(ctx, pid))


@require("admin")
async def plugin_contexts(request: web.Request) -> web.Response:
    """The context names of a pasted kubeconfig / talosconfig (``{"text": ...}``) or, with ``{"id": <source>}``
    and no text, of the stored one. Answers names only: no credential, server address or file content."""
    ctx = request.app[CTX]
    cls = _plugin_cls(ctx, request.match_info["type"])
    name = getattr(cls, "context_secret", "")
    if not name:
        raise ApiError(404, "not_found", "this source type has no contexts")
    body = await read_json(request)
    text = body.get("text")
    if text in (None, ""):
        pid = body.get("id")
        row = ctx.settings.get_object("plugins", pid) if isinstance(pid, str) and ID_RE.match(pid) else None
        if row is None or row.doc.get("type") != request.match_info["type"]:
            raise ApiError(422, "invalid", "paste the file first")
        try:
            text = ctx.settings.secret_lookup("plugins", pid)(row.doc, name)
        except Exception:  # noqa: BLE001 undecryptable / unreadable: the same answer as 'nothing stored'
            text = None
        if not text:
            raise ApiError(422, "invalid", "nothing stored: paste the file first")
    if not isinstance(text, str) or len(text) > MAX_MULTILINE_SECRET:
        raise ApiError(422, "invalid", f"text must be at most {MAX_MULTILINE_SECRET} characters")
    try:
        names, current = cls.contexts(text)
    except ValueError as e:
        raise ApiError(422, "invalid", str(e)[:200]) from None
    if not names:
        raise ApiError(422, "invalid", "the file has no contexts")
    return web.json_response({"contexts": names[:200], "current": current if current in names else None})


class _BadOptions(Exception):
    def __init__(self, message: str, field: str | None = None) -> None:
        super().__init__(message)
        self.field = field


def _reads(ctx: Any) -> dict[str, Any]:
    """What a Test/choices context may read of the running server: other sources' facts and health (read-only), so a
    derived source (``energy``) tests against what the server has now."""
    from ttywall.plugins.base import source_health_lookup

    store = getattr(ctx, "store", None)
    if store is None:
        return {}
    return {"fact_lookup": store.fact, "source_lookup": source_health_lookup(store)}


async def _probe_setup(request: web.Request, body: dict[str, Any]):
    """The plugin class, document and secret lookup of a stored source or of the form's unsaved one
    (``type``, ``config``, typed ``secrets``), for the calls that talk to the source without saving anything
    (Test, choices). Typed secrets are for this call only. Raises ``_BadOptions`` for options that do not validate."""
    from ttywall.config import get_secret

    ctx = request.app[CTX]
    pid = request.match_info["id"]
    if not ID_RE.match(pid):
        raise ApiError(422, "invalid", "bad id")
    row = ctx.settings.get_object("plugins", pid)
    if row is not None and body.get("type") not in (None, row.doc.get("type")):
        row = None  # an unsaved source of another type that happens to share the name: never the stored secrets
    if row is None and not body.get("type"):
        raise ApiError(404, "not_found", "no such source")
    if row is None and "config" not in body:
        raise ApiError(400, "bad_request", "send the unsaved form as config (and type)")
    ptype = str(row.doc.get("type")) if row is not None else str(body.get("type"))
    cls = _plugin_cls(ctx, ptype)
    names = set(cls.secrets)
    if "config" in body:
        cfg = _keep_refs(row.doc if row else None, _clean_config(body["config"], names))
        _no_new_refs(f"source {pid!r}", cfg, row.doc if row else None, _plugin_legit(cls))
        cfg.pop("id", None), cfg.pop("type", None)
        doc = {"id": pid, "type": ptype, **cfg}
    else:
        doc = dict(row.doc)
    typed = _secrets_in(body, names, cls.secrets_multiline)
    from ttywall.plugins.base import validate_options

    import jsonschema

    try:
        validate_options(cls, doc)
    except jsonschema.ValidationError as e:
        from ttywall.plugins.base import describe_invalid

        raise _BadOptions(f"invalid option {describe_invalid(e)}",
                          ".".join(str(p) for p in e.absolute_path)[:120] or None) from None
    store_lookup = ctx.settings.secret_lookup("plugins", pid) if row is not None else None
    moves = _secret_moves(body, cls) if row is not None else {}  # rows reordered but not saved yet

    def lookup(config: Mapping[str, Any], name: str) -> str | None:
        if name in typed:
            return typed[name]
        if name in moves:  # a _file/_env reference stays with its position and wins, as after the save
            old, ref = moves[name], get_secret(config, name)
            return ref if ref is not None else ctx.settings.get_secret("plugins", pid, old) if old else None
        return store_lookup(config, name) if store_lookup else get_secret(config, name)

    from ttywall.plugins.base import inherit_server_mqtt

    cur = ctx.config_getter()
    doc, lookup = inherit_server_mqtt(cls, doc, lookup, (cur.mqtt, cur.secret_lookup("settings", "mqtt")))
    return pid, cls, doc, lookup


def _tests_saved(ctx: Any, pid: str, cls: Any, body: Mapping[str, Any]) -> bool:
    """Whether a Test call tried the saved configuration of an enabled source: no form, or a form that a save would not
    change (no typed secret, no moved row). Only then may a passing Test make the running source retry."""
    row = ctx.settings.get_object("plugins", pid)
    if row is None or not row.enabled or body.get("type") not in (None, row.doc.get("type")):
        return False
    if _secrets_in(body, set(cls.secrets), cls.secrets_multiline):
        return False
    if any(new != old for new, old in _secret_moves(body, cls).items()):
        return False
    if "config" not in body:
        return True
    cfg = _keep_refs(row.doc, _clean_config(body["config"], set(cls.secrets)))
    cfg.pop("id", None), cfg.pop("type", None)
    return {"id": pid, "type": row.doc.get("type"), **cfg} == {"id": pid, **row.doc}


@require("admin")
async def plugin_test(request: web.Request) -> web.Response:
    """Run the plugin's ``test`` once with the stored configuration, or with the form's unsaved one
    (``config``, ``secrets``, ``type``). Typed secrets are used for this call only. Never changes anything stored; a
    passing Test of the saved configuration lets a source waiting after a failure retry at once (``retrying``)."""
    from ttywall.core.httpclient import HttpSessions
    from ttywall.core.scheduler import _secret_values, redact as redact_text
    from ttywall.plugin_api import AuthError
    from ttywall.plugins.base import Context

    ctx = request.app[CTX]
    body = await read_json(request) if request.can_read_body else {}
    try:
        pid, cls, doc, lookup = await _probe_setup(request, body)
    except _BadOptions as e:
        out = {"ok": False, "message": str(e)}
        if e.field:
            out["field"] = e.field  # the option the refusal is about: the form marks its input
        return web.json_response(out)
    plugin = cls()
    if getattr(cls, "uses_server_tls", False) and ctx.tls is not None:
        plugin.server_tls = (ctx.tls.cert_file, ctx.tls.key_file)
    sessions = HttpSessions()
    c = Context(pid, doc, publish=lambda _s: None, set_status=lambda *a, **k: None,
                interval=float(getattr(cls, "default_interval", 30.0)), http_factory=sessions, secret_lookup=lookup,
                origin="ui", **_reads(ctx))
    secret_values = _secret_values(plugin, doc, lookup)
    saved = _tests_saved(ctx, pid, cls, body)  # before the test: what is about to be tried
    revs = tuple(ctx.settings.secret_names("plugins", pid))  # (name, time stored) of the secrets it uses
    try:
        try:
            msg = await asyncio.wait_for(plugin.test(c), TEST_TIMEOUT)
            out = {"ok": True, "message": redact_text(str(msg), secret_values)[:400]}
        except NotImplementedError:
            out = {"ok": False, "supported": False, "message": "this source type has no test"}
        except asyncio.TimeoutError:
            out = {"ok": False, "message": f"no answer within {TEST_TIMEOUT:g} s"}
        except AuthError as e:
            out = {"ok": False, "message": redact_text("authentication failed: " + str(e), secret_values)[:400]}
        except Exception as e:  # noqa: BLE001 whatever the plugin raises: the message is redacted
            out = {"ok": False, "message": redact_text(f"{type(e).__name__}: {e}", secret_values).rstrip(": ")[:400]}
    finally:
        await sessions.close()
    # still the saved configuration and the same stored secrets: after a save during the test, the source already runs
    # with something this test did not try
    if out["ok"] and saved and ctx.retry_source is not None and _tests_saved(ctx, pid, cls, body) \
            and tuple(ctx.settings.secret_names("plugins", pid)) == revs and ctx.retry_source(pid):
        out["retrying"] = True
        out["message"] += " (the source was waiting after a failure: it is retrying now)"
    _audit(ctx, request, "source_test", pid)
    return web.json_response(out)


CHOICES_MAX = 5000


def _choice_names(cls) -> set[str]:
    """The lists a source type offers: the ones named by its options and by its widgets' options (page editor)."""
    schemas = [getattr(cls, "config_schema", {}) or {}]
    schemas += [w.options_schema for w in (getattr(cls, "widgets", {}) or {}).values()
                if isinstance(getattr(w, "options_schema", None), dict)]
    out: set[str] = set()
    for sc in schemas:
        for v in (sc.get("properties") or {}).values():
            if isinstance(v, dict) and isinstance(v.get("x-ttywall"), dict) and v["x-ttywall"].get("choices"):
                out.add(str(v["x-ttywall"]["choices"]))
    return out


def _clean_choice(c: Any) -> dict[str, Any] | None:
    """One option of a plugin's ``choices``, cut down to the documented shape (text only, bounded)."""
    if not isinstance(c, dict) or not isinstance(c.get("value"), str) or not c["value"]:
        return None

    def txt(v: Any, n: int) -> str:
        return "".join(ch for ch in str(v if v is not None else "") if ch.isprintable())[:n]

    out: dict[str, Any] = {"value": txt(c["value"], 200), "label": txt(c.get("label") or c["value"], 120),
                           "detail": txt(c.get("detail", ""), 200), "group": txt(c.get("group", ""), 60)}
    facets = c.get("facets")
    out["facets"] = ({txt(k, 30): [txt(x, 80) for x in (v if isinstance(v, (list, tuple)) else [v]) if x][:20]
                      for k, v in list(facets.items())[:8]} if isinstance(facets, dict) else {})
    return out


@require("admin")
async def plugin_choices(request: web.Request) -> web.Response:
    """The plugin's read-only lookup for a form field (``{"field": <name>, "type", "config", "secrets"}``, the unsaved
    form like Test). Answers ``{"choices": [{value, label, detail, group, facets}]}``; a failure is 502 with the
    redacted message. Changes nothing."""
    from ttywall.core.httpclient import HttpSessions
    from ttywall.core.scheduler import _secret_values, redact as redact_text
    from ttywall.plugin_api import AuthError
    from ttywall.plugins.base import Context

    ctx = request.app[CTX]
    body = await read_json(request) if request.can_read_body else {}
    field = body.get("field")
    try:
        pid, cls, doc, lookup = await _probe_setup(request, body)
    except _BadOptions as e:
        raise ApiError(422, "invalid", str(e), field=e.field) from None
    if not isinstance(field, str) or field not in _choice_names(cls):
        raise ApiError(404, "not_found", "this source type has no such list")
    plugin = cls()
    sessions = HttpSessions()
    c = Context(pid, doc, publish=lambda _s: None, set_status=lambda *a, **k: None,
                interval=float(getattr(cls, "default_interval", 30.0)), http_factory=sessions, secret_lookup=lookup,
                origin="ui", **_reads(ctx))
    secret_values = _secret_values(plugin, doc, lookup)
    try:
        try:
            raw = await asyncio.wait_for(plugin.choices(c, field), TEST_TIMEOUT)
            if not isinstance(raw, (list, tuple)):
                raise TypeError("choices() must return a list")
        except NotImplementedError:
            raise ApiError(404, "not_found", "this source type has no such list") from None
        except asyncio.TimeoutError:
            raise ApiError(502, "upstream", f"no answer within {TEST_TIMEOUT:g} s") from None
        except AuthError as e:
            raise ApiError(502, "upstream", redact_text("authentication failed: " + str(e), secret_values)[:300]) from None
        except ApiError:
            raise
        except Exception as e:  # noqa: BLE001 whatever the plugin raises: the message is redacted
            raise ApiError(502, "upstream",
                           redact_text(f"{type(e).__name__}: {e}", secret_values).rstrip(": ")[:300]) from None
    finally:
        await sessions.close()
    out = [x for x in (_clean_choice(r) for r in raw[:CHOICES_MAX]) if x]
    _audit(ctx, request, "source_choices", f"{pid}/{field}")
    return web.json_response({"choices": out, "truncated": len(raw) > CHOICES_MAX})


MQTT_TEST_TIMEOUT = 8.0


@require("admin")
async def mqtt_test(request: web.Request) -> web.Response:
    """Connect once to the broker of the MQTT form (``settings``, typed ``secrets``) or, without them, the one in
    force; disconnect at once. Publishes and subscribes to nothing, changes nothing. The stored password is used
    only for the broker it was saved for (same host and port): a changed host never receives it."""
    import secrets as _secrets
    import time
    import ssl

    import aiomqtt

    from ttywall.control.mqtt import resolve_credentials

    ctx = request.app[CTX]
    body = await read_json(request) if request.can_read_body else {}
    cur = ctx.settings.get_section("mqtt")
    stored = dict(cur[0]) if cur and isinstance(cur[0], dict) else dict(ctx.config_getter().mqtt or {})
    form = body.get("settings")
    if form is None:
        m = stored
    elif isinstance(form, dict):
        m = {k: v for k, v in form.items() if v is not None and v != ""}
        _no_url_creds("mqtt", m)
    else:
        raise ApiError(400, "bad_request", 'send {"settings": {...}, "secrets": {...}} or nothing')
    if not m.get("host"):
        return web.json_response({"ok": False, "message": "enter the broker host first"})
    port = m.get("port", 8883 if m.get("tls") else 1883)
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        return web.json_response({"ok": False, "message": "port: a number from 1 to 65535"})
    typed = _secrets_in(body, set(SECTION_SECRETS["mqtt"]))
    same = (str(m.get("host")), port) == (str(stored.get("host")), stored.get("port", 8883 if stored.get("tls") else 1883))
    user, pw = (None, None)
    if same:
        lookup = ctx.settings.secret_lookup("settings", "mqtt")
        try:
            user, pw = resolve_credentials({**stored, **{k: v for k, v in m.items() if k == "username"}}, lookup)
        except Exception:  # noqa: BLE001 a reference that cannot be read: test without it, the broker says why
            user, pw = None, None
    if "username" in m:
        user = str(m["username"])
    user, pw = typed.get("username", user), typed.get("password", pw)
    kw: dict[str, Any] = {"hostname": str(m["host"]), "port": port, "username": user, "password": pw,
                          "identifier": "ttywall-test-" + _secrets.token_hex(4), "clean_session": True, "keepalive": 10,
                          "timeout": MQTT_TEST_TIMEOUT}
    if m.get("tls"):
        try:
            kw["tls_context"] = ssl.create_default_context(cafile=m.get("ca_file"))
        except (OSError, ssl.SSLError) as e:
            return web.json_response({"ok": False, "message": f"CA file: {e.__class__.__name__}"})
    t0 = time.monotonic()
    try:
        async with asyncio.timeout(MQTT_TEST_TIMEOUT):
            async with aiomqtt.Client(**kw):
                pass
        out = {"ok": True, "message": f"connected to {m['host']}:{port}" + (" with TLS" if m.get("tls") else "")
               + (f" as {user}" if user else " without a user name") + f" in {1000 * (time.monotonic() - t0):.0f} ms"}
    except TimeoutError:
        out = {"ok": False, "message": f"no answer from {m['host']}:{port} within {MQTT_TEST_TIMEOUT:g} s"}
    except aiomqtt.MqttCodeError as e:
        rc = str(getattr(e, "rc", "") or e)
        why = "user name or password refused" if any(x in rc.lower() for x in ("auth", "password", "4", "5", "134", "135")) else rc
        out = {"ok": False, "message": f"the broker refused the connection: {why}"[:300]}
    except Exception as e:  # noqa: BLE001 DNS, refused, TLS: the type and text, never the password
        text = str(e)
        if pw:
            text = text.replace(pw, "***")
        out = {"ok": False, "message": f"{type(e).__name__}: {text}".rstrip(": ")[:300]}
    _audit(ctx, request, "mqtt_test", str(m.get("host"))[:100])
    return web.json_response(out)


# ---- settings sections ----------------------------------------------------------------------


def _section_or_404(name: str) -> str:
    if name not in WRITABLE_SECTIONS:
        raise ApiError(404, "not_found", f"no such settings section (writable: {', '.join(WRITABLE_SECTIONS)})")
    return name


def _check_timezone(value: Any) -> None:
    from ttywall.config import known_timezones
    if not isinstance(value, str) or value not in known_timezones():
        raise ApiError(422, "invalid", "general.timezone: unknown time zone, use an IANA name such as Europe/Berlin or UTC",
                       field="timezone")


METRICS_TOKEN_MIN = 16


def _check_metrics_token(tok: str) -> None:
    """A bearer token Prometheus can send as is: printable ASCII without spaces, long enough not to be guessed
    (/metrics has no throttle)."""
    if not (METRICS_TOKEN_MIN <= len(tok) <= 512) or not all("!" <= c <= "~" for c in tok):
        raise ApiError(422, "invalid", f"the metrics token must be {METRICS_TOKEN_MIN} to 512 printable characters "
                                       "without spaces", field="metrics_token")


@require("admin")
async def section_put(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    name = _section_or_404(request.match_info["section"])
    cur = ctx.settings.get_section(name)
    guard_locked(f"the {name!r} settings", cur[1] if cur else None)
    body = await read_json(request)
    if "settings" not in body:
        raise ApiError(400, "bad_request", 'send {"settings": ..., "secrets": {...}}')
    doc = body["settings"]
    if isinstance(doc, dict):
        doc = {k: v for k, v in doc.items() if v is not None and v != ""}
        _no_url_creds(name, doc)
        if name == "general" and "timezone" in doc:
            _check_timezone(doc["timezone"])
        if name in ("mqtt", "general"):
            doc = _keep_refs(cur[0] if cur else None, doc)
        _no_new_refs(f"the {name!r} settings", doc, cur[0] if cur and isinstance(cur[0], dict) else None,
                     SECTION_LEGIT.get(name, set()))
    secrets = _secrets_in(body, set(SECTION_SECRETS.get(name, ())))
    if "metrics_token" in secrets:
        _check_metrics_token(secrets["metrics_token"])
    if "username" in secrets and "username" in doc:
        raise ApiError(422, "invalid", "give the MQTT user name once: as a plain option or as a secret", field="username")
    p = request[PRINCIPAL]
    try:
        ctx.settings.set_section(name, doc, actor=p.actor)
        for sname, value in secrets.items():
            ctx.settings.set_secret("settings", name, sname, value, actor=p.actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e, prefix=(name,)) from None
    _audit(ctx, request, "settings_edit", name)
    await _changed(ctx)
    return web.json_response(section_doc(ctx, name))


@require("admin")
async def section_patch(request: web.Request) -> web.Response:
    """Change some keys of the ``general`` section and leave the rest as stored (null or "" removes a key). Several web
    forms share that section (#757): with ``PUT`` each would have to send back the keys of the others, and a page open
    in another tab would undo what was saved since it loaded."""
    ctx = request.app[CTX]
    guard_readonly(ctx)
    name = _section_or_404(request.match_info["section"])
    if name != "general":
        raise ApiError(404, "not_found", "only the general section is changed key by key: use PUT")
    body = await read_json(request)   # before the stored document is read: nothing may change in between
    changes = body.get("settings")
    if not isinstance(changes, dict):
        raise ApiError(400, "bad_request", 'send {"settings": {"<key>": <value or null>}, "secrets": {...}}')
    cur = ctx.settings.get_section(name)
    guard_locked(f"the {name!r} settings", cur[1] if cur else None)
    old = cur[0] if cur and isinstance(cur[0], dict) else {}
    given = {k: v for k, v in changes.items() if v is not None and v != ""}
    _no_url_creds(name, given)
    if "timezone" in given:
        _check_timezone(given["timezone"])
    doc = {k: v for k, v in {**old, **given}.items() if k in given or k not in changes}
    _no_new_refs(f"the {name!r} settings", doc, old, SECTION_LEGIT.get(name, set()))
    secrets = _secrets_in(body, set(SECTION_SECRETS[name]))
    if "metrics_token" in secrets:
        _check_metrics_token(secrets["metrics_token"])
    p = request[PRINCIPAL]
    try:
        if not doc and not secrets and not ctx.settings.secret_info("settings", name):
            if cur:   # nothing left to store: no empty section stays behind
                ctx.settings.delete_section(name, actor=p.actor)
        elif doc != old or (cur is None and secrets):
            ctx.settings.set_section(name, doc, actor=p.actor)
        for sname, value in secrets.items():
            ctx.settings.set_secret("settings", name, sname, value, actor=p.actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e, prefix=(name,)) from None
    _audit(ctx, request, "settings_edit", name)
    await _changed(ctx)
    return web.json_response(section_doc(ctx, name))


@require("admin")
async def section_delete(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    name = _section_or_404(request.match_info["section"])
    cur = ctx.settings.get_section(name)
    if cur is None:
        raise ApiError(404, "not_found", "nothing stored for this section")
    guard_locked(f"the {name!r} settings", cur[1])
    try:
        ctx.settings.delete_section(name, actor=request[PRINCIPAL].actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e) from None
    _audit(ctx, request, "settings_reset", name)
    await _changed(ctx)
    return web.json_response({"deleted": name})


def section_doc(ctx, name: str) -> dict[str, Any]:
    got = ctx.settings.get_section(name)
    doc, origin = got if got else (None, None)
    return {"section": name, "origin": origin, "locked": origin == "file", "settings": redact(doc),
            "secrets": [{k: s[k] for k in ("name", "set", "updated", "needs_reentry")}
                        for s in ctx.settings.secret_info("settings", name)]}


@require("admin")
async def section_secret_delete(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    guard_readonly(ctx)
    name = _section_or_404(request.match_info["section"])
    sname = request.match_info["name"]
    cur = ctx.settings.get_section(name)
    guard_locked(f"the {name!r} settings", cur[1] if cur else None)
    try:
        ctx.settings.delete_secret("settings", name, sname, actor=request[PRINCIPAL].actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e) from None
    _audit(ctx, request, "secret_delete", f"settings/{name}/{sname}")
    await _changed(ctx)
    return web.json_response(section_doc(ctx, name))


@require("control")
async def flashing_put(request: web.Request) -> web.Response:
    """The master flash switch (also an MQTT switch): applies now; the stored default is ``problems.flashing``."""
    ctx = request.app[CTX]
    body = await read_json(request)
    if not isinstance(body.get("on"), bool):
        raise ApiError(400, "bad_request", 'send {"on": true|false}')
    ctx.controller.set_flashing(body["on"])
    _audit(ctx, request, "flashing_on" if body["on"] else "flashing_off")
    return web.json_response({"flashing_enabled": ctx.store.flashing_enabled})


# ---- displays: assign (dashboards of a display), text mirror -------------------------------------


def _saver_options(raw: Any) -> dict:
    """``screensaver.options`` without empty values; those of an installed saver are checked against its schema (of one
    that is not installed here they are kept as they are)."""
    if raw in (None, ""):
        return {}
    if not isinstance(raw, dict) or not all(isinstance(v, dict) for v in raw.values()):
        raise ApiError(422, "invalid", "screensaver.options is an object: saver name to {option: value}", field="screensaver")
    out: dict = {}
    for style, values in raw.items():
        values = {k: v for k, v in values.items() if v not in (None, "")}
        if style in ss.available():
            wrong = ss.option_values(style, values)[1]
            if wrong:
                raise ApiError(422, "invalid", "; ".join(wrong), field="screensaver")
        if values:
            out[style] = values
    return out


def _check_saver_pages(ctx, new: dict, old: dict) -> None:
    """A ``page:<name>`` style or playlist entry that is new must name a page a display can show as screensaver. One
    that is already stored stays (its page may have been deleted since), so that other settings can be saved."""
    def named(sv: dict) -> set[str]:
        playlist = sv.get("playlist")
        return {x for x in [sv.get("style"), *(playlist if isinstance(playlist, list) else [])] if ss.page_of(x)}

    wrong = named(new) - named(old) - set(ss.page_styles(ctx.config_getter().pages))
    if wrong:
        raise ApiError(422, "invalid", "screensaver: no such page (or a game page): "
                       + ", ".join(sorted(ss.page_of(x) for x in wrong)), field="screensaver")


@require("admin")
async def display_assign(request: web.Request) -> web.Response:
    """What a display is set up to show: the ``displays.<id>`` settings object (pages and rotation of its own, or a
    dashboard; console font; theme override; schedules switch)."""
    ctx = request.app[CTX]
    guard_readonly(ctx)
    did = request.match_info["id"]
    known = {d.id for d in ctx.displays.list()} | set(ctx.config_getter().displays)
    if did not in known:
        raise ApiError(404, "not_found", "no such display")
    cur = ctx.settings.get_object("display_configs", did)
    guard_locked(f"display {did!r}", cur.origin if cur else None)
    body = await read_json(request)
    unknown = set(body) - {"pages", "rotate", "dashboard", "font", "theme", "schedules", "mode", "night", "brightness", "fps", "bandwidth",
                            "keyboard", "messages", "bell", "bell_pattern", "bell_quiet", "lock_vt", "motion", "jitter", "screensaver", "header", "games"}
    if unknown:
        raise ApiError(400, "bad_request", 'send "pages" (a list of page names), "rotate" (a duration), "dashboard", '
                                           '"font", "theme", "schedules" (true|false), "mode" (text|graphics), "night" (off|red), "brightness" (10-100), "fps" '
                                           '(5-20), "bandwidth" (kB/s), "messages" (banner|widget-only|off), "bell" (off|once|repeat), "bell_pattern" ({count 1-5, every 10-3600 s, max 1-50}), "bell_quiet" ({from, to, mode: off|once}), "header" ({clock: left|center|right|off, date, seconds, spinner: true|false}), "lock_vt" (true|false), "motion" (true|false), "jitter" (true|false), "games" (on|off), "screensaver" ({style: off|a saver name|page:<page name>|random, after (minutes), fps, max_kbytes, blocked_by, interrupt_on, resume_after, with_problems, allow_heavy, playlist, every, speed: slow|normal|fast, pixel_fps 5-60, options: {x-name: {option: value}} of external savers}) and/or "keyboard" (an object: mode, hints, idle, hold, wake, '
                                           'wake_for, dashboards, keys, goto_key)')
    doc = dict(cur.doc) if cur else {}
    if "pages" in body:
        pages = body["pages"]
        if not isinstance(pages, list) or not all(isinstance(x, str) for x in pages):
            raise ApiError(422, "invalid", "pages must be a list of page names", field="pages")
        if pages:
            doc["pages"] = pages
        else:
            doc.pop("pages", None)
    if "rotate" in body:
        if body["rotate"] in (None, "", 0):
            doc.pop("rotate", None)
        else:
            doc["rotate"] = body["rotate"]
    for key in ("dashboard", "font", "theme"):
        if key in body:
            if body[key] in (None, ""):
                doc.pop(key, None)
            elif isinstance(body[key], str):
                doc[key] = body[key]
            else:
                raise ApiError(422, "invalid", f"{key} is a name", field=key)
    if "mode" in body:
        if body["mode"] in (None, "", "text"):
            doc.pop("mode", None)
        elif body["mode"] == "graphics":
            doc["mode"] = "graphics"
        else:
            raise ApiError(422, "invalid", "mode is text or graphics", field="mode")
    if "games" in body:
        if body["games"] in (None, "", "off", False):
            doc.pop("games", None)          # off is the default
        elif body["games"] in ("on", True):
            doc["games"] = "on"
        else:
            raise ApiError(422, "invalid", "games is on or off", field="games")
    if "messages" in body:
        if body["messages"] in (None, "", "banner"):
            doc.pop("messages", None)
        elif body["messages"] in ("widget-only", "off"):
            doc["messages"] = body["messages"]
        else:
            raise ApiError(422, "invalid", "messages is banner, widget-only or off", field="messages")
    if "header" in body:
        hd = body["header"]
        if hd in (None, "", {}):
            doc.pop("header", None)
        elif not isinstance(hd, dict) or set(hd) - {"clock", "date", "seconds", "spinner"}:
            raise ApiError(422, "invalid", "header is an object with clock (left|center|right|off), date, seconds, spinner (true|false)", field="header")
        else:
            hd = {k: v for k, v in hd.items() if v not in (None, "")}
            if hd:
                doc["header"] = hd
            else:
                doc.pop("header", None)
    if "screensaver" in body:
        sv = body["screensaver"]
        if sv in (None, ""):
            doc.pop("screensaver", None)
        elif not isinstance(sv, dict):
            raise ApiError(422, "invalid", "screensaver is an object: style, after (minutes), fps, max_kbytes, blocked_by, interrupt_on, resume_after, with_problems, allow_heavy, playlist, every, speed, pixel_fps, options", field="screensaver")
        else:
            if "options" in sv:
                sv = {**sv, "options": _saver_options(sv["options"])}
            _check_saver_pages(ctx, sv, (cur.doc.get("screensaver") if cur else None) or {})
            sv = {k: v for k, v in sv.items() if v not in (None, "", {}) and (v != [] or k == "interrupt_on")
                  and not (k == "interrupt_on" and isinstance(v, list) and sorted(v) == ["key", "message", "problem"])
                  and not (k in ("resume_after", "every") and v == 0) and not (k == "allow_heavy" and v is False)}
            if sv.get("style", "off") == "off" and set(sv) <= {"style"}:
                doc.pop("screensaver", None)
            else:
                doc["screensaver"] = sv
    clear_lock = False
    if "lock_vt" in body:
        if body["lock_vt"] in (None, False, "", "false"):
            doc.pop("lock_vt", None)
        elif body["lock_vt"] in (True, "true"):
            doc["lock_vt"] = True
        else:
            raise ApiError(422, "invalid", "lock_vt is true or false", field="lock_vt")
        clear_lock = True  # the setting just saved is what counts, not an older MQTT switch (cleared once saved)
    clear_motion = False
    if "motion" in body:
        if body["motion"] in (None, True, "", "true"):
            doc.pop("motion", None)          # on is the default
        elif body["motion"] in (False, "false"):
            doc["motion"] = False
        else:
            raise ApiError(422, "invalid", "motion is true or false", field="motion")
        clear_motion = True
    if "jitter" in body:
        if body["jitter"] in (None, False, "", "false"):
            doc.pop("jitter", None)          # off is the default
        elif body["jitter"] in (True, "true"):
            doc["jitter"] = True
        else:
            raise ApiError(422, "invalid", "jitter is true or false", field="jitter")
    if "bell" in body:
        if body["bell"] in (None, "", "off"):
            doc.pop("bell", None)
        elif body["bell"] in ("once", "repeat"):
            doc["bell"] = body["bell"]
        else:
            raise ApiError(422, "invalid", "bell is off, once or repeat", field="bell")
    if "bell_pattern" in body:
        bp = body["bell_pattern"]
        if bp in (None, "", {}):
            doc.pop("bell_pattern", None)
        else:
            from ttywall.config import parse_bell_pattern

            try:
                parse_bell_pattern(did, bp)
            except ConfigError as e:
                raise ApiError(422, "invalid", str(e), field="bell_pattern") from None
            doc["bell_pattern"] = dict(bp)
    clear_quiet = False
    if "bell_quiet" in body:
        bq = body["bell_quiet"]
        if bq in (None, "", {}) or (isinstance(bq, dict) and not bq.get("from") and not bq.get("to")):
            doc.pop("bell_quiet", None)
        elif not isinstance(bq, dict) or set(bq) - {"from", "to", "mode"}:
            raise ApiError(422, "invalid", "bell_quiet is an object with from, to (HH:MM) and mode (off|once)", field="bell_quiet")
        else:
            bq = {k: v for k, v in bq.items() if v not in (None, "")}
            from ttywall.core.schedules import parse_hhmm

            for k in ("from", "to"):
                try:
                    parse_hhmm(bq.get(k))
                except ValueError:
                    raise ApiError(422, "invalid", f"bell_quiet.{k} is a time of day (HH:MM)", field=f"bell_quiet.{k}") from None
            if bq.get("mode", "off") not in ("off", "once"):
                raise ApiError(422, "invalid", "bell_quiet.mode is off or once", field="bell_quiet.mode")
            doc["bell_quiet"] = bq
        clear_quiet = True  # #442: the quiet hours just saved count, not older MQTT overrides of them
    clear_look = []
    if "night" in body:
        if body["night"] in (None, "", "off"):
            doc.pop("night", None)
        elif body["night"] == "red":
            doc["night"] = "red"
        else:
            raise ApiError(422, "invalid", "night is off or red", field="night")
        clear_look.append("night")  # the setting just saved counts, not an older override of it
    if "brightness" in body:
        b = body["brightness"]
        if b in (None, "", 100):
            doc.pop("brightness", None)
        elif isinstance(b, bool) or not isinstance(b, int) or not 10 <= b <= 100:
            raise ApiError(422, "invalid", "brightness is a whole number from 10 to 100", field="brightness")
        else:
            doc["brightness"] = b
        clear_look.append("brightness")
    for key, lo, hi in (("fps", 5, 20), ("bandwidth", 50, 100000)):
        if key in body:
            v = body[key]
            if v in (None, ""):
                doc.pop(key, None)
            elif isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
                raise ApiError(422, "invalid", f"{key} is a number from {lo} to {hi}", field=key)
            else:
                doc[key] = int(v) if key == "fps" else v
    if "keyboard" in body:
        kb = body["keyboard"]
        if kb in (None, "", {}):
            doc.pop("keyboard", None)
        elif not isinstance(kb, dict) or set(kb) - {"mode", "hints", "idle", "hold", "wake", "wake_for", "dashboards",
                                                           "keys", "goto_key"}:
            raise ApiError(422, "invalid", "keyboard is an object with mode, hints, idle, hold, wake, wake_for, "
                                           "dashboards, keys, goto_key", field="keyboard")
        else:
            doc["keyboard"] = {k: v for k, v in kb.items() if v not in (None, "")}
            if not doc["keyboard"]:
                doc.pop("keyboard")
    if "schedules" in body:
        if not isinstance(body["schedules"], bool):
            raise ApiError(422, "invalid", "schedules is true or false", field="schedules")
        if body["schedules"]:
            doc.pop("schedules", None)
        else:
            doc["schedules"] = False
    try:
        ctx.settings.put_object("display_configs", did, doc, actor=request[PRINCIPAL].actor)
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e, _assign_field(e, did)) from None
    if clear_lock:
        ctx.store.clear_display_state(did, "lock_vt")
    if clear_motion:
        ctx.store.clear_display_state(did, "motion")
    if clear_look:
        ctx.store.clear_display_state(did, *clear_look)
    if clear_quiet:
        ctx.store.clear_display_state(did, "bell_quiet_from", "bell_quiet_to", "bell_quiet_mode")
    _audit(ctx, request, "display_assign", did)
    await _changed(ctx)
    return web.json_response({"id": did, "pages": doc.get("pages", []), "rotate": doc.get("rotate", 0),
                              **{k: doc[k] for k in ("dashboard", "font", "theme", "schedules", "mode", "night", "brightness", "fps", "bandwidth",
                                           "keyboard", "messages", "bell", "bell_pattern", "bell_quiet", "lock_vt", "motion", "jitter", "screensaver", "header", "games")
                                 if k in doc}})


_RUNS_CACHE: "OrderedDict[bytes, list[list[list[Any]]]]" = OrderedDict()
_RUNS_CACHE_MAX = 8


def grid_runs(grid) -> list[list[list[Any]]]:
    """The cells of a grid as rows of styled text runs ``[text, fg, bg, bold]`` (what the browser shows in a <pre>).

    Several open mirrors of one display ask for the same cells every second: the answer is kept per cell content
    (a digest, so a grid changed in place or rendered again with the same cells is handled alike). The result is
    shared, callers only serialise it."""
    h = hashlib.blake2b(digest_size=16)
    h.update(b"%d,%d;" % (grid.cols, grid.rows))
    for part in (grid.cp, grid.fg, grid.bg, grid.attrs):
        h.update(part)
    key = h.digest()
    hit = _RUNS_CACHE.get(key)
    if hit is not None:
        _RUNS_CACHE.move_to_end(key)
        return hit
    rows = _grid_runs(grid)
    _RUNS_CACHE[key] = rows
    while len(_RUNS_CACHE) > _RUNS_CACHE_MAX:
        _RUNS_CACHE.popitem(last=False)
    return rows


def _grid_runs(grid) -> list[list[list[Any]]]:
    rows = []
    cols = grid.cols
    for y in range(grid.rows):
        a = y * cols
        b = a + cols
        attrs = grid.attrs[a:b]
        text = "".join(
            [chr(cp) if cp >= 32 and cp != 0x7F and not 0x80 <= cp < 0xA0 else " " for cp in grid.cp[a:b]]
        )
        fg, bg, at = grid.fg[a:b], grid.bg[a:b], grid.attrs[a:b]
        if any(c & ATTR_PICTURE for c in attrs):     # a camera thumbnail: the web never shows a picture (#283)
            text = "".join(" " if c & ATTR_PICTURE else ch for ch, c in zip(text, attrs))
            fg = bytes(7 if c & ATTR_PICTURE else v for v, c in zip(fg, attrs))
            bg = bytes(0 if c & ATTR_PICTURE else v for v, c in zip(bg, attrs))
        runs: list[list[Any]] = []
        start = 0
        for x in range(1, cols + 1):
            if x == cols or fg[x] != fg[x - 1] or bg[x] != bg[x - 1] or (at[x] & 1) != (at[x - 1] & 1):
                runs.append([text[start:x], fg[start], bg[start], bool(at[start] & 1)])
                start = x
        rows.append(runs)
    return rows


@require("read")
async def display_screen(request: web.Request) -> web.Response:
    """Text mirror: the cells the device shows right now (the viewer's last frame), as styled runs."""
    ctx = request.app[CTX]
    did = request.match_info["id"]
    cfg = ctx.config_getter()
    if did not in cfg.displays and ctx.displays.get(did) is None:
        raise ApiError(404, "not_found", "no such display")
    v = ctx.registry.get(did) if ctx.registry is not None else None
    in_gfx = v is not None and getattr(v, "gfx_pump", None) is not None
    # a display showing a graphics page (D26): the mirror shows the page's text version, which is not sent
    if in_gfx and hasattr(ctx.registry, "want_mirror"):
        # the server renders the text version only while somebody looks at it: ask, and give it a moment
        ctx.registry.want_mirror(v)
        for _ in range(8):
            if v.mirror_grid is not None and ctx.registry.clock() - v.mirror_at <= 2.0:
                break
            await asyncio.sleep(0.1)
    grid = getattr(v, "mirror_grid" if in_gfx else "last_grid", None) if v is not None else None
    if v is None or grid is None:
        return web.json_response({"id": did, "connected": v is not None, "cols": None, "rows": None, "lines": [],
                                  "page": getattr(v, "page", None),
                                  "screen_on": bool(getattr(v, "screen_on", True)) if v is not None else None})
    theme = ctx.registry.theme_for(did) if hasattr(ctx.registry, "theme_for") else None
    return web.json_response({"id": did, "connected": True, "cols": grid.cols, "rows": grid.rows,
                              "page": getattr(v, "page", None), "screen_on": bool(getattr(v, "screen_on", True)),
                              "graphics": in_gfx,
                              "camera": ctx.registry.camera_note(did) if hasattr(ctx.registry, "camera_note") else None,
                              "lines": grid_runs(grid), "palette": list(theme.palette) if theme else None})


# ---- YAML export, import, history ------------------------------------------------------------------


def _placeholder_names(ctx, doc: dict[str, Any]) -> list[str]:
    """Plugin secret placeholders (``<name>_file: /secrets/<id>/<name>``) an export carries."""
    out = []
    for p in doc.get("plugins", []):
        for name in ctx.settings.plugin_secret_names(str(p.get("type", ""))):
            if p.get(f"{name}_file") == f"/secrets/{p.get('id')}/{name}":
                out.append(f"plugins/{p.get('id')}/{name}")
    for sec in SECTIONS:
        d = doc.get(sec)
        if isinstance(d, dict):
            out += [f"{sec}/{k[:-5]}" for k, v in d.items() if k.endswith("_file") and v == f"/secrets/{sec}/{k[:-5]}"]
    return out


def _drop_references(doc: dict[str, Any]) -> list[str]:
    """Remove ``<x>_file`` / ``<x>_env`` references other than the export's own placeholders; names only are reported."""
    out = []
    for owner, d in [(f"plugins/{p.get('id')}", p) for p in doc.get("plugins", [])] + \
            [(s, doc[s]) for s in SECTIONS if isinstance(doc.get(s), dict)]:
        oid = owner.split("/", 1)[-1]
        for k in [k for k in d if k.endswith(_REF_SUFFIXES)]:
            if k.endswith("_file") and d[k] == f"/secrets/{oid}/{k[:-5]}":
                continue
            out.append(f"{owner}: {k}")
            del d[k]
    return out


@require("admin")
async def config_export(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    doc = await asyncio.to_thread(ctx.settings.export)
    need = _placeholder_names(ctx, doc)
    omitted = _drop_references(doc)
    head = ("# ttywall configuration export. Secrets are never exported.\n"
            "# Each '<name>_file: /secrets/...' below stands for a stored secret: after an import the secret is\n"
            "# marked for re-entry (Sources page), or give the file at that path.\n")
    if need:
        head += "# Secrets to re-enter: " + ", ".join(need) + "\n"
    if omitted:
        head += ("# Not exported (they point to files or environment variables of this machine; set them again where "
                 "this is loaded): " + ", ".join(omitted) + "\n")
    text = head + yaml.safe_dump(doc, sort_keys=False, default_flow_style=False, allow_unicode=True)
    _audit(ctx, request, "config_export")
    return web.Response(text=text, content_type="text/yaml", charset="utf-8",
                        headers={"Content-Disposition": 'attachment; filename="ttywall-config.yaml"'})


def _strip_placeholders(ctx, data: dict[str, Any]) -> list[str]:
    """Drop the export's secret placeholders (they point to files that do not exist here) and return the secrets
    that need re-entry."""
    marked = []
    for p in data.get("plugins", []) if isinstance(data.get("plugins"), list) else []:
        if not isinstance(p, dict):
            continue
        for name in ctx.settings.plugin_secret_names(str(p.get("type", ""))):
            if p.get(f"{name}_file") == f"/secrets/{p.get('id')}/{name}":
                del p[f"{name}_file"]
                marked.append(f"plugins/{p.get('id')}/{name}")
    for sec in SECTIONS:
        d = data.get(sec)
        if isinstance(d, dict):
            for k in [k for k, v in d.items() if k.endswith("_file") and v == f"/secrets/{sec}/{k[:-5]}"]:
                del d[k]
                marked.append(f"{sec}/{k[:-5]}")
    return marked


def _import_refs_unchanged(ctx, data: dict[str, Any]) -> None:
    """An import through the web interface may not add or change ``<x>_file`` / ``<x>_env`` references (see
    :func:`_no_new_refs`); the ones already stored may be repeated."""
    plugins = data.get("plugins")
    for p in plugins if isinstance(plugins, list) else []:
        if not isinstance(p, dict) or not isinstance(p.get("id"), str):
            continue
        cls = ctx.settings.plugin_class(str(p.get("type", "")))
        legit = _plugin_legit(cls)
        row = ctx.settings.get_object("plugins", p["id"])
        _no_new_refs(f"source {p['id']!r}", p, row.doc if row else None, legit)
        if cls is not None and not (row is not None and row.origin == "file"):
            _web_save_gate(cls, p["id"], p, row.doc if row else None)
    pages = data.get("pages")
    if isinstance(pages, dict):
        from ttywall.render.qrwidget import web_ref_errors

        old = dict(ctx.config_getter().pages)
        old.update({r.id: r.doc for r in ctx.settings.list_objects("pages")})
        bad = web_ref_errors(pages, old, lambda pg: [n for n, _ in ctx.settings.secret_names('pages', pg)])
        if bad:
            raise ApiError(422, "invalid", "; ".join(bad)[:400])
    for sec in SECTIONS:
        d = data.get(sec)
        if isinstance(d, dict):
            cur = ctx.settings.get_section(sec)
            _no_new_refs(f"section {sec}", d, cur[0] if cur and isinstance(cur[0], dict) else None,
                         SECTION_LEGIT.get(sec, set()))


def _import_layouts_valid(ctx, data: dict[str, Any]) -> None:
    """Pages imported through the web interface follow the page editor's layout rules (issue #15: inside the grid, no
    overlap); pages the bootstrap file manages are skipped by the import and are not checked here."""
    from ttywall.core import pagelayout as PL
    from ttywall.render.templatewidget import page_syntax_errors

    pages = data.get("pages")
    for name, doc in pages.items() if isinstance(pages, dict) else []:
        row = ctx.settings.get_object("pages", str(name))
        if not isinstance(doc, dict) or (row is not None and row.origin == "file"):
            continue
        bad = PL.problems(doc, limit=True) or [m for _, m in page_syntax_errors(doc)]  # #410: placeholders parse
        if bad:
            raise ApiError(422, "invalid", f"pages.{name}: " + "; ".join(bad)[:400])


def _truthy(v: Any) -> bool:
    return v is True or (isinstance(v, str) and v.lower() in ("1", "true", "yes", "on"))


@require("admin")
async def config_import(request: web.Request) -> web.Response:
    """Body: JSON ``{"yaml": "...", "replace": bool, "dry_run": bool}`` or raw YAML with ``?dry_run=1&replace=1``."""
    ctx = request.app[CTX]
    if "json" in request.content_type:
        body = await read_json(request)
        text, replace, dry = body.get("yaml"), _truthy(body.get("replace")), _truthy(body.get("dry_run"))
        if not isinstance(text, str):
            raise ApiError(400, "bad_request", 'send {"yaml": "<document>", "dry_run": true|false, "replace": ...}')
    else:
        raw = await request.read()
        text = raw.decode("utf-8", "replace")
        replace, dry = _truthy(request.query.get("replace")), _truthy(request.query.get("dry_run"))
    if len(text.encode()) > MAX_IMPORT_BYTES:
        raise ApiError(413, "too_large", "the document is larger than 1 MiB")
    if not dry:
        guard_readonly(ctx)
    try:
        data = yamlload.load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" (line {mark.line + 1})" if mark else ""
        raise ApiError(400, "bad_yaml", f"the document is not valid YAML{where}") from None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ApiError(400, "bad_yaml", "the document must be a YAML mapping")
    # a document may carry more than the store holds (server:, plugin_dirs:): those are process settings
    ignored = [k for k in ("server", "plugin_dirs", "timezone") if k in data]
    for k in ignored:
        del data[k]
    gen = data.get("general")
    if isinstance(gen, dict) and gen.get("timezone") not in (None, ""):
        _check_timezone(gen["timezone"])
    reentry = _strip_placeholders(ctx, data)
    _import_refs_unchanged(ctx, data)
    _import_layouts_valid(ctx, data)
    p = request[PRINCIPAL]
    try:
        rep = await asyncio.to_thread(lambda: ctx.settings.import_document(
            data, replace=replace, actor=p.actor, dry_run=dry))
    except (ConfigError, LockedError, KeyError) as e:
        raise _fail(e) from None
    if not dry:
        _audit(ctx, request, "config_import", f"{len(rep.added)} added, {len(rep.updated)} updated, "
                                              f"{len(rep.removed)} removed")
        await _changed(ctx)
    return web.json_response({"dry_run": dry, "added": rep.added, "updated": rep.updated, "removed": rep.removed,
                              "skipped_managed_by_file": rep.skipped, "diff": rep.diff, "ignored": ignored,
                              "reenter_secrets": reentry})


@require("admin")
async def history_one(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    try:
        rev = int(request.match_info["rev"])
    except ValueError:
        raise ApiError(404, "not_found", "no such revision") from None
    snap = ctx.settings.history_snapshot(rev)
    if snap is None:
        raise ApiError(404, "not_found", "no such revision (old revisions are trimmed)")
    return web.json_response({"revision": rev, "snapshot": redact(snap)})


@require("admin")
async def history_revert(request: web.Request) -> web.Response:
    ctx = request.app[CTX]
    try:
        rev = int(request.match_info["rev"])
    except ValueError:
        raise ApiError(404, "not_found", "no such revision") from None
    body = await read_json(request) if request.can_read_body else {}
    dry = _truthy(body.get("dry_run"))
    if not dry:
        guard_readonly(ctx)
    p = request[PRINCIPAL]
    try:
        rep = await asyncio.to_thread(lambda: ctx.settings.revert(rev, actor=p.actor, dry_run=dry))
    except (ConfigError, LockedError, KeyError) as e:
        if isinstance(e, KeyError):
            raise ApiError(404, "not_found", "no such revision (old revisions are trimmed)") from None
        raise _fail(e) from None
    if not dry:
        _audit(ctx, request, "config_revert", str(rev))
        await _changed(ctx)
    return web.json_response({"dry_run": dry, "revision": rev, "added": rep.added, "updated": rep.updated,
                              "removed": rep.removed, "skipped_managed_by_file": rep.skipped, "diff": rep.diff})


USER_RE = re.compile(r"^[A-Za-z0-9._@-]{1,64}$")


@require("admin")
async def user_create(request: web.Request) -> web.Response:
    """A local user (the way to people who sign in on the direct port, notably in Home Assistant app mode,
    where there is no first-run account)."""
    from ttywall.web import passwords

    ctx = request.app[CTX]
    body = await read_json(request)
    name, pw, role = body.get("name"), body.get("password"), body.get("role", "viewer")
    if not isinstance(name, str) or not USER_RE.match(name):
        raise ApiError(422, "invalid", "name: 1-64 letters, digits and . _ @ -", field="name")
    if role not in ("admin", "viewer"):
        raise ApiError(422, "invalid", "role: admin or viewer", field="role")
    if not isinstance(pw, str) or not (passwords.MIN_LENGTH <= len(pw) <= passwords.MAX_LENGTH):
        raise ApiError(422, "weak_password", f"the password needs at least {passwords.MIN_LENGTH} characters", field="password")
    if ctx.auth.user_by_name(name) is not None:
        raise ApiError(409, "exists", "a user with this name exists", field="name")
    h = await ctx.auth._hash(pw)
    try:  # a concurrent request may have taken the name while the password was hashed
        ctx.settings.db.execute("INSERT INTO users (name, password_hash, role, must_change, created) "
                                "VALUES (?,?,?,0,?)", (name, h, role, ctx.auth.clock()))
    except sqlite3.IntegrityError:
        raise ApiError(409, "exists", "a user with this name exists", field="name") from None
    _audit(ctx, request, "user_created", name)
    return web.json_response({"ok": True, "name": name, "role": role}, status=201)


@require("admin")
async def mqtt_status(request: web.Request) -> web.Response:
    """The MQTT bridge's connection state for Settings > MQTT (refreshed after a save)."""
    from ttywall.web.pages import mqtt_state_text

    ctx = request.app[CTX]
    st = ctx.mqtt_status() if ctx.mqtt_status else None
    return web.json_response({"state": mqtt_state_text(st), "connected": bool(st and st.get("connected")),
                              "last_error": st.get("last_error") if st else None})


def add_routes(app: web.Application, prefix: str) -> None:
    r = app.router
    r.add_post(prefix + "/users", user_create)
    r.add_post(prefix + "/plugins", plugin_create)
    r.add_put(prefix + "/plugins/{id}", plugin_put)
    r.add_patch(prefix + "/plugins/{id}", plugin_patch)
    r.add_delete(prefix + "/plugins/{id}", plugin_delete)
    r.add_get(prefix + "/plugins/{id}/references", plugin_references)
    r.add_post(prefix + "/plugins/{id}/test", plugin_test)
    r.add_post(prefix + "/plugins/{id}/choices", plugin_choices)
    r.add_post(prefix + "/settings/mqtt/test", mqtt_test)
    r.add_get(prefix + "/settings/mqtt/status", mqtt_status)
    r.add_post(prefix + "/plugin-types/{type}/contexts", plugin_contexts)
    r.add_put(prefix + "/plugins/{id}/secrets/{name}", secret_put)
    r.add_delete(prefix + "/plugins/{id}/secrets/{name}", secret_delete)
    r.add_put(prefix + "/settings/{section}", section_put)
    r.add_patch(prefix + "/settings/{section}", section_patch)
    r.add_delete(prefix + "/settings/{section}", section_delete)
    r.add_delete(prefix + "/settings/{section}/secrets/{name}", section_secret_delete)
    r.add_put(prefix + "/flashing", flashing_put)
    r.add_put(prefix + "/displays/{id}/assignment", display_assign)
    r.add_get(prefix + "/displays/{id}/screen", display_screen)
    r.add_get(prefix + "/config/export", config_export)
    r.add_post(prefix + "/config/import", config_import)
    r.add_get(prefix + "/config/history/{rev}", history_one)
    r.add_post(prefix + "/config/history/{rev}/revert", history_revert)
