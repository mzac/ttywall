"""External plugins (docs/plugins/exec.md, docs/plugins/http_snapshot.md): the snapshot a program or an endpoint
sends, checked as untrusted input, and the generic ``table`` widget that shows its items.

The wire format is one JSON object with the fields of :class:`~ttywall.core.state.Snapshot`
(``items``, ``facts``, ``partial``, ``removed``, ``series``); each item has the fields of
:class:`~ttywall.core.state.Item`. :func:`snapshot_schema` generates its JSON Schema from the dataclasses
(``docs/snapshot.schema.json``, kept in sync by a test); :func:`parse_snapshot` enforces it with limits.
"""

from __future__ import annotations

import collections.abc
import dataclasses
import math
import types
import typing
from typing import Any, Mapping

from ttywall.core.severity import Severity
from ttywall.core.state import Item, Series, Snapshot, SourceView
from ttywall.plugin_api import Canvas, Column, SizeHints, TermProfile
from ttywall.plugins._common import C_GREY, SEV_FG, SEV_WORD, Cell, ProblemsWidget, draw_table, notice

MAX_ITEMS = 500
MAX_FACTS = 500
MAX_REMOVED = 500
MAX_LABELS = 16
MAX_SERIES = 16
MAX_POINTS = 2000
MAX_LIST = 2000          # numbers in one list fact
MAX_KEY = 128            # item keys, fact keys, label names: refused when longer (cutting would merge keys)
MAX_TITLE = 120
MAX_DETAIL = 240
MAX_LABEL_VALUE = 64
MAX_TEXT_FACT = 240
MAX_LINE = 1024 * 1024   # one snapshot, in bytes
SEVERITIES = [s.name.lower() for s in Severity]


def clean_text(value: Any, limit: int) -> str:
    """Printable characters only (anything else becomes a space), single line, cut at ``limit``."""
    text = value if isinstance(value, str) else str(value)
    return "".join(c if c.isprintable() else " " for c in text[: limit * 2]).strip()[:limit]


