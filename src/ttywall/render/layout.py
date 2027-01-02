"""Page layout: header, footer and boxes on a logical grid."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any, Mapping

from ttywall.core import pagescenes
from ttywall.core.wxkinds import WX_KINDS
from ttywall.core.state import Problem, Store
from ttywall.render import widgets as W
from ttywall.render import boxunits
from ttywall.render.appearance import Appearance, draw_frame, fill_box, merge_defaults, parse_appearance
from ttywall.render.cells import BoxMark, Canvas, Grid, PixelMark
from ttywall.render.creditline import credits_of, draw_credit
from ttywall.render.info import HeaderInfo
from ttywall.render.term import TermProfile
from ttywall.render.themes import resolve_virtual

log = logging.getLogger(__name__)

MIN_BOX_W = 12  # boxes mapped smaller than this (cells) are dropped on small screens
MIN_BOX_H = 3
MIN_PIXEL_W, MIN_PIXEL_H = 4, 2  # a pixel box smaller than this (cells, inside the border) shows its text


@dataclass(frozen=True)
class Box:
    widget: str
    x: int
    y: int
    w: int
    h: int
    title: str = ""
    options: Mapping[str, Any] = field(default_factory=dict)
    appearance: Appearance | None = None  # border, accent, title, padding (#92); None = the usual look


@dataclass(frozen=True)
class Page:
    name: str
    grid_cols: int
    grid_rows: int
    boxes: tuple[Box, ...]
    title: str = ""


def parse_page(name: str, raw: Mapping[str, Any], look: Any = ()) -> Page:
    """``look``: the theme's default box appearance (#535); the page's own ``appearance`` and each box's go over it."""
    grid = raw.get("grid") or {}
    gc = max(1, int(grid.get("cols", 12)))
    gr = max(1, int(grid.get("rows", 12)))
    boxes = []
    for b in raw.get("boxes") or []:
        at = list(b.get("at") or [0, 0, gc, gr])
        at += [0] * (4 - len(at))
        boxes.append(
            Box(
                widget=str(b.get("widget", "")),
                x=int(at[0]),
                y=int(at[1]),
                w=int(at[2]),
                h=int(at[3]),
                title=str(b.get("title") or ""),
                options=dict(b.get("options") or {}),
                appearance=parse_appearance(merge_defaults(b.get("appearance"), raw.get("appearance"), look)),
            )
        )
    return Page(name, gc, gr, tuple(boxes), str(raw.get("title") or ""))


def _edges(n: int, total: int) -> list[int]:
    """n+1 integer edges splitting ``total`` cells; remainders spread evenly."""
    return [i * total // n for i in range(n + 1)]


def box_rects(page: Page, width: int, height: int) -> list[tuple[Box, int, int, int, int]]:
    """Cell rectangles (x, y, w, h) per box; adjacent boxes tile exactly."""
    ex = _edges(page.grid_cols, width)
    ey = _edges(page.grid_rows, height)
    out = []
    for b in page.boxes:
        x0 = min(max(b.x, 0), page.grid_cols)
        y0 = min(max(b.y, 0), page.grid_rows)
        x1 = min(max(b.x + b.w, x0), page.grid_cols)
        y1 = min(max(b.y + b.h, y0), page.grid_rows)
        out.append((b, ex[x0], ey[y0], ex[x1] - ex[x0], ey[y1] - ey[y0]))
    return out


def _draw_notice(canvas: Canvas, lines: list[str], fg: int = W.C_AMBER) -> None:
    for i, ln in enumerate(lines[: canvas.h]):
        canvas.text_ellipsis(0, i, ln, canvas.w, fg)


def _frame(canvas: Canvas, box: Box, bs: W.BorderStyle, title: str, label: str = "", calm_fg: int | None = None) -> Canvas:
    """The frame of a widget box with the box's own appearance (#92); the state in ``bs`` always wins."""
    return draw_frame(canvas, box.appearance, bs, title, label, calm_fg)


_CALM = W.border_style(W.BoxState.CALM, 0)


def _mark(grid_marks: list[BoxMark], canvas: Canvas, inner: Canvas, box: Box, index: int, title: str, source: str,
          scroll: Mapping[int, int]) -> None:
    """Tell the keyboard layer (17.8) where this box is; its widget then says which item each row shows."""
    m = BoxMark(index, box.widget, title, source, canvas.x, canvas.y, canvas.w, canvas.h,
                inner.x, inner.y, inner.w, inner.h)
    inner.marker = m
    inner.scroll = max(0, int(scroll.get(index, 0)))
    grid_marks.append(m)


# JSON Schemas of the options of the two layout-level core widgets (#72): the page editor builds their forms from them,
# pageoptions checks them on a write. ``collapse`` is the layout's own option and is not listed here.
PROBLEMS_OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "group": {"enum": ["auto", "off"], "title": "Group",
                  "description": "auto: problems of one kind on several objects are shown as one line; off: one line each"},
        "columns": {"enum": [1, 2], "title": "Columns", "description": "2 shows the problems in two columns"},
    },
}
MESSAGES_OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "limit": {"type": "integer", "minimum": 1, "maximum": 50, "title": "Most messages shown",
                  "description": "default 20"},
    },
}


def problems_options(options: Mapping[str, Any]) -> dict[str, Any]:
    """``group: auto|off`` and ``columns: 1|2`` of a problems box (anything else is the default)."""
    group = str(options.get("group", "auto")).lower()
    try:
        columns = int(options.get("columns", 1))
    except (TypeError, ValueError):
        columns = 1
    return {"group": group if group in ("auto", "off") else "auto", "columns": 2 if columns == 2 else 1}


def _shown_problems(widget: Any, view: Any, problems: list[Problem]) -> list[Problem]:
    """A box's tag and border tell about what the box shows. A widget with ``shown_items(view)`` returns the item
    keys it renders (or None when it cannot say: then the whole source counts); only the problems of those items
    stay, plus the source's own synthetic one (stale, failed), which concerns every box."""
    try:
        keys = widget.shown_items(view)
    except Exception:
        log.exception("widget shown_items failed")
        return problems
    if keys is None:
        return problems
    keys = set(keys)
    return [p for p in problems if p.synthetic or p.item_key in keys]


def collapse_wanted(box: Box) -> bool:
    """``collapse: auto`` on a box (#161); anything else is off."""
    return str(box.options.get("collapse", "off")).lower() == "auto"


