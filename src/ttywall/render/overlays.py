"""The keyboard layer drawn over a rendered page (docs/architecture.md 17.8): selection and focus marks, and the
overlay boxes (help, problem details, box details, dashboard chooser, confirmation).

Everything here writes cells into a copy of the page's grid. Text comes from sources (untrusted) and passes
``Canvas.text``'s filter like all other text. Overlays never cover the header row or the footer row.
"""

from __future__ import annotations

import textwrap
from typing import Any, Sequence

from ttywall import __version__
from ttywall.core.severity import Severity
from ttywall.core.state import Problem, SourceState, Store
from ttywall.render import widgets as W
from ttywall.render.cells import BoxMark, Canvas, Grid, sanitize
from ttywall.render.term import TermProfile

# reverse video uses the theme's text and background roles (grey on black in every theme, also the mono one)
REV_FG, REV_BG = W.C_BLACK, W.C_GREY

Line = "str | tuple[str, int, bool]"


# ---- selection and focus ----------------------------------------------------------------------------------------


def draw_selection(grid: Grid, mark: BoxMark, key: str) -> bool:
    """Reverse video on the row showing ``key`` (never colour alone: the border cell in front of it is ``>``).
    False when that row is not drawn now (scrolled out, or gone)."""
    for y, x, w, k in mark.rows:
        if k != key:
            continue
        for xx in range(x, x + w):
            cp, _fg, _bg, attrs = grid.get(xx, y)
            grid.set(xx, y, cp, REV_FG, REV_BG, bool(attrs & 1))
        gx = x - 1 if x > 0 else x
        grid.set(gx, y, ">", REV_FG, REV_BG, True)
        return True
    return False


def draw_focus(grid: Grid, mark: BoxMark) -> None:
    """The focused box: its plain border turns bright (light blue, bold) and its title becomes ``[ TITLE ]`` in
    reverse video, so the focus is seen from across the room. A border in an alert colour (flashing red/amber)
    keeps its colour and its flashing; never colour alone: the title mark is always there."""
    if mark.w < 2 or mark.h < 2:
        return
    x0, y0, x1, y1 = mark.x, mark.y, mark.x + mark.w - 1, mark.y + mark.h - 1
    edge = [(x, y0) for x in range(x0, x1 + 1)] + [(x, y1) for x in range(x0, x1 + 1)] + \
           [(x0, y) for y in range(y0 + 1, y1)] + [(x1, y) for y in range(y0 + 1, y1)]
    for x, y in edge:
        if 0 <= x < grid.cols and 0 <= y < grid.rows:
            cp, fg, bg, attrs = grid.get(x, y)
            if fg in (W.C_GREY, W.C_DIM, W.C_WHITE, W.C_GREEN, W.C_LIGHTGREEN):
                grid.set(x, y, cp, W.C_LIGHTBLUE, bg, True)
    if mark.w < 8:
        return
    room = mark.w - 2 - 4
    title = sanitize(mark.title)
    if len(title) > room:
        title = title[: max(0, room - 1)] + "~"
    text = f"[ {title} ]"
    for i, ch in enumerate(text):
        grid.set(mark.x + 1 + i, mark.y, ch, REV_FG, REV_BG, True)


# ---- overlay frame ---------------------------------------------------------------------------------------------


def overlay_rect(cols: int, rows: int) -> tuple[int, int, int, int]:
    """(x, y, w, h) of an overlay: centred and bounded on a big grid, everything between the header row and the
    footer row on a grid smaller than 100x30."""
    area_h = max(0, rows - 2)
    if cols < 100 or rows < 30:
        return 0, 1, cols, area_h
    w = min(cols - 8, 96)
    h = min(area_h - 4, 30)
    return (cols - w) // 2, 1 + (area_h - h) // 2, w, h


