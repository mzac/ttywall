"""Golden frames of the keyboard layer (17.8): hint bar with a selection, and each overlay, at 240x67, 160x45 and
40x8 in both glyph profiles (the stock console font and a terminal with Unicode). Regenerate only on an intended
visual change: ``UPDATE_GOLDEN=1``."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.conftest import FakeClock
from tests.transport.test_keys import Rig
from ttywall.core.severity import Severity
from ttywall.core.state import Item, Snapshot
from ttywall.render.term import LINUX, XTERM

GOLDEN = Path(__file__).resolve().parents[1] / "golden" / "keys"
SIZES = [(240, 67), (160, 45), (40, 8)]
PROFILES = {"linux": LINUX, "xterm": XTERM}


def dump(g) -> str:
    """The text, then one style character per cell (a legend of fg/bg/bold follows): compact and reviewable."""
    out = list(g.text_lines())
    styles: dict[tuple, str] = {}
    letters = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    rows = []
    for y in range(g.rows):
        row = []
        for x in range(g.cols):
            i = y * g.cols + x
            k = (g.fg[i], g.bg[i], g.attrs[i] & 1)
            if k not in styles:
                styles[k] = letters[len(styles) % len(letters)]
            row.append(styles[k])
        rows.append("".join(row))
    out.append("--- style")
    out += rows
    out.append("--- legend (fg,bg,bold)")
    out += [f"{v} = {k[0]},{k[1]},{k[2]}" for k, v in styles.items()]
    return "\n".join(out) + "\n"


def check(name: str, g) -> None:
    path = GOLDEN / f"{name}.txt"
    got = dump(g)
    if os.environ.get("UPDATE_GOLDEN") or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(got, encoding="utf-8")
        if not os.environ.get("UPDATE_GOLDEN"):
            pytest.fail(f"golden {name} did not exist; created, review and re-run")
        return
    assert got == path.read_text(encoding="utf-8")


def rig(cols, rows, prof, mode="operate", keys=None):
    clock = FakeClock(1_800_000_000.0)
    kb = {"mode": mode, "hints": "always", "dashboards": ["alt"], **({"keys": keys} if keys else {})}
    r = Rig(clock, kb, profile=PROFILES[prof], cols=cols, rows=rows)
    r.store.publish("nas", Snapshot(items=(
        Item("disk-volume1", "volume1 degraded", Severity.CRIT, "RAID: 1 of 4 disks failed; rebuild not started"),
        Item("fan", "fan 2 slow", Severity.WARN, "2100 rpm, expected 3000"))))
    r.store.publish("nas2", Snapshot(items=(Item("ups", "ups on battery", Severity.CRIT, "runtime 12 min"),)))
    r.pass_()
    return r


STATES = ["hints", "help", "problem", "box", "chooser", "confirm"]


def drive(r, state):
    if state == "hints":
        r.key("down", "down")
    elif state == "help":
        r.key("?")
    elif state == "problem":
        r.key("down", "enter")
    elif state == "box":
        r.key("tab", "enter")
    elif state == "chooser":
        r.key("d")
    elif state == "confirm":
        r.key("A")
    return r.v.last_grid


@pytest.mark.parametrize("prof", sorted(PROFILES))
@pytest.mark.parametrize("cols,rows", SIZES)
@pytest.mark.parametrize("state", STATES)
def test_golden(state, cols, rows, prof):
    r = rig(cols, rows, prof)
    base = r.v.last_grid
    g = drive(r, state)
    check(f"{state}_{cols}x{rows}_{prof}", g)
    if state in ("help", "problem", "box", "chooser", "confirm"):
        assert r.v.keys.overlay is not None
        # an overlay never covers the header row or the footer row
        header = lambda grid: grid.row_text(0)[: cols - 30]  # the clock part can change; the left part must not
        assert header(g) == header(base)
        foot = lambda grid: grid.row_text(rows - 1)
        assert foot(g)[:12] == foot(base)[:12]
        for y in (0, rows - 1):
            assert all(g.get(x, y)[0] == base.get(x, y)[0] for x in range(0, min(cols, 12)))


@pytest.mark.parametrize("prof", sorted(PROFILES))
def test_selection_is_readable_without_colour(prof):
    """Never colour alone: the selected row has ``>`` and reverse video (grey on black swapped), and the focused
    box title is bracketed, in every profile."""
    r = rig(160, 45, prof)
    g = drive(r, "hints")
    sel = [y for y in range(g.rows) if g.get(1, y)[0] == ord(">") or ">" in g.row_text(y)[:3]]
    assert sel
    y = sel[0]
    from ttywall.render import overlays as O

    assert (g.get(5, y)[1], g.get(5, y)[2]) == (O.REV_FG, O.REV_BG)
    assert "[ PROBLEMS ]" in g.row_text(0 + 1)


@pytest.mark.parametrize("prof", sorted(PROFILES))
def test_navigate_hint_bar_has_no_operate_keys(prof):
    r = rig(240, 67, prof, mode="navigate")
    foot = r.v.last_grid.row_text(66)
    assert "? help" in foot and "a ack" not in foot and "m mute" not in foot


def test_stock_font_profile_only_uses_glyphs_the_console_has():
    from tests.render.test_layout import STOCK_FONT_EXTRA

    for state in STATES:
        r = rig(160, 45, "linux")
        g = drive(r, state)
        text = "".join(g.text_lines())
        bad = {c for c in text if ord(c) > 0x7E and c not in STOCK_FONT_EXTRA}
        assert not bad, (state, bad)


CUSTOM = {"k": "p2", "h": {"page": "p3"}, "x": {"screen": "toggle"}, "f6": {"identify": True}}


@pytest.mark.parametrize("prof", sorted(PROFILES))
@pytest.mark.parametrize("cols,rows", SIZES)
@pytest.mark.parametrize("state", ["hints", "help"])
def test_golden_custom_keys(state, cols, rows, prof):
    """Custom keys (#155): after the built-in hints, ``? help`` last; a 'Custom keys' section in the help."""
    r = rig(cols, rows, prof, keys=CUSTOM)
    g = drive(r, state)
    check(f"custom_{state}_{cols}x{rows}_{prof}", g)
    if state == "hints" and cols >= 160:
        foot = g.row_text(rows - 1)
        assert foot.index("m mute") < foot.index("F6 identify") < foot.index("? help")
    if state == "help" and cols >= 160:
        assert "Custom keys" in "".join(g.text_lines())