def _widget_options(box: Box) -> Mapping[str, Any]:
    """The options the widget sees: ``collapse`` belongs to the layout."""
    if "collapse" not in box.options:
        return box.options
    return {k: v for k, v in box.options.items() if k != "collapse"}


def collapsed_label(store: Store, box: Box) -> str | None:
    """The word for a box that has nothing to show and may shrink to one line (#161), else None. Nothing to show =
    a problems box without problems, or a source box whose source is healthy and has no open problem among the items
    the box shows. Values, notes and messages never collapse."""
    if not collapse_wanted(box):
        return None
    if box.widget == "problems":
        return "all clear" if not store.problems() else None
    if box.widget in ("value", "machines", "note", "template", "messages", "backups", "wind", "trend", "suntimes", "forecast", "history", *WX_KINDS):
        return None
    plugin_id, _, wname = box.widget.partition(".")
    if plugin_id not in store.source_ids():
        return None
    view = store.view(plugin_id)
    probs = [p for p in store.problems() if p.source_id == plugin_id]
    factory = store.widget_factories(plugin_id).get(wname)
    if factory is None:
        return None
    try:
        widget = factory(_widget_options(box))
        if hasattr(widget, "render_group"):
            members = group_members(store, getattr(widget, "group", None) or "") or [plugin_id]
            probs = [p for p in store.problems() if p.source_id in members]
        elif hasattr(widget, "shown_items"):
            probs = _shown_problems(widget, view, probs)
    except Exception:
        return None
    if probs:
        return None
    label, _fg = W.state_label(probs, view)
    return label if label in ("ok", "all clear", "") else None


def _reflow(rects: list[tuple[Box, int, int, int, int]], collapsed: set[int]) -> list[tuple[Box, int, int, int, int]]:
    """Shrink the collapsed boxes (indexes into ``rects``) to one row and give the rows to a neighbour in the same
    column: the boxes below it grow upwards, else the boxes above grow downwards and the strip moves to the
    bottom. A neighbour may overlap the strip's columns only partly (#261) if the rows it grows into, in its own
    columns, are free of other boxes; otherwise it stays as it is. Without such a neighbour the strip stays where
    it is. Boxes are handled in page order, so the result is stable."""
    out = [list(r[1:]) for r in rects]
    for i in sorted(collapsed):
        x, y, w, h = out[i]
        free = h - 1
        if free <= 0:
            continue

        def adjacent(j: int, edge: str) -> bool:
            """j is another live box touching box i's lower/upper edge whose columns overlap i's."""
            if j == i or j in collapsed:
                return False
            jx, jy, jw, jh = out[j]
            if jx + jw <= x or jx >= x + w:
                return False
            return jy == y + h if edge == "below" else jy + jh == y

        def clear(j: int, top: int, bottom: int) -> bool:
            """No box but i and j lies in j's columns on the rows ``top``..``bottom`` (half open): j may grow there."""
            jx, _jy, jw, _jh = out[j]
            for k, (kx, ky, kw, kh) in enumerate(out):
                if k in (i, j):
                    continue
                if kx < jx + jw and kx + kw > jx and ky < bottom and ky + kh > top:
                    return False
            return True

        below = [j for j in range(len(out)) if adjacent(j, "below") and clear(j, y + 1, y + h)]
        above = [j for j in range(len(out)) if adjacent(j, "above") and clear(j, y, y + free)]
        if below:
            for j in below:
                out[j][1] -= free
                out[j][3] += free
            out[i][3] = 1
            out[i][1] = y
        elif above:
            for j in above:
                out[j][3] += free
            out[i][1] = y + free
            out[i][3] = 1
        else:
            out[i][3] = 1
    return [(rects[k][0], *out[k]) for k in range(len(rects))]