def wrap(lines: Sequence[Any], width: int) -> list[tuple[str, int, bool]]:
    out: list[tuple[str, int, bool]] = []
    width = max(1, width)
    for ln in lines:
        text, fg, bold = (ln, W.C_TEXT, False) if isinstance(ln, str) else ln
        text = sanitize(text)
        if not text:
            out.append(("", fg, bold))
            continue
        indent = text[: len(text) - len(text.lstrip(" "))]
        for part in textwrap.wrap(text, width, subsequent_indent=indent,
                                  replace_whitespace=False, drop_whitespace=False, break_long_words=True) or [""]:
            out.append((part, fg, bold))
    return out


def draw_overlay(grid: Grid, profile: TermProfile, title: str, lines: Sequence[Any], scroll: int = 0,
                 right: str = "", selected: int | None = None) -> int:
    """Draw the overlay box; returns the largest useful scroll offset (the caller clamps its state to it).
    ``selected`` is a line index drawn in reverse (the chooser)."""
    x, y, w, h = overlay_rect(grid.cols, grid.rows)
    if w < 4 or h < 3:
        return 0
    root = Canvas(grid, glyphs=profile.glyphs)
    c = root.sub(x, y, w, h)
    c.fill(0, 0, w, h, " ", W.C_TEXT, W.C_BLACK)
    inner = c.box("single", title, right, W.C_GREY, W.C_BLACK, False, title_fg=W.C_WHITE, title_bold=True)
    pad = 1 if inner.w > 20 else 0
    body = wrap(lines, inner.w - 2 * pad)
    max_scroll = max(0, len(body) - inner.h)
    scroll = min(max(0, scroll), max_scroll)
    for i, (text, fg, bold) in enumerate(body[scroll: scroll + inner.h]):
        sel = selected is not None and scroll + i == selected
        if sel:
            inner.fill(0, i, inner.w, 1, " ", REV_FG, REV_BG)
            inner.text(pad, i, text, REV_FG, REV_BG, True)
        else:
            inner.text(pad, i, text, fg, W.C_BLACK, bold)
    if max_scroll:
        mark = f"{scroll + 1}-{min(len(body), scroll + inner.h)}/{len(body)}"
        c.text(max(2, w - 3 - len(mark)), h - 1, f" {mark} ", W.C_DIM, W.C_BLACK)
    return max_scroll


# ---- contents --------------------------------------------------------------------------------------------------


def _dur(seconds: float) -> str:
    return W.fmt_long_age(max(0, seconds))


def _kv(k: str, v: str, fg: int = W.C_TEXT, bold: bool = False) -> tuple[str, int, bool]:
    return (f"{k:<14}{v}", fg, bold)


def problem_lines(store: Store, p: Problem, *, now: float, tz: str, resolved_at: float | None = None) -> list[Any]:
    """Problem details (17.8): everything is in the store already; nothing secret, nothing to follow."""
    sev = W.SEV_WORD.get(p.severity, "?")
    lines: list[Any] = []
    if resolved_at is not None:
        lines.append((f"RESOLVED {W.format_clock(resolved_at, tz)[1]}", W.C_GREEN, True))
    lines.append(_kv("severity", {"CRIT": "critical", "WARN": "warning", "UNKN": "unknown", "INFO": "info",
                                  "OK": "ok"}.get(sev, sev), W.SEV_COLOR.get(p.severity, W.C_TEXT), True))
    lines.append(_kv("source", p.source_id))
    kind, _, obj = p.item_key.partition("/")
    lines.append(_kv("kind", kind if obj else "-"))
    lines.append(_kv("object", obj or p.item_key))
    lines.append(_kv("title", p.title, W.C_WHITE, True))
    lines.append(_kv("since", f"{W.format_clock(p.since, tz)[1]}  ({_dur(now - p.since)} ago)"))
    if p.synthetic:
        lines.append(_kv("acknowledged", "no (source problem)" if not p.acked else "yes"))
    elif resolved_at is not None:
        lines.append(_kv("acknowledged", "-"))
    else:
        at = store.ack_time(p.key)
        if at is not None:
            by = store.ack_by(p.key)
            lines.append(_kv("acknowledged", f"by {by or 'ttywall'} at {W.format_clock(at, tz)[1]}"))
        elif p.acked:
            lines.append(_kv("acknowledged", "upstream (the source reports its own)"))
        else:
            lines.append(_kv("acknowledged", "no"))
    try:
        view = store.view(p.source_id)
        st = view.status
        age = "never" if st.last_ok is None else f"{_dur(now - st.last_ok)} ago"
        lines.append(_kv("source state", f"{st.state.value}, last data {age}"))
    except Exception:  # noqa: BLE001 - the source may be gone
        pass
    lines.append("")
    lines.append(p.detail or "(no further detail)")
    return lines


