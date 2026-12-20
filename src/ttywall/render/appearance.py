"""Per-box appearance (#92): the ``appearance:`` of a page box, its checks and the frame it draws.

``appearance`` sits next to ``title`` and ``options`` of a box::

    - widget: problems
      at: [0, 0, 6, 6]
      appearance: {border: rounded, accent: cyan, title: center, state_tag: false, padding: 1}

Everything is optional; a box without ``appearance`` is drawn exactly as before. State always wins (17.6): a warn, crit
(flashing), acknowledged or stale box takes the state's colour whatever the accent, and ``border: none`` shows the state in
a coloured title bar. Accent colours are theme roles (slots of the 16-colour console), so themes recolour them (17.3).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, sanitize

BORDERS = ("single", "double", "heavy", "rounded", "ascii", "dashed", "none")
TITLES = ("left", "center", "hidden")
# accent / title colour: a theme role as the console slot it is drawn with (the theme's roles remap the slots)
ROLE_SLOT: dict[str, int] = {
    "dim": W.C_DIM, "accent": 13, "cyan": W.C_CYAN, "green": W.C_GREEN, "blue": W.C_BLUE, "magenta": W.C_MAGENTA,
    "grey": W.C_GREY, "white": W.C_WHITE, "info": W.C_LIGHTBLUE, "ok": W.C_LIGHTGREEN,
}

APPEARANCE_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "border": {"enum": list(BORDERS), "title": "Border",
                   "description": "unset: single, with the double (critical) and dotted (stale) lines of the alert state. "
                                  "none: no border, the widget gets the space and the state shows in a coloured title bar. "
                                  "rounded, heavy and dashed fall back to single where the console font lacks the glyphs"},
        "accent": {"enum": list(ROLE_SLOT), "title": "Accent colour",
                   "description": "theme role of the border and title; a state (warn, critical, stale) overrides it"},
        "title_color": {"enum": list(ROLE_SLOT), "title": "Title colour", "description": "default: the accent colour"},
        "title": {"enum": list(TITLES), "title": "Title", "description": "left (default), centre or hidden"},
        "state_tag": {"type": "boolean", "title": "State tag",
                      "description": "the state at the right of the title (ok, 1 warn); off hides it only while all is calm"},
        "padding": {"enum": [0, 1], "title": "Padding", "description": "empty cells between border and widget"},
        "fill": {"type": "boolean", "title": "Fill",
                 "description": "fill the box with the theme's fill colour (role fill; a theme without it shows no change). "
                                "State colours keep their own background"},
    },
}
# what a page or a theme can set for all its boxes (#535); a box's own appearance wins over the page's, the page's over the theme's
DEFAULT_KEYS = ("border", "title", "fill")
DEFAULT_PROPS: dict[str, Any] = {k: APPEARANCE_SCHEMA["properties"][k] for k in DEFAULT_KEYS}
DEFAULTS_SCHEMA: dict[str, Any] = {"type": "object", "additionalProperties": False, "properties": DEFAULT_PROPS}


@dataclass(frozen=True)
class Appearance:
    border: str | None = None
    accent: int | None = None
    title_color: int | None = None
    title: str = "left"
    state_tag: bool = True
    padding: int = 0
    fill: bool = False


def merge_defaults(box: Any, page: Any = None, theme: Any = ()) -> Mapping[str, Any]:
    """The box's appearance with the page's and the theme's defaults under it (box > page > theme), tolerant: a default
    that does not check is ignored."""
    out: dict[str, Any] = {}
    for layer in (dict(theme) if theme else {}, page, box):
        if isinstance(layer, Mapping):
            for k, v in layer.items():
                if layer is not box and k not in DEFAULT_KEYS:
                    continue
                if layer is not box and (isinstance(v, bool) != (k == "fill") or (k != "fill" and v not in DEFAULT_PROPS[k]["enum"])):
                    continue
                out[k] = v
    return out


def fill_box(canvas: Canvas) -> None:
    """The fill role (#535): every cell of the box on the plain background gets the fill colour. Cells with another
    background (the state's bars, flash colours, bars of a widget) keep theirs, so state always wins."""
    from ttywall.render.term import V_FILL

    g, w = canvas.grid, canvas.grid.cols
    for y in range(canvas.y, canvas.y + canvas.h):
        for i in range(y * w + canvas.x, y * w + canvas.x + canvas.w):
            if g.bg[i] == W.C_BLACK:
                g.bg[i] = V_FILL


def parse_appearance(raw: Any) -> Appearance | None:
    """The typed appearance, None when there is nothing to apply; a value that does not check is ignored (the
    server rejects it on a write, ``check_appearance``)."""
    if not isinstance(raw, Mapping) or not raw:
        return None
    b = raw.get("border")
    a, t = raw.get("accent"), raw.get("title_color")
    ti = raw.get("title")
    pad = raw.get("padding")
    return Appearance(
        border=b if b in BORDERS else None,
        accent=ROLE_SLOT.get(a) if isinstance(a, str) else None,
        title_color=ROLE_SLOT.get(t) if isinstance(t, str) else None,
        title=ti if ti in TITLES else "left",
        state_tag=raw.get("state_tag") is not False,
        padding=1 if pad == 1 and not isinstance(pad, bool) else 0,
        fill=raw.get("fill") is True,
    )


def check_appearance(raw: Any, where: str = "appearance", props: Mapping[str, Any] | None = None) -> list[tuple[str, str]]:
    """(option, message) of every wrong setting (empty = fine); never echoes the value."""
    if raw is None:
        return []
    if not isinstance(raw, Mapping):
        return [("", f"{where}: must be a mapping")]
    props = APPEARANCE_SCHEMA["properties"] if props is None else props
    out = []
    for k, v in raw.items():
        sch = props.get(k)
        if sch is None:
            out.append((str(k), f"{where}: unknown option {str(k)[:30]} (known: {', '.join(sorted(props))})"))
        elif "enum" in sch:
            if isinstance(v, bool) or v not in sch["enum"]:
                out.append((k, f"{where}.{k}: allowed: {', '.join(str(e) for e in sch['enum'])}"))
        elif not isinstance(v, bool):
            out.append((k, f"{where}.{k}: must be true or false"))
    return out


def draw_frame(canvas: Canvas, app: Appearance | None, bs: "W.BorderStyle", title: str, label: str,
               calm_fg: int | None = None) -> Canvas:
    """Draw the box frame and return the inner canvas. Without ``app`` this is today's ``Canvas.box`` call."""
    calm = bs.state is W.BoxState.CALM
    fg = calm_fg if (calm and calm_fg is not None) else bs.fg
    if app is None:
        return canvas.box(bs.style, title, label, fg, bs.bg, bs.bold, title_bold=True, accent=bs.accent)
    if calm and app.accent is not None and calm_fg is None:
        fg = app.accent  # a widget's own colour (the messages box's severity) wins over the accent
    tcol = app.title_color if (calm and app.title_color is not None) else None
    shown = title if app.title != "hidden" else ""
    # the state tag is never hidden once something is wrong (colour is not the only signal, 17.6)
    tag = label if (app.state_tag or not calm) else ""
    if app.border == "none":
        inner = _bar(canvas, bs, fg, tcol, shown, tag, app.title)
    else:
        style = app.border or bs.style
        if app.border == "single" and bs.state in (W.BoxState.CRIT_FLASH, W.BoxState.STALE):
            style = bs.style  # the double / dotted line is the state's second signal
        centre = app.title == "center" and bool(shown)
        inner = canvas.box(style, "" if centre else shown, tag, fg, bs.bg, bs.bold, title_fg=tcol, title_bold=True,
                           accent=bs.accent)
        if centre and canvas.w >= 2 and canvas.h >= 2:
            _centre_title(canvas, shown, tag, bs, fg if tcol is None else tcol)
    if app.padding and inner.w > 2 and inner.h > 2:
        inner = inner.sub(1, 1, inner.w - 2, inner.h - 2)
    return inner


def _centre_title(canvas: Canvas, title: str, tag: str, bs: "W.BorderStyle", fg: int) -> None:
    t = f" {sanitize(title)} "
    right = len(tag) + 2 if tag else 0
    room = canvas.w - 4 - right
    if room < 3:
        return
    if len(t) > room:
        t = t[: room - 1] + " "
    x = max(2, (canvas.w - len(t)) // 2)
    if x + len(t) > canvas.w - 2 - right:
        x = 2  # no room to centre beside the tag: left
    f, b, bold = bs.accent if bs.accent is not None else (fg, bs.bg, True)
    canvas.text(x, 0, t, f, b, bold)


def _bar(canvas: Canvas, bs: "W.BorderStyle", fg: int, tcol: int | None, title: str, tag: str, align: str) -> Canvas:
    """``border: none``: the title (and tag) on the first row; when there is a state the row is a coloured bar, in
    the flash colours while the box flashes."""
    if canvas.h < 1:
        return canvas
    calm = bs.state is W.BoxState.CALM
    if calm and not title and not tag:
        return canvas
    if calm:
        f, b, bold = (tcol if tcol is not None else fg), bs.bg, True
    elif bs.accent is not None:
        f, b, bold = bs.accent
    else:
        f, b, bold = W.C_BLACK, bs.fg, True  # inverse: black on the state's colour
    if not calm:
        canvas.fill(0, 0, canvas.w, 1, " ", f, b, bold)
    t, g = sanitize(title), sanitize(tag)
    right = f" {g} " if g else ""
    left = f" {t} " if t else ""
    if len(right) > canvas.w:
        right = ""
    room = canvas.w - len(right)
    if len(left) > room:
        left = left[: max(0, room - 1)] + " " if room >= 2 else ""
    x = 0
    if align == "center" and left:
        x = max(0, (room - len(left)) // 2)
    if left:
        canvas.text(x, 0, left, f, b, bold)
    if right:
        canvas.text(canvas.w - len(right), 0, right, f, b, bold)
    return canvas.sub(0, 1, canvas.w, canvas.h - 1)
