"""KPI header strip (#11, docs/architecture.md 17.7): one row under the header with up to eight values read from
any source's facts or items (``dashboards.<id>.kpi``). A cell is ``LABEL value unit`` coloured by its thresholds;
cells share the width evenly and are separated by a dim bar; a narrow screen shows only the first cells that
get ten columns each. The specs are those of the core ``value`` widget."""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from ttywall.render import widgets as W
from ttywall.render.cells import Canvas
from ttywall.render.valuewidget import _arrow, read

_MIN_CELL = 10  # columns a cell needs for a short label and a value


def draw_kpi_strip(canvas: Canvas, store: Any, specs: Sequence[Mapping[str, Any]], now: float) -> None:
    w = canvas.w
    specs = specs[:max(1, w // _MIN_CELL)]  # a narrow screen shows the first cells that fit, not eight unreadable ones
    n = len(specs)
    if n == 0 or w < 8:
        return
    canvas.fill(0, 0, w, 1, " ", W.C_GREY, W.C_BLACK, False)
    sep = "|"
    cell = w // n
    for i, spec in enumerate(specs):
        rd = read(store, spec, str(spec.get("source") or ""), now)
        x0 = i * cell
        cw = cell if i < n - 1 else w - x0
        if i:
            canvas.text(x0, 0, sep, W.C_DIM)
            x0, cw = x0 + 1, cw - 1
        value = rd.text + (" " + rd.unit if rd.unit else "") + (" " + _arrow(canvas, rd.trend) if rd.trend else "")
        vw = min(len(value), cw - 2)
        lab_w = max(0, cw - vw - 2)
        label = rd.label.upper()
        if label and lab_w >= 2:
            canvas.text_ellipsis(x0 + 1, 0, label, lab_w, W.C_DIM if rd.dim else W.C_GREY)
        canvas.text_ellipsis(x0 + cw - vw - 1, 0, value, vw, rd.fg, bold=not rd.dim)