def group_lines(store: Store, g: Any, *, now: float, tz: str) -> list[Any]:
    """A grouped row (problemgroups.py): what the members share, then one line per member."""
    first = g.first
    sev = W.SEV_WORD.get(first.severity, "?")
    lines: list[Any] = [
        _kv("problems", str(len(g.members)), W.C_WHITE, True),
        _kv("severity", sev, W.SEV_COLOR.get(first.severity, W.C_TEXT), True),
        _kv("source", first.source_id),
        _kv("check", g.check, W.C_WHITE, True),
        _kv("oldest", f"{W.format_clock(g.since, tz)[1]}  ({_dur(now - g.since)} ago)"),
        _kv("acknowledged", "yes" if g.acked else "no"),
    ]
    if len({p.detail for p in g.members}) == 1:  # the same for all; else each member line shows its own
        lines += ["", first.detail or "(no further detail)"]
    lines += ["", ("members", W.C_DIM, True)]
    for p in sorted(g.members, key=lambda q: q.since):
        obj = p.title.rpartition(" / ")[0] if " / " in p.title else p.title
        lines.append(f"{obj:<24} {W.fmt_age(now - p.since):>5}  {p.detail}")
    return lines


def box_lines(store: Store, mark: BoxMark, config: Any, *, now: float) -> list[Any]:
    lines: list[Any] = []
    if not mark.source:
        probs = store.problems()
        lines.append(_kv("box", mark.title))
        lines.append(_kv("shows", "all open problems"))
        lines.append(_kv("open", str(len(probs))))
    else:
        ptype = next((pc.type for pc in getattr(config, "plugins", ()) if pc.id == mark.source), "?")
        lines.append(_kv("source", mark.source))
        lines.append(_kv("plugin", ptype))
        try:
            view = store.view(mark.source)
        except Exception:  # noqa: BLE001
            lines.append(_kv("state", "unknown source", W.C_AMBER))
            return lines
        st = view.status
        colour = W.C_GREEN if st.state is SourceState.FRESH else W.C_AMBER
        lines.append(_kv("state", st.state.value.replace("_", " "), colour, True))
        lines.append(_kv("last data", "never" if st.last_ok is None else f"{_dur(now - st.last_ok)} ago"))
        if st.last_error:
            lines.append(_kv("last error", st.last_error))
        counts = {s: 0 for s in (Severity.CRIT, Severity.WARN, Severity.UNKNOWN, Severity.INFO, Severity.OK)}
        for it in view.items:
            counts[it.severity] = counts.get(it.severity, 0) + 1
        lines.append("")
        lines.append(_kv("items", ", ".join(f"{n} {W.SEV_WORD[s].lower()}" for s, n in counts.items() if n) or "none"))
    for c in mark.credits:
        lines.append(_kv("credit", c.text))
        if c.licence:
            lines.append(_kv("licence", c.licence))
        if c.url:
            lines.append(_kv("terms", c.url))
    hidden = max(0, len(mark.keys) - len(mark.rows))
    lines.append(_kv("rows", f"{len(mark.rows)} shown" + (f", {hidden} did not fit" if hidden else "")))
    if mark.source and any(p.id == mark.source and p.type == "timer" for p in getattr(config, "plugins", ())):
        lines += ["", ("timer in operate mode (the first one in the box)", W.C_DIM, True),
                  "s start    p pause / resume", "c cancel   + add one minute"]
    return lines


