from __future__ import annotations

import random

import pytest

from ttywall.render.cells import Grid
from ttywall.render.diff import attach_sequence, detach_sequence, diff
from ttywall.render.term import LINUX, XTERM, XTERM_ASCII
from tests.render.termmodel import normalize, replay

PROFILES = [LINUX, XTERM, XTERM_ASCII]
CHARS = "abcXYZ019 ─│┌█░·•"


def rand_grid(rng: random.Random, cols: int, rows: int, density: float = 1.0) -> Grid:
    g = Grid(cols, rows)
    for y in range(rows):
        for x in range(cols):
            if rng.random() < density:
                g.set(x, y, rng.choice(CHARS), rng.randrange(16), rng.randrange(16), rng.random() < 0.3)
    return g


def mutate(rng: random.Random, g: Grid, n: int) -> Grid:
    g = g.copy()
    for _ in range(n):
        x, y = rng.randrange(g.cols), rng.randrange(g.rows)
        g.set(x, y, rng.choice(CHARS), rng.randrange(16), rng.randrange(16), rng.random() < 0.3)
    return g


@pytest.mark.parametrize("profile", PROFILES, ids=lambda p: p.name)
def test_full_repaint_random(profile):
    rng = random.Random(1)
    for cols, rows in [(1, 1), (5, 3), (40, 8), (80, 24)]:
        g = rand_grid(rng, cols, rows)
        out = diff(None, g, profile)
        assert b"\n" not in out and b"\r" not in out
        assert replay(profile, cols, rows, out) == normalize(g, profile)


@pytest.mark.parametrize("profile", PROFILES, ids=lambda p: p.name)
def test_incremental_sequence(profile):
    rng = random.Random(7)
    cols, rows = 60, 20
    cur = rand_grid(rng, cols, rows)
    chunks = [diff(None, cur, profile)]
    for n in (1, 3, 10, 80, 400, 0, 5):
        nxt = mutate(rng, cur, n)
        chunks.append(diff(cur, nxt, profile))
        cur = nxt
        assert replay(profile, cols, rows, *chunks) == normalize(cur, profile)


def test_size_change_is_full_repaint():
    g1, g2 = Grid(10, 5), Grid(12, 5)
    g2.set(3, 3, "x")
    assert diff(g1, g2, XTERM) == diff(None, g2, XTERM)


def test_identical_is_empty():
    g = rand_grid(random.Random(3), 30, 10)
    assert diff(g, g.copy(), LINUX) == b""


def test_bottom_right_and_no_wrap():
    # fill everything including bottom-right; model asserts no write past edge
    g = Grid(20, 6)
    g.fill(0, 0, 20, 6, "#", 2, 1)
    out = diff(None, g, LINUX)
    assert b"\n" not in out
    assert replay(LINUX, 20, 6, out) == g
    # changing only the bottom-right cell works and needs no wrap
    g2 = g.copy()
    g2.set(19, 5, "Z", 3, 0)
    out2 = diff(g, g2, LINUX)
    assert b"\n" not in out2
    assert replay(LINUX, 20, 6, out, out2) == g2


def test_run_merging_and_gap_writethrough():
    prev = Grid(80, 3)
    new = prev.copy()
    for x in (10, 12):  # one unchanged cell between: cheaper to write through
        new.set(x, 1, "x")
    out = diff(prev, new, XTERM).decode()
    assert out.count("\x1b[2;") == 1
    far = prev.copy()
    far.set(10, 1, "x")
    far.set(60, 1, "x")
    assert diff(prev, far, XTERM).decode().count("\x1b[2;") == 2


def test_sgr_only_on_change():
    g = Grid(20, 2)
    for x in range(10):
        g.set(x, 0, "a", 2, 0)
    out = diff(Grid(20, 2), g, XTERM).decode()
    assert out.count("m") == 1  # one SGR for the whole run


def test_linux_sgr_mapping():
    g = Grid(4, 1)
    g.set(0, 0, "a", 9, 12)  # bright fg, bright bg
    out = diff(None, g, LINUX).decode()
    assert "\x1b[0;1;31;44m" in out
    out = diff(None, g, XTERM).decode()
    assert "\x1b[0;91;104m" in out


