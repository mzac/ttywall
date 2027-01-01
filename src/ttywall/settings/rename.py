"""Rename a source, dashboard, theme or schedule and rewrite every reference to it (issue #230; pages have
``SettingsStore.rename_page``). One transaction, one history revision.

Every place where a name can be written is listed in ``REFERENCES`` (and the look-alikes that are not one in
``NOT_REFERENCES``): ``tests/settings/test_rename.py`` walks the configuration schema, the widget option schemas and
the plugin schemas and fails for a property that is in neither, so a new reference cannot be forgotten.
Runtime state (acks, timeline, timers ...) is moved by ``ttywall.core.renamestate`` in the running server.
"""

from __future__ import annotations

import copy
import fnmatch
import re
import time
from dataclasses import dataclass, field
from typing import Any, Mapping

from ttywall.config import BUILTIN_SELF, ConfigError
from ttywall.core.pagescenes import PAGE_SCENES
from ttywall.core.wxkinds import WX_KINDS

KINDS = ("plugins", "dashboards", "themes", "schedules")
# the same rules as a create in the web interface (api_write.ID_RE, api_layout.OBJ_ID)
_OBJECT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")
NAME_RE = {"plugins": re.compile(r"^[A-Za-z0-9_-]{1,64}$"), "dashboards": _OBJECT_NAME, "themes": _OBJECT_NAME,
           "schedules": _OBJECT_NAME}
NAME_RULE = {"plugins": "letters, digits, '-' and '_' (at most 64)",
             **{k: "letters, digits, '-', '_' and '.' (at most 40, starting with a letter or digit)"
                for k in ("dashboards", "themes", "schedules")}}
RESERVED_SOURCES = (BUILTIN_SELF["id"], "webhooks")  # ids of built-in sources: runtime state would be merged

_WEATHER = ("wind", "trend", "suntimes", "forecast", "history", *WX_KINDS)
_LISTED = ("strip", "timeline", "sla", "backups")  # options.sources: ids or {source}
_SECTIONS = ("rules", "problems", "walls")
_OBJECTS = ("plugins", "pages", "display_configs", "dashboards", "themes", "schedules", "webhooks")

# schema paths (see the test for the notation) that hold the name of a ...
REFERENCES: dict[str, frozenset[str]] = {
    "plugins": frozenset({
        "config.pages.*.boxes[].widget", "config.pages.*.graphics.source", "config.pages.*.graphics.forecast",
        "config.pages.*.graphics.fallback", "config.pages.*.graphics.conditions", "config.pages.*.graphics.transit",
        "config.pages.*.graphics.inputs",
        "config.pages.*.graphics.satellites", "config.pages.*.graphics.space", "config.pages.*.graphics.cameras", "config.pages.*.graphics.lamps",
        "config.pages.*.graphics.machines", "config.pages.*.graphics.calendar", "config.pages.*.graphics.printer",
        "config.pages.*.graphics.sky",
        "config.dashboards.*.kpi[].source", "config.rules[].match.source", "config.problems.sources",
        "config.webhooks.*.rules[].do.camera", "config.webhooks.*.rules[].do.counter.board",
        "widget:value.source", "widget:value.values[].source", "widget:strip.sources", "widget:strip.sources[].source",
        "widget:timeline.sources", "widget:timeline.sources[].source", "widget:sla.sources",
        "widget:sla.sources[].source", "widget:backups.sources", "widget:template.text", "widget:history.rows[].source",
        "widget:machines.rows[].source",
        *(f"widget:{w}.source" for w in _WEATHER),
        "widget:timer.big.from", "widget:timer.list.from", "widget:timer.tile.from",
        "plugin:energy.source", "plugin:garden.sensors[].source", "plugin:nowplaying.source", "plugin:endoflife.products", "plugin:advisories.cpes",
    }),
    "dashboards": frozenset({
        "config.displays.*.dashboard", "config.displays.*.keyboard.dashboards", "config.displays.*.keyboard.keys",
        "config.dashboards.*.keys", "config.schedules.*.set.dashboard", "config.webhooks.*.rules[].do.dashboard",
    }),
    "themes": frozenset({
        "config.displays.*.theme", "config.dashboards.*.theme", "config.schedules.*.set.theme", "config.server.theme",
    }),
    "schedules": frozenset(),  # nothing in the configuration names a schedule (only the runtime provenance does)
}
# property names that look like a reference and are not one
NOT_REFERENCES = frozenset({
    "config.general.self_source", "config.displays.*.schedules", "config.displays.*.bell_quiet.from",
    "config.pages.*.graphics.forecast_label", "plugin:rooms.schedule_url", "config.dashboards", "config.dashboards.*.kpi", "config.themes",
    "config.schedules", "config.problems.sources.*", "plugin:advisories.products", "plugin:bgp.sourceapp",
    "plugin:camera.cameras", "plugin:protect.cameras",  # camera names inside the source
    "plugin:frigate.severity.camera_offline", "plugin:protect.severity.camera_offline",
    "plugin:aws.health_severity.scheduledChange", "plugin:jsm_ops.schedules",  # schedules of Jira
    "plugin:ntp.targets", "plugin:ping.targets", "plugin:sky.targets", "plugin:timer.timers[].target",
    "plugin:schoolday.holidays[].from",  # the first day of a holiday
    "widget:camera.camera.camera", "widget:homeassistant.camera.camera", "widget:protect.camera.camera",
    "widget:sla.target", "widget:timeline.target",  # uptime percent
})


