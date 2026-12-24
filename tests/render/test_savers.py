"""Screensavers (#89): deterministic frames (golden), only glyphs the profile has, 16 colours, tick-based time."""
from __future__ import annotations

import os
import random
from pathlib import Path

import pytest

from ttywall.render import orbnet, savers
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
    ok = allowed(glyphs) | ({"▀", "▄", "▓"} if glyphs.half_blocks else set())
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
    assert [len(savers._solid(n)[1]) for n in savers.Wireframe.SOLIDS][:3] == [12, 12, 30]
    verts, edges = savers._solid("wordmark")  # the extruded lettering: every edge joins two vertices, front and back copies
    assert len(edges) > 60 and all(a < len(verts) and b < len(verts) for a, b in edges)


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


def test_heavy_savers_are_marked():
    assert sorted(n for n, c in savers.REGISTRY.items() if c.heavy) == ["fire", "plasma"]


def test_random_skips_heavy_unless_allowed():
    from ttywall.core import screensaver as ss

    heavy = frozenset(n for n, c in savers.REGISTRY.items() if c.heavy)
    cfg = ss.ScreensaverConfig(style="random")
    assert {ss.pick(cfg, i, heavy) for i in range(60)} == set(ss.SAVERS) - heavy
    cfg = ss.ScreensaverConfig(style="random", allow_heavy=True)
    assert {ss.pick(cfg, i, heavy) for i in range(60)} == set(ss.SAVERS)


def test_life_uses_half_block_pixels_where_the_font_has_them():
    s = savers.make("life", 60, 20, UNICODE_GLYPHS, seed=1)
    assert s.h == 40
    g = Grid(60, 20)
    s.draw(g)
    assert {chr(c) for c in g.cp} & set("▀▄█")
    assert max(g.bg) < 8  # a lower pixel is a background colour
    assert savers.make("life", 60, 20, LINUX_GLYPHS, seed=1).h == 20


def test_clock_shows_the_time_it_is_given_and_moves():
    s = savers.make("clock", 80, 23, LINUX_GLYPHS, seed=1)
    s.clock_text = "21:45"
    a = Grid(80, 23)
    s.draw(a)
    for _ in range(savers.Clock.DRIFT):
        s.step()
    b = Grid(80, 23)
    s.draw(b)
    assert a != b and any(c != 32 for c in a.cp)


@pytest.mark.parametrize("size", [(40, 7), (80, 23), (160, 44), (240, 66)])
def test_clock_keeps_am_pm_of_the_12h_format(size):
    cols, rows = size
    s = savers.make("clock", cols, rows, LINUX_GLYPHS, seed=1)
    s.clock_text = "10:45 PM"
    for _ in range(savers.Clock.DRIFT * 3 + 1):  # a few places, each one inside the grid
        g = Grid(cols, rows)
        s.draw(g)
        assert "PM" in "".join(chr(c) for c in g.cp)
        s.step()


@pytest.mark.parametrize("size", [(40, 8), (80, 23), (160, 44), (240, 66)])
def test_clock_shows_the_date_under_the_time_inside_the_grid(size):
    cols, rows = size
    s = savers.make("clock", cols, rows, LINUX_GLYPHS, seed=1)
    s.clock_text, s.date_text = "10:45 PM", "Tue 2026-12-22"
    for _ in range(12):  # a dozen places
        g = Grid(cols, rows)
        s.draw(g)
        lines = g.text_lines()
        at = [i for i, line in enumerate(lines) if "Tue 2026-12-22" in line]
        assert len(at) == 1 and any(line.strip() for line in lines[: at[0]])
        assert "PM" in "".join(lines)
        for _ in range(savers.Clock.DRIFT):
            s.step()


def test_snow_piles_up_and_melts_away():
    s = savers.make("snow", 40, 8, LINUX_GLYPHS, seed=1)
    deepest, melted = 0.0, False
    for _ in range(3000):
        s.step()
        assert max(s.pile) <= s.deep + 0.5
        deepest = max(deepest, max(s.pile))
        melted = melted or (deepest >= s.deep and not any(s.pile))
    assert deepest >= s.deep and melted


