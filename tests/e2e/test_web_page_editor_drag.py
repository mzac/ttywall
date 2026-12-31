"""Dragging boxes in the page editor, Grafana style (issue #15): the box follows the pointer, a placeholder shows where it
lands, the others move aside live, Esc cancels, a drop equals the placeholder and the server agrees; nothing overlaps.
Real pointer events at 1280x800, CDP touch events at 390x844. Skipped without /usr/bin/chromium or Playwright."""

from __future__ import annotations

import random

import pytest

from tests.e2e.helpers import settle
from tests.e2e.test_web_page_editor import (BOXES, CHROMIUM, DESKTOP, PHONE, base, cell_px, centre,  # noqa: F401
                                            open_editor, overlap_free, set_boxes, sync_playwright, two_boxes)

pytestmark = pytest.mark.skipif(not __import__("os").path.exists(CHROMIUM), reason="needs /usr/bin/chromium")
TILED = [[c * 4, r * 4, 4, 4] for r in range(3) for c in range(3)]
UNDO = "(() => [document.querySelector('#pe-undo').disabled, document.querySelector('#pe-redo').disabled])()"


def tiled_page(pg, boxes, page_id):
    """A page with exactly these boxes (all clocks), written through the API and opened in the editor: a fresh undo history."""
    page = {"grid": {"cols": 12, "rows": 12}, "boxes": [{"widget": "clk.clock", "at": a} for a in boxes]}
    err = pg.evaluate("""async ([id, page]) => {
      const r = await fetch('api/v1/pages/' + id, {method: 'PUT', credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': document.querySelector('meta[name=csrf-token]').content},
        body: JSON.stringify(page)});
      return r.ok ? '' : await r.text(); }""", [page_id, page])
    assert err == "", err
    pg.reload()
    pg.locator("#pages tbody tr", has_text=page_id).locator("button:has-text('Edit')").click()
    pg.wait_for_selector("#pe-overlay .pe-b >> nth=1")
    pg.wait_for_function("() => document.querySelector('#pe-stage').style.width")
    pg.wait_for_selector("#preview span")
    assert pg.evaluate(BOXES) == boxes
    assert pg.evaluate(UNDO) == [True, True]
    pg.wait_for_timeout(500)  # the preview answered and the font fitted: the stage has its final size


def drag(pg, x, y, dx, dy, steps=12, trace=None, release=True):
    pg.mouse.move(x, y)
    pg.mouse.down()
    for k in range(1, steps + 1):
        pg.mouse.move(x + dx * k / steps, y + dy * k / steps)
        if trace is not None:
            trace.append(pg.evaluate(BOXES))
    if release:
        pg.mouse.up()


@pytest.fixture()
def desk(base):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, DESKTOP, "x")
            pg.click("#page-cancel")
            tiled_page(pg, TILED, "t" + str(random.randrange(10 ** 9)))
            yield pg
            assert [e for e in pg.errors if "422" not in e] == [], pg.errors
            ctx.close()
        finally:
            br.close()


def test_the_box_follows_the_pointer_the_placeholder_shows_the_landing_and_no_snap_back(desk):
    pg = desk
    previews = []
    pg.on("request", lambda r: previews.append(r.url) if r.url.endswith("/pages/preview") else None)
    cw, ch = cell_px(pg)
    x, y, _ = centre(pg, 0)
    trace = []
    pg.mouse.move(x, y); pg.mouse.down()
    n0 = len(previews)
    for k in range(1, 31):  # 12 cells to the right (well past the grid edge), in small steps
        pg.mouse.move(x + cw * 12 * k / 30, y)
        trace.append(pg.evaluate(BOXES)[0][0])
        if k == 10:
            lifted = pg.locator("#pe-overlay .pe-b.lift")
            assert lifted.count() == 1 and pg.locator("#pe-ph").is_visible()
            b = lifted.bounding_box()
            assert abs(b["x"] + b["width"] / 2 - (x + cw * 4)) < 4, (b, x)  # pixel for pixel under the pointer
            assert pg.evaluate("getComputedStyle(document.querySelector('#preview')).opacity") != "1"  # stale text is dimmed
    assert len(previews) == n0, "the preview must not reload under a drag"
    # once the box has left x=0 it never snaps back while the button is held; it ends in the last column
    left = [i for i, v in enumerate(trace) if v != 0]
    assert left and all(v != 0 for v in trace[left[0]:]), trace
    assert trace == sorted(trace) and trace[-1] == 8, trace
    pg.mouse.up()
    settle(pg)
    got = pg.evaluate(BOXES)
    assert got[0] == [8, 0, 4, 4] and overlap_free(got) and len(previews) == n0 + 1, (got, len(previews) - n0)
    assert pg.locator("#pe-overlay .pe-b.lift").count() == 0