@dataclass
class RenameResult:
    updated: list[str] = field(default_factory=list)  # "pages/wan", "section rules" ...
    warnings: list[str] = field(default_factory=list)


class _Rollback(Exception):
    pass


class NameTaken(ConfigError):
    pass


_FACT_LISTS = {"endoflife": "products", "advisories": "cpes"}  # options with '...:fact:<source id>.<key>' lines


def _swap(v: Any, old: str, new: str) -> Any:
    return new if v == old else v


def _camera(v: Any, old: str, new: str) -> Any:
    """``<source>/<camera>``, a name two cameras share ``Name (<source>)``, or an entry mapping."""
    if isinstance(v, str):
        if v.startswith(old + "/"):
            return new + v[len(old):]
        if v.endswith(f" ({old})"):
            return v[:-len(old) - 2] + new + ")"
        return v
    if isinstance(v, dict):
        out = dict(v)
        if out.get("source") == old:
            out["source"] = new
        elif not out.get("source") and isinstance(out.get("camera"), str) and out["camera"].startswith(old + "/"):
            out["camera"] = new + out["camera"][len(old):]
        return out
    return v


def _source_entry(s: Any, old: str, new: str) -> Any:
    if isinstance(s, dict):
        return {**s, "source": new} if s.get("source") == old else s
    return _swap(s, old, new)


def _box(b: dict, old: str, new: str, types: Mapping[str, str]) -> None:
    widget = b.get("widget")
    o = b.get("options")
    o = o if isinstance(o, dict) else {}
    if not isinstance(widget, str):
        return
    head, dot, tail = widget.partition(".")
    if dot and head == old:
        b["widget"] = f"{new}.{tail}"
    if widget in ("value", "machines") or widget in _WEATHER:
        if o.get("source") == old:
            o["source"] = new
        for key in ("values", "rows"):
            if isinstance(o.get(key), list):
                o[key] = [_source_entry(v, old, new) if isinstance(v, dict) else v for v in o[key]]
    elif widget in _LISTED and isinstance(o.get("sources"), list):
        o["sources"] = [_source_entry(s, old, new) for s in o["sources"]]
    elif widget == "template" and isinstance(o.get("text"), str):
        from ttywall.core.template import rename_source

        o["text"] = rename_source(o["text"], old, new)
    elif dot and types.get(head) == "timer" and isinstance(o.get("from"), list):
        o["from"] = [_swap(s, old, new) for s in o["from"]]


def _graphics(g: dict, old: str, new: str) -> None:
    companions = {k for scene in PAGE_SCENES.values() for k in scene.companions}
    for key in {"source", "forecast", *companions}:
        if g.get(key) == old:
            g[key] = new
    if isinstance(g.get("fallback"), list):
        g["fallback"] = [_swap(s, old, new) for s in g["fallback"]]
    elif g.get("fallback") == old:
        g["fallback"] = new
    if isinstance(g.get("cameras"), list):
        g["cameras"] = [_camera(c, old, new) for c in g["cameras"]]
    for key in ("lamps", "machines"):
        if isinstance(g.get(key), list):
            g[key] = [_source_entry(x, old, new) if isinstance(x, dict) else x for x in g[key]]
    if isinstance(g.get("inputs"), dict):         # #827: "<source>.<fact>"
        g["inputs"] = {k: f"{new}.{v.partition('.')[2]}" if isinstance(v, str) and v.startswith(old + ".") else v
                       for k, v in g["inputs"].items()}


