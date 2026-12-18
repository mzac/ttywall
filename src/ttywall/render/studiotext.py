"""The text version of a studio clock page (#164): what text displays, the web mirror and ``/view`` show for a page with
``graphics: {scene: clock}`` and no boxes. A big-digit clock (``render/bignum.py``), a seconds bar, the date, the zones, a
countdown and the lamps as coloured labels. Pure text: never an error, never a picture."""
from __future__ import annotations

from typing import Any, Mapping

from ttywall.core import clockopts as CO
from ttywall.core.lamps import lamp_state
from ttywall.render import widgets as W
from ttywall.render.bignum import big_number, big_size, fit_best
from ttywall.render.cells import Canvas

# 16-colour slots of the console: red 1, green 2, yellow 3, blue 4, magenta 5, cyan 6, white 15
_SLOTS = {1: (205, 49, 49), 2: (13, 188, 121), 3: (229, 229, 16), 4: (36, 114, 200), 5: (188, 63, 188),
          6: (17, 168, 205), 15: (255, 255, 255)}


def nearest_slot(rgb: tuple[int, int, int]) -> int:
    """The 16-colour slot closest to ``rgb`` (by hue and brightness, plain distance is enough at this size)."""
    return min(_SLOTS, key=lambda k: sum((a - b) ** 2 for a, b in zip(_SLOTS[k], rgb)))


def draw_clock_text(store: Any, area: Canvas, graphics: Mapping[str, Any], default_tz: str, time_format: str,
                    page_name: str = "") -> None:
    try:
        o = CO.normalise(graphics, default_tz)
    except ValueError:
        area.text_ellipsis(0, 0, f"page {page_name!r}: bad clock options", area.w, W.C_RED)
        return
    now = float(store.clock())
    hf = o["hour_format"] if o["hour_format"] != "inherit" else ("12h" if time_format == "12h" else "24h")
    hm, ss, ampm = CO.clock_texts(now, o["tz"], hf)
    dt = CO.local(now, o["tz"])
    fg = nearest_slot(o["digits"])
    sfg = nearest_slot(o["seconds_ring"])
    extras: list[tuple[str, Any]] = []            # (kind, data) in drawing order; dropped from the end when short of rows
    if o["seconds"] != "off":
        extras.append(("bar", int(ss)))
    if o["date"]:
        extras.append(("date", f"{dt.strftime('%a')} {dt.day} {dt.strftime('%b')} {dt.year}"))
    if o["tz_label"]:
        extras.append(("date", CO.zone_text(dt)))
    if o["countdown"]:
        label, left = CO.countdown_remaining(o["countdown"], now, o["tz"])
        extras.append(("cd", f"{label} {CO.fmt_countdown(left)}"))
    if o["zones"]:
        extras.append(("zones", "   ".join(f"{lab} {CO.clock_texts(now, tz, hf)[0].strip()}" for lab, tz in o["zones"])))
    if o["lamps"]:
        extras.append(("lamps", None))
    keep = len(extras)
    text = hm.strip()
    k, style = fit_best(text, area.w, max(1, area.h - keep), area.glyphs, 32)
    while not k and keep > 1:                      # not enough room for big digits with all rows: drop the least important
        keep -= 1
        drop = next((i for i in (1, 2, 3, 0) if i < len(extras) and extras[i][0] != "lamps"), len(extras) - 1)
        del extras[drop]
        k, style = fit_best(text, area.w, max(1, area.h - len(extras)), area.glyphs, 32)
    rows = min(len(extras), max(0, area.h - 1))
    if not k:                                       # plain text, one line
        s = f"{text}{(' ' + ampm) if ampm else ''}:{ss}" if o["seconds"] != "off" else text
        area.text_ellipsis(max(0, (area.w - len(s)) // 2), max(0, area.h // 2), s, area.w, fg, bold=True)
        return
    bw, bh = big_size(text, area.glyphs, k, style)
    top = max(0, (area.h - bh - rows) // 2)
    big_number(area, max(0, (area.w - bw) // 2), top, text, fg, k, style=style)
    y = top + bh
    for kind, data in extras[:rows]:
        if y >= area.h:
            break
        if kind == "bar":
            label = f" :{ss}" + (f" {ampm}" if ampm else "")
            bw_ = max(0, min(area.w - len(label), 60))
            x0 = max(0, (area.w - bw_ - len(label)) // 2)
            full = area.glyphs.shades[-1]
            empty = area.glyphs.shades[1] if len(area.glyphs.shades) > 1 else "."
            filled = round(bw_ * data / 60.0)
            for i in range(bw_):
                area.put(x0 + i, y, full if i < filled else empty, sfg if i < filled else W.C_DIM)
            area.text(x0 + bw_, y, label, sfg, bold=True)
        elif kind == "lamps":
            _lamps(store, area, y, o["lamps"])
        else:
            area.text_ellipsis(max(0, (area.w - len(data)) // 2), y, data, area.w, W.C_GREY if kind != "cd" else sfg,
                               bold=kind == "cd")
        y += 1


def _lamps(store: Any, area: Canvas, y: int, lamps: tuple) -> None:
    """One row of ``[LABEL]`` per lamp: lit ones bold in the lamp's colour, off ones dim, unknown ones ``?``."""
    parts = []
    for label, src, fact, item, on, colour in lamps:
        st = lamp_state(store, src, fact, item, on)
        parts.append((f"[{label}]" if st else f"[{label}]" if st is False else f"[{label}?]", st, nearest_slot(colour)))
    total = sum(len(p[0]) for p in parts) + 2 * (len(parts) - 1)
    x = max(0, (area.w - total) // 2)
    for s, st, slot in parts:
        area.text(x, y, s, slot if st else W.C_DIM, bold=bool(st), max_w=max(0, area.w - x))
        x += len(s) + 2