def test_a_full_page_resizes_by_taking_space_from_the_neighbour(desk):
    pg = desk
    cw, ch = cell_px(pg)
    pg.locator("#pe-overlay .pe-b").nth(4).click()
    h = pg.locator("#pe-overlay .pe-b.sel .pe-h[data-z=e]")
    hb = h.bounding_box()
    assert hb["width"] >= 11
    drag(pg, hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2, cw * 1.1, 0)
    settle(pg)
    got = pg.evaluate(BOXES)
    assert got[4] == [4, 4, 5, 4] and got[5][0] == 9 and got[5][2] == 3 and overlap_free(got), got
    # further than the neighbour can give: it stops at its minimum and stays there (no jump back to the start)
    hb = pg.locator("#pe-overlay .pe-b.sel .pe-h[data-z=e]").bounding_box()
    tr = []
    drag(pg, hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2, cw * 9, 0, steps=18, trace=tr)
    settle(pg)
    widths = [t[4][2] for t in tr]
    assert widths == sorted(widths) and widths[-1] >= 5 and overlap_free(pg.evaluate(BOXES)), widths
    assert all(overlap_free(t) for t in tr)


def test_a_full_page_corner_resize_and_an_arrow_key_trade(desk):
    pg = desk
    cw, ch = cell_px(pg)
    pg.locator("#pe-overlay .pe-b").nth(4).click()
    hb = pg.locator("#pe-overlay .pe-b.sel .pe-h[data-z=se]").bounding_box()
    drag(pg, hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2, cw * 1.1, ch * 1.1)
    settle(pg)
    got = pg.evaluate(BOXES)  # the corner takes a column from the east box and a row from the south box
    assert got[4] == [4, 4, 5, 5] and got[5] == [9, 4, 3, 4] and got[7] == [4, 9, 4, 3] and overlap_free(got), got
    pg.keyboard.press("Control+z")
    assert pg.evaluate(BOXES) == TILED
    # one cell to the right has no room on a full page: the arrow key trades places with the neighbour instead
    pg.locator("#pe-overlay .pe-b").nth(4).focus()
    pg.keyboard.press("ArrowRight")
    settle(pg)
    got = pg.evaluate(BOXES)
    assert got[4] == [8, 4, 4, 4] and got[5] == [4, 4, 4, 4] and overlap_free(got), got


def test_esc_cancels_a_drag_and_a_drag_that_changes_nothing_leaves_no_undo_step(desk):
    pg = desk
    cw, ch = cell_px(pg)
    x, y, _ = centre(pg, 4)
    pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x - cw * 3, y, steps=8)
    assert pg.evaluate(BOXES)[4] != [4, 4, 4, 4]
    pg.keyboard.press("Escape")
    assert pg.evaluate(BOXES) == TILED and "cancelled" in pg.inner_text("#pe-status")
    pg.mouse.move(x - cw * 4, y, steps=3); pg.mouse.up()  # the rest of the gesture does nothing
    assert pg.evaluate(BOXES) == TILED and pg.evaluate(UNDO) == [True, True]
    # a wiggle that ends where it began, and a drag the page cannot follow
    drag(pg, x, y, cw * 0.3, ch * 0.3)
    drag(pg, x, y, cw * 1.2, 0)
    settle(pg)
    assert pg.evaluate(BOXES) == TILED and pg.evaluate(UNDO) == [True, True]


