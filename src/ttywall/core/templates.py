"""Built-in templates (#144, the example dashboards of #83): pages and a dashboard that name ROLES, not sources.

A template file in ``ttywall/templates/*.yaml`` holds ``roles`` (each with ``label`` and the source ``types`` that can
fill it; ``kind: entity`` roles are one sensor of such a source), ``pages`` and a ``dashboard``. A string ``@role`` (or ``@role.widget``) in a page is replaced by the id of the
source chosen for that role. A box that mentions a role nobody fills is left out, a page left without such a box is
left out, and the dashboard lists the pages that remain. ``@a|b`` takes the first filled role; a box, list entry or
page may say ``needs``, ``unless`` or ``if_config``; boxes of one ``flex`` group share their row. ``instantiate`` returns a normal settings document (``pages``
and ``dashboards``): what the user gets are ordinary editable objects, nothing refers back to the template."""
from __future__ import annotations

import re
from importlib import resources
from typing import Any, Mapping

from ttywall.core import yamlload

NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class TemplateError(ValueError):
    """The roles or the name given do not fit the template (``field`` names the offender)."""

    def __init__(self, msg: str, field: str | None = None) -> None:
        super().__init__(msg)
        self.field = field


def _load_all() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for f in sorted(resources.files("ttywall").joinpath("templates").iterdir(), key=lambda p: p.name):
        if f.name.endswith(".yaml"):
            doc = yamlload.load(f.read_text(encoding="utf-8"))
            out[str(doc["id"])] = doc
    # the dialog offers the first one: ``order`` (default 0) keeps the weather templates in front
    return dict(sorted(out.items(), key=lambda kv: kv[1].get("order", 0)))


_CACHE: dict[str, dict[str, Any]] | None = None


def all_templates() -> dict[str, dict[str, Any]]:
    global _CACHE
    if _CACHE is None:
        _CACHE = _load_all()
    return _CACHE


def get(tid: str) -> dict[str, Any] | None:
    return all_templates().get(tid)


def _role_re(doc: dict[str, Any]) -> re.Pattern[str]:
    name = "(?:" + "|".join(sorted(map(re.escape, doc["roles"]), key=len, reverse=True)) + ")"
    return re.compile(rf"@({name}(?:\|{name})*)(?![A-Za-z0-9_])(\.(?:fact|unit)(?![A-Za-z0-9_]))?")


def is_entity(spec: dict[str, Any]) -> bool:
    """A role filled by one entity of a source (``<source id>/<entity id>``), not by a source."""
    return spec.get("kind") == "entity"


ENTITY_RE = re.compile(r"^([A-Za-z0-9_-]{1,64})/(sensor\.[a-z0-9_]{1,200})$")


def _strings(o: Any):
    if isinstance(o, str):
        yield o
    elif isinstance(o, list):
        for x in o:
            yield from _strings(x)
    elif isinstance(o, dict):
        for x in o.values():
            yield from _strings(x)


class _Fill:
    """The chosen roles applied to a template's strings. ``@a|b`` takes the first of the roles that is filled; for an
    entity role ``@a`` is the source id, ``@a.fact`` and ``@a.unit`` the entity's facts."""

    def __init__(self, doc: dict[str, Any], roles: dict[str, str], configs: Mapping[str, Mapping[str, Any]]) -> None:
        self.doc, self.roles, self.configs = doc, roles, configs
        self.rx = _role_re(doc)

    def _first(self, alternatives: str) -> str | None:
        return next((r for r in alternatives.split("|") if r in self.roles), None)

    def mentions(self, o: Any) -> bool:
        return any(self.rx.search(s) for s in _strings(o))

    def resolvable(self, o: Any) -> bool:
        return all(self._first(m.group(1)) for s in _strings(o) for m in self.rx.finditer(s))

    def text(self, s: str) -> str:
        def one(m: re.Match[str]) -> str:
            role = self._first(m.group(1))
            assert role is not None
            value, suffix = self.roles[role], m.group(2) or ""
            if not is_entity(self.doc["roles"][role]):
                return value + suffix
            sid, _, eid = value.partition("/")
            return {"": sid, ".fact": f"entity/{eid}/value", ".unit": f"entity/{eid}/unit"}[suffix]
        return self.rx.sub(one, s)

    def wanted(self, o: Mapping[str, Any]) -> bool:
        """The conditions a box or list entry names: ``needs`` (all filled), ``unless`` (none filled) and
        ``if_config`` ([role, option]: the option of the chosen source is on)."""
        if any(r not in self.roles for r in o.get("needs", ())) or any(r in self.roles for r in o.get("unless", ())):
            return False
        cond = o.get("if_config")
        return not cond or bool(self.configs.get(self.roles.get(cond[0], ""), {}).get(cond[1]))

    def value(self, o: Any) -> Any:
        """``o`` filled; a list entry that does not apply is dropped. ``None``: nothing is left of it."""
        if isinstance(o, str):
            return self.text(o) if self.resolvable(o) else None
        if isinstance(o, dict):
            out = {k: self.value(v) for k, v in o.items() if k not in _CONDITIONS}
            return None if any(v is None and o[k] is not None for k, v in out.items()) else out
        if isinstance(o, list):
            out = [self.value(x) for x in o if not isinstance(x, dict) or self.wanted(x)]
            out = [x for x in out if x is not None]
            return out if out or not o else None
        return o


