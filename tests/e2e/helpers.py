"""Shared helpers for the page editor e2e tests."""

from __future__ import annotations

import time

OVERLAY_BOXES = "#pe-overlay .pe-b"


def settle(pg, boxes: str = OVERLAY_BOXES) -> None:
    """The boxes slide (CSS transition, 150 ms) after a drop or a refused drag, and again when the server's answer to the
    move arrives: wait until no animation runs and the boxes (`boxes` = their selector) have not moved for 300 ms. Call it
    before reading box positions right after a drop: a fixed sleep is a race."""
    snap = "(sel) => [document.getAnimations().length, [...document.querySelectorAll(sel)].map(b => { " \
           "const r = b.getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })]"
    last, calm, end = None, 0, time.monotonic() + 10
    while calm < 6 and time.monotonic() < end:
        now = pg.evaluate(snap, boxes)
        calm = calm + 1 if now == last and now[0] == 0 else 0
        last = now
        pg.wait_for_timeout(50)
    assert calm >= 6, "the boxes never came to rest"


def section(pg, name: str) -> None:
    """Choose a section in the side menu: its tab, or the select a long menu becomes on a narrow screen (#756)."""
    pg.wait_for_load_state("load")
    if pg.locator("select.sidenav-select").is_visible():
        pg.select_option("select.sidenav-select", "#" + name)
    else:
        pg.click(f"#tabl-{name}")