def _bindings(holder: Any, old: str, new: str) -> None:
    keys = holder.get("keys") if isinstance(holder, dict) else None
    if isinstance(keys, dict):
        holder["keys"] = {k: ({"dashboard": new} if b == {"dashboard": old} else b) for k, b in keys.items()}


def _rules_of(doc: Any) -> list[dict]:
    rules = doc.get("rules") if isinstance(doc, dict) else None
    return [r["do"] for r in rules or () if isinstance(r, dict) and isinstance(r.get("do"), dict)]


def rewrite(target: str, holder: str, doc: Any, old: str, new: str, types: Mapping[str, str]) -> Any:
    """``doc`` (an object of kind ``holder``, or a settings section) with every ``target`` name ``old`` replaced."""
    d = copy.deepcopy(doc)
    if target == "plugins":
        if holder == "rules" and isinstance(d, list):
            for r in d:
                m = r.get("match") if isinstance(r, dict) else None
                if isinstance(m, dict) and m.get("source") == old:
                    m["source"] = new
            return d
        if not isinstance(d, dict):
            return d
        if holder == "problems" and isinstance(d.get("sources"), dict):
            d["sources"] = {_swap(k, old, new): v for k, v in d["sources"].items()}
        elif holder == "pages":
            for b in d.get("boxes") or ():
                if isinstance(b, dict):
                    _box(b, old, new, types)
            if isinstance(d.get("graphics"), dict):
                _graphics(d["graphics"], old, new)
        elif holder == "dashboards" and isinstance(d.get("kpi"), list):
            d["kpi"] = [_source_entry(c, old, new) if isinstance(c, dict) else c for c in d["kpi"]]
        elif holder == "webhooks":
            for do in _rules_of(d):
                if "camera" in do:
                    do["camera"] = _camera(do["camera"], old, new)
                if isinstance(do.get("counter"), dict):
                    do["counter"]["board"] = _camera(do["counter"].get("board"), old, new)
        elif holder == "plugins":
            if d.get("type") in ("energy", "nowplaying") and d.get("source") == old:
                d["source"] = new
            elif d.get("type") == "garden" and isinstance(d.get("sensors"), list):
                d["sensors"] = [_source_entry(s, old, new) if isinstance(s, dict) else s for s in d["sensors"]]
            elif d.get("type") in _FACT_LISTS and isinstance(d.get(_FACT_LISTS[d["type"]]), list):
                option = _FACT_LISTS[d["type"]]
                d[option] = [re.sub(rf"(:fact:){re.escape(old)}(\.)", rf"\g<1>{new}\g<2>", p)
                             if isinstance(p, str) else p for p in d[option]]
    elif isinstance(d, dict) and target == "dashboards":
        if holder == "display_configs":
            if d.get("dashboard") == old:
                d["dashboard"] = new
            kb = d.get("keyboard")
            if isinstance(kb, dict):
                if isinstance(kb.get("dashboards"), list):
                    kb["dashboards"] = [_swap(x, old, new) for x in kb["dashboards"]]
                _bindings(kb, old, new)
        elif holder == "dashboards":
            _bindings(d, old, new)
        elif holder == "schedules" and isinstance(d.get("set"), dict) and d["set"].get("dashboard") == old:
            d["set"]["dashboard"] = new
        elif holder == "webhooks":
            for do in _rules_of(d):
                if do.get("dashboard") == old:
                    do["dashboard"] = new
    elif isinstance(d, dict) and target == "themes":
        if holder in ("display_configs", "dashboards") and d.get("theme") == old:
            d["theme"] = new
        elif holder == "schedules" and isinstance(d.get("set"), dict) and d["set"].get("theme") == old:
            d["set"]["theme"] = new
    return d


def move_secrets(store: Any, kind: str, old: str, new: str) -> None:
    """Inside a transaction. The owner is part of what a value is encrypted with, so it is encrypted again; a value
    that cannot be read is dropped (it has to be entered again anyway)."""
    from ttywall.settings.secrets import NeedsReentry

    for name, _ in store.secret_names(kind, old):
        try:
            value = store.get_secret(kind, old, name)
        except NeedsReentry:
            value = None
        store.db.execute("DELETE FROM secrets WHERE kind=? AND owner=? AND name=?", (kind, old, name))
        if value:
            nonce, ct = store.box.encrypt(kind, new, name, value)
            store.db.execute("INSERT INTO secrets (kind, owner, name, nonce, ciphertext, key_id, updated) "
                             "VALUES (?,?,?,?,?,?,?)", (kind, new, name, nonce, ct, store.box.key_id, time.time()))


