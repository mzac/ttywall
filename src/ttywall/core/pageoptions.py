"""Widget options of page boxes, checked against each widget's ``options_schema``.

A box ``{"widget": "hassio.tiles", "options": {...}}`` names a source instance and one of its widgets; the widget
class may carry ``options_schema`` (JSON Schema, section 9 of docs/plugins.md). On a write (web, CLI, import) a wrong
option is an error naming page, box, option and the allowed values; on load (a file at start, or stored pages that
were written before this check) it is a warning and the option is dropped, so the widget uses its default.
Widgets without a schema are not checked.
"""

from __future__ import annotations

import copy
import logging
from functools import lru_cache
from typing import Any, Mapping, Sequence

import jsonschema
from ttywall.core.wxkinds import WX_KINDS

log = logging.getLogger(__name__)
_warned: set[str] = set()


@lru_cache(maxsize=4)
def _registry(plugin_dirs: tuple[str, ...]) -> Any:
    from ttywall.plugins.base import load_registry

    return load_registry(plugin_dirs)


def _schema_of(types: Mapping[str, str], widget: str, plugin_dirs: Sequence[str]) -> Mapping[str, Any] | None:
    if widget == "value":  # the core big-number widget (#158)
        from ttywall.render.valuewidget import OPTIONS_SCHEMA

        return OPTIONS_SCHEMA
    if widget in ("wind", "trend", "suntimes", "forecast", "history", *WX_KINDS):  # core weather widgets and history graph (#162)
        from ttywall.render.weatherwidgets import SCHEMAS as WEATHER

        return WEATHER[widget]
    if widget == "machines":  # the core machine rows (#823)
        from ttywall.render.machineswidget import OPTIONS_SCHEMA as MACHINES

        return MACHINES
    if widget == "note":  # the core static text widget (#131)
        from ttywall.render.notewidget import OPTIONS_SCHEMA as NOTE_SCHEMA

        return NOTE_SCHEMA
    if widget == "template":  # the core template widget (#200)
        from ttywall.render.templatewidget import OPTIONS_SCHEMA as TEMPLATE_SCHEMA

        return TEMPLATE_SCHEMA
    if widget == "strip":  # the core status strip (#159)
        from ttywall.render.stripwidget import OPTIONS_SCHEMA as STRIP

        return STRIP
    if widget == "timeline":  # the core incident timeline (#133)
        from ttywall.render.timelinewidget import OPTIONS_SCHEMA as TIMELINE

        return TIMELINE
    if widget == "sla":  # the core uptime/SLA tiles (#133)
        from ttywall.render.timelinewidget import SLA_OPTIONS_SCHEMA as SLA

        return SLA
    if widget == "backups":  # the core backups widget (#49)
        from ttywall.render.backupswidget import OPTIONS_SCHEMA as BACKUPS

        return BACKUPS
    if widget == "qr":  # the core QR code widget (#132)
        from ttywall.render.qrwidget import OPTIONS_SCHEMA as QR_SCHEMA

        return QR_SCHEMA
    if widget == "problems":  # the built-in problems box (#72)
        from ttywall.render.layout import PROBLEMS_OPTIONS_SCHEMA

        return PROBLEMS_OPTIONS_SCHEMA
    if widget == "messages":
        from ttywall.render.layout import MESSAGES_OPTIONS_SCHEMA

        return MESSAGES_OPTIONS_SCHEMA
    inst, _, wname = widget.partition(".")
    ptype = types.get(inst)
    if not ptype or not wname:
        return None
    try:
        cls = _registry(tuple(plugin_dirs)).get(ptype)
    except KeyError:
        return None
    factory = (getattr(cls, "widgets", None) or {}).get(wname)
    schema = getattr(factory, "options_schema", None)
    return schema if isinstance(schema, Mapping) else None


def core_schema(widget: str) -> Mapping[str, Any] | None:
    """The options schema of a core widget (``problems``, ``value``, ``note``...), None for a source widget."""
    return _schema_of({}, widget, ()) if "." not in widget else None


def _allowed(sub: Mapping[str, Any]) -> str:
    if "enum" in sub:
        return "allowed: " + ", ".join(str(v) for v in sub["enum"])
    for alt in sub.get("anyOf") or ():
        if isinstance(alt, Mapping) and "enum" in alt:
            return _allowed(alt) + " or a number" if any(a.get("type") == "number" for a in sub["anyOf"]) else _allowed(alt)
    t = sub.get("type")
    if t == "boolean":
        return "allowed: true, false"
    if t in ("integer", "number"):
        lo, hi = sub.get("minimum"), sub.get("maximum")
        rng = f" from {lo}" if lo is not None else ""
        rng += f" to {hi}" if hi is not None else ""
        return f"a {t}{rng}".strip()
    if t:
        return f"a {t}"
    return "see the widget's documentation"


def _sub_schema(schema: Mapping[str, Any], path: Sequence[Any]) -> Mapping[str, Any]:
    """The part of ``schema`` that describes the value at ``path`` (object properties and array items)."""
    sub: Any = schema
    for p in path:
        if isinstance(p, int) or (isinstance(p, str) and p.isdigit() and "items" in sub):
            sub = sub.get("items") or {}
        else:
            props = sub.get("properties") or {}
            sub = props.get(p) or sub.get("additionalProperties") or {}
        if not isinstance(sub, Mapping):
            sub = {}
    return sub