_CONDITIONS = ("needs", "unless", "if_config", "flex")


def _flex(template: list[dict[str, Any]], kept: list[tuple[str | None, dict[str, Any]]]) -> None:
    """Boxes of one ``flex`` group share the width the group has in the template, so a box left out leaves no hole."""
    for group in {g for g, _ in kept if g}:
        cells = [b["at"] for b in template if b.get("flex") == group]
        left = min(a[0] for a in cells)
        span = max(a[0] + a[2] for a in cells) - left
        boxes = [b for g, b in kept if g == group]
        for i, b in enumerate(boxes):
            a, z = left + span * i // len(boxes), left + span * (i + 1) // len(boxes)
            b["at"] = [a, b["at"][1], z - a, b["at"][3]]


def instantiate(doc: dict[str, Any], roles: dict[str, str], prefix: str | None = None,
                configs: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """The ``pages``/``dashboards`` document for the chosen roles (role -> source id, or ``source/entity`` for an
    entity role; leave a role out to skip it). ``configs`` are the sources' options (source id -> options)."""
    unknown = set(roles) - set(doc["roles"])
    if unknown:
        raise TemplateError(f"unknown role {sorted(unknown)[0]!r}", "roles")
    roles = {r: s for r, s in roles.items() if s}
    if not roles:
        raise TemplateError("pick a source for at least one role", "roles")
    for r, value in roles.items():
        if is_entity(doc["roles"][r]) and not ENTITY_RE.match(value):
            raise TemplateError(f"{r}: write <source id>/sensor.<name>", f"roles.{r}")
    prefix = prefix or str(doc.get("prefix") or doc["id"])
    if not NAME_RE.match(prefix):
        raise TemplateError("name: letters, digits, '-' and '_' (at most 64)", "prefix")
    longest = max((len(k) for k in doc["pages"]), default=0)
    if len(prefix) + 1 + longest > 64:   # page names follow the same rule as any page id (at most 64)
        raise TemplateError(f"name: at most {63 - longest} characters for this template", "prefix")
    fill = _Fill(doc, roles, configs or {})
    pages: dict[str, Any] = {}
    for key, page in doc["pages"].items():
        if not fill.wanted(page):
            continue
        graphics = page.get("graphics")
        if graphics is not None:
            if not fill.resolvable(graphics.get("source", "")):
                continue   # the picture has nothing to show
            graphics = {k: fill.value(v) for k, v in graphics.items() if fill.resolvable(v)}
        kept: list[tuple[str | None, dict[str, Any]]] = []
        used = graphics is not None and fill.mentions(page["graphics"])
        for box in page["boxes"]:
            if not fill.wanted(box):
                continue
            out = fill.value(box)
            if out is None:
                continue   # a role nobody fills: the box is left out
            used = used or fill.mentions(box)
            kept.append((box.get("flex"), out))
        if kept and used:
            _flex(page["boxes"], kept)
            extra = {k: v for k, v in page.items() if k not in ("boxes", "graphics", *_CONDITIONS)}
            if graphics is not None:
                extra["graphics"] = graphics
            pages[f"{prefix}-{key}"] = {**extra, "boxes": [b for _, b in kept]}
    if not pages:
        raise TemplateError("none of the chosen sources fits a page of this template", "roles")
    dash = {**doc.get("dashboard", {}), "pages": list(pages)}
    dash.setdefault("title", str(doc["title"]))
    return {"pages": pages, "dashboards": {prefix: dash}}