def move_row(store: Any, kind: str, old: str, new: str) -> None:
    """Inside a transaction: the object's own row (its position and ``enabled`` stay) and its secrets."""
    doc = store.get_object(kind, old).doc
    if kind == "plugins":
        doc = {**doc, "id": new}
    from ttywall.settings.store import _dumps

    store.db.execute(f"UPDATE {kind} SET id=?, json=?, updated=? WHERE id=?", (new, _dumps(doc), time.time(), old))
    move_secrets(store, kind, old, new)


def rename(store: Any, kind: str, old: str, new: str, *, actor: str = "system",
           dry_run: bool = False) -> RenameResult:
    """Raises ``KeyError`` (no such object), ``LockedError`` (the object, or for a dashboard or theme something that
    names it, is managed by the configuration file), ``NameTaken`` or ``ConfigError`` (bad name). ``dry_run`` reports
    what would change and changes nothing."""
    from ttywall.settings.store import LockedError, _dumps, _norm

    if kind not in KINDS:
        raise ConfigError(f"{kind!r} cannot be renamed")
    if not NAME_RE[kind].match(new):
        raise ConfigError(f"the name needs to be {NAME_RULE[kind]}", path=("id",))
    res = RenameResult()
    rev = None
    try:
        with store.db.transaction():
            cur = store.get_object(kind, old)
            if cur is None:
                raise KeyError(f"{kind}/{old}")
            if cur.locked:
                raise LockedError(f"{kind}/{old} is managed by the configuration file")
            if new == old:
                return res
            if store.get_object(kind, new) is not None or (kind == "plugins" and new in RESERVED_SOURCES):
                raise NameTaken(f"the name {new!r} is taken")
            store.validate_object(kind, new, {**cur.doc, "id": new} if kind == "plugins" else cur.doc)
            if kind == "themes" and (store.process.server or {}).get("theme") == old:
                raise LockedError("server.theme of the configuration file names this theme")
            sources = store.list_objects("plugins")
            types = {o.id: str(o.doc.get("type", "")) for o in sources}

            def file_uses(what: str) -> None:
                if kind != "plugins":  # the configuration would name something that does not exist
                    raise LockedError(f"{what} names it and is managed by the configuration file")
                res.warnings.append(f"{what} is managed by the configuration file and still uses the name {old!r}")

            move_row(store, kind, old, new)
            for holder in _OBJECTS:
                for o in store.list_objects(holder):
                    d = rewrite(kind, holder, o.doc, old, new, types)
                    if d == o.doc:
                        continue
                    if o.locked:
                        file_uses(f"{holder}/{o.id}")
                        continue
                    store.db.execute(f"UPDATE {holder} SET json=?, updated=? WHERE id=?",
                                     (_dumps(_norm(d)), time.time(), o.id))
                    res.updated.append(f"{holder}/{new if holder == kind and o.id == new else o.id}")
            for name in _SECTIONS:
                cur_s = store.get_section(name)
                if cur_s is None:
                    continue
                d = rewrite(kind, name, cur_s[0], old, new, types)
                if d == cur_s[0]:
                    continue
                if cur_s[1] == "file":
                    file_uses(f"section {name!r}")
                    continue
                store._put_section(name, _norm(d), "ui")
                res.updated.append(f"section {name}")
            if kind == "plugins":
                rules = store.get_section("rules")
                for i, r in enumerate(rules[0] if rules and isinstance(rules[0], list) else []):
                    pat = (r.get("match") or {}).get("source") if isinstance(r, dict) else None
                    if pat and pat != new and fnmatch.fnmatchcase(old, pat) and not fnmatch.fnmatchcase(new, pat):
                        res.warnings.append(f"alert rule {i + 1} matches sources by the pattern {pat!r}, which does "
                                            f"not match {new!r}")
            store._check()
            if dry_run:
                raise _Rollback
            rev = store._committed(f"rename {kind}/{old} to {new}", actor)
            store._record_renames(rev, [(kind, old, new)])
    except _Rollback:
        return res
    store._notify(rev)
    return res