def test_boids_flock_together():
    s = savers.make("boids", 80, 23, LINUX_GLYPHS, seed=1)

    def agreement():  # share of birds whose arrow head is the most common one
        g = Grid(80, 23)
        s.draw(g)
        heads = [chr(c) for c in g.cp if chr(c) in "<>^v"]
        return max(heads.count(h) for h in "<>^v") / len(heads)

    before = agreement()
    seen = []
    for t in range(1500):
        s.step()
        if t > 500 and t % 50 == 0:
            seen.append(agreement())
    assert sum(seen) / len(seen) > before


def test_maze_is_solved_then_restarts():
    s = savers.make("maze", 41, 15, LINUX_GLYPHS, seed=2)
    for _ in range(400):
        s.step()
        if s.path and s.shown >= len(s.path):
            break
    assert s.path and s.shown >= len(s.path) and not s.stack
    assert s.path[0] == (1, 1) and s.path[-1] == (2 * s.mw - 1, 2 * s.mh - 1)
    for _ in range(savers.Maze.HOLD + 2):
        s.step()
    assert s.stack  # a new maze is being carved


# Measured bytes per second the differ emits for each saver at 240x67 at the default 5 fps, 600 ticks, stock linux
# console; the ceilings leave about 30 % over the measurement so a change that makes a saver hungrier fails here.
# The display's byte cap (max_kbytes, default 32) skips frames above it: tests/transport/test_screensaver.py.
KBPS_CEILING = {"rain": 29, "starfield": 35, "wireframe": 24, "flyby": 4, "bounce": 1, "life": 43, "pipes": 1.5,
                "fire": 44, "plasma": 40, "maze": 1.5, "aquarium": 4.5, "clock": 0.6,
                "fireworks": 5, "snow": 7.5, "boids": 4,
                "polylines": 31, "ant": 1, "sort": 11, "scribe": 1.8, "orb": 27}


def _kbps(name, glyphs, fps=5):
    from ttywall.render.diff import diff
    from ttywall.render.term import LINUX

    s = savers.make(name, 240, 66, glyphs, seed=1)
    s.clock_text, s.date_text = ("21:45", "Tue 2026-12-22") if name == "clock" else ("", "")
    prev, total, n = None, 0, 400
    for t in range(n):
        s.step()
        if t < 100:
            continue  # settle
        g = Grid(240, 67)
        s.draw(g, 1)
        total += len(diff(prev, g, LINUX)) if prev is not None else 0
        prev = g
    return total / (n - 100) * fps / 1000.0


@pytest.mark.parametrize("name", sorted(savers.REGISTRY))
def test_bandwidth_is_pinned(name):
    assert name in KBPS_CEILING
    kb = _kbps(name, LINUX_GLYPHS)
    assert kb < KBPS_CEILING[name], f"{name}: {kb:.1f} kB/s"


def test_density_hint_thins_the_busy_savers():
    for name in ("rain", "starfield", "flyby", "fireworks", "snow", "boids", "ant"):
        full = savers.make(name, 120, 40, LINUX_GLYPHS, seed=1)
        thin = savers.make(name, 120, 40, LINUX_GLYPHS, seed=1, density=0.3)
        attr = {"rain": "active", "starfield": "stars", "snow": "flakes", "boids": "birds", "ant": "ants"}.get(name)
        n = lambda s: (s.max_rockets if name == "fireworks" else s.want() if name == "flyby"
                       else sum(getattr(s, attr)) if name == "rain" else len(getattr(s, attr)))
        assert n(thin) < n(full), name
    assert savers.density_for(32) == 1.0 and savers.density_for(8) == 0.25 and savers.density_for(1) == 0.2


def test_flyby_terminal_shows_the_display_name_and_nothing_else_unsafe():
    s = savers.make("flyby", 80, 23, LINUX_GLYPHS, seed=1, label="desk\x1b[31m-1")
    assert "\x1b" not in s.label
    s._spawn(10.0, "named", 2, 3)
    g = Grid(80, 24)
    s.draw(g, 1)
    text = "".join(chr(c) for c in g.cp)
    assert s.label in text


