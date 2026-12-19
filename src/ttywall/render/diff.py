"""Cell-grid differ: turns (previous grid, new grid) into terminal bytes.

Only absolute cursor addressing is used (never CR/LF/scroll). Autowrap is off
after ``attach_sequence`` so the bottom-right cell may be written; after
writing the last column the cursor position is treated as unknown.
"""

from __future__ import annotations

from ttywall.render.cells import ATTR_BOLD, PLACEHOLDER, Grid, cell_char
from ttywall.render.term import TermProfile

ESC = "\x1b"


def _is_linux(profile: TermProfile) -> bool:
    return profile.name.startswith("linux")


def sgr_for(profile: TermProfile, fg: int, bg: int, bold: bool) -> str:
    """Absolute SGR (always starts with a reset) for one cell style.

    On linux the reset state is known (fg 7, bg 0) so default params are
    omitted; bold selects the bright variant and bright backgrounds fold.
    """
    parts = ["0"]
    if _is_linux(profile):
        if bold or fg >= 8:
            parts.append("1")
        f = fg & 7
        b = bg & 7
        if f != 7:
            parts.append(str(30 + f))
        if b != 0:
            parts.append(str(40 + b))
    else:
        if bold:
            parts.append("1")
        parts.append(str(30 + fg) if fg < 8 else str(90 + fg - 8))
        parts.append(str(40 + bg) if bg < 8 else str(100 + bg - 8))
    return f"{ESC}[{';'.join(parts)}m"


def _move(x: int, y: int) -> str:
    return f"{ESC}[{y + 1};{x + 1}H"


def _ch(cp: int) -> str:
    """Exactly one cell of output for a grid code point (defence in depth for
    grids filled through ``Grid.set`` without ``Canvas`` sanitizing)."""
    if 32 <= cp < 0x7F:
        return chr(cp)
    if cp > 0x10FFFF or cp < 0:
        return PLACEHOLDER
    return cell_char(chr(cp)) or " "


_BOLD_ONLY = bytes(a & ATTR_BOLD for a in range(256))


class _CharMap(dict):
    """code point -> the one output character ``_ch`` gives it, computed once per distinct value."""

    def __missing__(self, cp: int) -> str:
        c = self[cp] = _ch(cp)
        return c


def _full_paint(new: Grid, profile: TermProfile) -> bytes:
    """Every cell, one cursor move per row and one SGR per run of equal style; the same bytes the cell loop of
    ``diff`` writes for a grid without a predecessor (a full paint never has a gap to skip)."""
    cols, rows = new.cols, new.rows
    out: list[str] = []
    sgr_cache: dict[tuple[int, int, int], str] = {}
    chars = _CharMap()
    cur_style: tuple[int, int, int] | None = None
    ncp, nfg, nbg = new.cp, new.fg, new.bg
    bold = new.attrs.translate(_BOLD_ONLY)
    for y in range(rows):
        a = y * cols
        b = a + cols
        if cols == 0:
            continue
        out.append(_move(0, y))
        # style key per cell as one int, so runs are found without building tuples
        keys = [(f << 16) | (g << 8) | t for f, g, t in zip(nfg[a:b], nbg[a:b], bold[a:b])]
        text = "".join(map(chars.__getitem__, ncp[a:b]))
        start = 0
        for x in range(1, cols + 1):
            if x < cols and keys[x] == keys[start]:
                continue
            k = keys[start]
            style = (k >> 16, (k >> 8) & 0xFF, k & 0xFF)
            if style != cur_style:
                s = sgr_cache.get(style)
                if s is None:
                    s = sgr_cache[style] = sgr_for(profile, style[0], style[1], bool(style[2]))
                out.append(s)
                cur_style = style
            out.append(text[start:x])
            start = x
    return "".join(out).encode("utf-8")