def test_undo_redo_and_the_drop_equals_what_the_server_says(desk):
    pg = desk
    cw, ch = cell_px(pg)
    x, y, _ = centre(pg, 4)
    drag(pg, x, y, -cw * 3, 0)  # the middle of the box is over the west box: they trade
    live = pg.evaluate(BOXES)
    assert live[4] == [0, 4, 4, 4] and live[3] == [4, 4, 4, 4] and overlap_free(live), live
    settle(pg)
    assert pg.evaluate(BOXES) == live  # the server answered the same
    assert pg.evaluate(UNDO) == [False, True]
    pg.locator("#pe-overlay .pe-b").nth(0).focus()
    pg.keyboard.press("Control+z")
    assert pg.evaluate(BOXES) == TILED and pg.evaluate(UNDO) == [True, False]
    pg.keyboard.press("Control+Shift+z")
    assert pg.evaluate(BOXES) == live
    pg.keyboard.press("Control+z"); pg.keyboard.press("Control+y")
    assert pg.evaluate(BOXES) == live


def test_random_drags_never_overlap_and_the_server_agrees(desk):
    pg = desk
    rng = random.Random(7)
    cw, ch = cell_px(pg)
    for n in range(24):
        boxes = pg.evaluate(BOXES)
        i = rng.randrange(len(boxes))
        b = pg.locator("#pe-overlay .pe-b").nth(i)
        if rng.random() < 0.5:  # a resize by a handle
            b.click()
            z = rng.choice(["e", "s", "w", "n", "se", "nw"])
            hb = pg.locator(f"#pe-overlay .pe-b.sel .pe-h[data-z={z}]").bounding_box()
            x, y = hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2
        else:
            x, y, _ = centre(pg, i)
        tr = []
        drag(pg, x, y, rng.uniform(-5, 5) * cw, rng.uniform(-5, 5) * ch, steps=10, trace=tr)
        assert all(overlap_free(t) for t in tr), (n, tr)
        after = pg.evaluate(BOXES)
        settle(pg)
        assert pg.evaluate(BOXES) == after and overlap_free(after), (n, after, pg.evaluate(BOXES))
        assert sum(w * h for _, _, w, h in after) <= 144
    assert pg.evaluate("document.querySelector('#pe-overlay').dataset.bad") == "no"


def test_gravity_floats_the_dropped_box_and_the_placeholder_shows_it(base):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, DESKTOP, "gravity")
            two_boxes(pg)
            set_boxes(pg, [[0, 0, 6, 4], [6, 0, 6, 4]])
            pg.check("#pe-float")  # gravity is opt-in
            cw, ch = cell_px(pg)
            x, y, _ = centre(pg, 1)
            pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x, y + ch * 5, steps=8)
            ph = pg.locator("#pe-ph").bounding_box(); st = pg.locator("#pe-stage").bounding_box()
            assert ph["y"] - st["y"] < ch * 1.5  # the placeholder is already up at the top
            pg.mouse.up()
            settle(pg)
            assert pg.evaluate(BOXES)[1] == [6, 0, 6, 4]
            ctx.close()
        finally:
            br.close()


@pytest.mark.parametrize("viewport,name", [(DESKTOP, "free"), (PHONE, "freephone")])
def test_a_dropped_box_stays_and_pack_up_closes_the_gap_and_undo_restores(base, viewport, name):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx, pg = open_editor(br, base, viewport, name)
            two_boxes(pg)
            set_boxes(pg, [[0, 0, 6, 4], [6, 0, 6, 4]])
            assert not pg.is_checked("#pe-float")
            if viewport is DESKTOP:
                ch = cell_px(pg)[1]
                x, y, _ = centre(pg, 1)
                pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x, y + ch * 2, steps=6); pg.mouse.move(x, y + ch * 3.1, steps=4)
                pg.mouse.up()
            else:  # on a phone the on-screen buttons move the selected box
                pg.locator("#pe-overlay .pe-b").nth(1).focus()
                for _ in range(3):
                    pg.click("#pe-down")
            settle(pg)
            moved = pg.evaluate(BOXES)
            assert moved[1][1] == 3 and moved[0] == [0, 0, 6, 4], moved  # it stays where it was dropped
            pg.click("#pe-pack")
            pg.wait_for_function("() => document.querySelector('#pe-status').textContent.includes('floated up')")
            assert pg.evaluate(BOXES)[1] == [6, 0, 6, 4]
            pg.click("#pe-undo")
            assert pg.evaluate(BOXES) == moved
            ctx.close()
        finally:
            br.close()


