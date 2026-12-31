"""The text version of a photo page (text displays, the web mirror, /view): one line with the position, never a
picture, a caption or an id. It never causes a fetch."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping
from zoneinfo import ZoneInfo

from ttywall.core import photoopts
from ttywall.core.state import SourceState, Store
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas


def draw_photos_text(store: Store, area: Canvas, graphics: Mapping[str, Any], tz: str, page_name: str) -> None:
    try:
        o = photoopts.normalise(graphics, tz)
    except ValueError:
        o = None
    box = area.box("single", (o and o["title"] or page_name).upper(), "", W.C_CYAN)
    lines: list[tuple[str, int]] = []
    hub = getattr(store, "photos", None)
    if o is None or o["source"] not in store.source_ids():
        lines.append(("[photos] no such source", W.C_DIM))
    else:
        state = hub.peek(o["source"], o["order"], o["duration"]) if hub is not None else None
        if state is None or state.count is None:
            lines.append(("[photos] waiting", W.C_DIM))
        elif not state.count:
            lines.append(("[photos] none", W.C_DIM))
        elif state.position:
            lines.append((f"[photos] {state.position} of {state.count}", W.C_DIM))
        else:
            lines.append((f"[photos] {state.count}", W.C_DIM))
        status = store.view(o["source"]).status
        since = status.last_ok or status.since
        if status.state is not SourceState.FRESH and since:
            lines.append((f"not updated since {datetime.fromtimestamp(since, ZoneInfo(tz)):%H:%M}", W.C_GREY))
    for i, (text, colour) in enumerate(lines[:max(0, box.h)]):
        box.text_ellipsis(1, i, text, max(0, box.w - 2), colour)