def _describe(err: jsonschema.ValidationError, schema: Mapping[str, Any]) -> tuple[tuple[Any, ...], str]:
    """(path of the option to drop, message) of one violation; never repeats the offending value. The path is empty
    when there is nothing to drop (a missing required option)."""
    path = list(err.absolute_path)
    sub = _sub_schema(schema, path)
    prefix = ".".join(str(p) for p in path)
    if err.validator == "additionalProperties" and isinstance(err.instance, Mapping):
        names = sorted(set(err.instance) - set(sub.get("properties") or ()))
        known = ", ".join(sorted(sub.get("properties") or ())) or "none"
        where = f"{prefix}: " if prefix else ""
        return (tuple(path) + (names[0],) if names else ()), f"{where}unknown option {', '.join(names)} (known: {known})"
    if err.validator == "anyOf" and all(isinstance(a, Mapping) and set(a) == {"required"} for a in err.validator_value):
        need = " or ".join(n for a in err.validator_value for n in a["required"])
        return (), f"{prefix or 'options'}: set {need}"
    name = prefix or "options"
    hint = ""
    if isinstance(err.instance, bool) and "enum" in sub and ("off" in sub["enum"] or "on" in sub["enum"]):
        hint = ' (in YAML write "off" and "on" in quotes: unquoted they are read as false and true)'
    return tuple(path), f"{name}: {_allowed(sub)}{hint}"


def _appearance_errors(raw: Any) -> list[tuple[str, str]]:
    """(option, message) of a wrong box ``appearance`` (#92)."""
    from ttywall.render.appearance import check_appearance

    return check_appearance(raw)


def option_errors(pages: Mapping[str, Any], plugin_types: Mapping[str, str],
                  plugin_dirs: Sequence[str] = ()) -> list[tuple[str, int, tuple[Any, ...], str]]:
    """(page, box number from 1, path of the option, message) for every wrong widget option."""
    out: list[tuple[str, int, tuple[Any, ...], str]] = []
    for pname, page in pages.items():
        if not isinstance(page, Mapping):
            continue
        for i, box in enumerate(page.get("boxes") or [], 1):
            if isinstance(box, Mapping) and "appearance" in box:  # the box look (#92): path starts at "appearance"
                out.extend((str(pname), i, ("appearance", m[0]), m[1]) for m in _appearance_errors(box["appearance"]))
            if not isinstance(box, Mapping) or not isinstance(box.get("options"), Mapping):
                continue
            opts = dict(box["options"])
            if "collapse" in opts:  # the layout's own option (#161), valid on every widget
                if opts["collapse"] is not False and str(opts["collapse"]).lower() not in ("off", "auto"):
                    out.append((str(pname), i, ("collapse",), "collapse: allowed: off, auto"))
                opts.pop("collapse")
            schema = _schema_of(plugin_types, str(box.get("widget", "")), plugin_dirs)
            if schema is None:
                continue
            for err in jsonschema.Draft202012Validator(schema).iter_errors(opts):
                opt, msg = _describe(err, schema)
                out.append((str(pname), i, opt, msg))
    return out


def format_error(e: tuple[str, int, tuple[Any, ...], str], pages: Mapping[str, Any]) -> str:
    page, n, _opt, msg = e
    widget = pages[page]["boxes"][n - 1].get("widget")
    return f"page {page!r}, box {n} ({widget}): {msg}"


def plugin_types_of(plugins: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    return {str(p["id"]): str(p["type"]) for p in plugins if isinstance(p, Mapping) and "id" in p and "type" in p}


def check_pages(pages: Mapping[str, Any], plugin_types: Mapping[str, str], plugin_dirs: Sequence[str] = ()) -> list[str]:
    """Messages for a write (empty = fine)."""
    return [format_error(e, pages) for e in option_errors(pages, plugin_types, plugin_dirs)]


def clean_pages(pages: Mapping[str, Any], plugin_types: Mapping[str, str],
                plugin_dirs: Sequence[str] = ()) -> dict[str, Any]:
    """The pages with every wrong option removed (the widget then uses its default), one warning each (an unquoted
    YAML ``off``/``on``, read as a boolean, becomes the word). Pages without wrong options are returned as they are."""
    errs = option_errors(pages, plugin_types, plugin_dirs)
    if not errs:
        return dict(pages)
    out = dict(pages)
    drops: set[tuple[str, int, tuple[Any, ...]]] = set()
    for e in errs:
        msg = format_error(e, pages)
        if msg not in _warned:
            _warned.add(msg)
            log.warning("%s; the default is used", msg)
        if e[2]:
            drops.add((e[0], e[1], e[2]))
    # deepest and last first, so removing an entry of a list does not move the next one
    for page, n, path in sorted(drops, key=lambda d: (d[0], d[1], d[2]), reverse=True):
        if out[page] is pages[page]:
            out[page] = copy.deepcopy(pages[page])
        if path[0] == "appearance":  # a wrong look is dropped, the box keeps the rest
            ap = out[page]["boxes"][n - 1].get("appearance")
            if isinstance(ap, dict):
                ap.pop(path[1], None)
            else:
                out[page]["boxes"][n - 1].pop("appearance", None)
            continue
        parent: Any = out[page]["boxes"][n - 1]["options"]
        try:
            for p in path[:-1]:
                parent = parent[p]
            was = parent.pop(path[-1]) if isinstance(parent, (dict, list)) else None
        except (KeyError, IndexError, TypeError):
            continue
        word = {False: "off", True: "on"}.get(was) if isinstance(was, bool) else None
        schema = _schema_of(plugin_types, str(pages[page]["boxes"][n - 1].get("widget", "")), plugin_dirs) or {}
        if word and isinstance(parent, dict) and word in _sub_schema(schema, path).get("enum", ()):
            parent[path[-1]] = word  # YAML reads an unquoted off/on as a boolean: that is what was meant
    return out