def test_byte_budgets_240x67():
    rng = random.Random(5)
    g = rand_grid(rng, 240, 67, density=0.3)
    g2 = g.copy()
    g2.set(100, 30, "Q", 7, 0)
    assert len(diff(g, g2, LINUX)) < 20
    g3 = g.copy()
    g3.set(239, 66, "Q", 7, 0)
    assert len(diff(g, g3, LINUX)) < 20
    full = diff(None, g, LINUX)
    assert len(full) < 120_000  # random noise is the worst case


def test_attach_detach():
    a = attach_sequence(LINUX).decode()
    assert a.startswith("\x1b[0m") and "\x1b]P0" in a and a.count("\x1b]P") == 16
    assert "\x1b[?25l" in a and "\x1b[?7l" in a and a.endswith("\x1b[2J\x1b[H")
    x = attach_sequence(XTERM).decode()
    assert "\x1b]P" not in x
    d = detach_sequence(LINUX).decode()
    assert d == "\x1b[0m\x1b[?7h\x1b[?25h\x1b[2J\x1b[H"


UNTRUSTED = [
    "Living room \U0001F6CB\ufe0f sofa",  # emoji + variation selector
    "温度センサー kitchen",  # CJK (wide)
    "Cafe\u0301 e\u0301\u0302 n\u0303",  # combining marks
    "a\u200db\u202eevil\u202c c\u2066x\u2069",  # ZWJ, bidi override, isolates
    "\U0001F468\u200d\U0001F469\u200d\U0001F467 family",  # ZWJ emoji sequence
    "\U0001F1E8\U0001F1E6 flag \ue000 pua",  # regional indicators, private use
]


@pytest.mark.parametrize("profile", [LINUX, XTERM])
def test_untrusted_text_keeps_cursor_in_sync(profile):
    """Emoji, CJK, combining and format characters in plugin text must not
    desync the terminal from the differ's model (each cell = one column)."""
    from ttywall.render.cells import Canvas

    cols, rows = 40, len(UNTRUSTED) + 1
    g = Grid(cols, rows)
    c = Canvas(g, glyphs=profile.glyphs)
    for y, s in enumerate(UNTRUSTED):
        c.text(0, y, s, fg=2)
        c.text(30, y, "|END", fg=3)  # anything after the text must land in place
    c.box("single", "\U0001F525 hot \u4e2d", "x\u0301")
    out = attach_sequence(profile) + diff(None, g, profile)
    assert replay(profile, cols, rows, out) == normalize(g, profile)
    # an incremental diff that skips cells must also land correctly
    g2 = g.copy()
    Canvas(g2, glyphs=profile.glyphs).text(35, 2, "\u00e9\u00e9", fg=1)
    assert replay(profile, cols, rows, out, diff(g, g2, profile)) == normalize(g2, profile)
    text = "\n".join(g.text_lines())
    assert "afé é ñ" in text  # NFC keeps composable accents (col 0 is the border)
    assert "\u200d" not in text and "\u202e" not in text


def test_differ_maps_raw_wide_codepoints():
    g = Grid(6, 1)
    g.set(0, 0, "\u4e2d")  # bypasses Canvas sanitizing
    g.set(1, 0, "\u0301")
    g.set(2, 0, "Z")
    out = diff(None, g, XTERM)
    m = replay(XTERM, 6, 1, out)
    assert chr(m.get(2, 0)[0]) == "Z"


def test_full_paint_one_move_per_row_and_runs():
    from ttywall.render.diff import diff as _diff
    from ttywall.render.term import LINUX as _L

    g = Grid(6, 3)
    for i in range(18):
        g.cp[i] = 65 + i
        g.fg[i] = 2 if (i % 6) < 3 else 7
    out = _diff(None, g, _L).decode()
    import re

    assert len(re.findall(r"\x1b\[\d+;\d+H", out)) == 3  # one cursor move per row
    assert "ABC" in out and "DEF" in out  # a style run is written as one piece