def test_touch_a_swipe_on_an_unselected_box_does_not_drag_and_handles_are_finger_sized(base):
    with sync_playwright() as p:
        br = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        try:
            ctx = br.new_context(viewport=PHONE, has_touch=True, is_mobile=True)
            pg = ctx.new_page()
            pg.goto(base + "login")
            pg.fill("#username", "admin"); pg.fill("#password", "e2e-editor-password-91")
            pg.keyboard.press("Enter")
            pg.wait_for_url(lambda u: not u.endswith("/login"))
            pg.goto(base + "pages")
            pg.click("#page-new")
            pg.click("#page-newboxes")
            pg.wait_for_selector(".modal.modal-editor #page-form")
            pg.wait_for_selector("#preview span")
            pg.wait_for_function("() => document.querySelector('#pe-stage').style.width")
            two_boxes(pg)
            pg.uncheck("#pe-float")
            set_boxes(pg, [[0, 0, 12, 5], [0, 5, 12, 7]])
            cdp = ctx.new_cdp_session(pg)

            def touch(kind, x=None, y=None):
                cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [] if x is None else [{"x": x, "y": y, "id": 1}]})

            def swipe(x, y, dy, steps=8):
                touch("touchStart", x, y)
                for k in range(1, steps + 1):
                    touch("touchMove", x, y + dy * k / steps); pg.wait_for_timeout(20)
                touch("touchEnd")

            start = pg.evaluate(BOXES)
            x, y, _ = centre(pg, 0)
            swipe(x, y, 60)  # nothing is selected: this is a scroll, not a drag
            assert pg.evaluate(BOXES) == start
            pg.locator("#pe-overlay .pe-b").nth(0).tap()  # the first tap selects
            assert pg.locator("#pe-overlay .pe-b.sel").count() == 1
            assert pg.evaluate("getComputedStyle(document.querySelector('#pe-overlay .pe-b.sel')).touchAction") == "none"
            assert pg.evaluate("getComputedStyle(document.querySelector('#pe-overlay .pe-b:not(.sel)')).touchAction") == "pan-y"
            hb = pg.locator("#pe-overlay .pe-b.sel .pe-h[data-z=s]").bounding_box()
            assert hb["width"] >= 12 and hb["height"] >= 12  # a finger on a 30 px box: a third of it at most
            ch = cell_px(pg)[1]
            swipe(hb["x"] + hb["width"] / 2, hb["y"] + hb["height"] / 2, -ch * 1.1)  # the south handle: one row shorter
            settle(pg)
            got = pg.evaluate(BOXES)
            assert got[0][3] == 4 and overlap_free(got), got
            ctx.close()
        finally:
            br.close()


STAGE = "(() => { const r = document.querySelector('#pe-stage').getBoundingClientRect(); return [r.x, r.y, r.width, r.height]; })()"


def same_box(a, b):
    """Within a pixel: layout rounding moves the stage by a fraction of a pixel between frames (CI saw 0.03 px); the
    #242 bug changed it by whole rows of the box tools."""
    return all(abs(p - q) < 1.0 for p, q in zip(a, b))


def test_selecting_and_dragging_never_resizes_the_preview(desk):
    """#242: picking a box used to re-wrap the box tools (the Collapse choice appeared), which shrank the preview under
    the pointer, so the lifted box and the placeholder were out of step with the text and the overlay jumped."""
    pg = desk
    before = pg.evaluate(STAGE)
    x, y, _ = centre(pg, 0)
    pg.mouse.move(x, y); pg.mouse.down()  # the press selects the box and starts the drag
    for k in range(1, 9):
        pg.mouse.move(x + 14 * k, y + 6 * k)
        assert same_box(pg.evaluate(STAGE), before), k
    pg.mouse.up()
    settle(pg)
    assert same_box(pg.evaluate(STAGE), before)
    pg.locator("#pe-overlay .pe-b").nth(4).click()
    settle(pg)
    assert same_box(pg.evaluate(STAGE), before)
    # every overlay box stays inside the preview
    ok = pg.evaluate("""() => { const s = document.querySelector('#pe-stage').getBoundingClientRect(), g = [+document.querySelector('#page-cols').value, +document.querySelector('#page-rows').value];
      return Array.from(document.querySelectorAll('#pe-overlay .pe-b')).every(b => { const r = b.getBoundingClientRect();
        return r.x >= s.x - 1 && r.y >= s.y - 1 && r.right <= s.right + 1 && r.bottom <= s.bottom + 1; }); }""")
    assert ok