def board_lines(f: Any, row: str | None, operate: bool, fields: Sequence[Any]) -> tuple[list[Any], int | None]:
    """The opened box of a board (#812): its fields (or the rows of its list) with the one the keys change marked
    ``>`` (never colour alone). Returns the lines and the index of the marked one."""
    from ttywall.plugins.board import value_text

    lines: list[Any] = []
    selected = None
    if f["type"] == "list":
        rows = f.get("value") or []
        lines.append((f["label"], W.C_DIM, True))
        for i, r in enumerate(rows):
            if str(i) == row:
                selected = len(lines)
            lines.append(f"{'>' if str(i) == row else ' '} " + "  ".join(sanitize(c) for c in r))
        if not rows:
            lines.append("  empty")
        keys = ["Up/Down pick a row    - remove it (no pick: the last)    u undo"]
    else:
        wide = max((len(x["label"]) for x in fields), default=0)
        for x in fields:
            if x["id"] == f["id"]:
                selected = len(lines)
            lines.append((f"{'>' if x['id'] == f['id'] else ' '} {x['label']:<{wide}}  {sanitize(value_text(x))}",
                          W.C_TEXT, x["id"] == f["id"]))
        keys = ["Up/Down pick a field    + - change it    u undo"]
    lines.append("")
    lines += [(k, W.C_DIM, False) for k in keys] if operate \
        else [("This display cannot change boards (keyboard mode navigate).", W.C_DIM, False)]
    return lines, selected


def due_lines(rows: Sequence[Any], picked: str | None, operate: bool) -> tuple[list[Any], int | None]:
    """The opened box of due dates (#993): every date with the one ``d`` marks as done behind ``>``. ``rows``: as the
    engine evaluates them (``core/duedates.evaluate``)."""
    from ttywall.render.duemodel import days_text

    lines: list[Any] = []
    selected = None
    for r in rows:
        mark = r["id"] == picked
        if mark:
            selected = len(lines)
        left = "done" if r["done"] else days_text(r["days"])
        colour = W.C_DIM if r["done"] else W.C_TEXT
        lines.append((f"{'>' if mark else ' '} {r['due']}  {left:<16} {sanitize(r['name'])}", colour, mark))
    if not lines:
        lines.append("  no dates")
    lines.append("")
    lines.append(("Up/Down pick a row    d done (a one-off again: not done)    u undo" if operate
                  else "This display cannot change boards (keyboard mode navigate).", W.C_DIM, False))
    return lines, selected


def help_lines(mode: str, *, chooser: bool, display: str, dashboard: str, page: int, pages: int, client: str,
               rows_key: Sequence[tuple[str, str]], page_rows: Sequence[tuple[str, str, bool, bool]] = (),
               page_note: str = "", goto_key: str = "G", web: str = "") -> list[Any]:
    """``page_rows``: one ``(title, keys, current, too_small)`` per page of the dashboard, in order (#575)."""
    lines: list[Any] = []
    for k, what in rows_key:
        if not what:  # a section heading (the custom keys, #155)
            lines += ["", (k, W.C_DIM, True)]
        else:
            lines.append((f"{k:<22}{what}", W.C_TEXT, False))
    if page_rows:
        w = len(str(len(page_rows)))
        lines += ["", (f"Pages (1-9 jump, {goto_key} for the list)", W.C_DIM, True)]
        for i, (title, keys, cur, small) in enumerate(page_rows, 1):
            lines.append((f"{'>' if cur else ' '} {i:>{w}}  {keys:<3} {sanitize(title)}"
                          + ("  (shown)" if cur else "") + ("  (too small)" if small else ""),
                          W.C_AMBER if small else W.C_TEXT, cur))
        if page_note:
            lines.append((page_note, W.C_DIM, False))
    lines.append("")
    if mode != "operate":
        lines.append(("Not enabled on this display: acknowledge, mute, screen off (an administrator can allow "
                      "them in the display's keyboard mode).", W.C_DIM, False))
        lines.append("")
    lines.append(_kv("display", display))
    lines.append(_kv("dashboard", dashboard or "-"))
    lines.append(_kv("page", f"{page} of {pages}"))
    lines.append(_kv("client", client or "-"))
    lines.append(_kv("server", f"ttywall {__version__}"))
    if web:
        lines.append(_kv("web interface", sanitize(web)))
    return lines