def _number(v: Any) -> bool:
    """A finite JSON number that fits a float (a huge integer would raise OverflowError further on)."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    try:
        return math.isfinite(float(v))
    except OverflowError:
        return False


def _key(v: Any, where: str) -> str:
    if not isinstance(v, str) or not v or len(v) > MAX_KEY or not v.isprintable():
        raise ValueError(f"{where}: needs a printable text of 1 to {MAX_KEY} characters")
    return v


def _only(obj: Mapping[str, Any], allowed: set[str], where: str) -> None:
    extra = sorted(k for k in obj if k not in allowed)
    if extra:
        raise ValueError(f"{where}: unknown field {clean_text(extra[0], 40)!r}")


def parse_item(raw: Any, n: int) -> Item:
    where = f"item {n}"
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: must be an object")
    _only(raw, {f.name for f in dataclasses.fields(Item)}, where)
    key = _key(raw.get("key"), f"{where} key")
    title = raw.get("title", key)
    if not isinstance(title, str):
        raise ValueError(f"{where}: title must be text")
    detail = raw.get("detail", "")
    if not isinstance(detail, str):
        raise ValueError(f"{where}: detail must be text")
    try:
        sev = Severity.parse(raw.get("severity", "ok"))
    except ValueError:
        raise ValueError(f"{where}: severity must be one of {', '.join(SEVERITIES)}") from None
    since = raw.get("since")
    if since is not None and (not _number(since) or since < 0):
        raise ValueError(f"{where}: since must be epoch seconds or null")
    ack = raw.get("upstream_ack", False)
    if not isinstance(ack, bool):
        raise ValueError(f"{where}: upstream_ack must be true or false")
    labels = raw.get("labels") or {}
    if not isinstance(labels, dict) or len(labels) > MAX_LABELS:
        raise ValueError(f"{where}: labels must be an object of at most {MAX_LABELS} entries")
    clean: dict[str, str] = {}
    for k, v in labels.items():
        if not isinstance(v, str) or not _valid_key(k):
            raise ValueError(f"{where}: labels are text to text (names up to {MAX_KEY} printable characters)")
        clean[k] = clean_text(v, MAX_LABEL_VALUE)
    return Item(key, clean_text(title, MAX_TITLE) or key[:MAX_TITLE], sev, clean_text(detail, MAX_DETAIL),
                float(since) if since is not None else None, ack, clean)


def _valid_key(k: Any) -> bool:
    return isinstance(k, str) and 0 < len(k) <= MAX_KEY and k.isprintable()


def parse_series(raw: Any, n: int) -> Series:
    where = f"series {n}"
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: must be an object")
    _only(raw, {f.name for f in dataclasses.fields(Series)}, where)
    name = _key(raw.get("name"), f"{where} name")
    pts = raw.get("points", [])
    if not isinstance(pts, list) or len(pts) > MAX_POINTS:
        raise ValueError(f"{where}: points must be a list of at most {MAX_POINTS} [time, value] pairs")
    out = []
    for p in pts:
        if not (isinstance(p, list) and len(p) == 2 and _number(p[0]) and _number(p[1])):
            raise ValueError(f"{where}: a point is [epoch seconds, number]")
        out.append((float(p[0]), float(p[1])))
    return Series(name, clean_text(raw.get("unit", ""), 16), tuple(out))


def parse_snapshot(doc: Any) -> Snapshot:
    """A snapshot from decoded JSON. Raises ``ValueError`` (no value is quoted, only where the problem is)."""
    if not isinstance(doc, dict):
        raise ValueError("a snapshot is a JSON object")
    _only(doc, {f.name for f in dataclasses.fields(Snapshot)}, "snapshot")
    raw_items = doc.get("items", [])
    if not isinstance(raw_items, list) or len(raw_items) > MAX_ITEMS:
        raise ValueError(f"items: must be a list of at most {MAX_ITEMS}")
    items = [parse_item(r, n) for n, r in enumerate(raw_items, 1)]
    seen: set[str] = set()
    for i in items:
        if i.key in seen:
            raise ValueError(f"items: the key {clean_text(i.key, 40)!r} is used twice")
        seen.add(i.key)
    raw_facts = doc.get("facts") or {}
    if not isinstance(raw_facts, dict) or len(raw_facts) > MAX_FACTS:
        raise ValueError(f"facts: must be an object of at most {MAX_FACTS} entries")
    facts: dict[str, Any] = {}
    for k, v in raw_facts.items():
        if not _valid_key(k):
            raise ValueError(f"facts: names are printable text of 1 to {MAX_KEY} characters")
        if isinstance(v, bool) or _number(v):
            facts[k] = v
        elif isinstance(v, str):
            facts[k] = clean_text(v, MAX_TEXT_FACT)
        elif isinstance(v, list) and len(v) <= MAX_LIST and all(_number(x) for x in v):
            facts[k] = list(v)
        else:
            raise ValueError(f"facts: {clean_text(k, 40)!r} must be a number, text or a list of numbers")
    partial = doc.get("partial", False)
    if not isinstance(partial, bool):
        raise ValueError("partial: must be true or false")
    removed = doc.get("removed", [])
    if not isinstance(removed, list) or len(removed) > MAX_REMOVED:
        raise ValueError(f"removed: must be a list of at most {MAX_REMOVED} keys")
    removed = [_key(r, "removed") for r in removed]
    raw_series = doc.get("series", [])
    if not isinstance(raw_series, list) or len(raw_series) > MAX_SERIES:
        raise ValueError(f"series: must be a list of at most {MAX_SERIES}")
    series = [parse_series(s, n) for n, s in enumerate(raw_series, 1)]
    return Snapshot(items=tuple(items), facts=facts, partial=partial, removed=tuple(removed), series=tuple(series))


# ---- the JSON Schema, generated from the dataclasses ---------------------------------------------------------------

# what the code limits above say about a field; the field list, types and defaults come from the dataclasses
_FIELD_DOC: dict[tuple[str, str], dict[str, Any]] = {
    ("Item", "key"): {"description": "Stable, unique in the source: \"<kind>/<object>\". Never cut.", "minLength": 1,
                      "maxLength": MAX_KEY},
    ("Item", "title"): {"description": f"One line; cut at {MAX_TITLE} characters. Default: the key."},
    ("Item", "severity"): {"enum": SEVERITIES, "description": "Warn, crit and unknown are problems."},
    ("Item", "detail"): {"description": f"One line; cut at {MAX_DETAIL} characters."},
    ("Item", "since"): {"description": "Epoch seconds when it entered this severity; null: the first sighting."},
    ("Item", "upstream_ack"): {"description": "True when the source says it is acknowledged: shown, never flashes."},
    ("Item", "labels"): {"description": f"Text to text, at most {MAX_LABELS}; values cut at {MAX_LABEL_VALUE}.",
                         "maxProperties": MAX_LABELS},
    ("Snapshot", "items"): {"maxItems": MAX_ITEMS, "description": "Keys must be unique."},
    ("Snapshot", "facts"): {"maxProperties": MAX_FACTS,
                            "description": "Values for widgets: a number, text (cut at "
                                           f"{MAX_TEXT_FACT}), true/false or a list of numbers (at most {MAX_LIST}). "
                                           "credit, licence and credit_required name the data's provider."},
    ("Snapshot", "partial"): {"description": "false: replaces everything this source holds; true: merges by key."},
    ("Snapshot", "removed"): {"maxItems": MAX_REMOVED, "description": "Item keys to delete (with partial)."},
    ("Snapshot", "series"): {"maxItems": MAX_SERIES, "description": "Time series for graph widgets."},
    ("Series", "name"): {"minLength": 1, "maxLength": MAX_KEY},
    ("Series", "unit"): {"maxLength": 16},
    ("Series", "points"): {"maxItems": MAX_POINTS, "description": "[epoch seconds, value] in time order."},
}


def _type_schema(tp: Any) -> dict[str, Any]:
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if tp is str:
        return {"type": "string"}
    if tp is bool:
        return {"type": "boolean"}
    if tp is float:
        return {"type": "number"}
    if tp is Severity:
        return {"type": "string"}
    if origin in (typing.Union, types.UnionType):
        subs = [a for a in args if a is not type(None)]
        s = _type_schema(subs[0])
        return {**s, "type": [s["type"], "null"]} if len(subs) == 1 and "type" in s else {"anyOf": [_type_schema(a) for a in subs]}
    if origin in (collections.abc.Mapping, dict):
        if args and args[1] is str:
            return {"type": "object", "additionalProperties": {"type": "string"}}
        return {"type": "object", "additionalProperties": {"anyOf": [
            {"type": "number"}, {"type": "boolean"}, {"type": "string"}, {"type": "array", "items": {"type": "number"}, "maxItems": MAX_LIST}]}}
    if origin is tuple:
        if len(args) == 2 and args[1] is Ellipsis:
            inner = args[0]
            if dataclasses.is_dataclass(inner):
                return {"type": "array", "items": {"$ref": f"#/$defs/{inner.__name__}"}}
            return {"type": "array", "items": _type_schema(inner)}
        return {"type": "array", "prefixItems": [_type_schema(a) for a in args], "minItems": len(args),
                "maxItems": len(args)}
    raise TypeError(f"no schema for {tp!r}")  # a new field type: teach this function, the test points here


def _class_schema(cls: type, required: tuple[str, ...]) -> dict[str, Any]:
    hints = typing.get_type_hints(cls)
    props: dict[str, Any] = {}
    for f in dataclasses.fields(cls):
        s = _type_schema(hints[f.name])
        s.update(_FIELD_DOC.get((cls.__name__, f.name), {}))
        if f.name == "severity":
            s = {**s, "default": "ok"}
        elif f.default is not dataclasses.MISSING and f.default is not None and not isinstance(f.default, tuple):
            s["default"] = f.default
        props[f.name] = s
    out: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": props}
    if required:
        out["required"] = list(required)
    return out


def snapshot_schema() -> dict[str, Any]:
    """JSON Schema (draft 2020-12) of the snapshot an external plugin sends, built from the dataclasses."""
    schema = _class_schema(Snapshot, ())
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "https://github.com/mzac/ttywall/blob/main/docs/snapshot.schema.json",
        "title": "ttywall snapshot",
        "description": "One snapshot of an external plugin (type exec: one per line of stdout; type http_snapshot: "
                       "the answer body). Text is cut and reduced to printable characters; counts over the limits "
                       "are refused. Generated from ttywall.core.state by ttywall.plugins._snapshot.snapshot_schema.",
        **schema,
        "$defs": {"Item": _class_schema(Item, ("key",)), "Series": _class_schema(Series, ("name",))},
    }


# ---- the table widget ----------------------------------------------------------------------------------------------


class TableWidget:
    """Every item of the source: state, title, detail and chosen labels. Options: ``max``, ``problems_only``,
    ``labels`` (label names shown as extra columns)."""

    options_schema = {"type": "object", "additionalProperties": False, "properties": {
        "max": {"type": "integer", "minimum": 1, "maximum": 500, "title": "Most rows"},
        "problems_only": {"type": "boolean", "default": False, "title": "Only warn, crit and unknown"},
        "labels": {"type": "array", "items": {"type": "string"}, "maxItems": 4, "title": "Label columns",
                   "description": "Item labels shown as extra columns"}}}

    def __init__(self, options: Mapping[str, Any] | None = None) -> None:
        o = options or {}
        self.max = int(o["max"]) if o.get("max") else None
        self.problems_only = bool(o.get("problems_only"))
        self.labels = [str(x) for x in (o.get("labels") or [])][:4]

    def render(self, view: SourceView, canvas: Canvas, caps: TermProfile) -> None:
        items = [i for i in view.items if not self.problems_only or i.severity >= Severity.WARN]
        if not items:
            notice(canvas, view, "no problems" if self.problems_only and view.items else "no data")
            return
        items.sort(key=lambda i: (-int(i.severity), i.title.lower()))
        if self.max:
            items = items[: self.max]
        cols = [Column("STATE", 4, 10), Column("NAME", 8, 9), Column("DETAIL", 8, 5)]
        cols += [Column(n.upper()[:12], 4, 4) for n in self.labels]
        rows = []
        for i in items:
            fg = SEV_FG.get(i.severity, C_GREY)
            word = SEV_WORD[i.severity] + ("*" if i.upstream_ack else "")
            rows.append([Cell(word, fg, i.severity >= Severity.WARN), i.title, Cell(i.detail, fg if i.severity >= Severity.WARN else C_GREY)]
                        + [i.labels.get(n, "") for n in self.labels])
        draw_table(canvas, cols, rows)


TableWidget.size_hints = SizeHints((32, 8), (100, 24), None, "both")
WIDGETS = {"table": TableWidget, "problems": ProblemsWidget}
