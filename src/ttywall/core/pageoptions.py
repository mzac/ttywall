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


def _describe(err: jsonschema.ValidationError, schema: Mapping[str, Any]) -> tuple[str, str]:
    """(option name, message) of one violation; never repeats the offending value."""
    path = [str(p) for p in err.absolute_path]
    if err.validator == "additionalProperties" and not path:
        names = sorted(set(err.instance) - set(schema.get("properties") or ()))  # type: ignore[arg-type]
        known = ", ".join(sorted(schema.get("properties") or ())) or "none"
        return (names[0] if names else ""), f"unknown option {', '.join(names)} (known: {known})"
    sub: Any = schema
    for p in path:
        props = sub.get("properties") or {}
        sub = props.get(p) or sub.get("additionalProperties") or {}
        if not isinstance(sub, Mapping):
            sub = {}
    name = ".".join(path) or "options"
    hint = ""
    if isinstance(err.instance, bool) and "enum" in sub and ("off" in sub["enum"] or "on" in sub["enum"]):
        hint = ' (in YAML write "off" and "on" in quotes: unquoted they are read as false and true)'
    return (path[0] if path else ""), f"{name}: {_allowed(sub)}{hint}"


def option_errors(pages: Mapping[str, Any], plugin_types: Mapping[str, str],
                  plugin_dirs: Sequence[str] = ()) -> list[tuple[str, int, str, str]]:
    """(page, box number from 1, option, message) for every wrong widget option."""
    out: list[tuple[str, int, str, str]] = []
    for pname, page in pages.items():
        if not isinstance(page, Mapping):
            continue
        for i, box in enumerate(page.get("boxes") or [], 1):
            if not isinstance(box, Mapping) or not isinstance(box.get("options"), Mapping):
                continue
            schema = _schema_of(plugin_types, str(box.get("widget", "")), plugin_dirs)
            if schema is None:
                continue
            for err in jsonschema.Draft202012Validator(schema).iter_errors(dict(box["options"])):
                opt, msg = _describe(err, schema)
                out.append((str(pname), i, opt, msg))
    return out


def format_error(e: tuple[str, int, str, str], pages: Mapping[str, Any]) -> str:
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
    for e in errs:
        msg = format_error(e, pages)
        if msg not in _warned:
            _warned.add(msg)
            log.warning("%s; the default is used", msg)
        page, n, opt, _ = e
        if out[page] is pages[page]:
            out[page] = copy.deepcopy(pages[page])
        opts = out[page]["boxes"][n - 1]["options"]
        was = opts.pop(opt, None)
        word = {False: "off", True: "on"}.get(was) if isinstance(was, bool) else None
        schema = _schema_of(plugin_types, str(pages[page]["boxes"][n - 1].get("widget", "")), plugin_dirs) or {}
        if word and word in ((schema.get("properties") or {}).get(opt) or {}).get("enum", ()):
            opts[opt] = word  # YAML reads an unquoted off/on as a boolean: that is what was meant
    return out
