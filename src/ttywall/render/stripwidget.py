"""The core ``strip`` widget (issue #159): one line (two when narrow) with one coloured cell per source, such as
``K8S 8/8 · NET ok 14 ms · ICINGA 8w 4c(ack) · UPS 100% 1h``. No border: it is meant to sit in one or two rows.

Options (``OPTIONS_SCHEMA``): ``sources`` (the order; each an id or ``{source, label}``; default every source in
registration order), ``compact`` (no ``·`` separators, two spaces between cells) and ``hide_ok`` (leave out the
sources that are ok, green; stale, failed, missing and problem sources stay; ``all ok`` when none is left).

The text of a cell is the source's fact ``strip`` when it publishes one (a short string, the optional hook: a plugin
needs no API change to offer it), else the state and the open problems: ``ok``, ``2c 1w`` (crit, warn; ``u``
unknown), ``(ack)`` added when some are acknowledged, or ``stale`` / ``failed`` / ``auth failed``. The colour is the
worst severity: green, amber, red; a stale or failed source is dim amber / red. Text from sources is sanitised by
the canvas. When the cells do not fit in two lines the rest is replaced by ``+N``.
"""

from __future__ import annotations

from typing import Any, Mapping

from ttywall.core.severity import Severity
from ttywall.core.state import SourceState, Store
from ttywall.render import widgets as W
from ttywall.render.cells import Canvas, sanitize

MAX_SOURCES = 40
MAX_LINES = 2
MAX_STRIP = 40  # characters of a plugin's strip text

_SRC = {
    "oneOf": [
        {"type": "string", "maxLength": 64},
        {"type": "object", "additionalProperties": False, "required": ["source"],
         "properties": {"source": {"type": "string", "maxLength": 64}, "label": {"type": "string", "maxLength": 16}}},
    ]
}
OPTIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "sources": {"type": "array", "maxItems": MAX_SOURCES, "items": _SRC},
        "compact": {"type": "boolean"},
        "hide_ok": {"type": "boolean"},
    },
}


def shown_sources(options: Mapping[str, Any] | None) -> set[str]:
    """Source ids a strip names (empty when it shows every source)."""
    out: set[str] = set()
    for s in (options or {}).get("sources") or ():
        sid = s.get("source") if isinstance(s, Mapping) else s
        if isinstance(sid, str) and sid:
            out.add(sid)
    return out


def specs(store: Store, options: Mapping[str, Any]) -> list[tuple[str, str]]:
    """(source id, label) in display order."""
    raw = options.get("sources")
    if not isinstance(raw, list):
        return [(s, s.upper()) for s in store.source_ids()]
    out = []
    for s in raw[:MAX_SOURCES]:
        sid = s.get("source") if isinstance(s, Mapping) else s
        if not isinstance(sid, str) or not sid:
            continue
        label = s.get("label") if isinstance(s, Mapping) else None
        out.append((sid, str(label) if label else sid.upper()))
    return out


def cell(store: Store, sid: str, problems: list[Any] | None = None) -> tuple[str, int, bool]:
    """(text, colour, dim) of one source; ``problems`` is ``store.problems()`` when the caller has it."""
    if sid not in store.source_ids():
        return "missing", W.C_DIM, True
    view = store.view(sid)
    st = view.status.state
    if problems is None:
        problems = store.problems()
    probs = [p for p in problems if p.source_id == sid and not p.synthetic]
    unacked = [p for p in probs if not p.acked]
    n_crit = sum(1 for p in unacked if p.severity is Severity.CRIT)
    n_unk = sum(1 for p in unacked if p.severity is Severity.UNKNOWN)
    n_warn = len(unacked) - n_crit - n_unk
    if st is SourceState.AUTH_FAILED:
        return "auth failed", W.C_RED, True
    if st is SourceState.FAILED:
        return "failed", W.C_RED, True
    if st is SourceState.STALE:
        return ("stale" if view.status.last_ok is not None else "no data"), W.C_AMBER, True
    fact = view.facts.get("strip")
    text = sanitize(str(fact)).strip()[:MAX_STRIP] if isinstance(fact, str) and fact.strip() else ""
    if not text:
        bits = [f"{n}{c}" for n, c in ((n_crit, "c"), (n_warn, "w"), (n_unk, "u")) if n]
        acked = [p for p in probs if p.acked]
        for sev, c in ((Severity.CRIT, "c"), (Severity.WARN, "w"), (Severity.UNKNOWN, "u")):
            n = sum(1 for p in acked if p.severity is sev)
            if n:
                bits.append(f"{n}{c}(ack)")
        text = " ".join(bits) or "ok"
    if n_crit:
        return text, W.C_RED, False
    if n_warn or n_unk:
        return text, W.C_AMBER, False
    if probs:  # everything open is acknowledged: the colour of the worst one, not bold
        worst = max(p.severity for p in probs)
        return text, (W.C_RED if worst is Severity.CRIT else W.C_AMBER), True
    return text, W.C_LIGHTGREEN, False


def draw_strip(canvas: Canvas, store: Store, options: Mapping[str, Any]) -> None:
    """Draw the cells into ``canvas`` (the whole box, no border)."""
    if canvas.w <= 0 or canvas.h <= 0:
        return
    compact = bool(options.get("compact"))
    sep = "  " if compact else " \u00b7 "
    if canvas.glyphs.ellipsis != "\u2026" and not compact:
        sep = " | "  # ASCII profile: no middle dot
    problems = store.problems()
    cells = [(label, *cell(store, sid, problems)) for sid, label in specs(store, options)]
    if not cells:
        canvas.text_ellipsis(0, 0, "strip: no sources", canvas.w, W.C_DIM)
        return
    if options.get("hide_ok"):
        cells = [c for c in cells if not (c[2] == W.C_LIGHTGREEN and not c[3])]
        if not cells:
            canvas.text_ellipsis(0, 0, "all ok", canvas.w, W.C_LIGHTGREEN)
            return
    lines = min(MAX_LINES, canvas.h)
    x, y = 0, 0
    for i, (label, text, fg, dim) in enumerate(cells):
        label = sanitize(label)
        w = len(label) + 1 + len(text)
        lead = len(sep) if x else 0
        if x and x + lead + w > canvas.w:
            if y + 1 >= lines:
                rest = f"+{len(cells) - i}"
                if x + lead + len(rest) > canvas.w:
                    x = max(0, canvas.w - len(rest))
                    canvas.text(x, y, rest, W.C_DIM, max_w=len(rest))
                else:
                    canvas.text(x, y, sep + rest, W.C_DIM)
                return
            x, y, lead = 0, y + 1, 0
        if lead:
            canvas.text(x, y, sep, W.C_DIM)
            x += lead
        n = canvas.text(x, y, label, W.C_GREY, bold=True, max_w=canvas.w - x)
        n += canvas.text(x + n, y, " ", W.C_GREY)
        canvas.text(x + n, y, text, fg, bold=not dim)
        x += w
