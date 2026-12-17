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


def diff(prev: Grid | None, new: Grid, profile: TermProfile) -> bytes:
    full = prev is None or prev.cols != new.cols or prev.rows != new.rows
    cols, rows = new.cols, new.rows
    out: list[str] = []
    sgr_cache: dict[tuple[int, int, int], str] = {}
    cur_style: tuple[int, int, int] | None = None  # unknown at start
    cx = cy = -1  # cursor position; cx == -1 means unknown

    ncp, nfg, nbg, nat = new.cp, new.fg, new.bg, new.attrs
    if not full:
        assert prev is not None
        pcp, pfg, pbg, pat = prev.cp, prev.fg, prev.bg, prev.attrs

    for y in range(rows):
        base = y * cols
        end = base + cols
        if full:
            changed = list(range(cols))
        else:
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


def attach_sequence(profile: TermProfile) -> bytes:
    parts = [f"{ESC}[0m"]
    if _is_linux(profile) and profile.palette:
        for n, rgb in enumerate(profile.palette[:16]):
            parts.append(f"{ESC}]P{n:X}{rgb}")
    parts += [f"{ESC}[?25l", f"{ESC}[?7l", f"{ESC}[2J", f"{ESC}[H"]
    return "".join(parts).encode("ascii")


def detach_sequence(profile: TermProfile) -> bytes:
    return f"{ESC}[0m{ESC}[?7h{ESC}[?25h{ESC}[2J{ESC}[H".encode("ascii")
