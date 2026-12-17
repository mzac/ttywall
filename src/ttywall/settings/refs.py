"""Where a source id is used (issue #140): page boxes and page graphics, dashboards through those pages, user rules
and per-source alert overrides. Deleting a source that is still used is refused with these references."""

from __future__ import annotations

from typing import Any

from ttywall.config import ConfigError


class SourceInUse(ConfigError):
    """The source is still referenced; ``refs`` lists where (see :func:`source_refs`)."""

    def __init__(self, sid: str, refs: list[dict[str, Any]]) -> None:
        self.sid, self.refs = sid, refs
        super().__init__(f"source {sid!r} is still used by: " + "; ".join(r["text"] for r in refs))


def _widget_source(widget: Any) -> str | None:
    return widget.partition(".")[0] if isinstance(widget, str) and "." in widget else None


def source_refs(store: Any, sid: str) -> list[dict[str, Any]]:
    """References to source ``sid`` in the store as it is now. Each: ``{"kind": page|dashboard|rule|alert,
    "id": ..., "box": ..., "text": ..., "link": ...}``."""
    out: list[dict[str, Any]] = []
    used_pages: set[str] = set()
    # a radar page without ``graphics.source`` draws the first adsb source (transport/viewers.py graphics_spec)
    adsb = [r.id for r in store.list_objects("plugins", only_enabled=True)
            if isinstance(r.doc, dict) and r.doc.get("type") == "adsb"]
    default_adsb = adsb[0] if adsb else None
    for row in store.list_objects("pages"):
        doc = row.doc if isinstance(row.doc, dict) else {}
        label = f'page "{doc.get("title") or row.id}"' if doc.get("title") and doc.get("title") != row.id else f'page "{row.id}"'
        for b in doc.get("boxes") or []:
            if isinstance(b, dict) and _widget_source(b.get("widget")) == sid:
                title = b.get("title")
                what = f'box "{title}" ({b["widget"]})' if title else f'box {b["widget"]}'
                out.append({"kind": "page", "id": row.id, "box": title or "", "widget": b["widget"],
                            "text": f"{label}, {what}", "link": "/displays#pages"})
                used_pages.add(row.id)
        g = doc.get("graphics")
        if isinstance(g, dict) and (g.get("source") or default_adsb) == sid:
            what = "graphics source" if g.get("source") else "graphics (first ADS-B source, the default)"
            out.append({"kind": "page", "id": row.id, "box": "", "widget": "graphics",
                        "text": f"{label}, {what}", "link": "/displays#pages"})
            used_pages.add(row.id)
    for row in store.list_objects("dashboards"):
        pages = row.doc.get("pages") if isinstance(row.doc, dict) else None
        via = sorted(used_pages.intersection(pages or []))
        if via:
            out.append({"kind": "dashboard", "id": row.id, "box": "", "widget": "",
                        "text": f'dashboard "{row.id}" (through page {", ".join(via)})', "link": "/displays#dashboards"})
    rules = store.get_section("rules")
    for i, r in enumerate(rules[0] if rules and isinstance(rules[0], list) else []):
        if isinstance(r, dict) and isinstance(r.get("match"), dict) and r["match"].get("source") == sid:
            out.append({"kind": "rule", "id": str(i + 1), "box": "", "widget": "",
                        "text": f"alert rule {i + 1} ({r.get('action') or 'rule'} for source {sid})", "link": "/alerts#rules"})
    prob = store.get_section("problems")
    srcs = prob[0].get("sources") if prob and isinstance(prob[0], dict) else None
    if isinstance(srcs, dict) and sid in srcs:
        out.append({"kind": "alert", "id": sid, "box": "", "widget": "",
                    "text": f"alert override for source {sid}", "link": "/alerts#overrides"})
    return out