def test_polylines_stay_on_screen_and_keep_a_trail():
    s = savers.make("polylines", 80, 23, UNICODE_GLYPHS, seed=1)
    assert s.h == 46
    for _ in range(2000):
        s.step()
        for corners, old, _colour in s.shapes:
            assert all(0 <= c[0] <= s.w - 1 and 0 <= c[1] <= s.h - 1 for c in corners)
            assert len(old) < s.trail


def test_ant_follows_langtons_rule_and_starts_again():
    s = savers.make("ant", 40, 8, LINUX_GLYPHS, seed=1)
    s.painted, s.ants = {}, [[10, 4, 0, 6]]
    s.STEPS = 1
    s.step()  # empty cell: paint it, turn right, walk
    assert s.painted == {(10, 4): 6} and s.ants[0][:3] == [11, 4, 1]
    s.painted[(11, 4)] = 2
    s.step()  # painted: clear it, turn left, walk
    assert (11, 4) not in s.painted and s.ants[0][:3] == [11, 3, 0]
    s.age = s.LIMIT - 1
    s.step()
    assert s.age == 0 and not s.painted


@pytest.mark.parametrize("algorithm", range(4))
def test_sort_sorts_and_shuffles_again(algorithm):
    s = savers.make("sort", 240, 66, LINUX_GLYPHS, seed=1)
    s.algorithm = algorithm
    s._shuffle()
    for ticks in range(1, 2000):
        s.step()
        if s.hold:
            break
    assert s.hold and s.values == sorted(s.values) and ticks < 2 * s.RUN
    for _ in range(s.HOLD + 1):
        s.step()
    assert s.values != sorted(s.values) and s.algorithm == (algorithm + 1) % 4


def test_scribe_learns_dreams_and_writes_its_line():
    s = savers.make("scribe", 60, 20, LINUX_GLYPHS, seed=1)
    errors, dreams, lines = [], 0, 0
    for _ in range(3000):
        lesson, tries, line = s.lessons, s.tries, s.line
        s.step()
        if s.lessons == 1 and s.tries != tries:
            errors.append(s.err)
        dreams += s.lessons != lesson and s.dream
        lines += s.line > line
    assert len(errors) >= 3 and errors[-1] < errors[0] / 3
    assert dreams >= 2 and lines >= 1 and len(s.known) == s.KNOWN


def test_orb_recalls_and_misses_by_its_measured_overlap():
    s = savers.make("orb", 60, 20, LINUX_GLYPHS, seed=1)
    seen, stall, last, since = [], 0, None, 0
    for _ in range(3000):
        phase = s.phase
        s.step()
        since = 0 if s.phase != last else since + 1
        last, stall = s.phase, max(stall, since)
        if phase == "settle" and s.phase != "settle":
            seen.append(s.outcome)
            assert (s.outcome == "recalled") == (s.net.m[s.target] >= 0.955)
    assert seen.count("recalled") > 20 and stall <= s.CALM


@pytest.mark.parametrize("pattern,verdict", [(1, "recalled"), (-1, "inverted pattern"), (0, "mixture")])
def test_orb_memory_names_what_it_holds(pattern, verdict):
    net = orbnet.Memory(random.Random(3), orbnet.sphere(120), 4)
    net.s = [pattern * v for v in net.pat[1]] if pattern else [net.rng.choice((-1, 1)) for _ in range(net.n)]
    net.bind()
    assert net.verdict(1) == verdict
    assert net.verdict(2) == ("wrong pattern" if pattern == 1 else verdict)


def test_orb_dims_after_a_miss():
    s = savers.make("orb", 40, 8, LINUX_GLYPHS, seed=1)
    s.begin()
    s.net.s = [-v for v in s.net.pat[s.target]]
    s.net.bind()
    s.judge()
    g = Grid(40, 8)
    s.draw(g)
    assert s.outcome == "inverted pattern" and s.phase == "doubt"
    assert {g.fg[i] for i, c in enumerate(g.cp) if c != ord(" ")} == {savers.DIM}
