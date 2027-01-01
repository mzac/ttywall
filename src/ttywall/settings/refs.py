"""Where a source id is used (issue #140): page boxes and page graphics, dashboards through those pages, user rules
and per-source alert overrides. Deleting a source that is still used is refused with these references."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from ttywall.core.pictures import PICTURE_SOURCE
from ttywall.core import pagescenes
from ttywall.config import ConfigError
from ttywall.core.wxkinds import WX_KINDS


class SourceInUse(ConfigError):
    """The source is still referenced; ``refs`` lists where (see :func:`source_refs`)."""

    def __init__(self, sid: str, refs: list[dict[str, Any]]) -> None:
        self.sid, self.refs = sid, refs
        super().__init__(f"source {sid!r} is still used by: " + "; ".join(r["text"] for r in refs))


# Links into the web interface. Relative, without a leading slash (every page is one level below the application root),
# so that they stay inside a path prefix (Home Assistant ingress, a reverse proxy sub-path). All of them are made here.
DASHBOARDS_LINK = "pages#dashboards"
RULES_LINK = "alerts#rules"
OVERRIDES_LINK = "alerts#overrides"


def page_link(page_id: str, box: int | None = None) -> str:
    """Opens page ``page_id`` in the page editor, at box number ``box`` (from 1) if given."""
    at = f"&box={box}" if box is not None else ""
    return f"pages?page={quote(page_id, safe='')}{at}#pages"


def _widget_source(widget: Any) -> str | None:
    return widget.partition(".")[0] if isinstance(widget, str) and "." in widget else None


def _value_sources(options: Any) -> set[str]:
    """Sources a core ``value`` box reads (render/valuewidget.py ``shown_sources``)."""
    if not isinstance(options, dict):
        return set()
    top = str(options.get("source") or "")
    specs = options.get("values") if isinstance(options.get("values"), list) else [options]
    return {s for s in (str((v.get("source") if isinstance(v, dict) else None) or top) for v in specs) if s}


def box_sources(box: Any) -> set[str]:
    """The source ids a page box names: the part before the dot of ``<source>.<widget>``, or what a ``value`` box reads."""
    if not isinstance(box, dict):
        return set()
    if box.get("widget") == "value":
        return _value_sources(box.get("options"))
    if box.get("widget") == "machines":
        from ttywall.render.machinesmodel import row_sources

        return row_sources(box.get("options"))
    if box.get("widget") in ("wind", "trend", "suntimes", "forecast", "history", *WX_KINDS):
        from ttywall.render.weatherwidgets import shown_sources

        return shown_sources(box["widget"], box.get("options") if isinstance(box.get("options"), dict) else None)
    if box.get("widget") == "template":
        from ttywall.core.template import referenced_sources

        o = box.get("options")
        return referenced_sources(o.get("text")) if isinstance(o, dict) and isinstance(o.get("text"), str) else set()
    if box.get("widget") in ("strip", "timeline", "sla", "backups"):
        o = box.get("options")
        raw = o.get("sources") if isinstance(o, dict) and isinstance(o.get("sources"), list) else []
        return {x for x in ((s.get("source") if isinstance(s, dict) else s) for s in raw) if isinstance(x, str) and x}
    sid = _widget_source(box.get("widget"))
    return {sid} if sid else set()


def camera_sources(graphics: Any) -> set[str]:
    """Sources of the cameras a camera page lists (``"<source>/<camera>"`` or a mapping with ``source``)."""
    out: set[str] = set()
    if isinstance(graphics, dict) and isinstance(graphics.get("cameras"), list):
        for c in graphics["cameras"]:
            sid = (str(c.get("source") or "") or str(c.get("camera") or "").partition("/")[0]) if isinstance(c, dict) \
                else str(c).partition("/")[0] if isinstance(c, str) and "/" in c else ""
            if sid:
                out.add(sid)
    return out


def _page_label(row: Any, doc: dict[str, Any]) -> str:
    return f'page "{doc.get("title") or row.id}"' if doc.get("title") and doc.get("title") != row.id else f'page "{row.id}"'


def _box_ref(row: Any, doc: dict[str, Any], i: int, b: dict[str, Any], sid: str) -> dict[str, Any]:
    title = b.get("title")
    what = f'box "{title}" ({b["widget"]})' if title else f'box {b["widget"]}'
    locked = bool(getattr(row, "locked", False))  # a page of the configuration file: only the file can change it
    return {"kind": "page", "id": row.id, "box": title or "", "box_index": i, "widget": b["widget"], "source": sid,
            "text": f"{_page_label(row, doc)}, {what}" + (" (page managed by the configuration file)" if locked else ""),
            "link": page_link(row.id, i + 1), "removable": not locked}


def missing_source_boxes(store: Any) -> list[dict[str, Any]]:
    """Page boxes (and camera entries) that name a source which does not exist at all (deleted with force, by a file
    that went away, or by an import): ``source_refs`` entries with ``source`` set to the missing id."""
    from ttywall.config import BUILTIN_SELF, builtin_self_wanted

    rows = store.list_objects("plugins")
    have = {r.id for r in rows}
    gen = store.get_section("general")
    if builtin_self_wanted(gen[0] if gen and isinstance(gen[0], dict) else None,
                           [{"id": r.id, "type": (r.doc or {}).get("type") if isinstance(r.doc, dict) else None} for r in rows]):
        have.add(BUILTIN_SELF["id"])  # #445
    out: list[dict[str, Any]] = []
    for row in store.list_objects("pages"):
        doc = row.doc if isinstance(row.doc, dict) else {}
        for i, b in enumerate(doc.get("boxes") or []):
            for sid in sorted(box_sources(b) - have):
                out.append(_box_ref(row, doc, i, b, sid))
        g = doc.get("graphics")
        miss = _page_sources(g) | camera_sources(g)
        for sid in sorted(miss - have - {PICTURE_SOURCE}):   # uploaded pictures are no configured source
            out.append({"kind": "page", "id": row.id, "box": "", "box_index": None, "widget": "graphics", "source": sid,
                        "text": f"{_page_label(row, doc)}, graphics", "link": page_link(row.id),
                        "removable": False})
    return out


def _page_sources(g: Any) -> set[str]:
    """The sources a graphics option names: ``source`` and, for a source page, its companions (#800)."""
    if not isinstance(g, dict):
        return set()
    return pagescenes.sources_of(g)


def source_refs(store: Any, sid: str) -> list[dict[str, Any]]:
    """References to source ``sid`` in the store as it is now. Each: ``{"kind": page|dashboard|rule|alert,
    "id": ..., "box": ..., "text": ..., "link": ..., "removable": bool}``; ``removable`` is true for page boxes of ``ui`` pages
    (and for dashboards that name only such pages): ``remove_boxes`` takes them away. Schedules, MQTT entities and the problem
    filters hold no source id except the user rules and the per-source alert overrides listed here."""
    out: list[dict[str, Any]] = []
    used_pages: set[str] = set()
    blocked_pages: set[str] = set()
    # a radar page without ``graphics.source`` draws the first adsb source (transport/viewers.py graphics_spec)
    adsb = [r.id for r in store.list_objects("plugins", only_enabled=True)
            if isinstance(r.doc, dict) and r.doc.get("type") == "adsb"]
    default_adsb = adsb[0] if adsb else None
    for row in store.list_objects("pages"):
        doc = row.doc if isinstance(row.doc, dict) else {}
        label = _page_label(row, doc)
        for i, b in enumerate(doc.get("boxes") or []):
            if sid in box_sources(b):
                out.append(_box_ref(row, doc, i, b, sid))
                used_pages.add(row.id)
                if row.locked:
                    blocked_pages.add(row.id)
        g = doc.get("graphics")
        link = page_link(row.id)
        if isinstance(g, dict) and (g.get("source") or default_adsb) == sid:
            what = "graphics source" if g.get("source") else "graphics (first ADS-B source, the default)"
            out.append({"kind": "page", "id": row.id, "box": "", "box_index": None, "widget": "graphics", "source": sid,
                        "text": f"{label}, {what}", "link": link, "removable": False})
            used_pages.add(row.id)
            blocked_pages.add(row.id)
        elif sid in _page_sources(g):
            out.append({"kind": "page", "id": row.id, "box": "", "box_index": None, "widget": "graphics", "source": sid,
                        "text": f"{label}, graphics companion source", "link": link, "removable": False})
            used_pages.add(row.id)
            blocked_pages.add(row.id)
        if sid in camera_sources(g):
            out.append({"kind": "page", "id": row.id, "box": "", "box_index": None, "widget": "graphics", "source": sid,
                        "text": f"{label}, camera of this source", "link": link, "removable": False})
            used_pages.add(row.id)
            blocked_pages.add(row.id)
    for row in store.list_objects("dashboards"):
        pages = row.doc.get("pages") if isinstance(row.doc, dict) else None
        via = sorted(used_pages.intersection(pages or []))
        if via:
            out.append({"kind": "dashboard", "id": row.id, "box": "", "widget": "", "source": sid,
                        "text": f'dashboard "{row.id}" (through page {", ".join(via)})', "link": DASHBOARDS_LINK,
                        "removable": not blocked_pages.intersection(via)})
    rules = store.get_section("rules")
    for i, r in enumerate(rules[0] if rules and isinstance(rules[0], list) else []):
        if isinstance(r, dict) and isinstance(r.get("match"), dict) and r["match"].get("source") == sid:
            out.append({"kind": "rule", "id": str(i + 1), "box": "", "widget": "", "source": sid, "removable": False,
                        "text": f"alert rule {i + 1} ({r.get('action') or 'rule'} for source {sid})", "link": RULES_LINK})
    prob = store.get_section("problems")
    srcs = prob[0].get("sources") if prob and isinstance(prob[0], dict) else None
    if isinstance(srcs, dict) and sid in srcs:
        out.append({"kind": "alert", "id": sid, "box": "", "widget": "", "source": sid, "removable": False,
                    "text": f"alert override for source {sid}", "link": OVERRIDES_LINK})
    return out
