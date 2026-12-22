"""Built-in templates (#144, the example dashboards of #83): pages and a dashboard that name ROLES, not sources.

A template file in ``ttywall/templates/*.yaml`` holds ``roles`` (each with ``label`` and the source ``types`` that can
fill it), ``pages`` and a ``dashboard``. A string ``@role`` (or ``@role.widget``) in a page is replaced by the id of the
source chosen for that role. A box that mentions a role nobody fills is left out, a page left without such a box is
left out, and the dashboard lists the pages that remain. ``instantiate`` returns a normal settings document (``pages``
and ``dashboards``): what the user gets are ordinary editable objects, nothing refers back to the template."""
from __future__ import annotations

import re
from importlib import resources
from typing import Any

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
    return out


_CACHE: dict[str, dict[str, Any]] | None = None


def all_templates() -> dict[str, dict[str, Any]]:
    global _CACHE
    if _CACHE is None:
        _CACHE = _load_all()
    return _CACHE


def get(tid: str) -> dict[str, Any] | None:
    return all_templates().get(tid)


def _role_re(doc: dict[str, Any]) -> re.Pattern[str]:
    return re.compile(r"@(" + "|".join(sorted(map(re.escape, doc["roles"]), key=len, reverse=True)) + r")(?![A-Za-z0-9_])")


def _strings(o: Any):
    if isinstance(o, str):
        yield o
    elif isinstance(o, list):
        for x in o:
            yield from _strings(x)
    elif isinstance(o, dict):
        for x in o.values():
            yield from _strings(x)


def _fill(o: Any, rx: re.Pattern[str], roles: dict[str, str]) -> Any:
    if isinstance(o, str):
        return rx.sub(lambda m: roles[m.group(1)], o)
    if isinstance(o, list):
        return [_fill(x, rx, roles) for x in o]
    if isinstance(o, dict):
        return {k: _fill(v, rx, roles) for k, v in o.items()}
    return o


def instantiate(doc: dict[str, Any], roles: dict[str, str], prefix: str | None = None) -> dict[str, Any]:
    """The ``pages``/``dashboards`` document for the chosen roles (role -> source id; leave a role out to skip it)."""
    unknown = set(roles) - set(doc["roles"])
    if unknown:
        raise TemplateError(f"unknown role {sorted(unknown)[0]!r}", "roles")
    roles = {r: s for r, s in roles.items() if s}
    if not roles:
        raise TemplateError("pick a source for at least one role", "roles")
    prefix = prefix or str(doc.get("prefix") or doc["id"])
    if not NAME_RE.match(prefix):
        raise TemplateError("name: letters, digits, '-' and '_' (at most 64)", "prefix")
    longest = max((len(k) for k in doc["pages"]), default=0)
    if len(prefix) + 1 + longest > 64:   # page names follow the same rule as any page id (at most 64)
        raise TemplateError(f"name: at most {63 - longest} characters for this template", "prefix")
    rx = _role_re(doc)
    pages: dict[str, Any] = {}
    for key, page in doc["pages"].items():
        boxes = []
        used = False
        for box in page["boxes"]:
            need = {m.group(1) for s in _strings(box) for m in rx.finditer(s)}
            if need - set(roles):
                continue   # a role nobody fills: the box is left out
            used = used or bool(need)
            boxes.append(_fill(box, rx, roles))
        if boxes and used:
            pages[f"{prefix}-{key}"] = {**{k: v for k, v in page.items() if k != "boxes"}, "boxes": boxes}
    if not pages:
        raise TemplateError("none of the chosen sources fits a page of this template", "roles")
    dash = {**doc.get("dashboard", {}), "pages": list(pages)}
    dash.setdefault("title", str(doc["title"]))
    return {"pages": pages, "dashboards": {prefix: dash}}
