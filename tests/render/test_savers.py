"""Screensavers (#89): deterministic frames (golden), only glyphs the profile has, 16 colours, tick-based time."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from ttywall.render import savers
from ttywall.render.cells import Grid
from ttywall.render.term import ASCII_GLYPHS, LINUX_BLOCKS_GLYPHS, LINUX_GLYPHS, UNICODE_GLYPHS

GOLDEN = Path(__file__).resolve().parents[1] / "golden" / "savers"
PROFILES = {"linux": LINUX_GLYPHS, "xterm-ascii": ASCII_GLYPHS}
LATIN1_SYMBOLS = set("§±µ¶×÷Ø¦")


def frames(name, glyphs, cols, rows, which=(0, 1, 50)):
    s = savers.make(name, cols, rows, glyphs, seed=1)
    out, g = {}, None
    for t in range(max(which) + 1):
        if t in which:
            g = Grid(cols, rows)
            s.draw(g)
            out[t] = g
        s.step()
    return out


def allowed(glyphs):
    if glyphs == ASCII_GLYPHS:
        return {chr(c) for c in range(32, 127)}
    # stock linux console: ASCII, Latin-1 and the few symbols of the glyph set
    boxes = {c for b in (glyphs.single, glyphs.double) for c in (b.h, b.v, b.tl, b.tr, b.bl, b.br)}
    return {chr(c) for c in range(32, 127)} | LATIN1_SYMBOLS | {"·", glyphs.bullet} | boxes | set("░▒█")


@pytest.mark.parametrize("name", sorted(savers.REGISTRY))
@pytest.mark.parametrize("prof", sorted(PROFILES))
@pytest.mark.parametrize("size", [(40, 8), (120, 30)])
def test_golden_frames(name, prof, size):
    cols, rows = size
    text = []
    for t, g in frames(name, PROFILES[prof], cols, rows).items():
        text.append(f"-- frame {t}")
        text.extend(g.text_lines())
    got = "\n".join(text) + "\n"
    path = GOLDEN / f"{name}_{prof}_{cols}x{rows}.txt"
    if os.environ.get("UPDATE_GOLDEN") or not path.exists():
        path.write_text(got)
        if not os.environ.get("UPDATE_GOLDEN"):
            pytest.fail(f"golden {path.name} was missing and has been written: review and commit it")
    assert got == path.read_text()


@pytest.mark.parametrize("name", sorted(savers.REGISTRY))
@pytest.mark.parametrize("glyphs", [LINUX_GLYPHS, LINUX_BLOCKS_GLYPHS, UNICODE_GLYPHS, ASCII_GLYPHS])
def test_only_profile_glyphs_and_console_colours(name, glyphs):
    ok = allowed(glyphs) | ({"▀", "▄"} if glyphs.half_blocks else set())
    s = savers.make(name, 80, 23, glyphs, seed=7)
    for _ in range(500):
        s.step()
        g = Grid(80, 23)
        s.draw(g)
        assert {chr(c) for c in g.cp} <= ok
        assert max(g.fg) < 16 and max(g.bg) < 16


@pytest.mark.parametrize("name", sorted(savers.REGISTRY))
def test_same_seed_same_frames_and_something_moves(name):
    a = frames(name, LINUX_GLYPHS, 60, 20, which=(0, 30))
    b = frames(name, LINUX_GLYPHS, 60, 20, which=(0, 30))
    assert a[30] == b[30]
    assert a[0] != a[30]


@pytest.mark.parametrize("name", sorted(savers.REGISTRY))
def test_draw_stays_inside_the_given_rows(name):
    s = savers.make(name, 40, 8, LINUX_GLYPHS, seed=3)
    for _ in range(60):
        s.step()
    g = Grid(40, 10)
    s.draw(g, top=1)
    assert all(chr(c) == " " for c in g.cp[:40]) and all(chr(c) == " " for c in g.cp[9 * 40:])


@pytest.mark.parametrize("name", sorted(savers.REGISTRY))
@pytest.mark.parametrize("size", [(160, 45), (240, 67)])
def test_big_screens_fill_and_stay_cheap(name, size):
    """160x45 must not break, 240x67 is the target: the saver covers the screen and a frame (step + draw) stays well
    under the frame time in pure Python (generous bound: CI machines are slow)."""
    import time

    cols, rows = size
    s = savers.make(name, cols, rows, LINUX_GLYPHS, seed=1)
    for _ in range(40):
        s.step()
    t0 = time.perf_counter()
    n = 20
    for _ in range(n):
        s.step()
        g = Grid(cols, rows)
        s.draw(g)
    assert (time.perf_counter() - t0) / n < 0.05
    used = [i for i, c in enumerate(g.cp) if c != ord(" ")]
    if not s.fills:  # a figure that moves in the area (wireframe, bounce, flyby, pipes): it only has to draw something
        assert used
        return
    assert {i % cols for i in used} and max(i % cols for i in used) > cols * 3 // 4
    assert max(i // cols for i in used) > rows // 2


def test_wireframe_solids_have_their_edges():
    assert [len(savers._solid(n)[1]) for n in savers.Wireframe.SOLIDS] == [12, 12, 30]


def test_half_block_profiles_get_finer_wireframe_and_ascii_slopes():
    a = Grid(60, 16)
    s = savers.make("wireframe", 60, 15, UNICODE_GLYPHS, seed=1)
    s.draw(a, top=1)
    assert {chr(c) for c in a.cp} & set("▀▄█")
    b = Grid(60, 16)
    s = savers.make("wireframe", 60, 15, ASCII_GLYPHS, seed=1)
    s.draw(b, top=1)
    assert {chr(c) for c in b.cp} - {" "} <= set("-|/\\")


def test_registry_matches_the_names_in_core():
    from ttywall.core import screensaver as ss

    assert tuple(savers.REGISTRY) == ss.SAVERS