def _draw_camera_text(store: Store, area: Canvas, graphics: Mapping[str, Any], tz: str, page_name: str,
                      thumbnails: bool = False) -> None:
    """The text version of a camera page (text displays, the web mirror, /view): one placeholder line per camera,
    never an error. A text display never causes a fetch (the hub is only asked what it has), except on a page with
    ``thumbnail: true`` drawn for a display (``thumbnails``) whose font has half blocks: then every camera gets a
    half-block picture with its line under it."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from ttywall.core.camentry import parse_entry
    from ttywall.core.pictures import PICTURE_SOURCE

    hub = getattr(store, "cameras", None)
    box = area.box("single", page_name.upper(), "", W.C_CYAN)
    pictures = bool(thumbnails and graphics.get("thumbnail") is True and hub is not None and box.glyphs.half_blocks)
    entries = []
    for raw in graphics.get("cameras") or []:
        try:
            entries.append(parse_entry(raw, video=True))   # names only; the page's intervals were checked at load (#283)
        except ValueError:
            continue
    tiles: list[tuple] = []
    if pictures:
        from ttywall.render.gfx.cameras import tile_rects

        tiles = tile_rects("auto", len(entries[:9]), 0, 0, box.w, box.h, gap=1) if entries else []
        pictures = bool(tiles) and min(t[3] for t in tiles) >= 4 and min(t[2] for t in tiles) >= 16
    for i, c in enumerate(entries[:9 if pictures else max(0, box.h)]):
        src, cid = c.source, c.camera
        facts = store.view(src).facts if src in store.source_ids() else {}
        kind = "picture" if src == PICTURE_SOURCE else "camera"
        name = c.label or facts.get(f"camera/{cid}/name") or facts.get(f"entity/{cid}/name") \
            or (cid if src == PICTURE_SOURCE else cid.split(".", 1)[-1])
        if pictures:
            every = c.interval if c.interval is not None else graphics.get("interval", 5.0)
            st = hub.want(src, cid, max(5.0, float(every)))     # a thumbnail needs no video rate
        else:
            st = hub.peek(src, cid) if hub is not None else None
        if st is not None and st.frame is not None:
            try:
                when = datetime.fromtimestamp(st.frame.t, ZoneInfo(tz)).strftime("%H:%M:%S")
            except Exception:  # noqa: BLE001
                when = "--:--:--"
            when = "" if st.frame.still else f"{when} "
            text = f"[{kind} {name}] {when}{st.frame.size[0]}x{st.frame.size[1]}"
        elif st is not None:
            text = f"[{kind} {name}] " + ("no picture yet" if not st.error else "no picture")
        else:
            text = f"[{kind} {name}] text display"
        line, row = box, i
        if pictures:
            x, y, w, h = tiles[i]
            line, row = box.sub(x, y, w, h), h - 1
            if st.frame is not None:
                from ttywall.render.thumbnail import draw

                draw(line.sub(0, 0, w, h - 1), st.frame, fit=c.fit or str(graphics.get("fit", "fit")),
                     rotate=c.rotate, crop=c.crop)
        line.text_ellipsis(max(0, (line.w - len(text)) // 2), row, text, line.w, W.C_GREY)


def _draw_camera_tiles(area: Canvas, cams: Any, graphics: Mapping[str, Any], page_name: str) -> None:
    """The web editor's preview of a camera page: one labelled frame per camera in the layout the scene uses
    (``auto|1|2x2|3x3|1+3``), settings of the entry as a short line. NEVER a picture (docs/design/cameras.md)."""
    from ttywall.core.camentry import parse_entry
    from ttywall.render.gfx.cameras import tile_rects

    from ttywall.core.camentry import parse_grid, reading_order

    entries = []
    for raw in cams[:9]:
        try:
            entries.append(parse_entry(raw, video=True))   # interval checked at load; a video page may go to 0.1
        except ValueError:
            continue
    layout = str(graphics.get("layout", "auto"))
    try:
        grid = parse_grid(graphics.get("grid"))
    except ValueError:
        grid = (12, 8)
    if layout == "custom":   # a camera without a place (a draft) is not drawn; the rest in reading order, as on screen
        entries = reading_order([e for e in entries if e.at is not None])
    rects = tile_rects(layout, len(entries), 0, 0, area.w, area.h, gap=0, at=[e.at for e in entries], grid=grid)
    for i, (x, y, w, h) in enumerate(rects):
        if w < 3 or h < 3:
            continue
        c = entries[i] if i < len(entries) else None
        inner = area.sub(x, y, w, h).box("single", f"{i + 1}" + (f" {c.label or c.camera.split('.', 1)[-1]}" if c else ""),
                                         "" if c else "empty", W.C_CYAN if c else W.C_DIM)
        if c is None:
            continue
        bits = [f"{c.source}/{c.camera.split('.', 1)[-1]}"]
        if c.interval is not None:
            bits.append(f"every {c.interval:g}s")
        if c.rotate:
            bits.append(f"rotate {c.rotate}")
        if c.crop:
            bits.append("crop")
        if (c.fit or graphics.get("fit")) == "fill":
            bits.append("fill")
        for j, line in enumerate(("[camera]", " ".join(bits))):
            if j < inner.h:
                inner.text_ellipsis(max(0, (inner.w - len(line)) // 2), max(0, inner.h // 2 - 1) + j, line, inner.w, W.C_GREY)


def _draw_machines_box(store: Store, canvas: Canvas, box: Box, phase: int, index: int, marks: list[BoxMark],
                       scroll: Mapping[int, int], now: float) -> None:
    """The core ``machines`` box (#823): the border follows the stale or failed state of the sources read."""
    from ttywall.render import machinesmodel as MM
    from ttywall.render.machineswidget import draw_machines

    names = MM.row_sources(box.options)
    probs = [p for p in store.problems() if p.synthetic and p.source_id in names]
    title = box.title or "Machines"
    inner = _frame(canvas, box, W.border_style(W.box_state(probs, store), phase), title, "")
    _mark(marks, canvas, inner, box, index, title, "", scroll)
    try:
        draw_machines(inner, store, box.options, now)
    except Exception:
        log.exception("machines widget failed")
        inner.fill()
        _draw_notice(inner, ["machines: render error"], W.C_RED)


def _draw_value_box(store: Store, canvas: Canvas, box: Box, phase: int, index: int, marks: list[BoxMark],
                    scroll: Mapping[int, int], now: float) -> None:
    """The core ``value`` widget (#158, render/valuewidget.py): the border follows the problems of the items shown
    (and the stale or failed state of the sources read)."""
    from ttywall.render import valuewidget as V

    opts = box.options
    specs = opts.get("values") if isinstance(opts.get("values"), list) else [opts]
    top = str(opts.get("source") or "")
    wanted: dict[str, set[str] | None] = {}  # source -> item keys read (None: whole source counts)
    for sp in specs:
        if not isinstance(sp, Mapping):
            continue
        sid = str(sp.get("source") or top)
        if sp.get("item") is not None:
            keys = wanted.setdefault(sid, set())
            if keys is not None:
                keys.add(str(sp["item"]))
        else:
            wanted.setdefault(sid, set())
    probs = [p for p in store.problems() if p.source_id in wanted
             and (p.synthetic or p.item_key in (wanted[p.source_id] or ()))]
    bs = W.border_style(W.box_state(probs, store), phase)
    title = box.title or ""
    names = list(wanted)
    label, label_fg = ("", W.C_DIM)
    if len(names) == 1 and names[0] in store.source_ids():
        label, label_fg = W.state_label(probs, store.view(names[0]))
    inner = _frame(canvas, box, bs, title, label)
    _mark(marks, canvas, inner, box, index, title or "value", names[0] if len(names) == 1 else "", scroll)
    try:
        V.draw_value(inner, store, opts, now)
    except Exception:
        log.exception("value widget failed")
        inner.fill()
        _draw_notice(inner, ["value: render error"], W.C_RED)


def _draw_note_box(canvas: Canvas, box: Box, index: int, marks: list[BoxMark], scroll: Mapping[int, int]) -> None:
    """The core ``note`` widget (#131, render/notewidget.py): static text; a quiet border, no source."""
    from ttywall.render import notewidget as N

    inner = _frame(canvas, box, _CALM, box.title or "")
    _mark(marks, canvas, inner, box, index, box.title or "note", "", scroll)
    try:
        N.draw_note(inner, box.options)
    except Exception:
        log.exception("note widget failed")
        inner.fill()
        _draw_notice(inner, ["note: render error"], W.C_RED)


def _draw_template_box(store: Store, canvas: Canvas, box: Box, phase: int, index: int, marks: list[BoxMark],
                       scroll: Mapping[int, int], now: float) -> None:
    """The core ``template`` widget (#200, render/templatewidget.py): filled text; a quiet border, or with
    ``border: severity`` (#410) the border of the problems of the sources the text names (stale/failed included)."""
    from ttywall.render import templatewidget as TW

    sids = TW.border_sources(store, box.options)
    if sids:
        bs = W.border_style(W.box_state([p for p in store.problems() if p.source_id in sids], store), phase)
        inner = _frame(canvas, box, bs, box.title or "")
    else:
        inner = _frame(canvas, box, _CALM, box.title or "")
    _mark(marks, canvas, inner, box, index, box.title or "template", "", scroll)
    try:
        TW.draw_template(inner, store, box.options, now)
    except Exception:
        log.exception("template widget failed")
        inner.fill()
        _draw_notice(inner, ["template: render error"], W.C_RED)


def _draw_timeline_box(store: Store, canvas: Canvas, box: Box, index: int, marks: list[BoxMark],
                       scroll: Mapping[int, int], now: float, env: Any = None, pixels: bool = False,
                       pixel_marks: list[PixelMark] | None = None) -> None:
    """The core ``timeline`` widget (#133, render/timelinewidget.py): incident bars per source; a quiet border. On
    a display that shows pixel boxes the bar area alone is a picture (#543, render/timelinebars.py)."""
    from ttywall.render import timelinewidget as TLW

    inner = _frame(canvas, box, _CALM, box.title or "Timeline")
    _mark(marks, canvas, inner, box, index, box.title or "timeline", "", scroll)
    try:
        opt = (box.options or {}).get("pixels", "auto")
        picture = pixels and env is not None and pixel_marks is not None and opt is not False and opt != "off"
        bars = TLW.draw_timeline(inner, store, box.options, MIN_PIXEL_W if picture else 0)
        if bars is not None:
            from ttywall.render.timelinebars import TimelineBars

            widget = TimelineBars(bars)
            token = widget.pixel_state(None, env, now)
            pixel_marks.append(PixelMark(index, widget, None, env, token, inner.x + bars.x, inner.y + bars.y,
                                         bars.w, len(bars.keys)))
    except Exception:
        log.exception("timeline widget failed")
        inner.fill()
        _draw_notice(inner, ["timeline: render error"], W.C_RED)


def _draw_sla_box(store: Store, canvas: Canvas, box: Box, index: int, marks: list[BoxMark],
                  scroll: Mapping[int, int]) -> None:
    """The core ``sla`` widget (#133, render/timelinewidget.py): uptime tiles per source against a target."""
    from ttywall.render import timelinewidget as TLW

    inner = _frame(canvas, box, _CALM, box.title or "SLA")
    _mark(marks, canvas, inner, box, index, box.title or "sla", "", scroll)
    try:
        TLW.draw_sla(inner, store, box.options)
    except Exception:
        log.exception("sla widget failed")
        inner.fill()
        _draw_notice(inner, ["sla: render error"], W.C_RED)


def _draw_weather_box(store: Store, canvas: Canvas, box: Box, phase: int, index: int, marks: list[BoxMark],
                      scroll: Mapping[int, int], now: float, env: Any = None, pixels: bool = False,
                      pixel_marks: list[PixelMark] | None = None) -> None:
    """The core weather widgets and the history graph (#162, render/weatherwidgets.py): the border follows the
    problems of the sources read. On a display that shows pixel boxes the history graph is a picture
    (render/historypixels.py; the interior is then left blank and listed in ``pixel_marks``)."""
    from ttywall.render import weatherwidgets as WW

    names = sorted(WW.shown_sources(box.widget, box.options))
    probs = [p for p in store.problems() if p.source_id in names]
    bs = W.border_style(W.box_state(probs, store), phase)
    label, label_fg = ("", W.C_DIM)
    if len(names) == 1 and names[0] in store.source_ids():
        label, label_fg = W.state_label(probs, store.view(names[0]))
    title = box.title or WW.TITLES[box.widget]
    inner = _frame(canvas, box, bs, title, label)
    _mark(marks, canvas, inner, box, index, title, names[0] if len(names) == 1 else "", scroll)
    try:
        if (box.widget == "history" and pixels and env is not None and inner.w >= MIN_PIXEL_W
                and inner.h >= MIN_PIXEL_H):
            from ttywall.render import historypixels as HP

            if HP.pixels_wanted(box.options):
                rows = [r for r in (box.options or {}).get("rows") or [] if isinstance(r, Mapping)]
                widget = HP.HistoryPixels(box.options, HP.history_model(store, rows, box.options or {}, now))
                token = widget.pixel_state(None, env, now)
                if token is not None:
                    inner.fill()
                    if pixel_marks is not None:
                        pixel_marks.append(PixelMark(index, widget, None, env, token, inner.x, inner.y, inner.w, inner.h))
                    return
        WW.draw_weather(box.widget, inner, store, box.options, now)
    except Exception:
        log.exception("%s widget failed", box.widget)
        inner.fill()
        _draw_notice(inner, [f"{box.widget}: render error"], W.C_RED)


def _draw_wx_box(store: Store, canvas: Canvas, box: Box, phase: int, index: int, marks: list[BoxMark],
                 scroll: Mapping[int, int], now: float, env: Any, pixels: bool, profile: TermProfile,
                 pixel_marks: list[PixelMark] | None) -> None:
    """The pixel weather widgets (#564, render/wxwidgets.py): text everywhere, a picture on a display that shows pixel
    boxes (the interior is then left blank and listed in ``pixel_marks``)."""
    from ttywall.render import weatherwidgets as WW
    from ttywall.render import wxwidgets as WX

    names = sorted(WW.shown_sources(box.widget, box.options))
    probs = [p for p in store.problems() if p.source_id in names]
    bs = W.border_style(W.box_state(probs, store), phase)
    label, _fg = ("", W.C_DIM)
    if len(names) == 1 and names[0] in store.source_ids():
        label, _fg = W.state_label(probs, store.view(names[0]))
    title = box.title or WW.TITLES[box.widget]
    inner = _frame(canvas, box, bs, title, label)
    _mark(marks, canvas, inner, box, index, title, names[0] if len(names) == 1 else "", scroll)
    try:
        view = WW.get_view(store, str(box.options.get("source") or ""))
        view, options = boxunits.box(box.widget, view, box.options, WW.WX_QUANTITIES.get(box.widget, ()))
        widget = WX.WxBox(box.widget, options)
        if view is None:
            _draw_notice(inner, ["no source" if not widget.source else f'source "{widget.source}" does not exist'], W.C_GREY)
            return
        if pixels and env is not None and inner.w >= MIN_PIXEL_W and inner.h >= MIN_PIXEL_H:
            from dataclasses import replace

            benv = replace(env, source=widget.source)
            token = widget.pixel_state(view, benv, now)
            if token is not None:
                inner.fill()
                if pixel_marks is not None:
                    pixel_marks.append(PixelMark(index, widget, view, benv, token, inner.x, inner.y, inner.w, inner.h))
                return
        widget.render(view, inner, profile)
    except Exception:
        log.exception("%s widget failed", box.widget)
        inner.fill()
        _draw_notice(inner, [f"{box.widget}: render error"], W.C_RED)


def _draw_backups_box(store: Store, canvas: Canvas, box: Box, phase: int, index: int, marks: list[BoxMark],
                      scroll: Mapping[int, int], now: float) -> None:
    """The core ``backups`` widget (#49, render/backupswidget.py): the newest good backup per job; the border follows
    the worst job."""
    from ttywall.render import backupswidget as B

    jobs = B.collect(store, box.options, now)
    bs, right, right_fg = B.border(store, jobs, box.options, phase)
    inner = canvas.box(bs.style, box.title or "BACKUPS", right, bs.fg, bs.bg, bs.bold, title_bold=True,
                       accent=bs.accent)
    _mark(marks, canvas, inner, box, index, box.title or "backups", "", scroll)
    try:
        B.draw_backups(inner, jobs, box.options)
    except Exception:
        log.exception("backups widget failed")
        inner.fill()
        _draw_notice(inner, ["backups: render error"], W.C_RED)


def _draw_strip_box(store: Store, canvas: Canvas, box: Box, index: int, marks: list[BoxMark],
                    scroll: Mapping[int, int]) -> None:
    """The core ``strip`` widget (#159, render/stripwidget.py): one coloured cell per source, no border."""
    from ttywall.render import stripwidget as S

    canvas.fill()
    _mark(marks, canvas, canvas, box, index, box.title or "strip", "", scroll)
    try:
        S.draw_strip(canvas, store, box.options)
    except Exception:
        log.exception("strip widget failed")
        _draw_notice(canvas, ["strip: render error"], W.C_RED)


def _draw_qr_box(canvas: Canvas, box: Box, index: int, marks: list[BoxMark], scroll: Mapping[int, int],
                 env: Any = None, pixels: bool = False, pixel_marks: list[PixelMark] | None = None) -> None:
    """The core ``qr`` widget (#132, render/qrwidget.py): a QR code; a quiet border, no source. On a display that
    shows pixel boxes (#367) the interior is left blank and the code is drawn in pixels (``QrPixels``)."""
    from ttywall.render import qrwidget as QW

    inner = _frame(canvas, box, _CALM, box.title or "")
    _mark(marks, canvas, inner, box, index, box.title or "qr", "", scroll)
    try:
        if pixels and env is not None and QW.pixels_wanted(box.options) and inner.w >= MIN_PIXEL_W and inner.h >= MIN_PIXEL_H:
            widget = QW.QrPixels(box.options)
            token = widget.pixel_state(None, env, 0.0)
            if token is not None:
                inner.fill()
                if pixel_marks is not None:
                    pixel_marks.append(PixelMark(index, widget, None, env, token, inner.x, inner.y, inner.w, inner.h))
                return
        QW.draw_qr(inner, box.options)
    except Exception:
        log.exception("qr widget failed")  # never with the options: they may name a secret
        inner.fill()
        _draw_notice(inner, ["qr: render error"], W.C_RED)


def _draw_messages_box(store: Store, canvas: Canvas, box: Box, info: Any) -> None:
    """The core ``messages`` widget (#130, render/messages.py): the messages this display gets, newest first."""
    from ttywall.render import messages as M

    msgs = list(getattr(info, "messages", ()) or ())
    try:
        limit = max(1, min(50, int(box.options.get("limit", 20))))
    except (TypeError, ValueError):
        limit = 20
    sev = max((("info", "warn", "crit").index(m.severity) for m in msgs), default=-1)
    fg = (W.C_DIM, W.C_CYAN, W.C_AMBER, W.C_RED)[sev + 1]
    # the severity colour of the messages wins over the box's accent; with no message the accent applies (#92)
    inner = _frame(canvas, box, _CALM, box.title or "MESSAGES", str(len(msgs)) if msgs else "none",
                   fg if msgs else None)
    try:
        M.draw_widget(inner, msgs, getattr(info, "timezone", "UTC"), getattr(info, "time_format", "24h"), limit)
    except Exception:
        log.exception("messages widget failed")
        inner.fill()
        _draw_notice(inner, ["messages: render error"], W.C_RED)


def _box_sources(store: Store, box: Box) -> list[str]:
    """The sources a box shows data of (for their credits, #805). A source widget: its source, or every member of a
    comparing group. Status-only boxes (problems, strip, timeline, sla) show none."""
    if box.widget == "machines":
        from ttywall.render.machinesmodel import row_sources

        return sorted(row_sources(box.options))
    if box.widget == "value":
        o = box.options
        specs = o.get("values") if isinstance(o.get("values"), list) else [o]
        return sorted({str(sp.get("source") or o.get("source") or "") for sp in specs if isinstance(sp, Mapping)})
    if box.widget == "template":
        from ttywall.core.template import referenced_sources

        text = box.options.get("text")
        return sorted(referenced_sources(text)) if isinstance(text, str) else []
    if box.widget in WX_KINDS or box.widget in ("wind", "trend", "suntimes", "forecast", "history"):
        from ttywall.render import weatherwidgets as WW

        return sorted(WW.shown_sources(box.widget, box.options))
    plugin_id, _, wname = box.widget.partition(".")
    if not wname or plugin_id not in store.source_ids():
        return []
    factory = store.widget_factories(plugin_id).get(wname)
    if factory is None or not getattr(factory, "shows_credit", True):
        return []
    group = getattr(factory, "group", None) if hasattr(factory, "render_group") else None
    return group_members(store, group) if group else [plugin_id]


def _draw_box(
    store: Store, canvas: Canvas, box: Box, profile: TermProfile, phase: int, index: int = 0,
    marks: list[BoxMark] | None = None, scroll: Mapping[int, int] | None = None,
    env: Any = None, pixels: bool = False, pixel_marks: list[PixelMark] | None = None, info: Any = None,
) -> None:
    marks = marks if marks is not None else []
    pixel_marks = pixel_marks if pixel_marks is not None else []
    n, pn = len(marks), len(pixel_marks)
    _draw_widget_box(store, canvas, box, profile, phase, index, marks, scroll, env, pixels, pixel_marks, info)
    if len(marks) == n:
        return
    try:
        mark = marks[n]
        mark.credits = credits_of(store, _box_sources(store, box))
        if not mark.credits:
            return
        if any(getattr(p.widget, "pixel_credit", False) for p in pixel_marks[pn:]):
            return      # the picture prints it: once is enough (the details view still has it)
        bordered = not (box.appearance is not None and box.appearance.border == "none")
        # A picture that covers the last row of a box without a border would hide the credit: it gives up that row.
        over = next((p for p in pixel_marks[pn:] if not bordered and p.y + p.h == canvas.y + canvas.h), None)
        if over is not None and over.h <= getattr(over.widget, "pixel_min", (MIN_PIXEL_W, MIN_PIXEL_H))[1]:
            return      # no row to spare: the details view has it
        if draw_credit(canvas, mark, bordered) and over is not None:
            over.h -= 1
    except Exception:
        log.exception("credit of %s failed", box.widget)


def _draw_widget_box(
    store: Store, canvas: Canvas, box: Box, profile: TermProfile, phase: int, index: int = 0,
    marks: list[BoxMark] | None = None, scroll: Mapping[int, int] | None = None,
    env: Any = None, pixels: bool = False, pixel_marks: list[PixelMark] | None = None, info: Any = None,
) -> None:
    now = store.clock()
    marks = marks if marks is not None else []
    scroll = scroll or {}
    if box.widget == "problems":
        probs = store.problems()
        state = W.box_state(probs, store)
        bs = W.border_style(state, phase)
        n = len(probs)
        crit = sum(1 for p in probs if p.severity.label == "crit" and not p.acked)
        right = "all clear" if not n else (f"{n} open" if not crit else f"{crit} crit")
        inner = _frame(canvas, box, bs, box.title or "PROBLEMS", right)
        _mark(marks, canvas, inner, box, index, box.title or "PROBLEMS", "", scroll)
        try:
            W.draw_problems(inner, probs, now, **problems_options(box.options))
        except Exception:
            log.exception("problems widget failed")
            _draw_notice(inner, ["problems: render error"], W.C_RED)
        return

    if box.widget == "value":
        _draw_value_box(store, canvas, box, phase, index, marks, scroll, now)
        return

    if box.widget == "machines":
        _draw_machines_box(store, canvas, box, phase, index, marks, scroll, now)
        return

    if box.widget == "note":
        _draw_note_box(canvas, box, index, marks, scroll)
        return

    if box.widget == "template":
        _draw_template_box(store, canvas, box, phase, index, marks, scroll, now)
        return

    if box.widget == "qr":
        _draw_qr_box(canvas, box, index, marks, scroll, env, pixels, pixel_marks)
        return

    if box.widget == "messages":
        _draw_messages_box(store, canvas, box, info)
        return

    if box.widget in WX_KINDS:
        _draw_wx_box(store, canvas, box, phase, index, marks, scroll, now, env, pixels, profile, pixel_marks)
        return

    if box.widget in ("wind", "trend", "suntimes", "forecast", "history"):
        _draw_weather_box(store, canvas, box, phase, index, marks, scroll, now, env, pixels, pixel_marks)
        return

    if box.widget == "backups":
        _draw_backups_box(store, canvas, box, phase, index, marks, scroll, now)
        return

    if box.widget == "strip":
        _draw_strip_box(store, canvas, box, index, marks, scroll)
        return

    if box.widget == "timeline":
        _draw_timeline_box(store, canvas, box, index, marks, scroll, now, env, pixels, pixel_marks)
        return

    if box.widget == "sla":
        _draw_sla_box(store, canvas, box, index, marks, scroll)
        return

    plugin_id, _, wname = box.widget.partition(".")
    title = box.title or (box.widget.replace(".", " ") if wname else box.widget)
    probs_src: list[Problem] = [p for p in store.problems() if p.source_id == plugin_id]
    if plugin_id not in store.source_ids():
        # issue #140: a box whose source was deleted (or is disabled) says so, in red (the text is sanitised on draw)
        inner = canvas.box("dotted", title, "SOURCE DELETED", W.C_RED, W.C_BLACK)
        _draw_notice(inner, [f'source "{plugin_id}" does not exist', "(or is disabled)", "edit the page or restore it"],
                     W.C_RED)
        return
    view = store.view(plugin_id)
    factory = store.widget_factories(plugin_id).get(wname)
    widget, group, members, err = None, None, [plugin_id], None
    if factory is not None:
        try:
            widget = factory(_widget_options(box))
            group = getattr(widget, "group", None) if hasattr(widget, "render_group") else None
        except Exception as e:  # reported below, inside the box
            err = e
    if group:
        members = group_members(store, group) or [plugin_id]
        probs_src = [p for p in store.problems() if p.source_id in members]
    if widget is not None and not group and hasattr(widget, "shown_items"):
        probs_src = _shown_problems(widget, view, probs_src)
    state = W.box_state(probs_src, store)
    bs = W.border_style(state, phase)
    label, label_fg = W.state_label(probs_src, view)
    views = [store.view(s) for s in members] if group else [view]
    if group and hasattr(widget, "group_label"):
        try:
            label, label_fg = widget.group_label(views)
        except Exception:
            log.exception("widget %s failed", box.widget)
    inner = _frame(canvas, box, bs, title, label)
    _mark(marks, canvas, inner, box, index, title, plugin_id, scroll)
    if factory is None:
        _draw_notice(inner, [f"no widget '{wname}' in '{plugin_id}'"])
        return
    try:
        if err is not None:
            raise err
        quantities = getattr(factory, "unit_quantities", ())
        if quantities and not group:       # the box's display units (#587): converted once, before the widget reads
            shown, options = boxunits.box(wname, view, _widget_options(box), quantities)
            if shown is not view:
                view, widget = shown, factory(options)
        if not group and hasattr(widget, "pixel_state") and env is not None:  # a pixel box (#149): PixelBox
            benv = replace(env, source=plugin_id)
            bind = getattr(widget, "bind", None)
            if bind is not None:
                bind(benv)
            token = widget.pixel_state(view, benv, now) if pixels else None
            # a built-in widget may want more room than that for its picture (``pixel_min``, cells inside the border)
            min_w, min_h = getattr(widget, "pixel_min", (MIN_PIXEL_W, MIN_PIXEL_H))
            if token is not None and inner.w >= min_w and inner.h >= min_h:
                inner.fill()  # the interior stays blank: the picture is drawn over it
                if pixel_marks is not None:
                    pixel_marks.append(PixelMark(index, widget, view, benv, token, inner.x, inner.y, inner.w, inner.h))
                return
        if group:
            widget.render_group(views, inner, profile)
        else:
            widget.render(view, inner, profile)
    except Exception as e:  # widgets are third-party code: never propagate
        log.exception("widget %s failed", box.widget)
        inner.fill()
        _draw_notice(inner, ["widget error", f"{type(e).__name__}"], W.C_RED)


def group_members(store: Store, group: str) -> list[str]:
    """Sources whose plugin offers a widget of ``group`` (a widget class attribute, e.g. ``"dns"`` for every DNS
    blocker): a box of such a widget compares all of them (``render_group``)."""
    return [sid for sid in store.source_ids()
            if any(getattr(f, "group", None) == group for f in store.widget_factories(sid).values())]


# 3x5 block font for the identify screen.
_FONT = {
    "A": "010101111101101", "B": "110101110101110", "C": "011100100100011", "D": "110101101101110",
    "E": "111100110100111", "F": "111100110100100", "G": "011100101101011", "H": "101101111101101",
    "I": "111010010010111", "J": "001001001101010", "K": "101101110101101", "L": "100100100100111",
    "M": "101111111101101", "N": "110101101101101", "O": "010101101101010", "P": "110101110100100",
    "Q": "010101101110011", "R": "110101110101101", "S": "011100010001110", "T": "111010010010010",
    "U": "101101101101111", "V": "101101101101010", "W": "101101111111101", "X": "101101010101101",
    "Y": "101101010010010", "Z": "111001010100111",
    "0": "111101101101111", "1": "010110010010111", "2": "110001010100111", "3": "110001010001110",
    "4": "101101111001001", "5": "111100110001110", "6": "011100111101111", "7": "111001010010010",
    "8": "111101111101111", "9": "111101111001110",
    "-": "000000111000000", "_": "000000000000111", ".": "000000000000010", " ": "0" * 15,
}  # fmt: skip


def draw_big_text(canvas: Canvas, text: str, fg: int = W.C_WHITE) -> None:
    """Centered block-letter text, scaled to fit; plain bold text if too small."""
    text = text.upper()
    n = len(text)
    if n == 0:
        return
    full = canvas.glyphs.shades[-1]
    best = 0
    for sy in range(1, 8):
        sx = sy * 2
        if n * (3 * sx + sx) - sx <= canvas.w and 5 * sy <= canvas.h:
            best = sy
    if not best:
        canvas.text_ellipsis(max(0, (canvas.w - n) // 2), canvas.h // 2, text, canvas.w, fg, bold=True)
        return
    sy, sx = best, best * 2
    tw = n * 4 * sx - sx
    x0, y0 = (canvas.w - tw) // 2, (canvas.h - 5 * sy) // 2
    for ci, ch in enumerate(text):
        bits = _FONT.get(ch, _FONT[" "])
        for r in range(5):
            for c in range(3):
                if bits[r * 3 + c] == "1":
                    canvas.fill(x0 + ci * 4 * sx + c * sx, y0 + r * sy, sx, sy, full, fg)


class _QuietStore:
    """The store as one display sees it when that display never flashes: nothing flashes."""

    def __init__(self, store: Store) -> None:
        self._store = store

    def __getattr__(self, name: str):
        return getattr(self._store, name)

    def is_flashing(self, problem: Problem) -> bool:
        return False

    def screen_flash(self) -> bool:
        return False


def render_page(store: Store, page_name: str, cols: int, rows: int, profile: TermProfile, phase: int,
                header_info: HeaderInfo, scroll: Mapping[int, int] | None = None, pixels: Any = None,
                bodies: dict | None = None) -> Grid:
    """The page as a grid of console slots. A theme's profile keeps the role slots for ``themes.recolour``; any
    other resolves them to today's colours."""
    grid = _render_page(store, page_name, cols, rows, profile, phase, header_info, scroll, pixels, bodies)
    if not profile.virtual:
        resolve_virtual(grid)
    return grid


def _render_page(
    store: Store,
    page_name: str,
    cols: int,
    rows: int,
    profile: TermProfile,
    phase: int,
    header_info: HeaderInfo,
    scroll: Mapping[int, int] | None = None,
    pixels: Any = None,
    bodies: dict | None = None,
) -> Grid:
    """``bodies``: one render pass's cache of page bodies, shared by displays that differ only in header, footer and
    banner height (#543); the store does not change inside a pass. Not used with ``pixels``, ``scroll`` or a game.
    ``scroll`` (17.8): first row to draw per box index, for a display whose keyboard scrolled a box. The boxes
    drawn are listed in ``grid.marks``. ``pixels`` (a ``PixelEnv``, #149): the display can draw pixel boxes; their
    interiors are left blank and listed in ``grid.pixel_marks``. Without it every widget draws its text."""
    grid = Grid(cols, rows)
    root = Canvas(grid, glyphs=profile.glyphs)
    if cols <= 0 or rows <= 0:
        return grid
    if header_info.no_flash:
        store = _QuietStore(store)  # type: ignore[assignment]
    flash = phase if store.screen_flash() and header_info.screen_signal != "none" else None
    W.draw_header(root.sub(0, 0, cols, 1), store, header_info, flash)
    if rows >= 2:
        footer_flash = flash if header_info.screen_signal == "border" else None
        W.draw_footer(root.sub(0, rows - 1, cols, 1), store, header_info, cols, rows, footer_flash)
    area = root.sub(0, 1, cols, max(0, rows - 2))
    if area.h <= 0:
        return grid
    if header_info.kpi and not header_info.identify and area.h >= 7 and cols >= 40:  # KPI strip (#11): the body keeps six rows
        from ttywall.render.kpistrip import draw_kpi_strip

        draw_kpi_strip(area.sub(0, 0, cols, 1), store, header_info.kpi, header_info.now)
        area = area.sub(0, 1, cols, area.h - 1)
    if header_info.banner and not header_info.identify:  # message board (#130): a banner under the header
        from ttywall.render import messages as M

        bh = M.banner_height(header_info.banner, cols, area.h)
        if bh:
            M.draw_banner(area.sub(0, 0, cols, bh), header_info.banner, phase)
            area = area.sub(0, bh, cols, area.h - bh)
    if header_info.identify:
        draw_big_text(area, header_info.display_id)
        return grid
    if bodies is not None and pixels is None and not scroll and header_info.game is None:
        key = (page_name, area.x, area.y, area.w, area.h, profile.name, phase, header_info.no_flash, header_info.timezone,
               header_info.time_format, header_info.camera_tiles, header_info.thumbnails, int(header_info.now),
               tuple(getattr(m, "id", m) for m in header_info.messages))  # the messages widget is per display
        hit = bodies.get(key)
        if hit is not None:
            _paste(grid, hit[0], area)
            grid.marks.extend(hit[1])
            grid.pixel_marks.extend(hit[2])
            return grid
        n0, p0 = len(grid.marks), len(grid.pixel_marks)
        _draw_body(store, grid, area, page_name, profile, phase, header_info, scroll, pixels, cols, rows)
        bodies[key] = (_snap(grid, area), grid.marks[n0:], grid.pixel_marks[p0:])
        return grid
    _draw_body(store, grid, area, page_name, profile, phase, header_info, scroll, pixels, cols, rows)
    return grid


def _snap(grid: Grid, area: Canvas) -> tuple:
    """The cells of ``area`` as rows of slices (for ``_paste``)."""
    c = grid.cols
    rows = []
    for y in range(area.y, area.y + area.h):
        a = y * c + area.x
        b = a + area.w
        rows.append((grid.cp[a:b], bytes(grid.fg[a:b]), bytes(grid.bg[a:b]), bytes(grid.attrs[a:b])))
    return tuple(rows)


def _paste(grid: Grid, snap: tuple, area: Canvas) -> None:
    c = grid.cols
    for k, (cp, fg, bg, at) in enumerate(snap):
        a = (area.y + k) * c + area.x
        b = a + area.w
        grid.cp[a:b], grid.fg[a:b], grid.bg[a:b], grid.attrs[a:b] = cp, fg, bg, at


def _draw_body(store: Any, grid: Grid, area: Canvas, page_name: str, profile: TermProfile, phase: int,
               header_info: HeaderInfo, scroll: Mapping[int, int] | None, pixels: Any, cols: int, rows: int) -> None:
    """The page below the header (and banner) into ``area``."""
    raw = store.pages.get(page_name)
    if raw is None:
        box = area.box("single", "UNKNOWN PAGE", "", W.C_AMBER)
        _draw_notice(box, [f"page '{page_name}' is not configured"])
        return
    try:
        page = parse_page(page_name, raw, profile.look)
    except Exception:
        log.exception("bad page %s", page_name)
        box = area.box("single", "BAD PAGE", "", W.C_RED)
        _draw_notice(box, [f"page '{page_name}' is invalid"], W.C_RED)
        return
    if isinstance(raw.get("game"), Mapping):  # #604: a game page (render/gamewidget.py)
        from ttywall.render.gamewidget import draw_game

        draw_game(area, header_info.game, raw["game"], cols, rows, pixels, grid.pixel_marks)
        return
    cams = (raw.get("graphics") or {}).get("cameras") if (raw.get("graphics") or {}).get("scene") == "cameras" else None
    if not page.boxes and cams and header_info.camera_tiles:
        _draw_camera_tiles(area, cams, raw.get("graphics") or {}, page_name)
        return
    if not page.boxes and cams:
        _draw_camera_text(store, area, raw.get("graphics") or {}, header_info.timezone, page_name,
                          header_info.thumbnails)
        return
    gfx = raw.get("graphics") or {}
    if not page.boxes and gfx.get("scene") == "clock":      # #164: the studio clock's text version (render/studiotext.py)
        from ttywall.render.studiotext import draw_clock_text

        draw_clock_text(store, area, gfx, header_info.timezone, header_info.time_format, page_name)
        return
    if not page.boxes and gfx.get("scene") == "weather":     # #599: the weather scene's text version (render/weathertext.py)
        from ttywall.render.weathertext import draw_weather_text

        draw_weather_text(store, area, gfx, header_info.timezone, page_name)
        return
    if not page.boxes and gfx.get("scene") == "photos":      # #905: one line, never a picture (render/phototext.py)
        from ttywall.render.phototext import draw_photos_text

        draw_photos_text(store, area, gfx, header_info.timezone, page_name)
        return
    if not page.boxes and gfx.get("scene") in pagescenes.PAGE_SCENES:   # #742: the source's own text widgets
        page = parse_page(page_name, {"boxes": pagescenes.text_boxes(gfx)}, profile.look)
    if not page.boxes:
        # an empty page (a new one, all boxes removed): say so; the header counters still show any problem
        msg = [f"page '{page_name}' has no boxes", "add some in the web interface: Pages"]
        top = max(0, area.h // 2 - 1)
        for i, ln in enumerate(msg):
            if top + i < area.h:
                area.text_ellipsis(max(0, (area.w - len(ln)) // 2), top + i, ln, area.w, W.C_GREY)
        return
    from ttywall.plugins.base import PixelEnv

    env = pixels if pixels is not None else PixelEnv(cameras=getattr(store, "cameras", None),
                                                     photos=getattr(store, "photos", None),
                                                     timezone=header_info.timezone)
    rects = box_rects(page, area.w, area.h)
    fit = [r for r in rects if r[3] >= MIN_BOX_W and r[4] >= (1 if r[0].widget == "strip" else MIN_BOX_H)]
    has_problems = any(b.widget == "problems" for b in page.boxes)
    if not fit or (has_problems and not any(r[0].widget == "problems" for r in fit)):
        # terminal too small for this page: keep only the essential PROBLEMS box
        prob = next((b for b in page.boxes if b.widget == "problems"), Box("problems", 0, 0, 1, 1))
        fit = [(prob, 0, 0, area.w, area.h)]
    strips: dict[int, str] = {}
    if len(fit) > 1:
        for k, r in enumerate(fit):
            word = collapsed_label(store, r[0])
            if word is not None:
                strips[k] = word
        if strips:
            fit = _reflow(fit, set(strips))
    for k, (b, x, y, w, h) in enumerate(fit):
        try:
            if k in strips:
                title = b.title or ("PROBLEMS" if b.widget == "problems" else b.widget.replace(".", " "))
                sub = area.sub(x, y, w, h)
                sub.text_ellipsis(0, 0, f"{title}  {strips[k]}", w, W.C_DIM)
                continue
            idx = next((i for i, pb in enumerate(page.boxes) if pb is b), len(page.boxes))
            _draw_box(store, area.sub(x, y, w, h), b, profile, phase, idx, grid.marks, scroll, env,
                      pixels is not None, grid.pixel_marks, header_info)
            if b.appearance is not None and b.appearance.fill:
                fill_box(area.sub(x, y, w, h))
        except Exception:
            log.exception("box %s failed", b.widget)