def diff(prev: Grid | None, new: Grid, profile: TermProfile) -> bytes:
    full = prev is None or prev.cols != new.cols or prev.rows != new.rows
    if prev is None or full:
        return _full_paint(new, profile)
    cols, rows = new.cols, new.rows
    out: list[str] = []
    sgr_cache: dict[tuple[int, int, int], str] = {}
    cur_style: tuple[int, int, int] | None = None  # unknown at start
    cx = cy = -1  # cursor position; cx == -1 means unknown

    ncp, nfg, nbg, nat = new.cp, new.fg, new.bg, new.attrs
    pcp, pfg, pbg, pat = prev.cp, prev.fg, prev.bg, prev.attrs

    for y in range(rows):
        base = y * cols
        end = base + cols
        if (
            pcp[base:end] == ncp[base:end]
            and pfg[base:end] == nfg[base:end]
            and pbg[base:end] == nbg[base:end]
            and pat[base:end] == nat[base:end]
        ):
            continue
        changed = [
            x
            for x in range(cols)
            if pcp[base + x] != ncp[base + x]
            or pfg[base + x] != nfg[base + x]
            or pbg[base + x] != nbg[base + x]
            or pat[base + x] != nat[base + x]
        ]
        for x in changed:
            i = base + x
            style = (nfg[i], nbg[i], nat[i] & ATTR_BOLD)
            if cy == y and cx != -1 and x >= cx:
                gap = x - cx
                if gap:
                    mv = _move(x, y)
                    cost = sum(1 if ncp[base + k] < 128 else 3 for k in range(cx, x))
                    ok = cost < len(mv) and cur_style is not None
                    if ok:
                        for k in range(cx, x):
                            j = base + k
                            if (nfg[j], nbg[j], nat[j] & ATTR_BOLD) != cur_style:
                                ok = False
                                break
                    if ok:
                        out.append("".join(_ch(ncp[base + k]) for k in range(cx, x)))
                    else:
                        out.append(mv)
            else:
                out.append(_move(x, y))
            if style != cur_style:
                s = sgr_cache.get(style)
                if s is None:
                    s = sgr_cache[style] = sgr_for(profile, style[0], style[1], bool(style[2]))
                out.append(s)
                cur_style = style
            out.append(_ch(ncp[i]))
            cy = y
            cx = x + 1 if x + 1 < cols else -1  # wrap is off: cursor sticks, treat as unknown
    return "".join(out).encode("utf-8")


def palette_sequence(profile: TermProfile, *, reset: bool = False) -> bytes:
    """Set the 16-colour palette of ``profile``: ``ESC ] P`` on the linux console, OSC 4 on xterm-like terminals.
    With ``reset`` and no palette on an xterm profile: OSC 104 (back to the terminal's own colours). Empty when
    there is nothing to say (the linux profile without a palette)."""
    if _is_linux(profile):
        if not profile.palette:
            return b""
        return "".join(f"{ESC}]P{n:X}{rgb}" for n, rgb in enumerate(profile.palette[:16])).encode("ascii")
    if profile.palette:
        return "".join(f"{ESC}]4;{n};rgb:{rgb[0:2]}/{rgb[2:4]}/{rgb[4:6]}{ESC}\\"
                       for n, rgb in enumerate(profile.palette[:16])).encode("ascii")
    return f"{ESC}]104{ESC}\\".encode("ascii") if reset else b""


def attach_sequence(profile: TermProfile) -> bytes:
    pal = palette_sequence(profile).decode("ascii")
    return f"{ESC}[0m{pal}{ESC}[?25l{ESC}[?7l{ESC}[2J{ESC}[H".encode("ascii")


def detach_sequence(profile: TermProfile) -> bytes:
    reset = f"{ESC}]104{ESC}\\" if not _is_linux(profile) and profile.palette else ""
    return f"{ESC}[0m{ESC}[?7h{ESC}[?25h{reset}{ESC}[2J{ESC}[H".encode("ascii")
